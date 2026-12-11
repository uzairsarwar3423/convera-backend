"""Private object storage helper for downloading inputs and uploading results to Cloudinary."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Protocol

import cloudinary
import cloudinary.uploader
import httpx

from convera_engine.config import EngineConfig
from convera_engine.core.errors import PermanentJobError, TransientJobError


class StorageClient(Protocol):
    """Abstraction over signed download and private raw upload operations."""

    async def download_to_path(self, signed_url: str, destination: Path) -> Path: ...

    async def upload_private_raw(self, source_path: Path, public_id: str) -> dict[str, object]: ...


class CloudinaryStorageClient:
    """Streams signed input files via a pooled HTTP client and uploads results to Cloudinary."""

    def __init__(self, config: EngineConfig) -> None:
        self._configured = bool(
            config.cloudinary_cloud_name
            and config.cloudinary_api_key
            and config.cloudinary_api_secret
        )
        self._http_client: httpx.AsyncClient | None = None
        if self._configured:
            cloudinary.config(
                cloud_name=config.cloudinary_cloud_name,
                api_key=config.cloudinary_api_key,
                api_secret=config.cloudinary_api_secret,
                secure=True,
            )

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(
                timeout=httpx.Timeout(60.0),
                limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
                follow_redirects=False,
            )
        return self._http_client

    async def close(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()
            self._http_client = None

    async def download_to_path(self, signed_url: str, destination: Path) -> Path:
        try:
            client = self._get_client()
            async with client.stream("GET", signed_url) as response:
                if response.status_code in {401, 403, 404, 410}:
                    raise PermanentJobError(
                        "INPUT_EXPIRED",
                        f"Input asset unavailable (HTTP {response.status_code}).",
                    )
                if response.status_code >= 500:
                    raise TransientJobError(
                        "STORAGE_NETWORK_ERROR",
                        f"Storage server returned HTTP {response.status_code}.",
                    )
                response.raise_for_status()
                with destination.open("wb") as handle:
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        handle.write(chunk)
            return destination
        except (PermanentJobError, TransientJobError):
            raise
        except httpx.HTTPError as exc:
            raise TransientJobError("STORAGE_NETWORK_ERROR", f"Download failed: {exc}") from exc

    async def upload_private_raw(self, source_path: Path, public_id: str) -> dict[str, object]:
        if not self._configured:
            raise PermanentJobError(
                "STORAGE_CONFIG_ERROR", "Cloudinary credentials are not configured on worker."
            )

        def _sync_upload() -> dict[str, object]:
            return cloudinary.uploader.upload(
                str(source_path),
                resource_type="raw",
                type="authenticated",
                public_id=public_id,
                overwrite=False,
                unique_filename=False,
            )

        try:
            result = await asyncio.to_thread(_sync_upload)
            return {
                "publicId": str(result["public_id"]),
                "bytes": int(result["bytes"]),
                "resourceType": "raw",
                "deliveryType": "authenticated",
            }
        except Exception as exc:
            raise TransientJobError("STORAGE_NETWORK_ERROR", f"Upload failed: {exc}") from exc

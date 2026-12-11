"""Environment configuration loader for Convera Python Engine."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """Immutable runtime configuration for a Python conversion worker."""

    env: str
    redis_url: str
    cloudinary_cloud_name: str
    cloudinary_api_key: str
    cloudinary_api_secret: str
    cloudinary_root_folder: str
    job_payload_encryption_key: str
    worker_queue_name: str
    worker_concurrency: int
    unoserver_host: str
    unoserver_port: int
    temp_work_dir: Path
    max_job_timeout_seconds: int
    max_pdf_pages: int
    max_ocr_pages: int
    max_ooxml_uncompressed_bytes: int
    max_zip_compression_ratio: float
    health_port: int = 8087
    health_host: str = "0.0.0.0"

    @classmethod
    def from_env(cls) -> EngineConfig:
        """Build configuration from environment variables with safe development defaults."""
        return cls(
            env=os.getenv("ENV", "development"),
            redis_url=os.getenv("REDIS_URL", "redis://localhost:6379"),
            cloudinary_cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME", ""),
            cloudinary_api_key=os.getenv("CLOUDINARY_API_KEY", ""),
            cloudinary_api_secret=os.getenv("CLOUDINARY_API_SECRET", ""),
            cloudinary_root_folder=os.getenv("CLOUDINARY_ROOT_FOLDER", "convera/dev"),
            job_payload_encryption_key=os.getenv("JOB_PAYLOAD_ENCRYPTION_KEY", ""),
            worker_queue_name=os.getenv("WORKER_QUEUE_NAME", "convert-fast"),
            worker_concurrency=int(os.getenv("WORKER_CONCURRENCY", "4")),
            unoserver_host=os.getenv("UNOSERVER_HOST", "127.0.0.1"),
            unoserver_port=int(os.getenv("UNOSERVER_PORT", "2003")),
            temp_work_dir=Path(os.getenv("TEMP_WORK_DIR", "/tmp/convera-jobs")),
            max_job_timeout_seconds=int(os.getenv("MAX_JOB_TIMEOUT_SECONDS", "180")),
            max_pdf_pages=int(os.getenv("MAX_PDF_PAGES", "200")),
            max_ocr_pages=int(os.getenv("MAX_OCR_PAGES", "30")),
            max_ooxml_uncompressed_bytes=int(
                os.getenv("MAX_OOXML_UNCOMPRESSED_BYTES", str(250 * 1024 * 1024))
            ),
            max_zip_compression_ratio=float(os.getenv("MAX_ZIP_COMPRESSION_RATIO", "100.0")),
            health_port=int(os.getenv("HEALTH_PORT", "8087")),
            health_host=os.getenv("HEALTH_HOST", "0.0.0.0"),
        )

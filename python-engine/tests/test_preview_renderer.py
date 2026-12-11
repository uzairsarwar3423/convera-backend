"""Tests for on-demand multi-format in-app document preview rendering."""

from __future__ import annotations

import io
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

import docx
import openpyxl
import pikepdf
import pptx
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from PIL import Image, ImageDraw

from convera_engine.config import EngineConfig
from convera_engine.core.preview_renderer import run_preview_render_job
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool

HAS_LIBREOFFICE = shutil.which("libreoffice") is not None or shutil.which("soffice") is not None


class _LocalMockStorage:
    def __init__(self, source_map: dict[str, Path]) -> None:
        self.source_map = source_map
        self.uploads: dict[str, Path] = {}

    async def download_to_path(self, signed_url: str, destination: Path) -> Path:
        src = self.source_map[signed_url]
        destination.write_bytes(src.read_bytes())
        return destination

    async def upload_private_raw(self, source_path: Path, public_id: str) -> dict[str, object]:
        data = source_path.read_bytes()
        assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        return {"publicId": public_id, "bytes": len(data)}


class _CaptureEvents:
    def __init__(self) -> None:
        self.last_reply: dict[str, Any] | None = None
        self.last_manifest: dict[str, Any] | None = None
        self.last_blobs: dict[int, bytes] | None = None

    async def publish_preview_result(
        self,
        *,
        job_id: str,
        reply_key: str,
        manifest_key: str | None,
        manifest: dict[str, Any] | None,
        page_blobs: dict[int, bytes] | None = None,
        reply_payload: dict[str, Any],
        ttl_seconds: int = 3600,
    ) -> None:
        _ = (job_id, reply_key, manifest_key, ttl_seconds)
        self.last_reply = reply_payload
        self.last_manifest = manifest
        self.last_blobs = page_blobs


def _cfg(tmp_path: Path) -> EngineConfig:
    return EngineConfig(
        env="test",
        redis_url="redis://localhost:6379",
        worker_queue_name="convert-office",
        worker_concurrency=1,
        temp_work_dir=tmp_path / "work",
        cloudinary_cloud_name=None,
        cloudinary_api_key=None,
        cloudinary_api_secret=None,
        cloudinary_root_folder="convera/test",
        job_payload_encryption_key="a" * 64,
        max_pdf_pages=200,
        max_job_timeout_seconds=120,
        max_ooxml_uncompressed_bytes=50 * 1024 * 1024,
        max_zip_compression_ratio=100.0,
        unoserver_host="127.0.0.1",
        unoserver_port=2002,
        max_ocr_pages=30,
    )


async def test_preview_renderer_pdf_zip_and_encrypted_pdf(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.temp_work_dir.mkdir(parents=True, exist_ok=True)

    # Plain & protected PDFs
    plain_pdf = tmp_path / "sample.pdf"
    locked_pdf = tmp_path / "locked.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page(page_size=(595, 842))
        pdf.add_blank_page(page_size=(842, 595))
        pdf.save(plain_pdf)
        pdf.save(
            locked_pdf,
            encryption=pikepdf.Encryption(user="pass123", owner="owner123", R=4),
        )

    # ZIP containing 2 PNGs
    zip_path = tmp_path / "pages.zip"
    im = Image.new("RGB", (300, 200), (240, 248, 255))
    ImageDraw.Draw(im).rectangle([30, 30, 270, 170], fill=(37, 99, 235))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("page_1.png", buf.getvalue())
        zf.writestr("page_2.png", buf.getvalue())

    storage = _LocalMockStorage(
        {
            "u://plain": plain_pdf,
            "u://locked": locked_pdf,
            "u://zip": zip_path,
        }
    )

    ev_plain = _CaptureEvents()
    res_plain = await run_preview_render_job(
        {
            "kind": "preview_render",
            "jobId": "job_prev_1",
            "deviceId": "dev1",
            "extension": ".pdf",
            "signedUrl": "u://plain",
            "fromPage": 1,
            "toPage": 1,
            "replyKey": "r1",
            "manifestKey": "m1",
        },
        config=cfg,
        storage=storage,  # type: ignore[arg-type]
        events=ev_plain,
    )
    assert res_plain["pageCount"] == 1
    assert res_plain["totalPages"] == 2
    assert res_plain["hasMore"] is True
    assert ev_plain.last_reply is not None and ev_plain.last_reply["ok"] is True

    # Page 2 batch slice
    ev_plain_p2 = _CaptureEvents()
    res_plain_p2 = await run_preview_render_job(
        {
            "kind": "preview_render",
            "jobId": "job_prev_1",
            "deviceId": "dev1",
            "extension": ".pdf",
            "signedUrl": "u://plain",
            "fromPage": 2,
            "toPage": 10,
            "replyKey": "r1b",
            "manifestKey": "m1",
        },
        config=cfg,
        storage=storage,  # type: ignore[arg-type]
        events=ev_plain_p2,
    )
    assert res_plain_p2["pages"][0]["pageNumber"] == 2
    assert res_plain_p2["hasMore"] is False

    # Locked PDF without password -> PASSWORD_REQUIRED
    ev_locked = _CaptureEvents()
    res_locked = await run_preview_render_job(
        {
            "kind": "preview_render",
            "jobId": "job_prev_2",
            "deviceId": "dev1",
            "extension": ".pdf",
            "signedUrl": "u://locked",
            "replyKey": "r2",
            "manifestKey": "m2",
        },
        config=cfg,
        storage=storage,  # type: ignore[arg-type]
        events=ev_locked,
    )
    assert res_locked["errorCode"] == "PASSWORD_REQUIRED"

    # Locked PDF with valid encryptedPassword -> succeeds without caching
    ev_unlock = _CaptureEvents()
    key_bytes = bytes.fromhex(cfg.job_payload_encryption_key)
    iv = os.urandom(12)
    combined = AESGCM(key_bytes).encrypt(iv, b"pass123", None)
    enc_pwd = f"{iv.hex()}:{combined[-16:].hex()}:{combined[:-16].hex()}"
    res_unlock = await run_preview_render_job(
        {
            "kind": "preview_render",
            "jobId": "job_prev_2",
            "deviceId": "dev1",
            "extension": ".pdf",
            "signedUrl": "u://locked",
            "replyKey": "r2u",
            "manifestKey": "m2",
            "encryptedPassword": enc_pwd,
        },
        config=cfg,
        storage=storage,  # type: ignore[arg-type]
        events=ev_unlock,
    )
    assert res_unlock["pageCount"] == 2
    assert ev_unlock.last_manifest is None

    # ZIP image extraction
    ev_zip = _CaptureEvents()
    res_zip = await run_preview_render_job(
        {
            "kind": "preview_render",
            "jobId": "job_prev_3",
            "deviceId": "dev1",
            "extension": ".zip",
            "signedUrl": "u://zip",
            "replyKey": "r3",
            "manifestKey": "m3",
        },
        config=cfg,
        storage=storage,  # type: ignore[arg-type]
        events=ev_zip,
    )
    assert res_zip["pageCount"] == 2


@pytest.mark.skipif(not HAS_LIBREOFFICE, reason="LibreOffice required for Office previews")
async def test_preview_renderer_docx_pptx_and_xlsx(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.temp_work_dir.mkdir(parents=True, exist_ok=True)

    doc_p = tmp_path / "doc.docx"
    d = docx.Document()
    d.add_heading("Convera Word Preview", level=1)
    d.add_paragraph("Renders crisp in-app mobile pages.")
    d.save(doc_p)

    ppt_p = tmp_path / "deck.pptx"
    prs = pptx.Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    tb = s.shapes.add_textbox(
        pptx.util.Inches(1), pptx.util.Inches(1), pptx.util.Inches(6), pptx.util.Inches(1)
    )
    tb.text_frame.text = "Convera PPT Preview"
    prs.save(ppt_p)

    xlsx_p = tmp_path / "sheet.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["Metric", "Value"])
    ws.append(["Status", "Ready"])
    wb.save(xlsx_p)

    storage = _LocalMockStorage({"u://doc": doc_p, "u://ppt": ppt_p, "u://xlsx": xlsx_p})
    try:
        for idx, (ext, url) in enumerate(
            [(".docx", "u://doc"), (".pptx", "u://ppt"), (".xlsx", "u://xlsx")], start=1
        ):
            ev = _CaptureEvents()
            res = await run_preview_render_job(
                {
                    "kind": "preview_render",
                    "jobId": f"job_off_{idx}",
                    "deviceId": "dev1",
                    "extension": ext,
                    "signedUrl": url,
                    "replyKey": f"ro_{idx}",
                    "manifestKey": f"mo_{idx}",
                },
                config=cfg,
                storage=storage,  # type: ignore[arg-type]
                events=ev,
            )
            assert res["pageCount"] >= 1
    finally:
        await get_warm_libreoffice_pool().shutdown()

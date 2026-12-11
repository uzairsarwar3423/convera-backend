"""Concurrent LibreOffice stress test verifying isolated UserInstallation profiles."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pikepdf
import pytest

from convera_engine.libreoffice.runner import LibreOfficeRunner


@pytest.mark.skipif(
    shutil.which("libreoffice") is None and shutil.which("soffice") is None,
    reason="LibreOffice binary not available on host (runs inside python-engine Docker container)",
)
async def test_concurrent_libreoffice_conversions_avoid_lock_collisions(tmp_path: Path) -> None:
    runner = LibreOfficeRunner(timeout_seconds=60)
    inputs: list[Path] = []
    for i in range(4):
        src = tmp_path / f"doc_{i}.txt"
        src.write_text(f"Convera concurrency test document #{i}\n", encoding="utf-8")
        inputs.append(src)

    out_dir = tmp_path / "outputs"
    results = await asyncio.gather(
        *[runner.convert(src, out_dir, "pdf", profile_base_dir=tmp_path) for src in inputs]
    )

    assert len(results) == 4
    for pdf_path in results:
        assert pdf_path.is_file()
        assert pdf_path.stat().st_size > 0
        with pikepdf.open(pdf_path) as pdf:
            assert len(pdf.pages) >= 1

    # Ensure isolated profile directories were all cleaned up
    leftover_profiles = list(tmp_path.glob("lo-profile-*"))
    assert leftover_profiles == []

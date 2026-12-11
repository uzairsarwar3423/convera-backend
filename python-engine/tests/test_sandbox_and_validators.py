"""Tests for JobSandbox isolation and input/output binary security validators."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pikepdf
import pytest

from convera_engine.core.errors import PermanentJobError
from convera_engine.core.sandbox import JobSandbox
from convera_engine.security.validators import (
    validate_input_file,
    validate_ooxml_zip_safety,
    validate_output_file,
    validate_pdf_safety,
)


def _create_sample_pdf(path: Path, pages: int = 1, password: str | None = None) -> None:
    with pikepdf.Pdf.new() as pdf:
        for _ in range(pages):
            pdf.add_blank_page(page_size=(595, 842))
        if password:
            pdf.save(
                path,
                encryption=pikepdf.Encryption(user=password, owner=password, R=6),
            )
        else:
            pdf.save(path)


def test_sandbox_cleans_up_on_exception_and_blocks_traversal(tmp_path: Path) -> None:
    sandbox = JobSandbox(tmp_path, "job_12345678")
    with pytest.raises(RuntimeError), sandbox as sb:
        sample = sb.safe_input_path("../../evil.pdf")
        assert sample.parent == sb.inputs_dir.resolve()
        sample.write_bytes(b"hello")
        assert sb.root.exists()
        raise RuntimeError("boom")

    assert not sandbox.root.exists()


def test_validate_pdf_detects_encryption_corruption_and_page_limit(tmp_path: Path) -> None:
    valid_pdf = tmp_path / "valid.pdf"
    _create_sample_pdf(valid_pdf, pages=3)
    assert validate_input_file(valid_pdf, ".pdf", max_pages=10) == 3

    encrypted_pdf = tmp_path / "locked.pdf"
    _create_sample_pdf(encrypted_pdf, pages=1, password="secret")
    with pytest.raises(PermanentJobError) as exc_info:
        validate_pdf_safety(encrypted_pdf)
    assert exc_info.value.code == "ENCRYPTED_INPUT_UNSUPPORTED"

    too_many = tmp_path / "large.pdf"
    _create_sample_pdf(too_many, pages=5)
    with pytest.raises(PermanentJobError) as page_exc:
        validate_pdf_safety(too_many, max_pages=4)
    assert page_exc.value.code == "PAGE_LIMIT_EXCEEDED"

    spoofed = tmp_path / "spoofed.pdf"
    spoofed.write_bytes(b"MZ\x90\x00not-a-pdf")
    with pytest.raises(PermanentJobError) as spoof_exc:
        validate_input_file(spoofed, ".pdf")
    assert spoof_exc.value.code == "INVALID_FILE_FORMAT"


def test_validate_ooxml_zip_blocks_ratio_bomb_and_traversal(tmp_path: Path) -> None:
    bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"A" * (512 * 1024))

    with pytest.raises(PermanentJobError) as exc_info:
        validate_ooxml_zip_safety(bomb, ".docx", max_ratio=5.0)
    assert exc_info.value.code == "INVALID_FILE_FORMAT"

    traversal = tmp_path / "traversal.docx"
    with zipfile.ZipFile(traversal, "w") as zf:
        zf.writestr("../../outside.txt", b"hack")

    with pytest.raises(PermanentJobError) as trav_exc:
        validate_ooxml_zip_safety(traversal, ".docx")
    assert trav_exc.value.code == "INVALID_FILE_FORMAT"


def test_validate_output_file_verifies_pdf_structure(tmp_path: Path) -> None:
    out_pdf = tmp_path / "out.pdf"
    _create_sample_pdf(out_pdf, pages=2)
    validate_output_file(out_pdf, ".pdf")

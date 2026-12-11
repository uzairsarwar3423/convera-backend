"""Tool 14: Protect PDF (`protect-pdf`) using pikepdf AES-256 (R=6) encryption."""

from __future__ import annotations

import secrets

import pikepdf

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult


async def convert_protect_pdf(ctx: ConverterContext) -> ConverterResult:
    """Encrypt a PDF using AES-256 (PDF 2.0 R=6) without persisting or logging passwords."""
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local input file.")

    user_password = ctx.secrets.get("userPassword", "")
    if not user_password or len(user_password) < 6:
        raise PermanentJobError(
            "VALIDATION_ERROR", "A valid userPassword (minimum 6 characters) is required."
        )

    owner_password = ctx.secrets.get("ownerPassword") or secrets.token_urlsafe(32)
    allow_printing = bool(ctx.options.get("allowPrinting", True))
    allow_copying = bool(ctx.options.get("allowCopying", False))

    await ctx.emit_stage("converting", "Encrypting PDF with AES-256...")
    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "_protected", ".pdf"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)

    permissions = pikepdf.Permissions(
        print_highres=allow_printing,
        print_lowres=allow_printing,
        extract=allow_copying,
        modify_assembly=False,
        modify_annotation=False,
        modify_form=False,
        modify_other=False,
    )

    with pikepdf.open(src_spec.local_path) as pdf:
        pdf.save(
            out_path,
            encryption=pikepdf.Encryption(
                user=user_password,
                owner=owner_password,
                R=6,
                allow=permissions,
            ),
        )

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pdf",
        output_mime_type="application/pdf",
        allow_encrypted_pdf=True,
        metadata={"encryption": "AES-256", "allowPrinting": allow_printing},
    )

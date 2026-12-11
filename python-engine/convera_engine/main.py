"""CLI entrypoint for launching a Convera Python conversion worker."""

from __future__ import annotations

import asyncio

from convera_engine.config import EngineConfig
from convera_engine.converters.compress_pdf import convert_compress_pdf
from convera_engine.converters.excel_to_pdf import convert_excel_to_pdf
from convera_engine.converters.image_to_pdf import convert_image_to_pdf
from convera_engine.converters.merge_pdf import convert_merge_pdf
from convera_engine.converters.pdf_to_excel import convert_pdf_to_excel
from convera_engine.converters.pdf_to_image import convert_pdf_to_image
from convera_engine.converters.pdf_to_ppt import convert_pdf_to_ppt
from convera_engine.converters.pdf_to_word import convert_pdf_to_word
from convera_engine.converters.ppt_to_pdf import convert_ppt_to_pdf
from convera_engine.converters.ppt_to_word import convert_ppt_to_word
from convera_engine.converters.protect_pdf import convert_protect_pdf
from convera_engine.converters.split_pdf import convert_split_pdf
from convera_engine.converters.word_to_pdf import convert_word_to_pdf
from convera_engine.converters.word_to_ppt import convert_word_to_ppt
from convera_engine.core.registry import ConverterRegistry
from convera_engine.core.worker import run_worker


def build_default_registry() -> ConverterRegistry:
    """Build the canonical converter registry containing all 14 Convera v1.0 tools."""
    registry = ConverterRegistry()
    # Wave 1 (7 tools)
    registry.register("split-pdf", convert_split_pdf)
    registry.register("merge-pdf", convert_merge_pdf)
    registry.register("protect-pdf", convert_protect_pdf)
    registry.register("compress-pdf", convert_compress_pdf)
    registry.register("image-to-pdf", convert_image_to_pdf)
    registry.register("pdf-to-image", convert_pdf_to_image)
    registry.register("word-to-pdf", convert_word_to_pdf)

    # Wave 2 (7 tools)
    registry.register("ppt-to-pdf", convert_ppt_to_pdf)
    registry.register("excel-to-pdf", convert_excel_to_pdf)
    registry.register("word-to-ppt", convert_word_to_ppt)
    registry.register("ppt-to-word", convert_ppt_to_word)
    registry.register("pdf-to-ppt", convert_pdf_to_ppt)
    registry.register("pdf-to-word", convert_pdf_to_word)
    registry.register("pdf-to-excel", convert_pdf_to_excel)
    return registry


def main() -> None:
    config = EngineConfig.from_env()
    registry = build_default_registry()
    asyncio.run(run_worker(config, registry))


if __name__ == "__main__":
    main()

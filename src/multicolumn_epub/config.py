"""Environment-driven portable paths and runtime configuration for multicolumn-pdf-to-epub."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Tuple

OUTPUT_DIR = Path(os.environ.get("MC_EPUB_OUTPUT_DIR", "./output"))
CLIPPINGS_DIR = Path(os.environ.get("MC_EPUB_CLIPPINGS_DIR", str(OUTPUT_DIR / "clippings")))
OBSIDIAN_VAULT_DIR = Path(os.environ.get("OBSIDIAN_VAULT_DIR", str(OUTPUT_DIR / "vault")))
LOCAL_SEARCH_BIN = os.environ.get("LOCAL_SEARCH_BIN", "")
OCR_VENV_PYTHON = os.environ.get("OCR_VENV_PYTHON", "")


def ensure_external_storage(create_subdirs: bool = True) -> Tuple[bool, str]:
    """Ensure local output directories exist without hardcoded host paths."""
    if create_subdirs:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        CLIPPINGS_DIR.mkdir(parents=True, exist_ok=True)
    return True, str(OUTPUT_DIR)

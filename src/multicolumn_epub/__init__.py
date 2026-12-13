"""Zero-Defect Multi-Column PDF to EPUB 3.3 & Obsidian Markdown Engine."""

from .article_ir import ArticleIR, BlockIR, FigureIR, apply_guarded_ops, build_article_ir, reflow_blocks, sanitize_text, validate_article_ir
from .deep_classifier import BIG_FOUR_CODES, classify_and_select_deep_articles, score_article_deterministic
from .deep_extractor import audit_article_text, detect_page_columns, extract_complete_article_text
from .epub_builder import build_deep_reading_epub, build_deep_reading_markdown, validate_epub
from .proofread import export_proofread_batches, merge_proofread_batches, validate_proofread_record
from .release_gate import publish_no_clobber, validate_formal_articles

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "ArticleIR",
    "BlockIR",
    "FigureIR",
    "BIG_FOUR_CODES",
    "apply_guarded_ops",
    "audit_article_text",
    "build_article_ir",
    "build_deep_reading_epub",
    "build_deep_reading_markdown",
    "classify_and_select_deep_articles",
    "detect_page_columns",
    "export_proofread_batches",
    "extract_complete_article_text",
    "merge_proofread_batches",
    "publish_no_clobber",
    "reflow_blocks",
    "sanitize_text",
    "score_article_deterministic",
    "validate_article_ir",
    "validate_epub",
    "validate_formal_articles",
    "validate_proofread_record",
]

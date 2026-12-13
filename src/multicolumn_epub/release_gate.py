"""Formal deep EPUB release checks and atomic no-clobber publication helpers."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from .article_ir import ArticleIR
from .deep_extractor import audit_article_text
from .proofread import _article_raw_text


def validate_formal_articles(articles: List[ArticleIR]) -> Dict[str, Any]:
    """Reject empty, duplicate, malformed, or incomplete final article bodies."""
    if not articles:
        raise ValueError("Formal proofread release gate failed: empty article selection")
    ids = [a.article_id for a in articles]
    if any(not aid for aid in ids) or len(set(ids)) != len(ids):
        raise ValueError("Formal proofread release gate failed: missing or duplicate stable article IDs")

    fingerprints: Dict[str, str] = {}
    total_words = 0
    for article in articles:
        text = _article_raw_text(article)
        normalized = " ".join(text.split()).casefold()
        if not normalized:
            raise ValueError(f"Formal proofread release gate failed: empty article body {article.article_id}")
        if any(ch in text for ch in ("\ufffd", "\ufffe", "\u00ad")):
            raise ValueError(
                f"Formal proofread release gate failed: undecoded or broken characters in {article.article_id}"
            )
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        if digest in fingerprints:
            raise ValueError(
                f"Formal proofread release gate failed: duplicate article body IDs "
                f"{fingerprints[digest]} and {article.article_id}"
            )
        fingerprints[digest] = article.article_id
        audit = audit_article_text(text, title=article.title, source_pages=article.source_pages)
        if audit.get("broken_word_count", 0):
            raise ValueError(f"Formal proofread release gate failed: broken words remain in {article.article_id}")
        if audit.get("chrome_bleed_hits"):
            raise ValueError(f"Formal proofread release gate failed: newspaper chrome remains in {article.article_id}")
        if audit.get("has_unresolved_jump") or re.search(
            r"(?:\.\.\.|…)[’”\"']*$|\[注：原报|[\ufffd\ufffe]", text
        ):
            raise ValueError(
                f"Formal proofread release gate failed: unresolved jump or truncation {article.article_id}"
            )
        if not audit.get("ends_clean"):
            raise ValueError(f"Formal proofread release gate failed: incomplete ending in {article.article_id}")
        total_words += len(text.split())
    return {"articles": len(articles), "total_words": total_words, "unique_bodies": len(fingerprints)}


def publish_no_clobber(staged_path: Path, destination: Path) -> None:
    """Atomically install a staged file via hard link, failing if a prior deliverable exists."""
    staged_path = Path(staged_path)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(staged_path, destination)
    except FileExistsError as exc:
        raise FileExistsError(f"Refusing to overwrite existing formal deliverable: {destination}") from exc
    finally:
        staged_path.unlink(missing_ok=True)

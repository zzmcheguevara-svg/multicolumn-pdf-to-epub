"""
Full-Text Proofreading Stage & Faithfulness Validation Gate (`multicolumn_epub.proofread`).

Bridges deterministic multi-column extraction with full-text proofreading:
  1. `export_proofread_batches`: splits selected `ArticleIR`s + quality audit telemetry
     into `proofread_in/batch_NN.json` with source-PDF SHA-256 digests and no-clobber checks.
  2. `validate_proofread_record`: ensures proofread text preserves original factual words
     (content-word overlap >= 0.78, or >= 0.50 with `removed_bleed=True`), rejects
     residual broken ligatures / newspaper chrome / untrusted truncation annotations,
     and requires clean sentence endings.
  3. `merge_proofread_batches`: validates `proofread_out/batch_*.json` (with optional
     `strict=True` release-gate enforcement) and updates each `ArticleIR`'s blocks and
     word counts cleanly.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .article_ir import ArticleIR, reflow_blocks, resolve_source_pdf, sanitize_text, validate_article_ir
from .deep_extractor import _BROKEN_LIGATURE_RE, _CHROME_STOP_LINE_RE, audit_article_text

_WORD_ALPHA_RE = re.compile(r"[a-z]{3,}")
_TRAILING_JUMP_RE = re.compile(
    r"(?i)\b(?:continued\s+on\s+(?:page\s+)?[a-z]?\d{1,3}|please\s+turn\s+to\s+page)\s*\.?\s*$"
)
_CLEAN_ENDING_RE = re.compile(r'[.!?]["”’\')\]]*\s*$')


def _article_raw_text(ir: ArticleIR) -> str:
    return "\n\n".join(b.text for b in ir.blocks if b.text.strip())


def _sha256_file(path: Path) -> str:
    """Compute the SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    """Atomically write bytes to a regular file, rejecting symlink targets."""
    target = Path(path)
    if target.is_symlink():
        raise FileExistsError(f"Refusing to write through symlink: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def export_proofread_batches(
    articles_ir: List[ArticleIR],
    out_dir: Path,
    source_dir: Optional[Path] = None,
    plans: Optional[List[Dict[str, Any]]] = None,
    batch_size: int = 5,
) -> Dict[str, Any]:
    """Export full extracted text and audit diagnostics into `proofread_in/batch_NN.json`."""
    if not articles_ir or batch_size <= 0:
        raise ValueError("No proofread records or invalid batch size")

    out_dir = Path(out_dir)
    in_dir = out_dir / "proofread_in"
    (out_dir / "proofread_out").mkdir(parents=True, exist_ok=True)
    in_dir.mkdir(parents=True, exist_ok=True)

    digests: Dict[Path, str] = {}
    records: List[Dict[str, Any]] = []
    needs_count = 0
    clean_end_count = 0

    for ir in articles_ir:
        raw_text = _article_raw_text(ir)
        audit = audit_article_text(raw_text, title=ir.title, source_pages=ir.source_pages)
        if audit["needs_proofread"]:
            needs_count += 1
        if audit["ends_clean"]:
            clean_end_count += 1

        pdf_p = resolve_source_pdf({"code": ir.code, "newspaper_en": ir.newspaper_en}, source_dir, plans)
        if pdf_p and pdf_p.is_file() and pdf_p not in digests:
            digests[pdf_p] = _sha256_file(pdf_p)
        records.append({
            "article_id": ir.article_id,
            "code": ir.code,
            "newspaper_en": ir.newspaper_en,
            "newspaper_zh": ir.newspaper_zh,
            "category": ir.category,
            "section": ir.section,
            "source_pages": ir.source_pages,
            "title": ir.title,
            "subtitle": ir.subtitle,
            "byline": ir.byline,
            "source_pdf_path": str(pdf_p) if pdf_p else "",
            "source_sha256": digests.get(pdf_p) if pdf_p else None,
            "raw_text": raw_text,
            "quality_audit": audit,
        })

    pending: Dict[Path, bytes] = {}
    batch_files: List[str] = []
    for idx in range(0, len(records), batch_size):
        chunk = records[idx : idx + batch_size]
        b_num = (idx // batch_size) + 1
        b_path = in_dir / f"batch_{b_num:02d}.json"
        payload = {"batch": b_num, "count": len(chunk), "articles": chunk}
        pending[b_path] = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        batch_files.append(str(b_path))

    for old in in_dir.glob("batch_*.json"):
        if old not in pending or old.is_symlink() or old.read_bytes() != pending[old]:
            raise FileExistsError("Different proof sources. Keep the current review and use a new directory.")
    for path, data in pending.items():
        if not path.exists():
            _atomic_write(path, data)

    return {
        "proofread_dir": str(out_dir),
        "in_dir": str(in_dir),
        "out_dir": str(out_dir / "proofread_out"),
        "batch_files": batch_files,
        "total_articles": len(records),
        "needs_proofread_count": needs_count,
        "ends_clean_count": clean_end_count,
    }


def validate_proofread_record(
    orig_text: str,
    proofread_text: str,
    removed_bleed: bool = False,
    appended_missing_ending: bool = False,
) -> Tuple[bool, List[str]]:
    """
    Verify proofread text stays strictly faithful to source prose while eliminating
    broken words, newspaper chrome bleed, and mid-sentence truncated endings.
    """
    errors: List[str] = []
    clean_orig = sanitize_text(orig_text)
    clean_new = sanitize_text(proofread_text)

    if re.search(r"\[注：原报[^\]]+\]\s*$", clean_new):
        errors.append("untrusted_editorial_ending_annotation")

    if len(clean_new.split()) < 40:
        errors.append(f"too_short_after_proofread:{len(clean_new.split())}")

    if "\ufffe" in clean_new or "\u00ad" in clean_new:
        errors.append("unresolved_soft_hyphen_chars")

    broken_ligs = _BROKEN_LIGATURE_RE.findall(clean_new)
    if broken_ligs:
        errors.append(f"broken_ligatures_remain:{broken_ligs[:3]}")

    if _CHROME_STOP_LINE_RE.search(clean_new) or _TRAILING_JUMP_RE.search(clean_new):
        errors.append("trailing_newspaper_chrome_or_jump_marker")

    if not _CLEAN_ENDING_RE.search(clean_new):
        errors.append("incomplete_sentence_ending")

    orig_seq = _WORD_ALPHA_RE.findall(clean_orig.lower())
    orig_words = set(orig_seq)
    new_words = set(_WORD_ALPHA_RE.findall(clean_new.lower()))
    orig_wc = max(1, len(clean_orig.split()))
    new_wc = len(clean_new.split())

    if orig_words and new_words:
        covered_orig = orig_words & new_words
        if len(covered_orig) < len(orig_words):
            for idx, tok in enumerate(orig_seq):
                if tok in covered_orig:
                    continue
                if (idx + 1 < len(orig_seq) and (tok + orig_seq[idx + 1]) in new_words) or (
                    idx > 0 and (orig_seq[idx - 1] + tok) in new_words
                ):
                    covered_orig.add(tok)
        denom = (
            min(len(orig_words), len(new_words))
            if (removed_bleed and new_wc < int(orig_wc * 0.70))
            else len(orig_words)
        )
        overlap = len(covered_orig) / max(1, denom)
        min_overlap = 0.50 if removed_bleed else 0.78
        if overlap < min_overlap:
            errors.append(f"low_word_overlap:{overlap:.2f}<{min_overlap:.2f}")

    max_ratio = 10.0 if appended_missing_ending else 1.45
    base_cap = 1800 if (appended_missing_ending and orig_wc <= 250) else 120
    if new_wc > max(base_cap, int(orig_wc * max_ratio)):
        errors.append(f"excessive_length_expansion:{new_wc}/{orig_wc}")

    return len(errors) == 0, errors


def _load_proofread_map(proofread_dir: Path) -> Dict[str, Dict[str, Any]]:
    out_dir = Path(proofread_dir) / "proofread_out"
    if not out_dir.is_dir():
        out_dir = Path(proofread_dir)
    records: Dict[str, Dict[str, Any]] = {}
    for p in sorted(out_dir.glob("batch_*.json")):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        items = payload.get("articles", []) if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and item.get("article_id"):
                records[str(item["article_id"])] = item
    return records


def _load_batches(
    out_dir: Path,
    filename: Optional[str] = None,
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """Load a proofread batch directory without silently accepting malformed or duplicate records."""
    if not out_dir.is_dir():
        return {}, [f"proofread_output_dir_missing:{out_dir}"]
    records: Dict[str, Dict[str, Any]] = {}
    errors: List[str] = []
    files = [out_dir / filename] if filename else sorted(out_dir.glob("batch_*.json"))
    if not files:
        errors.append("proofread_output_batches_missing")
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"invalid_json:{path.name}:{type(exc).__name__}")
            continue
        items = payload.get("articles") if isinstance(payload, dict) else payload
        if not isinstance(items, list):
            errors.append(f"invalid_articles_list:{path.name}")
            continue
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                errors.append(f"invalid_record:{path.name}:{idx}")
                continue
            aid = str(item.get("article_id") or "").strip()
            if not aid:
                errors.append(f"missing_article_id:{path.name}:{idx}")
            elif aid in records:
                errors.append(f"duplicate_article_id:{aid}")
            else:
                records[aid] = item
    return records, errors


def merge_proofread_batches(
    articles_ir: List[ArticleIR],
    proofread_dir: Path,
    *,
    strict: bool = False,
) -> Dict[str, Any]:
    """Validate and apply `proofread_out/batch_*.json` outputs onto ArticleIR objects."""
    if strict:
        pr_map, strict_errors = _load_batches(Path(proofread_dir) / "proofread_out")
        source_map, source_errors = _load_batches(Path(proofread_dir) / "proofread_in")
        digests: Dict[Path, str] = {}
        strict_errors.extend(source_errors)

        expected_ids = [ir.article_id for ir in articles_ir]
        if any(not aid for aid in expected_ids) or len(set(expected_ids)) != len(expected_ids):
            strict_errors.append("duplicate_selected_article_id")
        for aid in expected_ids:
            if aid not in pr_map:
                strict_errors.append(f"missing_proofread_article_id:{aid}")
            if aid not in source_map:
                strict_errors.append(f"missing_exported_source_article_id:{aid}")
        expected_set = set(expected_ids)
        for aid in pr_map:
            if aid not in expected_set:
                strict_errors.append(f"unexpected_proofread_article_id:{aid}")
        for aid in source_map:
            if aid not in expected_set:
                strict_errors.append(f"unexpected_exported_source_article_id:{aid}")

        for ir in articles_ir:
            rec = pr_map.get(ir.article_id)
            source_rec = source_map.get(ir.article_id)
            if source_rec:
                has_pdf_binding = bool(source_rec.get("source_sha256") or source_rec.get("source_pdf_path"))
                if has_pdf_binding:
                    src = Path(source_rec.get("source_pdf_path") or "")
                    if not src.is_file() or not source_rec.get("source_sha256"):
                        strict_errors.append(f"missing_pdf:{ir.article_id}")
                    else:
                        if src not in digests:
                            digests[src] = _sha256_file(src)
                        if (
                            digests[src] != source_rec["source_sha256"]
                            or ir.source_pages != source_rec.get("source_pages")
                        ):
                            strict_errors.append(f"source_edition_changed:{ir.article_id}")
                elif "source_pages" in source_rec and ir.source_pages != source_rec.get("source_pages"):
                    strict_errors.append(f"source_edition_changed:{ir.article_id}")

            if rec is not None:
                for key in ("removed_bleed", "appended_missing_ending"):
                    if key in rec and type(rec[key]) is not bool:
                        strict_errors.append(f"invalid_flag:{ir.article_id}:{key}")
                if (
                    any(
                        rec.get(key) is False
                        for key in ("source_verified", "full_body_verified", "continuations_verified")
                    )
                    or rec.get("input_truncated")
                ):
                    strict_errors.append(f"incomplete_review:{ir.article_id}")

            if source_rec is not None and str(source_rec.get("raw_text") or "").strip() != _article_raw_text(ir).strip():
                strict_errors.append(f"source_text_mismatch:{ir.article_id}")
            if rec is not None and "raw_text" in rec and (
                str(rec.get("raw_text") or "").strip() != _article_raw_text(ir).strip()
            ):
                strict_errors.append(f"output_source_text_mismatch:{ir.article_id}")

        if strict_errors:
            raise ValueError("Formal proofread release gate failed: " + "; ".join(strict_errors[:12]))
    else:
        pr_map = _load_proofread_map(proofread_dir)

    matched = 0
    applied = 0
    rejected: List[Dict[str, Any]] = []

    for ir in articles_ir:
        rec = pr_map.get(ir.article_id)
        if not rec:
            continue
        matched += 1
        orig_text = _article_raw_text(ir)
        new_text = str(rec.get("proofread_text") or "").strip()
        if not new_text:
            rejected.append({"article_id": ir.article_id, "errors": ["empty_proofread_text"]})
            continue

        ok, errs = validate_proofread_record(
            orig_text=orig_text,
            proofread_text=new_text,
            removed_bleed=bool(rec.get("removed_bleed", False)),
            appended_missing_ending=bool(rec.get("appended_missing_ending", False)),
        )
        if not ok:
            rejected.append({"article_id": ir.article_id, "errors": errs})
            continue

        new_blocks = reflow_blocks(new_text, ir.source_pages)
        if not new_blocks:
            rejected.append({"article_id": ir.article_id, "errors": ["reflow_produced_no_blocks"]})
            continue

        ir.blocks = new_blocks
        ir.word_count = len(new_text.split())
        if rec.get("verified_title"):
            ir.title = sanitize_text(rec["verified_title"])
        if rec.get("verified_subtitle"):
            ir.subtitle = sanitize_text(str(rec["verified_subtitle"]))
        validate_article_ir(ir)
        applied += 1

    ends_clean_final = sum(
        1 for ir in articles_ir if _CLEAN_ENDING_RE.search(_article_raw_text(ir))
    )
    result = {
        "total_articles": len(articles_ir),
        "matched": matched,
        "applied": applied,
        "rejected": rejected,
        "ends_clean_final": ends_clean_final,
    }
    if strict:
        if result["applied"] != len(articles_ir) or result["rejected"]:
            raise ValueError(
                "Formal proofread release gate failed: not every selected article passed proofread validation"
            )
        if result["ends_clean_final"] != len(articles_ir):
            raise ValueError("Formal proofread release gate failed: one or more article endings are incomplete")
    return result

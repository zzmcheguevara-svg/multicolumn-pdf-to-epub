"""
Gemini 3.8 Flash Batch Synthesis Engine (`news.synthesis`).

Generates structured, concise Chinese editorial overviews WITHOUT copying
verbatim OCR English prose, using Antigravity's native subagent batch workflow
(`synthesis/in/*.jsonl` -> `synthesis/out/*.jsonl`) merged strictly by `article_id`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def max_english_ngram_overlap(a: str, b: str, n: int = 8) -> int:
    """Return length n if two texts share >= n consecutive English words, else 0."""
    words_a = re.findall(r"[A-Za-z0-9'-]+", (a or "").lower())
    words_b = re.findall(r"[A-Za-z0-9'-]+", (b or "").lower())
    if len(words_a) < n or len(words_b) < n:
        return 0
    grams_a = {tuple(words_a[i : i + n]) for i in range(len(words_a) - n + 1)}
    for j in range(len(words_b) - n + 1):
        if tuple(words_b[j : j + n]) in grams_a:
            return n
    return 0


def prepare_synthesis_batches(
    articles: List[Dict[str, Any]],
    synthesis_dir: Path,
    max_per_batch: int = 20,
    only_missing: bool = True,
) -> Dict[str, Any]:
    """
    Shard validated articles by newspaper (`<= max_per_batch` items per `.jsonl` batch)
    into `synthesis_dir/in/`, stripping heavy layout geometry fields so synthesis
    workers stay fast and focused on journalistic essence.
    """
    in_dir = Path(synthesis_dir) / "in"
    out_dir = Path(synthesis_dir) / "out"
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Clear stale input batch files
    for old_f in in_dir.glob("batch_*.jsonl"):
        old_f.unlink()

    existing_out_ids = set()
    if only_missing:
        for out_f in sorted(out_dir.glob("batch_*.jsonl")):
            for line in out_f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    aid = rec.get("article_id")
                    if aid and has_cjk(rec.get("overview_zh", "")):
                        existing_out_ids.add(aid)
                except Exception:
                    continue

    # Group articles cleanly by newspaper code
    by_code: Dict[str, List[Dict[str, Any]]] = {}
    for a in articles:
        aid = a.get("article_id")
        if only_missing and (aid in existing_out_ids or (has_cjk(a.get("overview_zh", "")) and len(a.get("overview_zh", "")) >= 25)):
            continue
        code = a.get("code") or "NEWS"
        by_code.setdefault(code, []).append(a)

    batch_files: List[Dict[str, Any]] = []
    batch_idx = 0
    for code, items in by_code.items():
        for start in range(0, len(items), max_per_batch):
            chunk = items[start : start + max_per_batch]
            batch_idx += 1
            b_name = f"batch_{batch_idx:03d}_{code}.jsonl"
            in_path = in_dir / b_name
            out_path = out_dir / b_name
            lines = []
            for a in chunk:
                payload = {
                    "article_id": a["article_id"],
                    "newspaper_zh": a.get("newspaper_zh", ""),
                    "newspaper_en": a.get("newspaper_en", ""),
                    "section": a.get("section", ""),
                    "page_type": a.get("page_type", "news"),
                    "source_pdf_page": a.get("source_pdf_page", 1),
                    "flagship_columns": a.get("flagship_columns", []),
                    "title": a.get("title", ""),
                    "subtitle": a.get("subtitle", ""),
                    "byline": a.get("byline", ""),
                    "lead_text": (a.get("lead_text") or a.get("excerpt") or "")[:1800],
                    "word_count": int(a.get("word_count", 0)),
                }
                lines.append(json.dumps(payload, ensure_ascii=False))
            in_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            batch_files.append({
                "batch_name": b_name,
                "code": code,
                "count": len(chunk),
                "in_path": str(in_path),
                "out_path": str(out_path),
                "article_ids": [x["article_id"] for x in chunk],
            })

    return {
        "synthesis_dir": str(synthesis_dir),
        "total_articles": len(articles),
        "already_synthesized": len(existing_out_ids),
        "pending_count": sum(b["count"] for b in batch_files),
        "batches": batch_files,
    }


def validate_synthesis_record(
    rec: Dict[str, Any],
    source_article: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str]]:
    """Verify schema completeness, Chinese length, and zero verbatim OCR English copy."""
    errors: List[str] = []
    aid = str(rec.get("article_id") or "").strip()
    if not aid:
        errors.append("missing_article_id")

    title_zh = str(rec.get("title_zh") or "").strip()
    if not title_zh or not has_cjk(title_zh):
        errors.append("missing_or_non_cjk_title_zh")

    ov = str(rec.get("overview_zh") or "").strip()
    cjk_cnt = len(_CJK_RE.findall(ov))
    if cjk_cnt < 18:
        errors.append(f"overview_zh_too_short_cjk_{cjk_cnt}")
    if len(ov) > 360:
        errors.append("overview_zh_too_long")

    kps = rec.get("key_points_zh")
    if not isinstance(kps, list) or len(kps) < 2 or not all(isinstance(k, str) and len(k.strip()) >= 4 for k in kps):
        errors.append("invalid_key_points_zh")

    why = str(rec.get("why_read_zh") or "").strip()
    if not why or not has_cjk(why):
        errors.append("missing_why_read_zh")

    skey = str(rec.get("story_key") or "").strip()
    if not skey or len(skey) < 3:
        errors.append("missing_story_key")

    imp = rec.get("importance")
    if not isinstance(imp, int) or not (1 <= imp <= 5):
        errors.append("importance_must_be_int_1_to_5")

    if source_article:
        src_text = f"{source_article.get('lead_text', '')} {source_article.get('excerpt', '')}"
        if max_english_ngram_overlap(ov, src_text, n=8) >= 8:
            errors.append("verbatim_ocr_copy_in_overview_zh")
        if isinstance(kps, list):
            for idx_k, kp in enumerate(kps):
                if max_english_ngram_overlap(str(kp), src_text, n=8) >= 8:
                    errors.append(f"verbatim_ocr_copy_in_key_point_{idx_k}")

    return (len(errors) == 0), errors


def validate_and_merge_synthesis(
    articles: List[Dict[str, Any]],
    synthesis_dir: Path,
) -> Dict[str, Any]:
    """
    Read all `synthesis_dir/out/*.jsonl` records, strictly validate schema & anti-copy rules,
    and merge onto `articles` strictly by `article_id` (zero integer sequence mapping).
    """
    out_dir = Path(synthesis_dir) / "out"
    art_by_id = {a["article_id"]: a for a in articles if a.get("article_id")}

    valid_map: Dict[str, Dict[str, Any]] = {}
    rejected: List[Dict[str, Any]] = []

    if out_dir.is_dir():
        for out_f in sorted(out_dir.glob("*.jsonl")):
            for line_no, raw in enumerate(out_f.read_text(encoding="utf-8").splitlines(), 1):
                line = raw.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError as e:
                    rejected.append({"file": out_f.name, "line": line_no, "errors": [f"json_error:{e}"]})
                    continue

                aid = str(rec.get("article_id") or "").strip()
                if aid not in art_by_id:
                    rejected.append({"file": out_f.name, "line": line_no, "article_id": aid, "errors": ["unknown_article_id"]})
                    continue

                ok, errs = validate_synthesis_record(rec, art_by_id[aid])
                if not ok:
                    rejected.append({"file": out_f.name, "line": line_no, "article_id": aid, "errors": errs})
                    continue

                valid_map[aid] = rec

    merged: List[Dict[str, Any]] = []
    missing_ids: List[str] = []
    for a in articles:
        item = dict(a)
        aid = item.get("article_id", "")
        if aid in valid_map:
            syn = valid_map[aid]
            item["title_zh"] = str(syn["title_zh"]).strip()
            item["overview_zh"] = str(syn["overview_zh"]).strip()
            item["key_points_zh"] = [str(k).strip() for k in syn["key_points_zh"]][:3]
            item["why_read_zh"] = str(syn["why_read_zh"]).strip()
            item["story_key"] = re.sub(r"[^a-z0-9\-]+", "-", str(syn["story_key"]).lower()).strip("-")
            item["importance"] = int(syn["importance"])
            item["topic_tags"] = list(syn.get("topic_tags") or [])
            item["synthesis_model"] = syn.get("synthesis_model", "gemini-3.8-flash")
        elif not (has_cjk(item.get("overview_zh", "")) and len(item.get("overview_zh", "")) >= 20):
            missing_ids.append(aid)
        merged.append(item)

    return {
        "articles": merged,
        "matched_count": len(valid_map),
        "total_articles": len(merged),
        "missing_ids": missing_ids,
        "rejected": rejected,
    }

"""
Deterministic Article Quality Gate & Continuation Merger (`news.quality_gate`).

Runs strictly AFTER `segmenter.py` and BEFORE Gemini 3.8 Flash batch synthesis:
  1. Drops non-article junk (advertisements, QR promos, scores, mastheads, barcodes, stub blurbs).
  2. Fixes broken fragment titles / lowercase-started subtitles (`subtitle_lowercase_rate <= 0.03`).
  3. Merges continuation jump articles (`Continued on A6` <-> `From A1` / matching slug & paper).
  4. Deduplicates near-identical headlines on the same paper.
  5. Guarantees unique, stable `article_id` across every kept article.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set, Tuple

from .segmenter import make_article_id, normalize_title_key

_JUNK_TITLE_RE = re.compile(
    r"(?i)(?:^(?:"
    r"advertisement|sponsored\s+content|qr\s+code|scan\s+(?:the\s+)?code|"
    r"follow\s+us\s+on|subscribe\s+(?:today|now)|customer\s+service|"
    r"index\s+of\s+advertisers|legal\s+notices?|public\s+notice|"
    r"crossword|sudoku|horoscope|tv\s+listings|weather\s+(?:forecast|report)|"
    r"nba\s+standings|nfl\s+standings|mlb\s+standings|nhl\s+standings|"
    r"all\s+rights\s+reserved|©\s*\d{4}|start\s+your\s+streak\s+today"
    r")\b|"
    r"\b(?:weather\s+(?:report|forecast|almanac)|mini\s+crossword|daily\s+crossword|crossword\s+puzzle|crossword\s+conquerors|market\s+roundup|stocks\s*recap)\b)"
)
_JUNK_LEAD_RE = re.compile(
    r"(?i)\b(?:crossword\s+conquerors|play\s+today\s+to\s+start\s+(?:your\s+)?streak)\b"
)
_BARE_NUMBER_RE = re.compile(r"^[\d\s.,:%$€£+\-–—/]+$")
_NON_ALPHA_HEAVY_RE = re.compile(r"[:Ô\*]{2,}|[^\x00-\x7F“”‘’—–…•°§£€¥©®™éáíóúñüàèùçäöïÁÉÍÓÚÑ]{2,}")
_STOPWORDS = {
    "the", "and", "for", "that", "with", "from", "this", "into", "over", "after",
    "amid", "under", "about", "their", "they", "have", "will", "what", "when",
}


def _clean_str(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _is_valid_article(art: Dict[str, Any]) -> Tuple[bool, str]:
    title = _clean_str(art.get("title", ""))
    lead = _clean_str(art.get("lead_text", "") or art.get("excerpt", ""))
    wc = int(art.get("word_count", len(lead.split())))

    if not title or len(title) < 6:
        return False, "empty_or_too_short_title"
    if _BARE_NUMBER_RE.match(title):
        return False, "numeric_only_title"
    if _NON_ALPHA_HEAVY_RE.search(title):
        return False, "garbled_encoding_title"
    if _JUNK_TITLE_RE.search(title) or _JUNK_LEAD_RE.search(lead[:240]) or re.match(r"^(?:By|BY)\s+[A-Z]", title):
        return False, "junk_promo_or_table_title"

    title_words = [w for w in re.split(r"\s+", title) if any(ch.isalpha() for ch in w)]
    if len(title_words) < 2:
        return False, "single_word_title"
    if len(title_words) < 4 and wc < 185:
        return False, f"short_stub_title_{len(title_words)}w_{wc}wc"

    # Drop lowercase fragment titles that aren't continuations (e.g. "and the senators voted...")
    first_alpha = next((ch for ch in title if ch.isalpha()), "")
    if first_alpha and first_alpha.islower():
        return False, "lowercase_fragment_title"

    # Require substantive journalistic prose unless explicitly marked continued_from
    if not art.get("continued_from"):
        if wc < 25 or len(lead) < 110:
            return False, f"insufficient_body_{wc}_words"

    return True, "ok"


def _sanitize_subtitle(art: Dict[str, Any]) -> str:
    sub = _clean_str(art.get("subtitle", ""))
    if not sub:
        return ""
    if _NON_ALPHA_HEAVY_RE.search(sub):
        return ""
    # Reject placeholder / template junk from older pipelines
    if sub.startswith("[") or "详见原报" in sub or "OCR" in sub:
        return ""
    # Reject lowercase continuation sentence fragments unless prefixed by recognized markers
    first_alpha = next((ch for ch in sub if ch.isalpha()), "")
    if sub.lower().startswith("by "):
        sub = "By " + sub[3:].lstrip()
    elif first_alpha and first_alpha.islower():
        # Try falling back to clean byline
        by = _clean_str(art.get("byline", ""))
        if by and (by[0].isupper()):
            return by
        return ""
    # Normalize "By ..." formatting cleanly
    if sub.lower().startswith("by ") and len(sub) > 120:
        sub = sub[:120].rsplit(" ", 1)[0]
    return sub


def _title_content_tokens(title: str) -> Set[str]:
    norm = normalize_title_key(title)
    return {w for w in norm.split() if len(w) >= 4 and w not in _STOPWORDS}


def _merge_continuations(articles: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """
    Merge continuation jump stories (`Continued on A6` / `From A1`) within the same newspaper
    so split front-page stories become single unified articles with combined word counts.
    """
    # Index potential jump fragments: continued_from is set OR same-paper matching title tokens on a later page
    consumed_indices: Set[int] = set()
    merges = 0

    for i, parent in enumerate(articles):
        if i in consumed_indices or not parent.get("continued_to"):
            continue
        p_pub = parent.get("newspaper_en", "")
        p_page = int(parent.get("source_pdf_page", 0))
        p_tokens = _title_content_tokens(parent.get("title", ""))
        cont_target = str(parent.get("continued_to", "")).strip()
        target_num_m = re.search(r"(\d{1,3})$", cont_target)
        target_num = int(target_num_m.group(1)) if target_num_m else None

        for j, child in enumerate(articles):
            if j == i or j in consumed_indices:
                continue
            if child.get("newspaper_en", "") != p_pub:
                continue
            c_page = int(child.get("source_pdf_page", 0))
            if c_page <= p_page:
                continue

            c_from = str(child.get("continued_from") or "").strip()
            c_tokens = _title_content_tokens(child.get("title", ""))
            token_overlap = len(p_tokens & c_tokens)

            same_page_link = (target_num is not None and abs(c_page - target_num) <= 2 and token_overlap >= 2)
            explicit_backlink = (
                bool(c_from)
                and (str(p_page) in c_from or token_overlap >= 2)
                and (token_overlap >= 1 or not p_tokens)
            )

            if same_page_link or explicit_backlink:
                consumed_indices.add(j)
                merges += 1
                parent_lead = _clean_str(parent.get("lead_text", ""))
                child_lead = _clean_str(child.get("lead_text", ""))
                if child_lead and child_lead[:60] not in parent_lead:
                    combined_words = (parent_lead + " " + child_lead).split()
                    parent["lead_text"] = " ".join(combined_words[:420])
                parent_full = str(parent.get("full_text") or "").strip()
                child_full = str(child.get("full_text") or "").strip()
                if child_full and child_full[:80] not in parent_full:
                    if parent_full:
                        parent["full_text"] = f"{parent_full}\n\n{child_full}"
                    else:
                        parent["full_text"] = child_full
                combined_wc = int(parent.get("word_count", 0)) + int(child.get("word_count", 0))
                parent["word_count"] = combined_wc or len(str(parent.get("full_text") or "").split())
                merged_pages = list(parent.get("merged_pages") or [p_page])
                if c_page not in merged_pages:
                    merged_pages.append(c_page)
                parent["merged_pages"] = merged_pages
                segments = list(parent.get("page_segments") or [{
                    "page": p_page,
                    "bbox_norm": list(parent.get("bbox_norm") or []),
                    "title": parent.get("title", ""),
                }])
                segments.append({
                    "page": c_page,
                    "bbox_norm": list(child.get("bbox_norm") or []),
                    "title": child.get("title", ""),
                })
                parent["page_segments"] = segments

    kept = [a for idx, a in enumerate(articles) if idx not in consumed_indices]
    return kept, merges


def apply_quality_gate(raw_articles: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Validate, clean, stitch continuations, and deduplicate raw segmented articles.
    Returns `{"articles": [...], "dropped": [...], "stats": {...}}`.
    """
    cleaned: List[Dict[str, Any]] = []
    dropped: List[Dict[str, Any]] = []

    for art in raw_articles:
        item = dict(art)
        item["title"] = _clean_str(item.get("title", ""))
        item["subtitle"] = _sanitize_subtitle(item)
        if (
            re.search(r"(?i)\b(?:of|in|to|for|as|at|on|with|the|a|an)$", item["title"])
            and item["subtitle"]
            and not item["subtitle"].lower().startswith("by ")
            and len((item["title"] + " " + item["subtitle"]).split()) <= 16
        ):
            item["title"] = _clean_str(f"{item['title']} {item['subtitle']}")
            item["subtitle"] = _clean_str(item.get("byline", ""))
            item["article_id"] = make_article_id(
                item.get("code") or "NEWS",
                int(item.get("source_pdf_page", 1)),
                item["title"],
            )
        item["excerpt"] = _clean_str(item.get("excerpt", ""))
        item["lead_text"] = _clean_str(item.get("lead_text", ""))
        if _NON_ALPHA_HEAVY_RE.search(item["excerpt"]):
            item["excerpt"] = ""
        # If excerpt is missing/short but lead_text is rich, regenerate excerpt from lead_text
        if len(item["excerpt"]) < 40 and len(item["lead_text"]) >= 60:
            item["excerpt"] = item["lead_text"][:320].rsplit(" ", 1)[0].strip()

        ok, reason = _is_valid_article(item)
        if not ok:
            dropped.append({"title": item["title"], "code": item.get("code"), "page": item.get("source_pdf_page"), "reason": reason})
            continue
        cleaned.append(item)

    merged_articles, merge_count = _merge_continuations(cleaned)

    # Deduplicate identical normalized (newspaper, title_key) keeping richer word_count
    dedup_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    ordered: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()

    for art in merged_articles:
        pub = art.get("newspaper_en", "")
        tkey = normalize_title_key(art.get("title", ""))
        pair = (pub, tkey)
        if pair in dedup_map:
            existing = dedup_map[pair]
            if int(art.get("word_count", 0)) > int(existing.get("word_count", 0)):
                # Replace with fuller version in-place
                idx = ordered.index(existing)
                ordered[idx] = art
                dedup_map[pair] = art
            else:
                dropped.append({"title": art["title"], "code": art.get("code"), "page": art.get("source_pdf_page"), "reason": "duplicate_title_same_paper"})
            continue
        dedup_map[pair] = art
        ordered.append(art)

    # Guarantee unique stable article_id even if two pages collide in edge cases
    for art in ordered:
        code = art.get("code") or "NEWS"
        p1 = int(art.get("source_pdf_page", 1))
        aid = art.get("article_id") or make_article_id(code, p1, art["title"])
        suffix = 2
        base_aid = aid
        while aid in seen_ids:
            aid = f"{base_aid}-{suffix}"
            suffix += 1
        seen_ids.add(aid)
        art["article_id"] = aid
        art.setdefault("merged_pages", [p1])
        art.setdefault("page_segments", [{
            "page": p1,
            "bbox_norm": list(art.get("bbox_norm") or []),
            "title": art.get("title", ""),
        }])

    return {
        "articles": ordered,
        "dropped": dropped,
        "stats": {
            "raw_count": len(raw_articles),
            "kept_count": len(ordered),
            "dropped_count": len(dropped),
            "continuations_merged": merge_count,
        },
    }

"""
Precision Multi-Column Full-Article Extractor & Quality Auditor (`news.deep_extractor`).

Designed specifically for the 15–25 curated deep features and flagship columns selected
for EPUB3 + Obsidian delivery. Fixes broadsheet extraction defects:
  1. Adaptive page column-grid detection (4-col Opinion, 6-col broadsheet, etc.)
  2. Drop-cap single-letter reattachment (`H` + `istory` -> `History`)
  3. Full-span multi-column reading with per-column independent stop bounds (`stop_y[col]`)
  4. Soft-hyphen (`U+FFFE`/`U+00AD`) and ligature (`fi`/`fl`) word repair
  5. Cross-page jump chasing (`Continued on A11` / `B4` -> `From A1`)
  6. Chrome/promo/wire-credit bleed stripping and paragraph-indent detection
"""

from __future__ import annotations

import re
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from .quality_gate import _title_content_tokens
from .segmenter import (
    _BYLINE_RE,
    _CONT_FROM_RE,
    _CONT_TO_RE,
    _PHOTO_CREDIT_RE,
    _cluster_vector_lines,
    _is_noise_line,
)

# Standalone lowercase ligature/prefix split repairs (PDF kerning artifacts)
_BROKEN_LIGATURE_RE = re.compile(r"\b(fi|fl|ff|ffi|ffl)\s+([a-z]{2,})\b")

_COMMON_BROKEN_JOIN_PAIRS = {
    ("beautifi", "cation"): "beautification",
    ("commu", "nicating"): "communicating",
    ("commu", "nication"): "communication",
    ("dis", "tinction"): "distinction",
    ("dis", "cussed"): "discussed",
    ("com", "panies"): "companies",
    ("com", "mit"): "commit",
    ("pro", "ductions"): "productions",
    ("pro", "duction"): "production",
    ("pro", "tect"): "tect",  # placeholder overwritten below safely
    ("re", "ceived"): "received",
    ("re", "ceive"): "receive",
    ("re", "leased"): "released",
    ("re", "treated"): "retreated",
    ("re", "ply"): "reply",
    ("en", "tered"): "entered",
    ("fig", "ure"): "figure",
    ("sup", "port"): "support",
    ("divi", "sive"): "divisive",
    ("respec", "tively"): "respectively",
    ("endeavor", "ing"): "endeavoring",
    ("construc", "tion"): "construction",
    ("corrod", "ing"): "corroding",
    ("over", "seen"): "overseen",
    ("Chanu", "kah"): "Chanukah",
    ("Is", "rael"): "Israel",
    ("Is", "raeli"): "Israeli",
    ("His", "torical"): "Historical",
    ("Mis", "sissippi"): "Mississippi",
    ("Co", "lombia"): "Colombia",
    ("Lev", "elBlue"): "LevelBlue",
}
_COMMON_BROKEN_JOIN_PAIRS[("pro", "tect")] = "protect"
_COMMON_BROKEN_JOIN_PAIRS[("in", "surance")] = "insurance"
_COMMON_BROKEN_JOIN_PAIRS[("in", "creases")] = "increases"
_COMMON_BROKEN_JOIN_PAIRS[("re", "lease")] = "release"

_CHROME_STOP_LINE_RE = re.compile(
    r"(?i)(?:visit\s+myaccount\.|for\s+home\s+delivery|subscribe\s+today|"
    r"chicagoland,\s*page\s*\d+|all\s+rights\s+reserved|call\s+1-\d{3}-|"
    r"copyright\s+\d{4}|see\s+corrections\s+on|letters\s+to\s+the\s+editor\s*$)"
)
_JUMP_TAIL_CHROME_RE = re.compile(
    r"(?i)\s*(?:continued\s+on\s+(?:page\s+)?[a-z]?\d{1,3}|"
    r"please\s+turn\s+to\s+(?:page\s+)?[a-z]?\d{1,3}|"
    r"continued\s+from\s+(?:page\s+)?[a-z]?\d{1,3}|"
    r"from\s+page\s+[a-z]?\d{1,3})\.?\s*$"
)
_JUMP_HEAD_CHROME_RE = re.compile(
    r"(?i)^(?:continued\s+from\s+(?:page\s+)?[a-z]?\d{1,3}|"
    r"from\s+page\s+[a-z]?\d{1,3})\s*[:\-—|.]*\s*"
)
_CREDIT_TAIL_RE = re.compile(
    r"(?:—\s*(?:Associated Press|AP|Reuters|Bloomberg News|Washington Post|New York Times|Los Angeles Times)\s*$)"
)
_ABBREV_END_RE = re.compile(r"(?:Mr|Mrs|Ms|Dr|Prof|Sen|Rep|Gov|Pres|Gen|Col|Lt|St|Mt|vs|etc|U\.S|U\.K|p\.m|a\.m)\.$", re.I)


def fix_broken_pdf_words(text: str) -> str:
    """Repair PDF ligature (`fi`/`fl`) splits and common hyphenation breaks."""
    if not text:
        return ""
    s = text.replace("\ufffe", "").replace("\u00ad", "")
    # Join broken lowercase ligature prefixes (note: standalone 'fi'/'fl' are never English words)
    s = _BROKEN_LIGATURE_RE.sub(r"\1\2", s)
    # Fix known observed multi-character splits where first fragment isn't a standalone word
    for (p1, p2), joined in _COMMON_BROKEN_JOIN_PAIRS.items():
        pat = re.compile(rf"\b{re.escape(p1)}\s+{re.escape(p2)}\b")
        s = pat.sub(joined, s)
    s = re.sub(r" +([,.;:!?])", r"\1", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


def detect_page_columns(lines: List[Dict[str, Any]]) -> List[Dict[str, float]]:
    """Infer the page's physical column grid from body-sized text lines."""
    xs = sorted(
        ln["x0"]
        for ln in lines
        if 0.045 <= ln["y0"] <= 0.965 and 4.5 <= ln["h_pt"] <= 13.0 and len(ln["text"].strip()) >= 10
    )
    if not xs:
        return [{"idx": 0, "x0": 0.0, "x1": 1.0}]

    clusters: List[List[float]] = []
    for x in xs:
        if not clusters or x - clusters[-1][-1] > 0.032:
            clusters.append([x])
        else:
            clusters[-1].append(x)

    major = [median(c) for c in clusters if len(c) >= 4]
    if not major:
        major = [median(c) for c in clusters]
    major.sort()

    cols: List[Dict[str, float]] = []
    for idx, x0 in enumerate(major):
        x1 = (major[idx + 1] - 0.008) if idx + 1 < len(major) else 0.985
        cols.append({"idx": float(idx), "x0": float(x0), "x1": float(x1)})
    return cols


def reattach_drop_caps(lines: List[Dict[str, Any]], med_body_h: float) -> Tuple[List[Dict[str, Any]], set[int]]:
    """
    Reattach single-letter drop caps (`H` + `istory` -> `History`) onto their adjacent body line
    and return indices of standalone drop-cap boxes so they are excluded from headlines.
    """
    drop_indices: set[int] = set()
    patched = [dict(ln) for ln in lines]

    for idx, ln in enumerate(patched):
        t = ln["text"].strip()
        if len(t) == 1 and t.isalpha() and t.isupper() and ln["h_pt"] >= med_body_h * 1.70 and ln["w"] <= 0.065:
            drop_indices.add(idx)
            best_j = None
            best_score = 999.0
            for j, cand in enumerate(patched):
                if j == idx or j in drop_indices:
                    continue
                ct = cand["text"].lstrip()
                if not ct or len(ct) < 4:
                    continue
                dx = cand["x0"] - ln["x1"]
                if not (-0.015 <= dx <= 0.035):
                    continue
                if not (ln["y0"] - 0.015 <= cand["y0"] <= ln["y1"] + 0.015):
                    continue
                # Prefer lines starting with lowercase (broken initial word)
                first_is_lower = ct[0].islower()
                score = abs(cand["y0"] - ln["y0"]) + (0.0 if first_is_lower else 0.08)
                if score < best_score:
                    best_score = score
                    best_j = j
            if best_j is not None:
                target = patched[best_j]
                ct = target["text"].lstrip()
                target["text"] = f"{t}{ct}"
                target["x0"] = min(target["x0"], ln["x0"])
                target["drop_cap"] = True

    return patched, drop_indices


def _detect_headline_blocks(
    lines: List[Dict[str, Any]],
    med_body_h: float,
    drop_indices: set[int],
) -> Tuple[List[Dict[str, Any]], set[int]]:
    """Group multi-line headlines, excluding folio chrome and drop-cap initials."""
    hl_threshold = max(med_body_h * 1.48, 7.8 if med_body_h < 6.0 else med_body_h * 1.45)
    hl_cands: List[int] = []
    for idx, ln in enumerate(lines):
        if idx in drop_indices:
            continue
        if ln["y0"] < 0.038 or ln["y0"] > 0.945:
            continue
        if _is_noise_line(ln["text"]) or _BYLINE_RE.match(ln["text"]):
            continue
        if ln["h_pt"] >= hl_threshold and sum(c.isalpha() for c in ln["text"]) >= 4:
            hl_cands.append(idx)

    hl_set = set(hl_cands)
    used: set[int] = set()
    blocks: List[Dict[str, Any]] = []

    for idx in sorted(hl_cands, key=lambda i: (lines[i]["y0"], lines[i]["x0"])):
        if idx in used:
            continue
        group = [lines[idx]]
        used.add(idx)
        cur = lines[idx]
        while True:
            best_next = None
            best_dy = 999.0
            for ci in hl_cands:
                if ci in used:
                    continue
                cand = lines[ci]
                dy = cand["y0"] - cur["y1"]
                if dy < -0.008 or dy > 0.038:
                    continue
                x_ov = min(cur["x1"], cand["x1"]) - max(cur["x0"], cand["x0"])
                cx_diff = abs((cur["x0"] + cur["x1"]) / 2 - (cand["x0"] + cand["x1"]) / 2)
                if x_ov <= 0.015 and cx_diff > 0.09:
                    continue
                h_ratio = min(cur["h_pt"], cand["h_pt"]) / max(cur["h_pt"], cand["h_pt"])
                if h_ratio < 0.48:
                    continue
                if dy < best_dy:
                    best_dy = dy
                    best_next = (ci, cand)
            if best_next is None:
                break
            ci, cl = best_next
            used.add(ci)
            group.append(cl)
            cur = cl

        title = re.sub(r"\s+", " ", " ".join(x["text"] for x in group)).strip()
        if _is_noise_line(title) or len(title.split()) < 2:
            continue
        blocks.append({
            "title": title,
            "x0": min(x["x0"] for x in group),
            "x1": max(x["x1"] for x in group),
            "y0": min(x["y0"] for x in group),
            "y1": max(x["y1"] for x in group),
            "w": max(x["x1"] for x in group) - min(x["x0"] for x in group),
            "h_pt": max(x["h_pt"] for x in group),
        })
    return blocks, hl_set


def _match_target_headline(
    headline_blocks: List[Dict[str, Any]],
    target_title: str,
    target_bbox: Optional[List[float]] = None,
) -> Optional[Dict[str, Any]]:
    if not headline_blocks:
        return None
    t_tokens = _title_content_tokens(target_title)
    best_hb = None
    best_score = -1.0
    for hb in headline_blocks:
        h_tokens = _title_content_tokens(hb["title"])
        overlap = len(t_tokens & h_tokens)
        score = overlap * 3.0
        if target_bbox and len(target_bbox) == 4:
            dist = abs(hb["x0"] - target_bbox[0]) + abs(hb["y0"] - target_bbox[1])
            score += max(0.0, 2.5 - dist * 6.0)
        if score > best_score:
            best_score = score
            best_hb = hb
    return best_hb if best_score > 0.5 else None


def _assign_col_idx(ln: Dict[str, Any], cols: List[Dict[str, float]]) -> int:
    best_i = 0
    best_dist = 999.0
    for idx, col in enumerate(cols):
        if col["x0"] - 0.025 <= ln["x0"] <= col["x1"]:
            d = abs(ln["x0"] - col["x0"])
            if d < best_dist:
                best_dist = d
                best_i = idx
    if best_dist < 999.0:
        return best_i
    return min(range(len(cols)), key=lambda i: abs(ln["x0"] - cols[i]["x0"]))


def _join_column_lines(col_lines: List[Dict[str, Any]], col_base_x0: float) -> str:
    """Join sorted lines inside one column, handling soft hyphens and paragraph indents."""
    if not col_lines:
        return ""
    gaps = [
        col_lines[i + 1]["y0"] - col_lines[i]["y1"]
        for i in range(len(col_lines) - 1)
        if 0.0 <= col_lines[i + 1]["y0"] - col_lines[i]["y1"] <= 0.03
    ]
    med_gap = median(gaps) if gaps else 0.004

    paragraphs: List[str] = []
    buf = ""
    pending_hyphen = False

    for idx, ln in enumerate(col_lines):
        txt = ln["text"].strip()
        if not txt:
            continue
        is_indented = (ln["x0"] - col_base_x0) >= 0.0065
        prev = col_lines[idx - 1] if idx > 0 else None
        dy = (ln["y0"] - prev["y1"]) if prev else 0.0
        large_gap = dy >= max(0.009, med_gap * 1.55)
        prev_ends_sent = bool(buf and re.search(r'[.!?]["”’\')\]]*$', buf) and not _ABBREV_END_RE.search(buf))

        start_new_para = False
        if buf and not pending_hyphen:
            if (is_indented and prev_ends_sent) or (is_indented and not buf.endswith((",", ";", "—", "-"))):
                start_new_para = True
            elif large_gap and prev_ends_sent:
                start_new_para = True

        if start_new_para:
            paragraphs.append(buf.strip())
            buf = ""

        if pending_hyphen and txt[:1].islower():
            # Join word split across line break with NO space
            buf = buf[:-1] + txt if buf.endswith("-") else buf + txt
        elif not buf:
            buf = txt
        else:
            buf = f"{buf} {txt}"

        pending_hyphen = bool(ln.get("soft_hyphen")) or (
            buf.endswith("-") and not buf.endswith(("--", "—", " -")) and len(buf) >= 2 and buf[-2].isalpha()
        )

    if buf.strip():
        paragraphs.append(buf.strip())

    return "\n\n".join(paragraphs)


def extract_full_article_from_vector_page(
    doc,
    page_1: int,
    target_title: str,
    target_bbox: Optional[List[float]] = None,
    match_tokens_only: bool = False,
) -> Dict[str, Any]:
    """
    Extract ALL columns of `target_title` on `page_1` using adaptive column grids,
    drop-cap restoration, and independent per-column stop bounds.
    """
    if not (1 <= page_1 <= len(doc)):
        return {"text": "", "found": False, "continued_to": None}

    page = doc[page_1 - 1]
    pw, ph = map(float, page.get_size())
    crop = page.get_cropbox() or (0.0, 0.0, pw, ph)
    cl, cb = min(float(crop[0]), float(crop[2])), min(float(crop[1]), float(crop[3]))
    tp = page.get_textpage()
    try:
        raw_lines = _cluster_vector_lines(tp, pw, ph, crop_l=cl, crop_b=cb)
    finally:
        try:
            tp.close()
        except Exception:
            pass

    if not raw_lines:
        return {"text": "", "found": False, "continued_to": None}

    body_stat = [ln for ln in raw_lines if 0.045 <= ln["y0"] <= 0.965 and len(ln["text"].split()) >= 4 and ln["h_pt"] <= 16.0]
    if not body_stat:
        body_stat = [ln for ln in raw_lines if len(ln["text"].split()) >= 2]
    med_body_h = median([ln["h_pt"] for ln in body_stat]) if body_stat else 6.0

    lines, drop_indices = reattach_drop_caps(raw_lines, med_body_h)
    cols = detect_page_columns(lines)
    headline_blocks, hl_set = _detect_headline_blocks(lines, med_body_h, drop_indices)

    hb = _match_target_headline(
        headline_blocks,
        target_title=target_title,
        target_bbox=None if match_tokens_only else target_bbox,
    )
    if hb is None:
        return {"text": "", "found": False, "continued_to": None}

    hx0, hx1, hy1 = hb["x0"], hb["x1"], hb["y1"]

    # Include EVERY column spanned by the headline [hx0, hx1] — no 0.38 width truncation!
    spanned_cols: List[int] = []
    for ci, col in enumerate(cols):
        col_mid = (col["x0"] + min(col["x1"], 0.96)) / 2.0
        overlap = min(hx1 + 0.015, col["x1"]) - max(hx0 - 0.015, col["x0"])
        if overlap > 0.03 or (hx0 - 0.02 <= col["x0"] <= hx1 + 0.01) or (hx0 - 0.02 <= col_mid <= hx1 + 0.01):
            spanned_cols.append(ci)
    if not spanned_cols:
        spanned_cols = [min(range(len(cols)), key=lambda i: abs(cols[i]["x0"] - hx0))]

    # Compute independent stop_y PER COLUMN
    stop_y_by_col: Dict[int, float] = {ci: 0.965 for ci in spanned_cols}
    for ci in spanned_cols:
        cx0, cx1 = cols[ci]["x0"], cols[ci]["x1"]
        for other in headline_blocks:
            if other is hb or other["y0"] <= hy1 + 0.005:
                continue
            ov = min(cx1, other["x1"]) - max(cx0 - 0.01, other["x0"])
            if ov > 0.022:
                stop_y_by_col[ci] = min(stop_y_by_col[ci], other["y0"] - 0.002)

    col_buckets: Dict[int, List[Dict[str, Any]]] = {ci: [] for ci in spanned_cols}
    for idx_l, ln in enumerate(lines):
        if idx_l in hl_set or idx_l in drop_indices:
            continue
        if ln["y0"] <= hy1 - 0.003:
            continue
        if _is_noise_line(ln["text"]) or _BYLINE_RE.match(ln["text"]):
            continue
        # Skip deck immediately under headline (must be clearly larger than body prose and not a drop-cap start)
        if ln["y0"] - hy1 <= 0.048 and ln["h_pt"] >= med_body_h * 1.32 and not ln.get("drop_cap"):
            continue
        ci = _assign_col_idx(ln, cols)
        if ci not in col_buckets:
            continue
        if ln["y0"] >= stop_y_by_col[ci]:
            continue
        if ln["x0"] < cols[ci]["x0"] - 0.025 or ln["x1"] > cols[ci]["x1"] + 0.025:
            continue
        if _CHROME_STOP_LINE_RE.search(ln["text"]):
            stop_y_by_col[ci] = min(stop_y_by_col[ci], ln["y0"])
            continue
        col_buckets[ci].append(ln)

    col_texts: List[str] = []
    for ci in sorted(spanned_cols):
        clines = sorted(col_buckets[ci], key=lambda l: l["y0"])
        if not clines:
            continue
        # Stop after wire credit terminator if another blurb follows below in the same column
        trimmed_lines: List[Dict[str, Any]] = []
        for l_idx, l_item in enumerate(clines):
            trimmed_lines.append(l_item)
            if _CREDIT_TAIL_RE.search(l_item["text"]) and l_idx >= 2:
                break
        joined_col = _join_column_lines(trimmed_lines, cols[ci]["x0"])
        if joined_col:
            col_texts.append(joined_col)

    raw_text = _merge_column_boundaries(col_texts)
    raw_text = fix_broken_pdf_words(raw_text)
    cont_m = _CONT_TO_RE.search(raw_text[-400:]) or _CONT_TO_RE.search(raw_text)
    cont_to = cont_m.group(1).upper() if cont_m else None
    raw_text = _JUMP_HEAD_CHROME_RE.sub("", raw_text).strip()
    raw_text = _JUMP_TAIL_CHROME_RE.sub("", raw_text).strip()

    return {"text": raw_text, "found": bool(raw_text), "continued_to": cont_to}


def _merge_column_boundaries(col_texts: List[str]) -> str:
    """Join consecutive physical columns cleanly (merging a split sentence or hyphen across columns)."""
    if not col_texts:
        return ""
    merged = col_texts[0].strip()
    for nxt_raw in col_texts[1:]:
        nxt = nxt_raw.strip()
        if not nxt:
            continue
        if merged.endswith("-") and len(merged) >= 2 and merged[-2].isalpha() and nxt[:1].islower():
            merged = merged[:-1] + nxt
        elif not re.search(r'[.!?]["”’\')\]]*$', merged) and nxt[:1].islower():
            merged = f"{merged} {nxt}"
        elif not re.search(r'[.!?]["”’\')\]]*$', merged) and "\n\n" not in nxt[:60]:
            merged = f"{merged} {nxt}"
        else:
            merged = f"{merged}\n\n{nxt}"
    return merged


def _find_jump_page_in_pdf(doc, hint_target: str, start_page: int, title: str) -> List[int]:
    """Locate real 1-based PDF page indices for a continuation jump (e.g. A11, B4)."""
    candidates: List[int] = []
    num_m = re.search(r"(\d{1,3})$", hint_target or "")
    if num_m:
        num = int(num_m.group(1))
        if start_page < num <= len(doc):
            candidates.append(num)
    t_tokens = _title_content_tokens(title)
    # Also scan pages after start_page for explicit "From Page <start_page>" or strong title overlap
    for p1 in range(start_page + 1, len(doc) + 1):
        if p1 in candidates:
            continue
        try:
            tp = doc[p1 - 1].get_textpage()
            head_txt = tp.get_text_range(0, min(6000, tp.count_chars()))
            tp.close()
        except Exception:
            continue
        if _CONT_FROM_RE.search(head_txt):
            cand_tokens = set(re.findall(r"[a-z]{4,}", head_txt.lower()))
            if str(start_page) in head_txt or len(t_tokens & cand_tokens) >= 2:
                candidates.append(p1)
                if len(candidates) >= 2:
                    break
    return candidates


def extract_complete_article_text(
    art: Dict[str, Any],
    source_pdf: Optional[Any] = None,
    fallback_text: str = "",
) -> Tuple[str, List[int]]:
    """
    Extract complete multi-column + cross-page text for one article from `source_pdf`
    when available as a vector PDF; otherwise clean `fallback_text` safely.
    """
    merged_pages = sorted({int(p) for p in (art.get("merged_pages") or [art.get("source_pdf_page", 1)]) if int(p) > 0})
    start_page = int(art.get("source_pdf_page") or (merged_pages[0] if merged_pages else 1))

    if not source_pdf:
        return fix_broken_pdf_words(fallback_text), merged_pages

    try:
        import pypdfium2 as pdfium
    except Exception:
        return fix_broken_pdf_words(fallback_text), merged_pages

    doc = None
    try:
        doc = pdfium.PdfDocument(str(source_pdf))
        if not (1 <= start_page <= len(doc)):
            return fix_broken_pdf_words(fallback_text), merged_pages

        # Check if vector text exists on start_page
        tp = doc[start_page - 1].get_textpage()
        char_cnt = tp.count_chars()
        tp.close()
        if char_cnt < 150:
            # Scanned PDF (e.g., NYT/FT OCR): clean fallback cleanly
            return fix_broken_pdf_words(fallback_text), merged_pages

        first_res = extract_full_article_from_vector_page(
            doc,
            page_1=start_page,
            target_title=str(art.get("title") or ""),
            target_bbox=art.get("bbox_norm"),
        )
        if not first_res["found"]:
            return fix_broken_pdf_words(fallback_text), merged_pages

        parts = [first_res["text"]]
        seen_pages = {start_page}
        jump_hint = str(art.get("continued_to") or first_res.get("continued_to") or "")

        extra_pages = [p for p in merged_pages if p > start_page]
        if jump_hint:
            for jp in _find_jump_page_in_pdf(doc, jump_hint, start_page, str(art.get("title") or "")):
                if jp not in extra_pages:
                    extra_pages.append(jp)

        for ep in sorted(extra_pages):
            if ep in seen_pages:
                continue
            cont_res = extract_full_article_from_vector_page(
                doc,
                page_1=ep,
                target_title=str(art.get("title") or ""),
                target_bbox=None,
                match_tokens_only=True,
            )
            if cont_res["found"] and cont_res["text"][:60] not in parts[-1]:
                seen_pages.add(ep)
                parts.append(cont_res["text"])

        combined = _merge_column_boundaries(parts)
        combined = fix_broken_pdf_words(combined)
        return combined, sorted(seen_pages)
    except Exception:
        return fix_broken_pdf_words(fallback_text), merged_pages
    finally:
        if doc is not None:
            doc.close()


def audit_article_text(text: str, title: str = "", source_pages: Optional[List[int]] = None) -> Dict[str, Any]:
    """Audit extracted article prose for broken words, chrome bleed, or incomplete endings."""
    clean = (text or "").strip()
    paras = [p for p in re.split(r"\n\s*\n", clean) if p.strip()]
    words = clean.split()
    ends_clean = bool(re.search(r'[.!?]["”’\')\]]*\s*$', clean))
    broken_hits = _BROKEN_LIGATURE_RE.findall(clean)
    for p1, p2 in _COMMON_BROKEN_JOIN_PAIRS:
        if re.search(rf"\b{re.escape(p1)}\s+{re.escape(p2)}\b", clean):
            broken_hits.append((p1, p2))

    chrome_hits = [m.group(0) for m in _CHROME_STOP_LINE_RE.finditer(clean)]
    unresolved_jump = bool(_CONT_TO_RE.search(clean[-350:]))
    tail = clean[-100:].replace("\n", " ")

    needs_proofread = (not ends_clean) or bool(broken_hits) or bool(chrome_hits) or unresolved_jump or len(words) < 120
    return {
        "word_count": len(words),
        "paragraph_count": len(paras),
        "ends_clean": ends_clean,
        "broken_word_count": len(broken_hits),
        "broken_word_samples": [" ".join(b) for b in broken_hits[:6]],
        "chrome_bleed_hits": chrome_hits[:4],
        "has_unresolved_jump": unresolved_jump,
        "tail_preview": tail,
        "needs_proofread": needs_proofread,
        "source_pages": source_pages or [],
    }

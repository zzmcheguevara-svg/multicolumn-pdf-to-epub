"""
Dual-Tier Article Segmenter (`news.segmenter`).

Tier 1 (Vector PDFs: `total_chars >= 150` via `pypdfium2`):
  Uses `tp.get_rect(j)` baseline clustering to reconstruct column-isolated lines
  with exact visual heights and PDF point coordinates, identifying headlines by
  relative visual font height (`>= max(7.2, median_body_h * 1.85)`) and attaching
  decks, bylines, and column-bounded body text cleanly without cross-column bleed.

Tier 2 (Scanned PDFs via batched `local_ocr_worker` Surya MPS):
  Uses `LayoutPredictor` reading order & strict column alignment (`Title` /
  `Section-header` paired to `Text` within column bounds `[x0-0.03, x1+0.03]`).

Tier 3 (macOS Vision fallback via `LocalVisionOCREngine` at high resolution).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from statistics import median
from typing import Any, Dict, List, Optional, Tuple

from .local_ocr_worker import is_surya_available, run_surya_tasks

_MASTHEAD_NOISE_PATTERNS = [
    r"^(?:the )?(?:wall street journal|new york times|washington post|los angeles times|boston globe|chicago tribune|usa today|financial times|new york post|daily news)\b\.?$",
    r"^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday),?\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2},?\s+\d{4}$",
    r"^(?:page\s+)?[a-z]?\d{1,2}\s*(?:\||•|★|$)",
    r"^(?:vol\.?\s+[ivxlcdm]+|no\.?\s+\d+|advertisement|sponsored|editorial board|letters to the editor|corrections|classifieds|index|contents|what['’]?s news)\.?$",
    r"^(?:u\.s\.|global|europe|asia|america|world)\s+edition$",
    r"^(?:business|opinion|news|world|nation|california|metro|style|sports|science|culture|life|money)\s*(?:\||$)",
]
_MASTHEAD_NOISE_RE = re.compile("|".join(_MASTHEAD_NOISE_PATTERNS), re.IGNORECASE)
_BARCODE_OR_GARBAGE_RE = re.compile(r"[:Ô\*]{2,}|[^\x00-\x7F“”‘’—–…•°§£€¥©®™éáíóúñüàèùçäöïÁÉÍÓÚÑ]{2,}|(?:/[A-Z][a-z]+){3,}")
_BYLINE_RE = re.compile(r"^(?:(?i:this article is by)\s+[A-Z]|(?i:by)\s+[A-Z][A-Za-z.\-'\s,]{2,60}|[A-Z][A-Z\s.\-']{3,45}\s+(?:IN|AT|ON)\s+[A-Z]{2,}(?:\s|$))")
_CONT_TO_RE = re.compile(r"(?i)(?:continued\s+on|please\s+turn\s+to|turn\s+to|see\s+[^.]{1,40}\s+on)\s+(?:page\s+)?([A-Z]?\d{1,3})")
_CONT_FROM_RE = re.compile(r"(?i)(?:continued\s+from|from)\s+(?:page\s+)?([A-Z]?\d{1,3})")
_PHOTO_CREDIT_RE = re.compile(r"^(?:FROM\s+LEFT|GETTY|REUTERS|ASSOCIATED\s+PRESS|AP\s+PHOTO|EPA|BLOOMBERG|AGENCE\s+FRANCE|AFP|SHUTTERSTOCK|[A-Z\s/.-]+/[A-Z\s/.-]+$)")


def normalize_title_key(title: str) -> str:
    s = (title or "").lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def make_article_id(code: str, source_pdf_page: int, title: str) -> str:
    h8 = hashlib.sha1(f"{code}|{source_pdf_page}|{normalize_title_key(title)}".encode("utf-8")).hexdigest()[:8]
    return f"{code}-P{source_pdf_page}-{h8}"


_LIGATURE_MAP = str.maketrans({
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\x0f": "ff",
    "\x1d": "ff",
    "\x1e": "ff",
    "\x1c": "ffi",
    "\x1f": "ffi",
})


_LIGATURE_CHARS = set("\ufb00\ufb01\ufb02\ufb03\ufb04\x0f\x1d\x1c\x1f")


def _clean_pdf_text(text: str) -> str:
    if not text:
        return ""
    s = text.replace("\x02", "").replace("\x03", " ").replace("\r", " ")
    s = s.replace("\ufffe", "").replace("\u00ad", "")
    s = s.translate(_LIGATURE_MAP)
    s = re.sub(r"[\x00-\x08\x0b-\x1f]", " ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"(\w)-\s+([a-z])", r"\1\2", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _is_garbage_or_barcode(text: str) -> bool:
    if not text:
        return True
    s = text.strip()
    if _BARCODE_OR_GARBAGE_RE.search(s):
        return True
    # Drop lines with very low alphanumeric proportion (e.g., ASCII art / glyph rules)
    alnum = sum(c.isalnum() for c in s)
    if len(s) >= 6 and alnum / len(s) < 0.42:
        return True
    return False


def _is_noise_line(text: str) -> bool:
    s = (text or "").strip()
    if not s or len(s) <= 2:
        return True
    if _is_garbage_or_barcode(s):
        return True
    if _MASTHEAD_NOISE_RE.match(s):
        return True
    if _PHOTO_CREDIT_RE.match(s) and len(s.split()) <= 10:
        return True
    if re.match(r"^[A-Z0-9\s|•·.,:/\-–—]+$", s) and len(s.split()) <= 3 and len(s) < 22:
        return True
    return False


def _extract_complete_excerpt(body_text: str, max_chars: int = 380) -> str:
    clean = _clean_pdf_text(body_text)
    if not clean:
        return ""
    # Split into sentences cleanly
    sentences = re.split(r"(?<=[.!?\"”])\s+(?=[A-Z0-9“\"(])", clean)
    out = []
    cur_len = 0
    for sent in sentences:
        s = sent.strip()
        if not s:
            continue
        if cur_len + len(s) > max_chars and out:
            break
        out.append(s)
        cur_len += len(s) + 1
        if cur_len >= 180 and len(out) >= 2:
            break
    joined = " ".join(out).strip()
    if not joined:
        joined = clean[:max_chars].rsplit(" ", 1)[0].strip()
    return joined


def _cluster_vector_lines(
    tp, pdf_w: float, pdf_h: float, crop_l: float = 0.0, crop_b: float = 0.0
) -> List[Dict[str, Any]]:
    """
    Build column-clean horizontal text lines directly from `pypdfium2` character
    stream (`FPDFText_GetUnicode` 1-to-1 aligned with `get_charbox(i)`), normalized
    against the page's CropBox origin (`crop_l, crop_b`) so trimmed columns (e.g. WSJ)
    are never clipped off, while keeping native PDF coordinates (`pdf_top_y`, `pdf_min_x`)
    exact for `/XYZ` jump links and treating embedded ligature control codes as glyphs.
    """
    import pypdfium2.raw as pdfium_c

    n_chars = tp.count_chars()
    if n_chars <= 0:
        return []

    _REAL_SPACES = {" ", "\u00a0", "\u2002", "\u2003", "\u2009", "\u200a", "\u200b"}
    groups: List[Dict[str, Any]] = []
    # Walk sequential runs in stream order (exact 1-to-1 index match with get_charbox)
    for i in range(n_chars):
        codepoint = pdfium_c.FPDFText_GetUnicode(tp.raw, i)
        if not codepoint:
            continue
        ch = chr(codepoint)
        if ch in "\r\n\t\x00\x02":
            continue
        raw_l, raw_b, raw_r, raw_t = tp.get_charbox(i)
        l = raw_l - crop_l
        r = raw_r - crop_l
        b = raw_b - crop_b
        t = raw_t - crop_b
        w_ch = r - l
        h_ch = t - b
        if ch in _REAL_SPACES:
            if groups:
                g_last = groups[-1]
                # Ignore zero/stale overlapping space charboxes tucked behind a wide ligature glyph
                if r >= g_last["r"] - 1.5 and not g_last["chars"][-1].isspace():
                    g_last["chars"].append(" ")
            continue
        # PDFium emits U+FFFE / U+00AD (often with 0,0,0,0 charbox) at soft hyphenation breaks
        if ch in ("\ufffe", "\u00ad"):
            if groups:
                groups[-1]["soft_hyphen"] = True
            continue
        # Only skip completely degenerate origin-0 boxes (keep valid positioned glyphs like WSJ thin 'l')
        if w_ch <= 0.0 and h_ch <= 0.0 and raw_l == 0.0 and raw_b == 0.0:
            continue
        # Skip out-of-page artifacts relative to visible CropBox
        if h_ch > 110.0 or l < -12 or r > pdf_w + 12:
            continue

        is_punct = not ch.isalnum()
        placed = False
        # First check most recent lines (common case in stream order)
        for g in reversed(groups[-8:]):
            y_mid_g = (g["b_med"] + g["t_med"]) / 2.0
            y_mid_c = (b + t) / 2.0
            base_tol = max(2.8, 0.50 * min(g["h_med"], h_ch if h_ch > 0.5 else g["h_med"]))
            same_row = abs(b - g["b_anchor"]) <= base_tol or abs(y_mid_c - y_mid_g) <= base_tol
            if not same_row:
                continue

            if not is_punct and h_ch > 0.5:
                min_h = min(h_ch, g["h_med"])
                max_h = max(h_ch, g["h_med"])
                # Prevent drop-caps (e.g. 17-35pt) from absorbing adjacent 6-9pt body letters
                max_ratio = 1.75 if (len(g["chars"]) <= 2 and max_h >= 12.0) else 2.2
                if max_h > max_ratio * max(min_h, 1.0):
                    continue

            gap_x = l - g["r"]
            # Newspaper column gutters are typically 9-14pt; cap body-line merge gap tightly
            if g["h_med"] < 11.5:
                max_gap = max(6.8, min(0.024 * pdf_w, 1.35 * g["h_med"]))
            else:
                max_gap = max(12.0, min(0.055 * pdf_w, 2.1 * g["h_med"]))
            # Allow ligature overlap (e.g. fi/fl sharing bbox) & italic overhang without crossing backward
            left_bound = g["l"] - max(4.0, 0.45 * g["h_med"])
            if l >= left_bound and gap_x <= max_gap:
                # Auto-insert word space when horizontal kerning gap clearly indicates a new word.
                # Raise threshold immediately after PDF ligatures (fi/fl/ff) to avoid "fi nal" / "fl ying".
                prev_ch = g["chars"][-1] if g["chars"] else ""
                space_thresh = max(2.2, 0.45 * g["h_med"]) if prev_ch in _LIGATURE_CHARS else max(1.4, 0.21 * g["h_med"])
                if gap_x > space_thresh and not prev_ch.isspace():
                    g["chars"].append(" ")
                g["chars"].append(ch)
                g["soft_hyphen"] = False
                if r > l or h_ch > 0.5:
                    g["l"] = min(g["l"], l)
                    g["r"] = max(g["r"], r)
                    g["b"] = min(g["b"], b)
                    g["t"] = max(g["t"], t)
                    g["raw_l"] = min(g["raw_l"], raw_l)
                    g["raw_t"] = max(g["raw_t"], raw_t)
                else:
                    g["r"] = max(g["r"], l + 0.35 * g["h_med"])
                if not is_punct and h_ch >= 1.2:
                    g["hs"].append(h_ch)
                    if len(g["hs"]) <= 20:
                        g["h_med"] = max(g["hs"])
                g["b_med"] = (g["b"] + g["t"]) / 2.0
                g["t_med"] = g["t"]
                placed = True
                break

        if not placed:
            init_h = h_ch if (not is_punct and h_ch >= 1.2) else 5.0
            groups.append({
                "chars": [ch],
                "l": l,
                "b": b,
                "r": max(r, l + 1.0),
                "t": max(t, b + 1.0),
                "raw_l": raw_l,
                "raw_t": max(raw_t, raw_b + 1.0),
                "b_anchor": b,
                "b_med": b,
                "t_med": max(t, b + 1.0),
                "hs": [init_h],
                "h_med": init_h,
            })

    lines: List[Dict[str, Any]] = []
    for g in groups:
        raw_joined = "".join(g["chars"])
        txt = _clean_pdf_text(raw_joined)
        soft_h = bool(g.get("soft_hyphen"))
        if soft_h and txt and not txt.endswith("-"):
            txt = txt + "-"
        if not txt or _is_garbage_or_barcode(txt):
            continue
        nx0 = max(0.0, min(1.0, g["l"] / pdf_w))
        nx1 = max(0.0, min(1.0, g["r"] / pdf_w))
        ny0 = max(0.0, min(1.0, 1.0 - (g["t"] / pdf_h)))
        ny1 = max(0.0, min(1.0, 1.0 - (g["b"] / pdf_h)))
        lines.append({
            "text": txt,
            "x0": nx0,
            "x1": nx1,
            "y0": ny0,
            "y1": ny1,
            "w": nx1 - nx0,
            "h_pt": max(g["hs"]),
            "pdf_top_y": round(g["raw_t"], 2),
            "pdf_min_x": round(g["raw_l"], 2),
            "soft_hyphen": soft_h,
        })

    # Re-sort final lines strictly visually top-to-bottom, left-to-right
    lines.sort(key=lambda l: (round(l["y0"], 3), round(l["x0"], 3)))
    return lines


def _segment_vector_page(
    pdf_p: Path,
    doc,
    page_meta: Dict[str, Any],
    code: str,
    pub_en: str,
    pub_zh: str,
) -> List[Dict[str, Any]]:
    page_1 = int(page_meta["page_1"])
    page = doc[page_1 - 1]
    pdf_w, pdf_h = map(float, page.get_size())
    crop = page.get_cropbox() or (0.0, 0.0, pdf_w, pdf_h)
    crop_l = min(float(crop[0]), float(crop[2]))
    crop_b = min(float(crop[1]), float(crop[3]))
    tp = page.get_textpage()
    try:
        lines = _cluster_vector_lines(tp, pdf_w, pdf_h, crop_l=crop_l, crop_b=crop_b)
    finally:
        try:
            tp.close()
        except Exception:
            pass

    if not lines:
        return []

    # Ignore running folio banner in the very top 4.5% and very bottom 3.5% unless rich prose
    body_lines_for_stat = [
        ln for ln in lines
        if 0.045 <= ln["y0"] <= 0.965 and len(ln["text"].split()) >= 4 and ln["h_pt"] <= 16.0
    ]
    if not body_lines_for_stat:
        body_lines_for_stat = [ln for ln in lines if len(ln["text"].split()) >= 2]
    med_body_h = median([ln["h_pt"] for ln in body_lines_for_stat]) if body_lines_for_stat else 6.0
    hl_threshold = max(med_body_h * 1.72, 7.8 if med_body_h < 6.0 else med_body_h * 1.58)

    # Identify candidate headline lines
    hl_candidates: List[int] = []
    for idx, ln in enumerate(lines):
        if ln["y0"] < 0.042 or ln["y0"] > 0.94:
            continue
        if _is_noise_line(ln["text"]):
            continue
        if ln["h_pt"] >= hl_threshold and not _BYLINE_RE.match(ln["text"]):
            # Avoid numeric tables / timestamps / index markers
            alpha_cnt = sum(c.isalpha() for c in ln["text"])
            if alpha_cnt >= 4:
                hl_candidates.append(idx)

    # Merge vertically adjacent multi-line headlines sharing horizontal span
    hl_set = set(hl_candidates)
    used_hl: set = set()
    headline_blocks: List[Dict[str, Any]] = []

    for idx in sorted(hl_candidates, key=lambda i: (lines[i]["y0"], lines[i]["x0"])):
        if idx in used_hl:
            continue
        seed = lines[idx]
        group = [seed]
        used_hl.add(idx)

        cur = seed
        while True:
            best_next = None
            best_dy = 999.0
            for cand_i in hl_candidates:
                if cand_i in used_hl:
                    continue
                cand = lines[cand_i]
                dy = cand["y0"] - cur["y1"]
                if dy < -0.008 or dy > 0.038:
                    continue
                # Must share X-column overlap or close center alignment
                x_ov = min(cur["x1"], cand["x1"]) - max(cur["x0"], cand["x0"])
                cx_diff = abs((cur["x0"] + cur["x1"]) / 2 - (cand["x0"] + cand["x1"]) / 2)
                if x_ov <= 0.015 and cx_diff > 0.09:
                    continue
                # Similar headline height (avoid merging a huge masthead with small kicker)
                h_ratio = min(cur["h_pt"], cand["h_pt"]) / max(cur["h_pt"], cand["h_pt"])
                if h_ratio < 0.48:
                    continue
                if dy < best_dy:
                    best_dy = dy
                    best_next = (cand_i, cand)
            if best_next is None:
                break
            ci, cl = best_next
            used_hl.add(ci)
            group.append(cl)
            cur = cl

        title = " ".join(x["text"] for x in group).strip()
        title = re.sub(r"\s+", " ", title)
        if _is_noise_line(title) or len(title.split()) < 2:
            continue

        x0 = min(x["x0"] for x in group)
        x1 = max(x["x1"] for x in group)
        y0 = min(x["y0"] for x in group)
        y1 = max(x["y1"] for x in group)
        headline_blocks.append({
            "title": title,
            "x0": x0,
            "x1": x1,
            "y0": y0,
            "y1": y1,
            "w": x1 - x0,
            "h_pt": max(x["h_pt"] for x in group),
            "pdf_top_y": max(x["pdf_top_y"] for x in group),
            "pdf_min_x": min(x["pdf_min_x"] for x in group),
        })

    # Attach body lines strictly within column bounds and bounded below by next headline
    articles: List[Dict[str, Any]] = []
    for i_hb, hb in enumerate(headline_blocks):
        col_pad = 0.008
        # For broadsheet banner headlines (width >= 0.36), search first for deck lines full width right below headline,
        # then restrict prose attachment to leftmost start column + adjacent covered columns if needed
        hx0, hx1, hy1 = hb["x0"], hb["x1"], hb["y1"]

        next_stop_y = 0.96
        for other in headline_blocks:
            if other is hb:
                continue
            if other["y0"] > hy1 + 0.005:
                # Does `other` block this headline's main start column?
                lead_col_x1 = min(hx1, hx0 + 0.24) if hb["w"] >= 0.36 else hx1
                x_ov = min(lead_col_x1 + col_pad, other["x1"]) - max(hx0 - col_pad, other["x0"])
                if x_ov > 0.025:
                    next_stop_y = min(next_stop_y, other["y0"])

        deck_parts: List[str] = []
        bylines: List[str] = []
        body_parts: List[str] = []

        # Collect candidate lines strictly under `hb` before `next_stop_y`
        cand_body = []
        for idx_l, ln in enumerate(lines):
            if idx_l in hl_set:
                continue
            if ln["y0"] <= hy1 - 0.003 or ln["y0"] >= next_stop_y:
                continue
            if _is_noise_line(ln["text"]):
                continue
            cx = (ln["x0"] + ln["x1"]) / 2.0
            in_full_span = (hx0 - col_pad) <= cx <= (hx1 + col_pad) and (ln["x0"] >= hx0 - 0.018) and (ln["x1"] <= hx1 + 0.018)
            if not in_full_span:
                continue
            # Deck right under headline (`dy <= 0.045`, slightly larger than median body, before first byline)
            if ln["y0"] - hy1 <= 0.048 and ln["h_pt"] >= med_body_h * 1.18 and not _BYLINE_RE.match(ln["text"]):
                deck_parts.append(ln)
                continue
            # For wide banner headlines, restrict prose attachment to first/second covered column unless deck already captured
            if hb["w"] >= 0.36:
                in_lead_cols = (hx0 - col_pad) <= cx <= (min(hx1, hx0 + 0.38) + col_pad)
                if not in_lead_cols:
                    continue
            cand_body.append(ln)

        # Sort column-by-column left-to-right, then top-to-bottom within ~0.18 column width buckets
        col_width_est = 0.175
        cand_body.sort(key=lambda l: (int((l["x0"] - hx0) / col_width_est) if hb["w"] >= 0.32 else 0, l["y0"]))

        for ln in cand_body:
            txt = ln["text"].strip()
            if not body_parts and _BYLINE_RE.match(txt) and len(txt.split()) <= 16:
                bylines.append(txt)
                continue
            body_parts.append(txt)

        deck_text = " ".join(d["text"] for d in sorted(deck_parts, key=lambda z: z["y0"])).strip()
        byline_text = " / ".join(bylines).strip()
        full_body = " ".join(body_parts).strip()
        full_body = re.sub(r"(\w)-\s+([a-z])", r"\1\2", full_body)
        full_body = re.sub(r"\s+", " ", full_body).strip()

        words = full_body.split()
        word_count = len(words)
        lead_text = " ".join(words[:350])
        excerpt = _extract_complete_excerpt(lead_text)

        cont_to_m = _CONT_TO_RE.search(full_body)
        cont_from_m = _CONT_FROM_RE.search(full_body[:220]) or ( _CONT_FROM_RE.search(deck_text) if deck_text else None )

        # Build clean subtitle: Deck > Byline > Section+Page metadata (NEVER a mid-sentence lowercase fragment!)
        if deck_text and deck_text[0].isupper():
            subtitle = deck_text
        elif byline_text:
            subtitle = byline_text
        else:
            subtitle = ""

        articles.append({
            "article_id": make_article_id(code, page_1, hb["title"]),
            "newspaper_en": pub_en,
            "newspaper_zh": pub_zh,
            "code": code,
            "source_pdf_page": page_1,
            "section": page_meta.get("section", "News"),
            "page_type": page_meta.get("page_type", "news"),
            "flagship_columns": [fc["name"] for fc in page_meta.get("flagship_columns", [])],
            "title": hb["title"],
            "subtitle": subtitle,
            "byline": byline_text,
            "excerpt": excerpt,
            "lead_text": lead_text,
            "full_text": full_body,
            "word_count": word_count,
            "top_y": hb["pdf_top_y"],
            "min_x": hb["pdf_min_x"],
            "pdf_size": [round(pdf_w, 2), round(pdf_h, 2)],
            "bbox_norm": [round(hb["x0"], 4), round(hb["y0"], 4), round(hb["x1"], 4), round(hb["y1"], 4)],
            "continued_to": cont_to_m.group(1).upper() if cont_to_m else None,
            "continued_from": cont_from_m.group(1).upper() if cont_from_m else None,
            "engine": "pypdfium2_vector_v1",
            "ocr_engine": "pypdfium2_vector_v1",
        })

    return articles


def _segment_surya_page(
    surya_res: Dict[str, Any],
    page_meta: Dict[str, Any],
    code: str,
    pub_en: str,
    pub_zh: str,
) -> List[Dict[str, Any]]:
    """Segment articles from Surya MPS LayoutPredictor + RecognitionPredictor output."""
    page_1 = int(page_meta["page_1"])
    blocks = surya_res.get("blocks", [])
    pdf_w, pdf_h = surya_res.get("pdf_size", [612.0, 792.0])
    if not blocks:
        return []

    # Clean text inside each block and normalize geometry
    norm_blocks: List[Dict[str, Any]] = []
    for b in blocks:
        lbl = b.get("label", "Text")
        if lbl in {"Picture", "Figure", "Table", "Page-header", "PageHeader", "Page-footer", "PageFooter"}:
            continue
        txt = _clean_pdf_text(b.get("text", ""))
        if not txt or _is_noise_line(txt):
            continue
        top_y_norm = float(b.get("topY", 0.0))
        if top_y_norm < 0.04 or top_y_norm > 0.96:
            continue
        x0 = float(b.get("x", 0.0))
        w = float(b.get("w", 0.0))
        h = float(b.get("h", 0.0))
        rec_lines = [x.get("text", "") for x in b.get("lines", []) if x.get("text")]
        det_cnt = int(b.get("det_line_count") or len(rec_lines))
        norm_blocks.append({
            "label": lbl,
            "text": txt,
            "lines": rec_lines,
            "rec_line_count": len(rec_lines),
            "det_line_count": det_cnt,
            "x0": x0,
            "x1": x0 + w,
            "y0": top_y_norm,
            "y1": top_y_norm + h,
            "w": w,
            "h": h,
            "position": int(b.get("position", 0)),
            "pdf_top_y": float(b.get("pdf_top_y", pdf_h * (1.0 - top_y_norm))),
            "pdf_min_x": float(b.get("pdf_min_x", pdf_w * x0)),
        })

    # Identify headline seeds from Surya layout labels
    title_indices: List[int] = []
    for idx, b in enumerate(norm_blocks):
        is_title_lbl = b["label"] in {"Title", "Section-header", "SectionHeader"}
        # Also detect unlabelled headline blocks that are tall single/two-line uppercase/titlecase headers
        line_cnt = max(1, len(b["lines"]))
        avg_line_h = b["h"] / line_cnt
        looks_like_hl = avg_line_h >= 0.017 and len(b["text"].split()) <= 18
        if (is_title_lbl or looks_like_hl) and len(b["text"].split()) >= 2 and b["w"] >= 0.08:
            # Never treat a byline ("By HANNAH EDGAR") as an article headline
            if _BYLINE_RE.match(b["text"].strip()):
                continue
            # Skip short Section-headers that are column rubrics (e.g. "OPINION", "BUSINESS", "IN BRIEF")
            if b["label"] in {"Section-header", "SectionHeader"} and len(b["text"].split()) <= 2 and len(b["text"]) <= 18:
                continue
            title_indices.append(idx)

    # Merge vertically close Title blocks sharing X-column
    used_t = set()
    headlines: List[Dict[str, Any]] = []
    for idx in sorted(title_indices, key=lambda i: (norm_blocks[i]["y0"], norm_blocks[i]["x0"])):
        if idx in used_t:
            continue
        seed = norm_blocks[idx]
        grp = [seed]
        used_t.add(idx)
        cur = seed
        while True:
            best = None
            best_dy = 999.0
            for ci in title_indices:
                if ci in used_t:
                    continue
                cb = norm_blocks[ci]
                dy = cb["y0"] - cur["y1"]
                if dy < -0.005 or dy > 0.025:
                    continue
                x_ov = min(cur["x1"], cb["x1"]) - max(cur["x0"], cb["x0"])
                if x_ov <= 0.02:
                    continue
                if dy < best_dy:
                    best_dy = dy
                    best = (ci, cb)
            if best is None:
                break
            used_t.add(best[0])
            grp.append(best[1])
            cur = best[1]

        title = re.sub(r"\s+", " ", " ".join(g["text"] for g in grp)).strip()
        if _is_noise_line(title) or len(title.split()) < 2:
            continue

        x0 = min(g["x0"] for g in grp)
        x1 = max(g["x1"] for g in grp)
        y0 = min(g["y0"] for g in grp)
        y1 = max(g["y1"] for g in grp)
        headlines.append({
            "title": title,
            "x0": x0,
            "x1": x1,
            "y0": y0,
            "y1": y1,
            "w": x1 - x0,
            "pdf_top_y": max(g["pdf_top_y"] for g in grp),
            "pdf_min_x": min(g["pdf_min_x"] for g in grp),
        })

    articles: List[Dict[str, Any]] = []
    title_set = set(title_indices)

    for hb in headlines:
        hx0, hx1, hy1 = hb["x0"], hb["x1"], hb["y1"]
        pad = 0.03
        next_stop_y = 0.96
        lead_x1 = min(hx1, hx0 + 0.25) if hb["w"] >= 0.36 else hx1
        for other in headlines:
            if other is hb or other["y0"] <= hy1 + 0.005:
                continue
            if min(lead_x1 + pad, other["x1"]) - max(hx0 - pad, other["x0"]) > 0.03:
                next_stop_y = min(next_stop_y, other["y0"])

        matched_blocks: List[Dict[str, Any]] = []
        for idx, b in enumerate(norm_blocks):
            if idx in title_set:
                continue
            if b["label"] == "Caption" and b["w"] > 0.35:
                continue
            if b["y0"] <= hy1 - 0.005 or b["y0"] >= next_stop_y:
                continue
            cx = (b["x0"] + b["x1"]) / 2.0
            if not ((hx0 - pad) <= cx <= (hx1 + pad)):
                continue
            # Restrict wide banners to primary leftmost columns
            if hb["w"] >= 0.36 and b["y0"] - hy1 > 0.06 and cx > (hx0 + 0.38 + pad):
                continue
            matched_blocks.append(b)

        col_w = 0.18
        matched_blocks.sort(key=lambda b: (int((b["x0"] - hx0) / col_w) if hb["w"] >= 0.32 else 0, b["y0"]))

        bylines: List[str] = []
        decks: List[str] = []
        prose: List[str] = []
        for mb in matched_blocks:
            t = mb["text"].strip()
            if not prose and _BYLINE_RE.match(t) and len(t.split()) <= 16:
                bylines.append(t)
                continue
            # Deck heuristic: short block right under headline before prose starts, starting uppercase
            if not prose and not decks and (mb["y0"] - hy1 <= 0.055) and 4 <= len(t.split()) <= 32 and t[0].isupper() and mb["label"] in {"Text", "List-item"}:
                decks.append(t)
                continue
            if mb["label"] == "Caption" and len(t.split()) < 25:
                continue
            prose.append(t)

        # If deck was actually the lead paragraph because prose is empty, move deck into prose
        if decks and not prose:
            prose = decks
            decks = []

        full_body_paras = "\n\n".join(re.sub(r"\s+", " ", p).strip() for p in prose if p.strip())
        full_body = re.sub(r"\s+", " ", " ".join(prose)).strip()
        words = full_body.split()
        # Scale word count proportionally if Text blocks were line-capped during fast Surya rec
        est_total_words = len(words)
        scaled_sum = 0
        for mb in matched_blocks:
            bw = len(mb["text"].split())
            rc = max(1, int(mb.get("rec_line_count", 1)))
            dc = max(rc, int(mb.get("det_line_count", rc)))
            scaled_sum += int(round(bw * (dc / float(rc))))
        if scaled_sum > est_total_words:
            est_total_words = scaled_sum
        lead_text = " ".join(words[:350])
        excerpt = _extract_complete_excerpt(lead_text)
        byline_text = " / ".join(bylines).strip()
        subtitle = decks[0] if (decks and decks[0][0].isupper()) else byline_text

        cont_to_m = _CONT_TO_RE.search(full_body)
        cont_from_m = _CONT_FROM_RE.search(full_body[:220])

        articles.append({
            "article_id": make_article_id(code, page_1, hb["title"]),
            "newspaper_en": pub_en,
            "newspaper_zh": pub_zh,
            "code": code,
            "source_pdf_page": page_1,
            "section": page_meta.get("section", "News"),
            "page_type": page_meta.get("page_type", "news"),
            "flagship_columns": [fc["name"] for fc in page_meta.get("flagship_columns", [])],
            "title": hb["title"],
            "subtitle": subtitle,
            "byline": byline_text,
            "excerpt": excerpt,
            "lead_text": lead_text,
            "full_text": full_body_paras or full_body,
            "word_count": est_total_words,
            "top_y": hb["pdf_top_y"],
            "min_x": hb["pdf_min_x"],
            "pdf_size": [round(pdf_w, 2), round(pdf_h, 2)],
            "bbox_norm": [round(hb["x0"], 4), round(hb["y0"], 4), round(hb["x1"], 4), round(hb["y1"], 4)],
            "continued_to": cont_to_m.group(1).upper() if cont_to_m else None,
            "continued_from": cont_from_m.group(1).upper() if cont_from_m else None,
            "engine": "surya_mps",
            "ocr_engine": "surya_mps",
        })

    return articles


def extract_articles_for_batch(
    page_plans: List[Dict[str, Any]],
    cache_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Extract structured articles across all kept pages in `page_plans`:
      - Tier 1 (`pypdfium2_vector_v1`) runs instantaneously on vector pages
      - Tier 2 (`surya_mps`) runs batched across all kept scanned pages
      - Tier 3 (`vision_fallback`) handles any scanned page if Surya fails
    Returns flat list of extracted raw articles prior to `quality_gate`.
    """
    import pypdfium2 as pdfium

    all_articles: List[Dict[str, Any]] = []
    surya_requests: List[Dict[str, Any]] = []
    surya_lookup: Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]] = {}

    for plan in page_plans:
        pdf_p = Path(plan["source_path"]).resolve()
        code = plan["code"]
        pub_en = plan["publication"]
        pub_zh = plan["zh"]
        kept_metas = [p for p in plan.get("pages", []) if p.get("decision") == "keep"]

        doc = pdfium.PdfDocument(str(pdf_p))
        try:
            for p_meta in kept_metas:
                # Skip pure dense market tables from article extraction
                if p_meta.get("page_type") == "markets_data":
                    continue
                n_chars = int(p_meta.get("total_chars", 0))
                if n_chars >= 150:
                    all_articles.extend(_segment_vector_page(pdf_p, doc, p_meta, code, pub_en, pub_zh))
                else:
                    p1 = int(p_meta["page_1"])
                    k = f"{pdf_p}#{p1}#full"
                    surya_requests.append({
                        "pdf_path": str(pdf_p),
                        "page_1": p1,
                        "mode": "full",
                        "dpi": 180,
                    })
                    surya_lookup[k] = (plan, p_meta)
        finally:
            doc.close()

    if surya_requests:
        surya_out: Dict[str, Dict[str, Any]] = {}
        if is_surya_available():
            try:
                surya_out = run_surya_tasks(surya_requests, cache_dir=cache_dir, timeout_sec=1800)
            except Exception:
                surya_out = {}

        for req in surya_requests:
            k = f"{req['pdf_path']}#{req['page_1']}#full"
            plan, p_meta = surya_lookup[k]
            if k in surya_out and surya_out[k].get("blocks"):
                all_articles.extend(
                    _segment_surya_page(
                        surya_out[k],
                        p_meta,
                        code=plan["code"],
                        pub_en=plan["publication"],
                        pub_zh=plan["zh"],
                    )
                )
            else:
                # Fallback to macOS Vision if Surya produced nothing or is unavailable
                try:
                    from article_extractor import LocalVisionOCREngine, NewspaperArticleExtractor

                    res = LocalVisionOCREngine.run_ocr_on_pdf(
                        pdf_path=req["pdf_path"],
                        start_page=req["page_1"],
                        end_page=req["page_1"],
                        height_px=2800,
                    )
                    pages = res.get("pages", [])
                    if pages:
                        arts = NewspaperArticleExtractor.extract_articles_from_page_blocks(
                            blocks=pages[0].get("blocks", []),
                            output_page=req["page_1"],
                            newspaper_zh=plan["zh"],
                            newspaper_en=plan["publication"],
                            source_pdf_page=req["page_1"],
                            section_name=p_meta.get("section", "News"),
                        )
                        for a in arts:
                            a["code"] = plan["code"]
                            a["article_id"] = make_article_id(plan["code"], req["page_1"], a["title"])
                            a["ocr_engine"] = "vision_fallback"
                            all_articles.append(a)
                except Exception:
                    pass

    return all_articles

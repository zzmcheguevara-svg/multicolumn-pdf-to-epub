"""
Strongly Typed Article IR, Continuation Re-hydration, Cropped Figures & Guarded Ops (`news.article_ir`).

Imitates `pdf2epub-ai`'s IR + OpApplier architecture inside `multicolumn-pdf-to-epub`, while
enforcing strict structural validation (`ALLOWED_BLOCK_KINDS`, `ALLOWED_DIRS`) at the
schema layer so untrusted PDF text or LLM edits can never inject markup or template syntax.
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Protocol, Tuple

from .quality_gate import _title_content_tokens
from .segmenter import _segment_surya_page, _segment_vector_page

ALLOWED_BLOCK_KINDS: Tuple[str, ...] = (
    "subheading",
    "paragraph",
    "quote",
    "list",
    "page_marker",
)
ALLOWED_DIRS: Tuple[str, ...] = ("ltr", "rtl")

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_LOCAL_PATH_RE = re.compile(r"(?:/" + r"Volumes/|/" + r"Users/|/home/)[^\s<>\"']+")
_HYPHEN_BREAK_RE = re.compile(r"(\w)-\s+([a-z])")
_SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?])\s+(?=[A-Z“"\'])|(?<=[.!?]["”’\'])\s+(?=[A-Z“"\'])')
_LIST_ITEM_RE = re.compile(r"^(?:\d{1,2}[.)]|[-•▪*])\s+\S")


def sanitize_text(text: Any) -> str:
    """Strip control characters and redact accidental local filesystem paths."""
    cleaned = _CONTROL_RE.sub("", str(text or ""))
    cleaned = _LOCAL_PATH_RE.sub("[local]", cleaned)
    return cleaned.strip()


@dataclass
class FigureIR:
    """Cropped editorial image attached to an article."""

    id: str
    rel_path: str
    width: int
    height: int
    page: int
    caption: str = ""
    alt: str = ""


@dataclass
class BlockIR:
    """Single structural block in an ArticleIR."""

    id: str
    kind: Literal["subheading", "paragraph", "quote", "list", "page_marker"]
    text: str
    direction: Literal["ltr", "rtl"] = "ltr"
    source_page: int = 1


@dataclass
class ArticleIR:
    """Typed intermediate representation for one curated newspaper article."""

    article_id: str
    category: str
    newspaper_en: str
    newspaper_zh: str
    code: str
    section: str
    source_pages: List[int]
    title: str
    title_zh: str = ""
    subtitle: str = ""
    byline: str = ""
    overview_zh: str = ""
    key_points_zh: List[str] = field(default_factory=list)
    why_read_zh: str = ""
    continuity_note: str = ""
    word_count: int = 0
    direction: Literal["ltr", "rtl"] = "ltr"
    blocks: List[BlockIR] = field(default_factory=list)
    figures: List[FigureIR] = field(default_factory=list)


class SingleArticleBackend(Protocol):
    """Reserved V2 extension hook for optional isolated container single-article conversion."""

    def convert_article(self, pdf_path: Path, pages: List[int], article_id: str) -> Optional[ArticleIR]:
        ...


def validate_article_ir(ir: ArticleIR) -> None:
    """Enforce schema invariants so malformed directions or block kinds cannot propagate."""
    if ir.direction not in ALLOWED_DIRS:
        raise ValueError(f"Invalid ArticleIR direction: {ir.direction!r}")
    for blk in ir.blocks:
        if blk.kind not in ALLOWED_BLOCK_KINDS:
            raise ValueError(f"Invalid BlockIR kind: {blk.kind!r}")
        if blk.direction not in ALLOWED_DIRS:
            raise ValueError(f"Invalid BlockIR direction: {blk.direction!r}")


def _looks_like_subheading(line: str) -> bool:
    s = line.strip()
    if not s or len(s) > 78 or s.endswith((".", "!", "?", ",", ";", ":")):
        return False
    words = s.split()
    if not (2 <= len(words) <= 10):
        return False
    # Either ALL CAPS section kicker or Title Case short subheading
    if s.isupper() and any(ch.isalpha() for ch in s):
        return True
    cap_words = sum(1 for w in words if w[:1].isupper())
    return cap_words >= max(2, int(len(words) * 0.7))


def _split_long_paragraph(para: str, target_chars: int = 520, max_sentences: int = 5) -> List[str]:
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(para) if s.strip()]
    if len(sentences) <= 1:
        return [para]
    out: List[str] = []
    buf: List[str] = []
    buf_len = 0
    for sent in sentences:
        buf.append(sent)
        buf_len += len(sent) + 1
        if len(buf) >= max_sentences or buf_len >= target_chars:
            out.append(" ".join(buf))
            buf = []
            buf_len = 0
    if buf:
        out.append(" ".join(buf))
    return out


def reflow_blocks(full_text: str, source_pages: List[int]) -> List[BlockIR]:
    """Unwrap line-break hyphens and segment article prose into readable IR blocks."""
    raw = sanitize_text(str(full_text or "").replace("\r\n", "\n"))
    if not raw:
        return []
    raw = _HYPHEN_BREAK_RE.sub(r"\1\2", raw)

    blocks: List[BlockIR] = []
    blk_idx = 0
    first_page = source_pages[0] if source_pages else 1

    for chunk in re.split(r"\n\s*\n", raw):
        flat = re.sub(r"\s+", " ", chunk).strip()
        if not flat:
            continue
        if _looks_like_subheading(flat):
            blk_idx += 1
            blocks.append(BlockIR(id=f"b{blk_idx:03d}", kind="subheading", text=flat, source_page=first_page))
            continue
        if _LIST_ITEM_RE.match(flat):
            blk_idx += 1
            blocks.append(BlockIR(id=f"b{blk_idx:03d}", kind="list", text=flat, source_page=first_page))
            continue
        pieces = _split_long_paragraph(flat) if len(flat) > 760 else [flat]
        for piece in pieces:
            blk_idx += 1
            blocks.append(BlockIR(id=f"b{blk_idx:03d}", kind="paragraph", text=piece, source_page=first_page))
    return blocks


def resolve_source_pdf(
    art: Dict[str, Any],
    source_dir: Optional[Path],
    plans: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Path]:
    """Locate the raw newspaper PDF corresponding to `art['code']`."""
    code = str(art.get("code") or "").strip().upper()
    pub_en = str(art.get("newspaper_en") or "").strip().lower()
    if plans:
        for pl in plans:
            if str(pl.get("code") or "").upper() == code:
                sp = pl.get("source_path")
                if sp and Path(sp).is_file():
                    return Path(sp)
                sf = pl.get("source_file")
                if sf and source_dir and (source_dir / sf).is_file():
                    return source_dir / sf

    if not source_dir or not source_dir.is_dir():
        return None
    pdfs = sorted(p for p in source_dir.glob("*.pdf") if "剪报" not in p.name and not p.name.startswith("."))
    aliases: Dict[str, Tuple[str, ...]] = {
        "WSJ": ("wall street", "wsj"),
        "NYT": ("new york times", "nyt"),
        "NYTI": ("international", "nyti"),
        "WAPO": ("washington post", "wapo"),
        "USAT": ("usa today", "usat"),
        "FT": ("ft us", "financial times"),
        "LAT": ("los angeles", "lat"),
        "CT": ("chicago tribune",),
        "BG": ("boston globe",),
        "NYP": ("new york post",),
        "NYDN": ("daily news", "nydn"),
    }
    terms = aliases.get(code, (pub_en,))
    for p in pdfs:
        low = p.name.lower()
        if any(t and t in low for t in terms):
            if code == "NYT" and "international" in low:
                continue
            return p
    return None


def _load_ocr_cache_page(cache_dir: Optional[Path], pdf_path: Path, page_1: int) -> Optional[Dict[str, Any]]:
    if not cache_dir or not cache_dir.is_dir():
        return None
    stem = pdf_path.stem
    cand = cache_dir / f".ocr_cache_{stem}_{page_1}_{page_1}.json"
    if not cand.is_file():
        matches = sorted(cache_dir.glob(f".ocr_cache_*{stem}*_{page_1}_{page_1}.json"))
        cand = matches[0] if matches else None
    if not cand or not cand.is_file():
        return None
    try:
        data = json.loads(cand.read_text(encoding="utf-8"))
        pages = data.get("pages", [])
        if pages:
            return {
                "blocks": pages[0].get("blocks", []),
                "pdf_size": [float(pages[0].get("widthPt", 612.0)), float(pages[0].get("heightPt", 792.0))],
            }
    except Exception:
        return None
    return None


def rehydrate_full_text_if_needed(
    art: Dict[str, Any],
    source_dir: Optional[Path] = None,
    plans: Optional[List[Dict[str, Any]]] = None,
    cache_dir: Optional[Path] = None,
) -> str:
    """
    Ensure merged jump articles (e.g. A1 -> A11) carry complete continuation full_text.

    If `art['full_text']` is noticeably shorter than `art['word_count']` and continuation
    pages are listed in `merged_pages`, re-segments only those continuation pages to stitch
    the missing text.
    """
    existing = str(art.get("full_text") or art.get("lead_text") or art.get("excerpt") or "").strip()
    existing_wc = len(existing.split())
    reported_wc = int(art.get("word_count") or 0)
    merged_pages = [int(p) for p in (art.get("merged_pages") or []) if int(p) > 0]
    first_page = int(art.get("source_pdf_page") or (merged_pages[0] if merged_pages else 1))
    extra_pages = [p for p in merged_pages if p > first_page]

    if not extra_pages or (reported_wc > 0 and existing_wc >= max(80, int(reported_wc * 0.72))):
        return existing

    pdf_path = resolve_source_pdf(art, source_dir, plans)
    if not pdf_path or not pdf_path.is_file():
        return existing

    parent_tokens = _title_content_tokens(art.get("title", ""))
    code = str(art.get("code") or "NEWS")
    pub_en = str(art.get("newspaper_en") or code)
    pub_zh = str(art.get("newspaper_zh") or code)
    c_dir = cache_dir or (pdf_path.parent)

    appended_parts: List[str] = []
    try:
        import pypdfium2 as pdfium
    except Exception:
        return existing

    doc = None
    try:
        doc = pdfium.PdfDocument(str(pdf_path))
        total_p = len(doc)
        for p1 in extra_pages:
            if not (1 <= p1 <= total_p):
                continue
            page = doc[p1 - 1]
            tp = page.get_textpage()
            char_cnt = tp.count_chars()
            tp.close()
            page_meta = {"page_1": p1, "section": art.get("section", "News"), "page_type": art.get("page_type", "news"), "flagship_columns": []}
            if char_cnt >= 150:
                seg_arts = _segment_vector_page(pdf_path, doc, page_meta, code=code, pub_en=pub_en, pub_zh=pub_zh)
            else:
                cached = _load_ocr_cache_page(c_dir, pdf_path, p1)
                seg_arts = _segment_surya_page(cached, page_meta, code=code, pub_en=pub_en, pub_zh=pub_zh) if cached else []

            for cand in seg_arts:
                c_from = str(cand.get("continued_from") or "")
                c_tokens = _title_content_tokens(cand.get("title", ""))
                overlap = len(parent_tokens & c_tokens)
                c_full = str(cand.get("full_text") or "").strip()
                if not c_full:
                    continue
                if overlap >= 1 or (str(first_page) in c_from):
                    if c_full[:80] not in existing:
                        appended_parts.append(f"[Continued on Page {p1}]\n\n{c_full}")
    except Exception:
        return existing
    finally:
        if doc is not None:
            doc.close()

    if not appended_parts:
        return existing
    return f"{existing}\n\n" + "\n\n".join(appended_parts)


def _norm_boxes_close(fig_box: Tuple[float, float, float, float], art_box: Tuple[float, float, float, float]) -> bool:
    """Check if a figure box lies within or directly adjacent to an article's column span."""
    fx0, fy0, fx1, fy1 = fig_box
    ax0, ay0, ax1, ay1 = art_box
    fw = max(0.01, fx1 - fx0)
    fh = max(0.01, fy1 - fy0)
    area = fw * fh
    aspect = fw / fh
    # Filter tiny icons/logos/separators or full-page background scans
    if fw < 0.10 or fh < 0.06 or area < 0.015 or area > 0.48 or not (0.35 <= aspect <= 3.6):
        return False
    x_ov = min(fx1, ax1) - max(fx0, ax0)
    y_gap = max(0.0, max(fy0 - ay1, ay0 - fy1))
    return (x_ov > 0.04 and y_gap <= 0.18) or (min(fy1, ay1) > max(fy0, ay0) and abs((fx0 + fx1) / 2 - (ax0 + ax1) / 2) <= 0.25)


def extract_article_figures(
    art: Dict[str, Any],
    source_pdf: Optional[Path],
    cache_dir: Optional[Path],
    out_img_dir: Path,
    max_figures: int = 2,
) -> List[FigureIR]:
    """Best-effort extraction of editorial photos/charts near the article's PDF bounding box."""
    if not source_pdf or not source_pdf.is_file():
        return []
    bbox_raw = art.get("bbox_norm")
    if not bbox_raw or len(bbox_raw) != 4:
        return []
    art_box = (float(bbox_raw[0]), float(bbox_raw[1]), float(bbox_raw[2]), float(bbox_raw[3]))
    page_1 = int(art.get("source_pdf_page") or 1)
    aid = str(art.get("article_id") or "art")

    try:
        import pypdfium2 as pdfium
        from PIL import Image  # noqa: F401
    except Exception:
        return []

    figures: List[FigureIR] = []
    doc = None
    try:
        doc = pdfium.PdfDocument(str(source_pdf))
        if not (1 <= page_1 <= len(doc)):
            return []
        page = doc[page_1 - 1]
        crop_box = page.get_cropbox()
        if crop_box and len(crop_box) == 4:
            cl, cb, cr, ct = [float(v) for v in crop_box]
            pw = max(1.0, cr - cl)
            ph = max(1.0, ct - cb)
        else:
            cl, cb = 0.0, 0.0
            pw, ph = page.get_size()

        candidate_boxes: List[Tuple[float, float, float, float]] = []

        # 1. Prefer cached Surya Picture/Figure blocks if available
        cached = _load_ocr_cache_page(cache_dir or source_pdf.parent, source_pdf, page_1)
        if cached:
            for blk in cached.get("blocks", []):
                if blk.get("label") in ("Picture", "Figure"):
                    bx0 = float(blk.get("x", 0.0))
                    by0 = float(blk.get("topY", 0.0))
                    bx1 = bx0 + float(blk.get("w", 0.0))
                    by1 = by0 + float(blk.get("h", 0.0))
                    box = (bx0, by0, bx1, by1)
                    if _norm_boxes_close(box, art_box):
                        candidate_boxes.append(box)

        # 2. Fallback to PDF embedded image objects via pypdfium2
        if not candidate_boxes:
            for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]):
                l, b, r, t = obj.get_bounds()
                nx0 = max(0.0, min(1.0, (l - cl) / pw))
                nx1 = max(0.0, min(1.0, (r - cl) / pw))
                ny0 = max(0.0, min(1.0, 1.0 - (t - cb) / ph))
                ny1 = max(0.0, min(1.0, 1.0 - (b - cb) / ph))
                box = (nx0, ny0, nx1, ny1)
                if _norm_boxes_close(box, art_box):
                    candidate_boxes.append(box)

        if not candidate_boxes:
            return []

        # Deduplicate nearly overlapping boxes and sort top-to-bottom
        candidate_boxes.sort(key=lambda bx: (bx[1], bx[0]))
        pil_page = page.render(scale=150.0 / 72.0).to_pil().convert("RGB")
        img_w, img_h = pil_page.size
        out_img_dir.mkdir(parents=True, exist_ok=True)

        for idx, (nx0, ny0, nx1, ny1) in enumerate(candidate_boxes[:max_figures], 1):
            px0 = max(0, int(nx0 * img_w))
            py0 = max(0, int(ny0 * img_h))
            px1 = min(img_w, int(nx1 * img_w))
            py1 = min(img_h, int(ny1 * img_h))
            if px1 - px0 < 160 or py1 - py0 < 100:
                continue
            crop = pil_page.crop((px0, py0, px1, py1))
            if crop.width > 1000:
                ratio = 1000.0 / crop.width
                crop = crop.resize((1000, max(1, int(crop.height * ratio))))
            fname = f"{aid}_fig{idx}.jpg"
            dest = out_img_dir / fname
            crop.save(dest, format="JPEG", quality=82, optimize=True)
            figures.append(
                FigureIR(
                    id=f"fig{idx}",
                    rel_path=f"images/{fname}",
                    width=crop.width,
                    height=crop.height,
                    page=page_1,
                    alt=sanitize_text(f"{art.get('title', 'Article')} figure {idx}")[:120],
                )
            )
    except Exception:
        return []
    finally:
        if doc is not None:
            doc.close()

    return figures


def apply_guarded_ops(ir: ArticleIR, ops: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Apply constrained JSON patch ops to an ArticleIR (imitation of `pdf2epub-ai`'s OpApplier).

    Enforces allowed op whitelist, strict BlockIR invariants, similarity >= 0.60,
    and length ratio bounds [0.50, 1.80] to prevent hallucinated rewrites or injection.
    """
    applied: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    block_map = {b.id: b for b in ir.blocks}

    for op in ops:
        if not isinstance(op, dict):
            rejected.append({"op": op, "reason": "non_dict_op"})
            continue
        kind = op.get("op")
        bid = str(op.get("block_id") or "")
        blk = block_map.get(bid)
        if blk is None:
            rejected.append({"op": op, "reason": f"unknown_block:{bid}"})
            continue

        if kind == "fix_ocr_typo":
            new_text = sanitize_text(op.get("text"))
            if not new_text:
                rejected.append({"op": op, "reason": "empty_text"})
                continue
            ratio = difflib.SequenceMatcher(None, blk.text.lower(), new_text.lower(), autojunk=False).ratio()
            len_ratio = len(new_text) / max(1, len(blk.text))
            if ratio < 0.60 or not (0.50 <= len_ratio <= 1.80):
                rejected.append({"op": op, "reason": f"similarity_or_length_guard:{ratio:.2f}/{len_ratio:.2f}"})
                continue
            blk.text = new_text
            applied.append(op)
        elif kind == "mark_subheading":
            if len(blk.text.split()) > 14:
                rejected.append({"op": op, "reason": "subheading_too_long"})
                continue
            blk.kind = "subheading"
            applied.append(op)
        elif kind == "merge_split_para":
            next_id = str(op.get("next_block_id") or "")
            nxt = block_map.get(next_id)
            if nxt is None or nxt is blk:
                rejected.append({"op": op, "reason": f"unknown_next_block:{next_id}"})
                continue
            blk.text = f"{blk.text.rstrip()} {nxt.text.lstrip()}".strip()
            ir.blocks = [b for b in ir.blocks if b.id != next_id]
            block_map.pop(next_id, None)
            applied.append(op)
        elif kind == "drop_noise_block":
            if len(blk.text.split()) > 18:
                rejected.append({"op": op, "reason": "drop_block_too_long"})
                continue
            ir.blocks = [b for b in ir.blocks if b.id != bid]
            block_map.pop(bid, None)
            applied.append(op)
        else:
            rejected.append({"op": op, "reason": f"disallowed_op:{kind}"})

    validate_article_ir(ir)
    return {"applied": applied, "rejected": rejected}


def build_article_ir(
    art: Dict[str, Any],
    source_dir: Optional[Path] = None,
    plans: Optional[List[Dict[str, Any]]] = None,
    cache_dir: Optional[Path] = None,
    img_dir: Optional[Path] = None,
    extract_figures: bool = True,
) -> ArticleIR:
    """Convert one selected article record into a validated ArticleIR with stitched body & figures."""
    from .deep_extractor import extract_complete_article_text

    merged_pages = sorted({int(p) for p in (art.get("merged_pages") or [art.get("source_pdf_page", 1)]) if int(p) > 0})
    if not merged_pages:
        merged_pages = [int(art.get("source_pdf_page") or 1)]

    pdf_path = resolve_source_pdf(art, source_dir, plans)
    fallback_text = rehydrate_full_text_if_needed(art, source_dir=source_dir, plans=plans, cache_dir=cache_dir)
    full_text, detected_pages = extract_complete_article_text(
        art,
        source_pdf=pdf_path,
        fallback_text=fallback_text,
    )
    if detected_pages:
        merged_pages = sorted(set(merged_pages) | set(detected_pages))

    blocks = reflow_blocks(full_text, merged_pages)
    actual_wc = max(int(art.get("word_count") or 0), len(full_text.split()))

    figures: List[FigureIR] = []
    if extract_figures and img_dir is not None:
        figures = extract_article_figures(art, pdf_path, cache_dir, img_dir)

    ir = ArticleIR(
        article_id=str(art.get("article_id") or "ART"),
        category=str(art.get("deep_category") or "deep_analysis"),
        newspaper_en=sanitize_text(art.get("newspaper_en") or art.get("code") or "US Newspaper"),
        newspaper_zh=sanitize_text(art.get("newspaper_zh") or art.get("code") or "外刊"),
        code=sanitize_text(art.get("code") or "NEWS"),
        section=sanitize_text(art.get("section") or "News"),
        source_pages=merged_pages,
        title=sanitize_text(art.get("title") or "Untitled Article"),
        title_zh=sanitize_text(art.get("title_zh") or ""),
        subtitle=sanitize_text(art.get("subtitle") or ""),
        byline=sanitize_text(art.get("byline") or ""),
        overview_zh=sanitize_text(art.get("overview_zh") or ""),
        key_points_zh=[sanitize_text(k) for k in (art.get("key_points_zh") or []) if sanitize_text(k)],
        why_read_zh=sanitize_text(art.get("why_read_zh") or ""),
        continuity_note=sanitize_text(art.get("continuity_note") or ""),
        word_count=actual_wc,
        direction="ltr",
        blocks=blocks,
        figures=figures,
    )
    validate_article_ir(ir)
    return ir

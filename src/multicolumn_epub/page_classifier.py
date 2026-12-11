"""
Dynamic Page Classifier (`news.page_classifier`).

Inspects every page of a newspaper PDF using:
  - Fast `pypdfium2` bounded top + bottom running header & body preview extraction for vector PDFs
  - Single-process batched Surya MPS header-strip OCR (or Vision fallback) for scanned PDFs

Classifies each page against `src/news/profiles.json` (`section_rules`,
`flagship_columns`, `global_exclude_patterns`, `keep_page_types`, and
`limited_page_types`), replacing brittle hardcoded page-number plans.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .local_ocr_worker import is_surya_available, run_surya_tasks
from .profiles import get_publication_profile, load_profiles, match_publication_profile

_STRONG_SPORTS_HEADER_RE = re.compile(
    r"(?i)\b(?:sports|pro\s+football|college\s+football|college\s+basketball|sports\s+calendar|sunday\s+sports)\b"
)
_STRONG_SPORTS_BODY_RE = re.compile(
    r"(?i)\b(?:scoreboard|box\s+score|american\s+conference|national\s+conference|"
    r"eastern\s+conference|western\s+conference|standings|passing\s+yards|"
    r"rushing\s+yards|team\s+stats|betting\s+line|nfl\s+roundup|nba\s+roundup|nfl\s+injury\s+report)\b"
)
_OPINION_HEADER_RE = re.compile(
    r"(?i)\b(?:opinion|editorial|editorials|perspective|perspectives|commentary|letters|review\s*&\s*outlook|the\s+ft\s+view)\b"
)
_PUZZLE_HEADER_RE = re.compile(
    r"(?i)\b(?:bonus\s+puzzle\s+page|the\s+post\s+puzzle\s+page|tv\s+crossword|today['’]?s\s+crossword|crossword\s+ii|su\s*doku|sudoku|jumble|horoscopes?)\b"
)
_PUZZLE_BODY_RE = re.compile(
    r"(?i)(?:unscramble\s+the\s+four\s+jumbles|difficulty\s+rating\s*[*★✮]|"
    r"\bacross\b.*\bdown\b|solution\s+to\s+yesterday['’]?s\s+puzzle|dear\s+abby|scrabble\s+g,\s*r,\s*a|for\s+release\s+january)"
)
_INSIDE_POINTER_RE = re.compile(
    r"(?is)\b(?:comics|weather|crossword|puzzle|sports)\s+(?:pages?\s+[a-z]?\d+|p\.?\s*\d+(?:-\d+)?)|"
    r"\bsports\s+and\s+audience\b|"
    r"\bsports\s+on\s+the\s+back\s*:[^\n]+|"
    r"\b(?:college|pro)\s+football\s+season\b"
)
# Case-sensitive teaser pattern: matches digest boxes like "SPORTS Alex Ovechkin... B7"
# without stripping all-caps running sports headers like "SPORTS EZ SU B7".
_SPORTS_DIGEST_TEASER_RE = re.compile(
    r"\bSPORTS\b(?=[\s\S]{4,120}?[a-z]{3,})[\s\S]{6,130}?\b[A-F]\d{1,2}\b(?=\s|$)"
)
_ZODIAC_DATE_RE = re.compile(
    r"(?i)\b(?:aries|taurus|gemini|cancer|leo|virgo|libra|scorpio|sagittarius|capricorn|aquarius|pisces)\s*"
    r"\(\s*(?:jan|feb|mar|march|apr|april|may|jun|june|jul|july|aug|sep|sept|oct|nov|dec)"
)
_BETTING_RACING_RE = re.compile(
    r"(?i)(?:\bmdn\s+clm|\byonkers\s+results\b|\block\s+of\s+the\s+day\b|\bbelmont\s+analysis\b|"
    r"\bexacta\b|\btrifecta\b|\bpost\s+standings\b|\bmdn;\s*\d+yo|\bfur\(T\)|\bbest\s+bets:)"
)
_NON_SPORTS_SECTION_BANNER_RE = re.compile(
    r"(?i)\b(?:business|markets|opinion|editorial|editorials|world|politics|style|arts|culture|science|metropolitan|california|money|review)\b"
)
_SPORTS_NARRATIVE_TERMS_RE = re.compile(
    r"(?i)\b(?:nba|nfl|nhl|mlb|mls|ncaa|knicks|yankees|mets|nets|jets|giants|rangers|"
    r"islanders|devils|dodgers|lakers|celtics|red\s+sox|cubs|bears|eagles|phillies|sabres|flames|oilers|canucks|"
    r"fourth\s+quarter|free[- ]throws?|touchdown|quarterback|edge\s+rusher|wide\s+receiver|"
    r"world\s+series|cy\s+young|gm\s+meetings|point\s+guard|reliever|free\s+agent|free\s+agency|"
    r"trade\s+request|playoffs|win(?:ning)?\s+streak|losing\s+streak|kickoff|mma|ufc|"
    r"cfp\s+ranking|figure\s+skat\w+|goaltender|netminder|hat\s+trick|opening\s+night|"
    r"general\s+manager|injured\s+reserve|defensive\s+end|cornerback|pass\s+rush|offensive\s+line|"
    r"dunk|double[- ]double|triple[- ]double|rebounds?|halftime|overtime|"
    r"scoring\s+slump|season\s+opener|st\.?\s*john['’]?s|pitino|coach\s+mike\s+brown|aaron\s+glenn|brian\s+cashman|"
    r"cam\s+skattebo|mika\s+zibanejad|egor\s+dëmin|eastern\s+conference|western\s+conference)\b"
)
_LOCAL_REAL_ESTATE_SUPPLEMENT_RE = re.compile(
    r"(?i)(?:\blocal\s+living\b.*\bhome\s+sales\b|\bPG\b.*\b(?:District\s+of\s+Columbia|Home\s+Sales|Custom\s+Blinds|gold\s*&\s*silver|TRIANGLE\s+AREA)\b)"
)
_LEGAL_BODY_RE = re.compile(
    r"(?i)(?:notice\s+of\s+(?:trustee['’]?s\s+sale|public\s+hearing|foreclosure\s+sale|petition)|"
    r"substitute\s+trustee|fictitious\s+business\s+name|probate\s+notice|classifieds?\s*/\s*legal\s+notices|"
    r"brock\s+and\s+scott,\s*pllc|\bclassified\b.*\btrustee\s+sales\b)"
)
_OBIT_HEADER_RE = re.compile(r"(?i)\b(?:obituaries|death\s+notices|paid\s+death\s+notices|in\s+memoriam)\b")
_TV_WEATHER_HEADER_RE = re.compile(
    r"(?is)\b(?:tv\s+listings|tonight['’]?s\s+highlights|what['’]?s\s+on\s+tonight|television\s+schedule|thursday\s+evening\s+tv|"
    r"all\s+times\s+central|on-screen\s+guide|cable/satellite\s+provider|"
    r"accuweather|local\s+forecast|chicago\s+forecast|regional\s+cities|national\s+cities|"
    r"cloudy\s+with\s+a\s+chance\s+of\s+rain|weather\s+report|washingtonpost\.com/weather|historical\s+average\s+record\s+actual\s+forecast|five-day\s+forecast)\b|"
    r"\bbest\s*bets\b.{0,160}\b(?:p\.m\.|a\.m\.)\s+on\s+(?:nick|abc|cbs|nbc|fox|netflix|hbo|bbcam)\b"
)
_MONEY_PRICE_RE = re.compile(r"\$\d[\d,]*(?:\.\d+)?(?:\s*million)?")
_FOLIO_CLEAN_RE = re.compile(r"<[^>]+>")


def _clean_text(s: str) -> str:
    no_tags = _FOLIO_CLEAN_RE.sub(" ", s or "")
    return re.sub(r"\s+", " ", no_tags).strip()


def _detect_flagship_matches(header_text: str, body_preview: str, profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    hay = f"{header_text}\n{body_preview[:1500]}".upper()
    hits = []
    for col in profile.get("flagship_columns", []):
        kws = col.get("keywords", [])
        if any(kw.upper() in hay for kw in kws):
            hits.append({
                "name": col["name"],
                "zh": col.get("zh", col["name"]),
                "priority": int(col.get("priority", 4)),
            })
    return hits


def _classify_single_page(
    page_1: int,
    header_text: str,
    body_preview: str,
    total_chars: int,
    profile: Dict[str, Any],
    keep_types: set,
    limited_types: Dict[str, int],
) -> Dict[str, Any]:
    h_clean = _clean_text(header_text)
    b_clean = _clean_text(body_preview)
    header_lines = [_clean_text(ln) for ln in (header_text or "").splitlines() if _clean_text(ln)]
    top_banner = " | ".join(header_lines[:4])

    flagship_hits = _detect_flagship_matches(h_clean, b_clean, profile)

    if page_1 == 1:
        return {
            "page_1": 1,
            "section": "Front Page (A1)",
            "page_type": "news",
            "decision": "keep",
            "reason": "front_page",
            "header_sample": top_banner[:140],
            "flagship_columns": flagship_hits,
            "total_chars": total_chars,
        }

    is_opinion = bool(_OPINION_HEADER_RE.search(h_clean[:900]))

    # Deterministic exclusions (with strong false-positive guards)
    exclude_reason: Optional[str] = None
    exclude_type: Optional[str] = None

    price_hits = _MONEY_PRICE_RE.findall(b_clean[:1200])
    is_real_estate_table = len(price_hits) >= 4 and bool(
        re.search(r"(?i)\b(?:st\.|ave\.|rd\.|dr\.|cir\.|ln\.|blvd\.|home\s+sales|transfers)\b", b_clean[:1200])
    )

    # Strip "Comics PAGE D5" / "Weather PAGE D6" / "Sports B10" table-of-contents pointers before puzzle/sports checks
    h_no_ptr = _SPORTS_DIGEST_TEASER_RE.sub(" ", _INSIDE_POINTER_RE.sub(" ", h_clean))
    b_no_ptr = _SPORTS_DIGEST_TEASER_RE.sub(" ", _INSIDE_POINTER_RE.sub(" ", b_clean[:3800]))

    if total_chars > 0 and (
        (
            total_chars < 1200
            and re.search(r"(?i)\b(?:advertisement|register\s+now|presented\s+by|live\s+summit)\b", f"{h_clean} {b_clean}")
        )
        or (
            total_chars < 3500
            and re.search(
                r"(?i)\b(?:offers?\s+cannot\s+be\s+combined|scan\s+to\s+sign\s+up|get\s+free\s+newsletter|new\s+subscriber\s+offer|no\s+service\s+appointment\s+needed)\b",
                f"{h_clean} {b_clean}",
            )
        )
        or (
            total_chars < 450
            and re.search(r"(?i)\b(?:learn\s+more|budget\s+billing|call\s+now)\b", f"{h_clean} {b_clean}")
        )
    ):
        exclude_type, exclude_reason = "ads", "full_page_advertisement"
    elif total_chars > 0 and total_chars < 180 and len(h_clean) < 70:
        exclude_type, exclude_reason = "ads", "low_text_graphic_or_ad"
    elif is_real_estate_table or _LOCAL_REAL_ESTATE_SUPPLEMENT_RE.search(f"{h_clean} {b_clean[:800]}"):
        exclude_type, exclude_reason = "ads", "real_estate_transactions_table"
    elif _LEGAL_BODY_RE.search(f"{h_clean} {b_clean[:1200]}"):
        exclude_type, exclude_reason = "legal_notice", "legal_or_classified_notice"
    elif (
        _PUZZLE_HEADER_RE.search(h_no_ptr)
        or _PUZZLE_BODY_RE.search(b_no_ptr[:1400])
        or len(_ZODIAC_DATE_RE.findall(f"{h_clean} {b_clean[:2600]}")) >= 2
    ):
        exclude_type, exclude_reason = "puzzles", "puzzles_or_comics"
    elif _TV_WEATHER_HEADER_RE.search(f"{h_no_ptr} {b_no_ptr[:600]}"):
        exclude_type, exclude_reason = "tv_listings", "tv_or_weather_listings"
    elif _OBIT_HEADER_RE.search(h_no_ptr):
        exclude_type, exclude_reason = "obituaries", "obituaries_directory"
    elif not is_opinion:
        header_sports = _STRONG_SPORTS_HEADER_RE.search(h_no_ptr)
        # Body sports detection only triggers on pages > 5 with >=2 scoreboard/racing signals,
        # OR >=3 narrative sports-beat signals when header lacks a non-sports section banner.
        distinct_sports = {m.lower() for m in _STRONG_SPORTS_BODY_RE.findall(b_no_ptr)} if page_1 > 5 else set()
        distinct_betting = {m.lower() for m in _BETTING_RACING_RE.findall(b_no_ptr)} if page_1 > 5 else set()
        has_non_sports_banner = bool(_NON_SPORTS_SECTION_BANNER_RE.search(h_clean[:300]))
        distinct_narrative = (
            {m.lower() for m in _SPORTS_NARRATIVE_TERMS_RE.findall(f"{h_no_ptr} {b_no_ptr}")}
            if (page_1 > 5 and not has_non_sports_banner)
            else set()
        )
        if (
            header_sports
            or len(distinct_sports) >= 2
            or len(distinct_betting) >= 2
            or len(distinct_narrative) >= 3
        ):
            exclude_type, exclude_reason = "sports", "sports_header_or_scoreboard"

    if exclude_type is not None:
        return {
            "page_1": page_1,
            "section": exclude_type.title(),
            "page_type": exclude_type,
            "decision": "exclude",
            "reason": exclude_reason,
            "header_sample": top_banner[:140],
            "flagship_columns": [],
            "total_chars": total_chars,
        }

    # Match publication-specific section rules against running header first, then top body slice
    matched_section = None
    matched_type = None
    for rule in profile.get("section_rules", []):
        pat = rule.get("pattern", "")
        if pat and re.search(pat, h_clean):
            matched_section = rule["section"]
            matched_type = rule["page_type"]
            break

    if matched_section is None:
        for rule in profile.get("section_rules", []):
            pat = rule.get("pattern", "")
            if pat and re.search(pat, b_clean[:450]):
                matched_section = rule["section"]
                matched_type = rule["page_type"]
                break

    if matched_section is None and flagship_hits:
        matched_section = flagship_hits[0]["name"]
        matched_type = (
            "opinion"
            if any(k in matched_section.upper() for k in ("OPINION", "LEX", "EDITORIAL", "IDEAS"))
            else "news"
        )

    if matched_section is None:
        matched_section = "General News / Interior" if page_1 <= 10 else "Unclassified Interior"
        matched_type = "unknown"

    # Decide keep vs exclude
    if matched_type in keep_types or matched_type in limited_types:
        decision = "keep"
        reason = f"matched_{matched_type}"
    elif matched_type == "unknown":
        # Vector pages with rich prose (>2500 chars) in main body (<=24) or scanned early pages (<=12) are kept for editorial screening
        if total_chars >= 2500 and page_1 <= 24:
            decision = "keep"
            reason = "rich_vector_interior_kept"
        elif total_chars == 0 and page_1 <= 12:
            decision = "keep"
            reason = "early_scanned_interior_default"
        else:
            decision = "exclude"
            reason = "unclassified_interior_low_value"
    else:
        decision = "exclude"
        reason = f"excluded_type_{matched_type}"

    return {
        "page_1": page_1,
        "section": matched_section,
        "page_type": matched_type,
        "decision": decision,
        "reason": reason,
        "header_sample": top_banner[:140],
        "flagship_columns": flagship_hits,
        "total_chars": total_chars,
    }


def _vision_header_fallback(pdf_path: Path, page_1: int, cache_dir: Optional[Path]) -> str:
    try:
        from article_extractor import LocalVisionOCREngine

        c_file = (cache_dir / f".vision_hdr_{pdf_path.stem}_p{page_1}.json") if cache_dir else None
        res = LocalVisionOCREngine.run_ocr_on_pdf(
            pdf_path=pdf_path,
            start_page=page_1,
            end_page=page_1,
            cache_json_path=c_file,
            height_px=1400,
        )
        pages = res.get("pages", [])
        if pages:
            blocks = [b for b in pages[0].get("blocks", []) if float(b.get("topY", 1.0)) <= 0.18]
            blocks.sort(key=lambda b: (float(b.get("topY", 0.0)), float(b.get("x", 0.0))))
            return "\n".join(b.get("text", "") for b in blocks if b.get("text"))
    except Exception:
        pass
    return ""


def _read_raw_pdf_headers(pdf_p: Path) -> Tuple[List[Dict[str, Any]], List[int], float]:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_p))
    num_pages = len(doc)
    raw_pages: List[Dict[str, Any]] = []
    scanned_indices: List[int] = []
    vector_char_counts: List[int] = []

    for idx in range(num_pages):
        page = doc[idx]
        w, h = page.get_size()
        tp = page.get_textpage()
        n_chars = tp.count_chars()
        vector_char_counts.append(n_chars)
        header_txt = ""
        body_txt = ""
        if n_chars >= 40:
            top_txt = tp.get_text_bounded(left=0, bottom=h * 0.85, right=w, top=h) or ""
            bot_txt = tp.get_text_bounded(left=0, bottom=0, right=w, top=h * 0.06) or ""
            stream_head = tp.get_text_range(0, min(n_chars, 260)) or ""
            # Combine running header, running footer folio, and initial text line
            first_line = stream_head.splitlines()[0] if stream_head.splitlines() else ""
            header_txt = "\n".join(part for part in (first_line, top_txt, bot_txt) if part.strip())
            body_txt = tp.get_text_range(0, min(n_chars, 4200)) or ""
        try:
            tp.close()
        except Exception:
            pass

        if n_chars < 120 or not _clean_text(header_txt):
            scanned_indices.append(idx + 1)

        raw_pages.append({
            "page_1": idx + 1,
            "header_text": header_txt,
            "body_preview": body_txt,
            "total_chars": n_chars,
        })
    doc.close()
    avg_chars = (sum(vector_char_counts) / num_pages) if num_pages else 0.0
    return raw_pages, scanned_indices, avg_chars


def _finalize_pdf_plan(
    pdf_p: Path,
    pub_name: str,
    profile: Dict[str, Any],
    raw_pages: List[Dict[str, Any]],
    avg_chars: float,
    keep_types: set,
    limited_types: Dict[str, int],
    out_plan_path: Optional[Path] = None,
) -> Dict[str, Any]:
    num_pages = len(raw_pages)
    is_vector_pdf = avg_chars >= 150.0
    classified = [
        _classify_single_page(
            page_1=rp["page_1"],
            header_text=rp["header_text"],
            body_preview=rp["body_preview"],
            total_chars=rp["total_chars"],
            profile=profile,
            keep_types=keep_types,
            limited_types=limited_types,
        )
        for rp in raw_pages
    ]

    for lim_type, max_cnt in limited_types.items():
        kept_cnt = 0
        candidates = [c for c in classified if c["page_type"] == lim_type and c["decision"] == "keep"]
        candidates.sort(key=lambda c: (0 if "digest" in c["header_sample"].lower() else 1, c["page_1"]))
        for c in candidates:
            kept_cnt += 1
            if kept_cnt > max_cnt:
                c["decision"] = "exclude"
                c["reason"] = f"exceeded_{lim_type}_limit_{max_cnt}"

    kept_pages = [c["page_1"] for c in classified if c["decision"] == "keep"]
    excluded_pages = [
        {
            "page_1": c["page_1"],
            "page_type": c["page_type"],
            "reason": c["reason"],
            "header": c["header_sample"],
        }
        for c in classified
        if c["decision"] == "exclude"
    ]
    unknown_pages = [c for c in classified if c["page_type"] == "unknown"]

    groups_map: Dict[str, List[int]] = {}
    groups_order: List[str] = []
    for c in classified:
        if c["decision"] != "keep":
            continue
        sec = c["section"]
        if sec not in groups_map:
            groups_map[sec] = []
            groups_order.append(sec)
        groups_map[sec].append(c["page_1"])

    groups: List[List[Any]] = []
    for sec in groups_order:
        ps = groups_map[sec]
        flagships = sorted(
            {
                fc["name"]
                for c in classified
                if c["section"] == sec and c["decision"] == "keep"
                for fc in c.get("flagship_columns", [])
            }
        )
        desc = " / ".join(flagships) if flagships else f"{sec} 核心版面"
        groups.append([sec, ps, desc])

    result = {
        "publication": pub_name,
        "code": profile.get("code", pub_name[:6].upper()),
        "zh": profile.get("zh", pub_name),
        "difficulty": profile.get("difficulty", "中"),
        "source_file": pdf_p.name,
        "source_path": str(pdf_p),
        "is_vector_pdf": is_vector_pdf,
        "avg_chars_per_page": round(avg_chars, 1),
        "total_pages": num_pages,
        "kept_pages": kept_pages,
        "kept_count": len(kept_pages),
        "excluded_pages": excluded_pages,
        "unknown_pages": unknown_pages,
        "groups": groups,
        "pages": classified,
    }

    if out_plan_path:
        p_out = Path(out_plan_path)
        p_out.parent.mkdir(parents=True, exist_ok=True)
        p_out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    return result


def classify_pdf_pages(
    pdf_path: Path,
    pub_name: Optional[str] = None,
    profiles: Optional[Dict[str, Any]] = None,
    cache_dir: Optional[Path] = None,
    out_plan_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Classify every page of a single newspaper PDF."""
    results = classify_batch(
        items=[{"pdf_path": pdf_path, "pub_name": pub_name}],
        profiles=profiles,
        cache_dir=cache_dir,
    )
    res = results[0]
    if out_plan_path:
        p_out = Path(out_plan_path)
        p_out.parent.mkdir(parents=True, exist_ok=True)
        p_out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return res


def classify_batch(
    items: List[Dict[str, Any]],
    profiles: Optional[Dict[str, Any]] = None,
    cache_dir: Optional[Path] = None,
    out_plan_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Classify all newspapers in a batch in one pass, batching all scanned header-strip
    requests into a single Surya MPS worker invocation to amortize model load overhead.
    Each item in `items` has `{"pdf_path": Path, "pub_name": Optional[str]}`.
    """
    cfg = profiles if profiles is not None else load_profiles()
    keep_types = set(cfg.get("keep_page_types", ["news", "opinion", "business", "world", "science", "culture"]))
    limited_types = {k: int(v) for k, v in cfg.get("limited_page_types", {"markets_data": 1}).items()}

    staged = []
    all_surya_tasks: List[Dict[str, Any]] = []

    for it in items:
        pdf_p = Path(it["pdf_path"]).resolve()
        pub_name = it.get("pub_name")
        if not pub_name:
            matched = match_publication_profile(pdf_p.name, profiles=cfg)
            pub_name = matched[0] if matched else pdf_p.stem
            profile = matched[1] if matched else {}
        else:
            profile = get_publication_profile(pub_name, profiles=cfg) or {}

        raw_pages, scanned_indices, avg_chars = _read_raw_pdf_headers(pdf_p)
        staged.append({
            "pdf_p": pdf_p,
            "pub_name": pub_name,
            "profile": profile,
            "raw_pages": raw_pages,
            "scanned_indices": scanned_indices,
            "avg_chars": avg_chars,
        })
        for p1 in scanned_indices:
            all_surya_tasks.append({
                "pdf_path": str(pdf_p),
                "page_1": p1,
                "mode": "header_strip",
                "dpi": 115,
            })

    surya_out: Dict[str, Dict[str, Any]] = {}
    if all_surya_tasks and is_surya_available():
        try:
            surya_out = run_surya_tasks(all_surya_tasks, cache_dir=cache_dir, timeout_sec=1200)
        except Exception:
            surya_out = {}

    results: List[Dict[str, Any]] = []
    for st in staged:
        pdf_p = st["pdf_p"]
        for entry in st["raw_pages"]:
            if entry["page_1"] in st["scanned_indices"]:
                k = f"{pdf_p}#{entry['page_1']}#header_strip"
                if k in surya_out and surya_out[k].get("header_text"):
                    entry["header_text"] = surya_out[k]["header_text"]
                elif not _clean_text(entry["header_text"]):
                    entry["header_text"] = _vision_header_fallback(pdf_p, entry["page_1"], cache_dir)

        res = _finalize_pdf_plan(
            pdf_p=pdf_p,
            pub_name=st["pub_name"],
            profile=st["profile"],
            raw_pages=st["raw_pages"],
            avg_chars=st["avg_chars"],
            keep_types=keep_types,
            limited_types=limited_types,
        )
        results.append(res)

    if out_plan_path:
        p_out = Path(out_plan_path)
        p_out.parent.mkdir(parents=True, exist_ok=True)
        p_out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    return results

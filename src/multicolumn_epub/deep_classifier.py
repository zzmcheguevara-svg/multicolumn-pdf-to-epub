"""
Two-Stage Deep Feature & Flagship Column Classifier (`news.deep_classifier`).

Stage 1 (Deterministic Prefilter):
  Scores every quality-gated article using word count, cross-page continuation,
  flagship column tags (`profiles.json`), section/page_type signals, byline, and
  editorial importance, rejecting news digests / briefs / boilerplate.

Stage 2 (Local Decision Model + Local Search Continuity):
  - Exports concise borderline candidates for local UACH `d1` structured review
    and merges returned `d1` choices/scores.
  - Queries Local Search Hub (`local-search`) read-only to detect ongoing multi-day
    coverage in Obsidian `外刊精读` / `US_Newspapers`, adding a continuity tag
    and modest relevance boost.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import os as _os
_LS_ENV = _os.environ.get("LOCAL_SEARCH_BIN", "").strip()
LOCAL_SEARCH_BIN = Path(_LS_ENV) if _LS_ENV else Path("/nonexistent_local_search")

BIG_FOUR_CODES: Tuple[str, ...] = ("NYT", "WAPO", "WSJ", "FT")

DEEP_CATEGORIES: Tuple[str, ...] = (
    "deep_feature",
    "flagship_column",
    "deep_analysis",
    "standard_news",
)

CATEGORY_META: Dict[str, Dict[str, str]] = {
    "deep_feature": {
        "part_id": "part_01",
        "part_title": "Part I · 深度调查与长篇特稿",
        "part_subtitle": "Deep Features, Front-Page Jumps & Investigative Longform",
        "zh": "深度特稿",
    },
    "flagship_column": {
        "part_id": "part_02",
        "part_title": "Part II · 王牌专栏与社评",
        "part_subtitle": "Flagship Columns, Lex, FT View, Heard on the Street & Opinions",
        "zh": "王牌专栏",
    },
    "deep_analysis": {
        "part_id": "part_03",
        "part_title": "Part III · 商业与科技深度解析",
        "part_subtitle": "Business, Markets, Science, Policy & Global Deep Analysis",
        "zh": "深度解析",
    },
    "standard_news": {
        "part_id": "excluded",
        "part_title": "常规快讯（不收入深度合集）",
        "part_subtitle": "Standard News & Briefs",
        "zh": "常规快讯",
    },
}

_DIGEST_REJECT_RE = re.compile(
    r"(?i)(?:^(?:what['’]?s\s+news|news\s+summary|world\s+briefing|briefly|"
    r"national\s+briefing|metro\s+briefing|business\s+briefs?|in\s+brief|"
    r"market\s+roundup|stocks?\s+recap|corrections?|for\s+the\s+record|"
    r"letters?\s+to\s+the\s+editor|voice\s+of\s+the\s+people|today['’]?s\s+contents)\b|"
    r"\b(?:scoreboard|box\s+score|lottery\s+numbers|obituaries)\b|"
    r"\b(?:notice\s+to\s+the\s+public|public\s+notice|legal\s+notice)\b|"
    r"\b(?:unsteady\s+session\s+on\s+wall\s+street|stocks?\s+(?:close|end|rebound|slip|fall|rise)\b|market\s+wrap)\b|"
    r"\blogs?\s+(?:fall|rise|drop|jump)\s+in\s+(?:sales|profits|earnings)\b)"
)

_SPORTS_REJECT_RE = re.compile(
    r"(?i)\b(?:nfl|nba|mlb|nhl|ncaa|pga|lpga|nascar|uefa|fifa|"
    r"super\s+bowl|world\s+series|playoffs?|quarterback|touchdown|"
    r"batting\s+average|hero\s+world\s+challenge|tiger\s+woods|"
    r"masters\s+tournament|wimbledon|grand\s+slam|box\s+score|halftime)\b"
)

_FEATURE_COLUMN_RE = re.compile(
    r"(?i)\b(?:a-hed|big\s+read|spotlight|investigat\w*|special\s+report|"
    r"cover\s+story|profile|long\s+read|weekend\s+essay|feature)\b"
)

_OPINION_COLUMN_RE = re.compile(
    r"(?i)\b(?:opinion|editorial|editorials|commentary|review\s*&\s*outlook|"
    r"lex\b|the\s+ft\s+view|heard\s+on\s+the\s+street|guest\s+essay|"
    r"op-ed|voices|ideas|column|columnist|outlook)\b"
)

_ANALYSIS_SECTION_RE = re.compile(
    r"(?i)\b(?:business|markets|companies|economy|finance|tech|technology|"
    r"science|health|world|international|politics|nation|policy|energy|"
    r"climate|california|culture|arts|review|money)\b"
)

_QUERY_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "into", "over", "after",
    "amid", "under", "about", "what", "when", "where", "how", "why", "will", "says",
    "said", "new", "more", "than", "are", "was", "were", "has", "have",
}


def _clean_text(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "")).strip()


def _effective_word_count(art: Dict[str, Any]) -> int:
    wc = int(art.get("word_count") or 0)
    full_wc = len(_clean_text(art.get("full_text")).split())
    return max(wc, full_wc)


def score_article_deterministic(art: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically score and classify a single article into one of 4 categories."""
    title = _clean_text(art.get("title"))
    section = _clean_text(art.get("section"))
    page_type = _clean_text(art.get("page_type"))
    byline = _clean_text(art.get("byline"))
    subtitle = _clean_text(art.get("subtitle"))
    flagships = [str(x).strip() for x in (art.get("flagship_columns") or []) if str(x).strip()]
    flag_joined = " | ".join(flagships)
    combined_meta = f"{section} | {page_type} | {flag_joined}"

    wc = _effective_word_count(art)
    merged_pages = art.get("merged_pages") or [art.get("source_pdf_page", 1)]
    is_multi_page = len(merged_pages) >= 2 or bool(art.get("continued_to"))
    importance = int(art.get("importance") or 0)
    has_byline = bool(byline) or subtitle.lower().startswith("by ")

    signals: List[str] = []

    # Reject digest/brief/boilerplate/sports immediately
    lead_preview = _clean_text(art.get("lead_text") or art.get("excerpt") or art.get("full_text"))[:300]
    if _DIGEST_REJECT_RE.search(title) or _DIGEST_REJECT_RE.search(section):
        return {
            "category": "standard_news",
            "det_score": 8,
            "tier": "exclude",
            "signals": ["digest_or_boilerplate"],
        }
    if _SPORTS_REJECT_RE.search(f"{title} {section} {lead_preview}"):
        return {
            "category": "standard_news",
            "det_score": 6,
            "tier": "exclude",
            "signals": ["sports_excluded"],
        }

    is_feature_col = bool(_FEATURE_COLUMN_RE.search(combined_meta) or _FEATURE_COLUMN_RE.search(title))
    code = str(art.get("code") or "").upper()
    page_num = int(art.get("source_pdf_page") or 0)
    is_opinion_col = bool(
        page_type.lower() == "opinion"
        or _OPINION_COLUMN_RE.search(combined_meta)
        or (code == "FT" and page_num >= 19 and wc >= 180)
    )
    is_analysis_sec = bool(_ANALYSIS_SECTION_RE.search(combined_meta))

    if wc < (35 if is_opinion_col else 120):
        return {
            "category": "standard_news",
            "det_score": 12,
            "tier": "exclude",
            "signals": [f"too_short_{wc}w"],
        }

    score = 0
    if wc >= 1000:
        score += 46
        signals.append(f"longform_{wc}w")
    elif wc >= 680:
        score += 36
        signals.append(f"deep_len_{wc}w")
    elif wc >= 420:
        score += 24
        signals.append(f"mid_len_{wc}w")
    elif wc >= 220:
        score += 12
    else:
        score += 4

    if is_multi_page:
        score += 18
        signals.append("multi_page_jump")
    if flagships:
        score += 14
        signals.append(f"flagship:{flagships[0]}")
    if has_byline:
        score += 8
        signals.append("byline")
    if importance >= 4:
        score += 10
        signals.append(f"importance_{importance}")
    elif importance == 3:
        score += 4
    if _clean_text(art.get("why_read_zh")):
        score += 4

    # Category assignment
    if is_feature_col and wc >= 250:
        category = "deep_feature"
        score += 10
        signals.append("feature_marker")
    elif is_opinion_col and wc >= 35:
        category = "flagship_column"
        score += 10
        signals.append("column_or_opinion")
    elif wc >= 680 or (is_multi_page and wc >= 420):
        category = "deep_feature"
    elif is_analysis_sec and wc >= 380 and (has_byline or flagships or importance >= 3):
        category = "deep_analysis"
    elif wc >= 420 and (has_byline or is_multi_page):
        category = "deep_analysis"
    else:
        category = "standard_news"

    score = max(0, min(100, score))

    if category == "standard_news" and score < 40:
        tier = "exclude"
    elif (category in ("deep_feature", "flagship_column") and score >= 74) or (
        category == "deep_analysis" and score >= 78 and wc >= 550
    ):
        tier = "auto_accept"
    else:
        tier = "borderline"

    return {
        "category": category,
        "det_score": score,
        "tier": tier,
        "signals": signals,
    }


def _extract_query_terms(title: str) -> str:
    words = re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", title or "")
    kept = [w for w in words if w.lower() not in _QUERY_STOPWORDS]
    return " ".join(kept[:5])


def enrich_candidates_with_local_search(
    candidates: List[Dict[str, Any]],
    date_label: str,
    enabled: bool = True,
    max_queries: int = 12,
    local_search_bin: Optional[Path] = None,
) -> Dict[str, Any]:
    """Query Local Search Hub read-only to find multi-day continuity in prior Obsidian notes."""
    bin_path = local_search_bin or LOCAL_SEARCH_BIN
    status: Dict[str, Any] = {
        "enabled": enabled,
        "queries_run": 0,
        "continuity_hits": 0,
        "errors": [],
        "available": bin_path.exists(),
    }
    if not enabled or not bin_path.exists():
        return status

    def _run_search_cmd(mode_args: List[str], timeout_sec: int) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        errs: List[str] = []
        try:
            proc = subprocess.run(
                [str(bin_path), "search", q, *mode_args, "--limit", "3"],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                if proc.stderr.strip():
                    errs.append(proc.stderr.strip()[:120])
                elif proc.returncode != 0:
                    errs.append(f"returncode:{proc.returncode}")
                return None, errs
            data = json.loads(proc.stdout)
            return data, errs
        except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as exc:
            errs.append(f"{type(exc).__name__}: {exc}")
            return None, errs

    def _has_usable_hits(data: Optional[Dict[str, Any]]) -> bool:
        if not isinstance(data, dict):
            return False
        return any(bool(grp.get("hits")) for grp in data.get("groups", []))

    def _has_hybrid_unavail(data: Optional[Dict[str, Any]]) -> bool:
        if not isinstance(data, dict):
            return False
        return any("HYBRID_CANDIDATE_SOURCES_UNAVAILABLE" in str(grp.get("error") or "") for grp in data.get("groups", []))

    for art in candidates[:max_queries]:
        q = _extract_query_terms(art.get("title", ""))
        if not q or len(q.split()) < 2:
            continue
        status["queries_run"] += 1

        payload, run_errs = _run_search_cmd(["--source", "hybrid"], timeout_sec=12)
        needs_fallback = (
            payload is None
            or (not _has_usable_hits(payload) and _has_hybrid_unavail(payload))
        )
        if needs_fallback:
            fb_payload, fb_errs = _run_search_cmd(["--source", "hybrid", "--mode", "keyword"], timeout_sec=6)
            status["fallback_queries"] = int(status.get("fallback_queries", 0)) + 1
            if fb_payload is not None and (_has_usable_hits(fb_payload) or not fb_errs):
                payload = fb_payload
                run_errs = fb_errs
            else:
                run_errs = fb_errs or run_errs

        for e in run_errs:
            if e and e not in status["errors"]:
                status["errors"].append(e)
        if payload is None:
            continue

        matched_dates: List[str] = []
        for grp in payload.get("groups", []):
            if grp.get("error"):
                err_tag = str(grp["error"])
                if err_tag not in status["errors"]:
                    status["errors"].append(err_tag)
            for hit in grp.get("hits", []):
                p = str(hit.get("path") or "")
                if ("外刊精读" in p or "US_Newspapers" in p or "TheEconomist" in p) and date_label not in p:
                    hit_path = Path(p)
                    parent_name = hit_path.parent.parent.name if hit_path.parent.name in ("articles", "text") else hit_path.parent.name
                    if parent_name and parent_name not in matched_dates:
                        matched_dates.append(parent_name)

        if matched_dates:
            status["continuity_hits"] += 1
            art["continuity_note"] = f"连续追踪专题（曾见于 {', '.join(matched_dates[:2])}）"
            art["deep_score"] = min(100, int(art.get("deep_score", 0)) + 4)

    return status


def _filter_allowed_articles(
    articles: List[Dict[str, Any]],
    allowed_codes: Optional[Iterable[str]],
) -> List[Dict[str, Any]]:
    if not allowed_codes:
        return list(articles)
    allow_set = {str(c).strip().upper() for c in allowed_codes if str(c).strip()}
    if not allow_set or "ALL" in allow_set:
        return list(articles)
    return [a for a in articles if str(a.get("code") or "").strip().upper() in allow_set]


def export_d1_candidates(
    articles: List[Dict[str, Any]],
    out_path: Path,
    max_items: int = 40,
    allowed_codes: Optional[Iterable[str]] = None,
) -> Path:
    """Write compact, sanitized borderline candidates for UACH local d1 review."""
    scoped = _filter_allowed_articles(articles, allowed_codes)
    candidates: List[Dict[str, Any]] = []
    for art in scoped:
        scored = score_article_deterministic(art)
        if scored["tier"] != "borderline":
            continue
        lead = _clean_text(art.get("lead_text") or art.get("excerpt") or art.get("full_text"))
        candidates.append({
            "article_id": art.get("article_id"),
            "code": art.get("code"),
            "section": art.get("section"),
            "page_type": art.get("page_type"),
            "flagship_columns": art.get("flagship_columns") or [],
            "word_count": _effective_word_count(art),
            "title": _clean_text(art.get("title")),
            "lead_preview": lead[:240],
            "det_category": scored["category"],
            "det_score": scored["det_score"],
            "signals": scored["signals"],
        })

    candidates.sort(key=lambda x: (-x["det_score"], -x["word_count"]))
    trimmed = candidates[:max_items]
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps({"count": len(trimmed), "candidates": trimmed}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return out_path


def _load_d1_decisions(raw_decisions: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Normalize either `{article_id: {...}}` or `{'decisions': [...]}` into a lookup map."""
    if not raw_decisions:
        return {}
    if isinstance(raw_decisions, dict) and isinstance(raw_decisions.get("decisions"), dict):
        return raw_decisions["decisions"]
    if isinstance(raw_decisions, dict) and isinstance(raw_decisions.get("decisions"), list):
        return {d["article_id"]: d for d in raw_decisions["decisions"] if isinstance(d, dict) and d.get("article_id")}
    if isinstance(raw_decisions, dict):
        return {k: v for k, v in raw_decisions.items() if isinstance(v, dict)}
    return {}


def classify_and_select_deep_articles(
    articles: List[Dict[str, Any]],
    date_label: str,
    d1_decisions: Optional[Dict[str, Any]] = None,
    use_local_search: bool = True,
    target_min: int = 15,
    target_max: int = 25,
    max_per_paper: int = 5,
    local_search_bin: Optional[Path] = None,
    allowed_codes: Optional[Iterable[str]] = None,
    include_all_columns: bool = False,
) -> Dict[str, Any]:
    """
    Classify articles in a newspaper batch and select a curated or Big-Four full-column
    deep-reading compendium.

    Each article is tagged with `deep_category`, `deep_score`, `deep_tier`, `deep_signals`,
    and `decision_source` (`uach_d1` or `deterministic`).
    """
    scoped_articles = _filter_allowed_articles(articles, allowed_codes)
    d1_map = _load_d1_decisions(d1_decisions)
    classified: List[Dict[str, Any]] = []
    borderline: List[Dict[str, Any]] = []
    cat_counts = {c: 0 for c in DEEP_CATEGORIES}

    for src in scoped_articles:
        art = dict(src)
        det = score_article_deterministic(art)
        aid = str(art.get("article_id") or "")
        category = det["category"]
        score = det["det_score"]
        decision_source = "deterministic"
        keep_override: Optional[bool] = None

        d1_item = d1_map.get(aid)
        if d1_item:
            d1_cat = str(d1_item.get("category") or "").strip()
            if d1_cat in DEEP_CATEGORIES:
                category = d1_cat
            if d1_item.get("score") is not None:
                # Blend d1 score (0..100 or 1..5 normalized) with deterministic baseline
                raw_s = float(d1_item["score"])
                norm_s = raw_s * 20.0 if raw_s <= 5.0 else raw_s
                score = int(round(0.45 * det["det_score"] + 0.55 * max(0.0, min(100.0, norm_s))))
            if "keep" in d1_item:
                keep_override = bool(d1_item["keep"])
            decision_source = "uach_d1"

        art["deep_category"] = category
        art["deep_score"] = score
        art["deep_tier"] = det["tier"]
        art["deep_signals"] = det["signals"]
        art["decision_source"] = decision_source
        if keep_override is False:
            art["deep_category"] = "standard_news"

        cat_counts[art["deep_category"]] = cat_counts.get(art["deep_category"], 0) + 1
        classified.append(art)
        if det["tier"] == "borderline":
            borderline.append(art)

    eligible = [a for a in classified if a["deep_category"] in ("deep_feature", "flagship_column", "deep_analysis")]
    eligible.sort(
        key=lambda a: (
            0 if a["decision_source"] == "uach_d1" else 1,
            -int(a.get("deep_score", 0)),
            -_effective_word_count(a),
        )
    )

    local_search_status = enrich_candidates_with_local_search(
        eligible,
        date_label=date_label,
        enabled=use_local_search,
        max_queries=min(20 if include_all_columns else 12, len(eligible)),
        local_search_bin=local_search_bin,
    )
    # Re-sort after potential continuity boost
    eligible.sort(key=lambda a: (-int(a.get("deep_score", 0)), -_effective_word_count(a)))

    # Selection across papers & the 3 deep categories
    selected: List[Dict[str, Any]] = []
    selected_ids: set[str] = set()
    selected_fingerprints: List[Tuple[str, int, set[str]]] = []
    paper_counts: Dict[str, int] = {}

    def _same_page_body_duplicate(art: Dict[str, Any]) -> bool:
        code = str(art.get("code") or "NEWS")
        pg = int(art.get("source_pdf_page") or 0)
        head_txt = _clean_text(art.get("lead_text") or art.get("full_text") or art.get("excerpt"))[:500].lower()
        words = {w for w in re.findall(r"[a-z]{4,}", head_txt)}
        if len(words) < 8:
            return False
        for s_code, s_pg, s_words in selected_fingerprints:
            if s_code == code and s_pg == pg and s_words:
                overlap = len(words & s_words) / min(len(words), len(s_words))
                if overlap >= 0.55:
                    return True
        return False

    def _try_pick(
        pool: List[Dict[str, Any]],
        cap_per_cat: Optional[int] = None,
        per_paper_limit: Optional[int] = max_per_paper,
        total_cap: Optional[int] = target_max,
    ) -> None:
        cat_picked = 0
        for art in pool:
            if total_cap is not None and len(selected) >= total_cap:
                break
            if cap_per_cat is not None and cat_picked >= cap_per_cat:
                break
            aid = str(art.get("article_id") or "")
            if aid in selected_ids:
                continue
            code = str(art.get("code") or "NEWS")
            if per_paper_limit is not None and paper_counts.get(code, 0) >= per_paper_limit:
                continue
            if _same_page_body_duplicate(art):
                continue
            pg = int(art.get("source_pdf_page") or 0)
            head_txt = _clean_text(art.get("lead_text") or art.get("full_text") or art.get("excerpt"))[:500].lower()
            words = {w for w in re.findall(r"[a-z]{4,}", head_txt)}
            selected.append(art)
            selected_ids.add(aid)
            selected_fingerprints.append((code, pg, words))
            paper_counts[code] = paper_counts.get(code, 0) + 1
            cat_picked += 1

    if include_all_columns:
        effective_max = max(target_max, 80) if target_max <= 25 else target_max
        # Pass 1: Preserve ALL non-duplicate flagship columns & opinions across Big Four (no cap)
        col_pool = [a for a in eligible if a["deep_category"] == "flagship_column"]
        _try_pick(col_pool, cap_per_cat=None, per_paper_limit=None, total_cap=None)

        # Pass 2: Include deep_feature & deep_analysis items meeting deep quality bar (or d1 kept)
        feat_analysis_pool = [
            a for a in eligible
            if a["deep_category"] in ("deep_feature", "deep_analysis")
            and (int(a.get("deep_score", 0)) >= 48 or a.get("decision_source") == "uach_d1")
        ]
        _try_pick(feat_analysis_pool, cap_per_cat=None, per_paper_limit=None, total_cap=max(effective_max, len(selected) + 15))
    else:
        # Pass 1: Reserve balanced slots across the 3 deep categories
        quotas = {
            "deep_feature": max(5, target_max // 3),
            "flagship_column": max(5, target_max // 3),
            "deep_analysis": max(4, target_max // 4),
        }
        for cat in ("deep_feature", "flagship_column", "deep_analysis"):
            cat_pool = [a for a in eligible if a["deep_category"] == cat]
            _try_pick(cat_pool, cap_per_cat=quotas[cat], per_paper_limit=max_per_paper)

        # Pass 2: Top up up to target_max with highest-scoring remaining eligible articles
        if len(selected) < target_max:
            _try_pick(eligible, per_paper_limit=max_per_paper)

        # Pass 3: If fewer than target_min due to strict per-paper cap, relax cap slightly
        if len(selected) < target_min and len(eligible) > len(selected):
            _try_pick(eligible, per_paper_limit=max_per_paper + 3)

    by_category: Dict[str, List[Dict[str, Any]]] = {
        "deep_feature": [],
        "flagship_column": [],
        "deep_analysis": [],
    }
    for art in selected:
        by_category[art["deep_category"]].append(art)

    # Keep deterministic reading order inside each part: importance/score desc then paper/page
    for cat in by_category:
        by_category[cat].sort(
            key=lambda a: (-int(a.get("deep_score", 0)), str(a.get("code", "")), int(a.get("source_pdf_page", 1)))
        )

    ordered_selected = (
        by_category["deep_feature"] + by_category["flagship_column"] + by_category["deep_analysis"]
    )

    return {
        "date_label": date_label,
        "selected": ordered_selected,
        "by_category": by_category,
        "borderline_candidates": borderline,
        "local_search_status": local_search_status,
        "stats": {
            "total_input_articles": len(articles),
            "category_counts_all": cat_counts,
            "eligible_count": len(eligible),
            "selected_count": len(ordered_selected),
            "selected_by_category": {k: len(v) for k, v in by_category.items()},
            "selected_by_paper": paper_counts,
            "d1_applied_count": sum(1 for a in ordered_selected if a.get("decision_source") == "uach_d1"),
            "continuity_tagged_count": sum(1 for a in ordered_selected if a.get("continuity_note")),
        },
    }

"""
Editorial Curation & Dynamic Paper Profiler (`news.editorial`).

Transforms gated + Flash-synthesized articles and dynamic page plans into an
editorially structured briefing package:
  1. Cross-paper story clustering -> `top_stories` (Top 10 今日要闻)
     Weighted by distinct-paper coverage, Front Page (A1) prominence, flagship
     column weight, Flash `importance`, and reduced weight for Page Six / gossip.
  2. Dynamic publication profiles -> `dynamic_profiles`
     Merges static strengths from `profiles.json` with today's actual A1 leads,
     matched flagship columns (with exact source pages), and exclusive/distinctive angles.
  3. Per-paper display curation -> `per_paper_display`
     Unlimited retention for Front Page (A1) + flagship-column articles; remaining
     articles sorted by importance & word count, capped at 25 cards with overflow
     moved cleanly into a compact clickable "More Articles" table.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

from .profiles import get_publication_profile, load_profiles

_TITLE_STOPWORDS = {
    "the", "and", "for", "that", "with", "from", "this", "into", "over", "after",
    "amid", "under", "about", "their", "they", "have", "will", "what", "when",
    "says", "say", "said", "more", "than", "new", "york", "trump", "news",
}
_GOSSIP_SECTIONS = {"page six", "gossip", "celebrity", "entertainment"}


def _title_tokens(title: str) -> Set[str]:
    words = re.findall(r"[a-z0-9]{4,}", (title or "").lower())
    return {w for w in words if w not in _TITLE_STOPWORDS}


def _story_slug_base(art: Dict[str, Any]) -> str:
    sk = re.sub(r"[^a-z0-9]+", "-", str(art.get("story_key", "")).lower()).strip("-")
    if sk and sk not in ("general", "misc", "other", "news", "brief"):
        return sk
    return ""


def _is_front_page(art: Dict[str, Any]) -> bool:
    return int(art.get("source_pdf_page", 0) or 0) == 1 or "front page" in str(art.get("section", "")).lower()


def _is_flagship_article(art: Dict[str, Any]) -> bool:
    return bool(art.get("flagship_columns"))


def _col_meta(col: Any) -> Tuple[str, str, int]:
    """Normalize a flagship_columns entry (str or dict) to (name, zh, priority)."""
    if isinstance(col, dict):
        name = str(col.get("name", ""))
        zh = str(col.get("zh") or name)
        pri = int(col.get("priority", 4) or 4)
        return name, zh, pri
    name = str(col or "")
    return name, name, 4


def _is_tabloid_gossip(art: Dict[str, Any]) -> bool:
    sec = str(art.get("section", "")).lower()
    if any(g in sec for g in _GOSSIP_SECTIONS):
        return True
    for col in art.get("flagship_columns", []) or []:
        cname, _, _ = _col_meta(col)
        if "page six" in cname.lower():
            return True
    return False


def _article_base_score(art: Dict[str, Any]) -> float:
    imp = float(art.get("importance", 3) or 3)
    score = imp * 2.0
    if _is_front_page(art):
        score += 3.5
    cols = art.get("flagship_columns") or []
    if cols:
        max_pri = max(_col_meta(c)[2] for c in cols)
        score += 0.6 * max_pri
    wc = int(art.get("word_count", 0) or 0)
    if wc >= 500:
        score += 1.0
    if _is_tabloid_gossip(art):
        score -= 3.5
    return score


def _cluster_articles(articles: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """
    Group cross-paper articles covering the same underlying event via normalized
    `story_key` first, then merge closely matching headline token clusters across papers.
    """
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    unkeyed: List[Dict[str, Any]] = []

    for art in articles:
        slug = _story_slug_base(art)
        if slug:
            buckets[slug].append(art)
        else:
            unkeyed.append(art)

    # Also attempt token-overlap merge among unkeyed articles and existing buckets
    clusters: List[Dict[str, Any]] = []
    for slug, items in buckets.items():
        tok_union: Set[str] = set()
        for it in items:
            tok_union |= _title_tokens(it.get("title", ""))
        clusters.append({"slug": slug, "items": list(items), "tokens": tok_union})

    for art in unkeyed:
        toks = _title_tokens(art.get("title", ""))
        best_cluster = None
        best_overlap = 0
        if len(toks) >= 2:
            for cl in clusters:
                # Prefer clusters from *different* papers sharing >= 3 strong title tokens
                shared = len(toks & cl["tokens"])
                same_paper_only = all(x.get("code") == art.get("code") for x in cl["items"])
                min_req = 3 if not same_paper_only else 4
                if shared >= min_req and shared > best_overlap:
                    best_overlap = shared
                    best_cluster = cl
        if best_cluster is not None:
            best_cluster["items"].append(art)
            best_cluster["tokens"] |= toks
        else:
            clusters.append({
                "slug": art.get("article_id", ""),
                "items": [art],
                "tokens": toks,
            })

    # Merge any two clusters whose token overlap is >= 4 words OR share exact slug stem (>=2 non-trivial tokens)
    merged: List[Dict[str, Any]] = []
    for cl in clusters:
        cl_items = cl["items"]
        cl_toks = cl["tokens"]
        target = None
        for m in merged:
            if cl["slug"] and m["slug"] and cl["slug"] == m["slug"]:
                target = m
                break
            shared = len(cl_toks & m["tokens"])
            if shared >= 4:
                target = m
                break
        if target is not None:
            target["items"].extend(cl_items)
            target["tokens"] |= cl_toks
        else:
            merged.append({"slug": cl["slug"], "items": list(cl_items), "tokens": set(cl_toks)})

    return [m["items"] for m in merged if m["items"]]


def _build_top_stories(articles: List[Dict[str, Any]], top_n: int = 10) -> List[Dict[str, Any]]:
    clusters = _cluster_articles(articles)
    scored: List[Tuple[float, List[Dict[str, Any]]]] = []

    for items in clusters:
        distinct_papers = {a.get("code") or a.get("newspaper_en") for a in items}
        n_papers = len(distinct_papers)
        a1_hits = sum(1 for a in items if _is_front_page(a))
        gossip_only = all(_is_tabloid_gossip(a) for a in items)
        max_art_score = max(_article_base_score(a) for a in items)
        avg_imp = sum(float(a.get("importance", 3) or 3) for a in items) / max(len(items), 1)
        cluster_score = (n_papers * 6.0) + (a1_hits * 2.5) + avg_imp * 2.0 + max_art_score * 0.5
        if gossip_only:
            cluster_score *= 0.35
        # Sort articles inside cluster so highest-authority/A1 lead is first
        items_sorted = sorted(items, key=lambda a: (_is_front_page(a), _article_base_score(a), int(a.get("word_count", 0))), reverse=True)
        scored.append((cluster_score, items_sorted))

    scored.sort(key=lambda x: x[0], reverse=True)

    top_stories: List[Dict[str, Any]] = []
    for rank, (score, items_sorted) in enumerate(scored[:top_n], 1):
        lead = items_sorted[0]
        seen_papers: Set[str] = set()
        paper_refs: List[Dict[str, Any]] = []
        for a in items_sorted:
            code = a.get("code") or ""
            if code in seen_papers:
                continue
            seen_papers.add(code)
            paper_refs.append({
                "article_id": a.get("article_id", ""),
                "code": code,
                "newspaper_en": a.get("newspaper_en", ""),
                "newspaper_zh": a.get("newspaper_zh", a.get("newspaper_en", "")),
                "source_pdf_page": int(a.get("source_pdf_page", 1)),
                "title": a.get("title", ""),
                "title_zh": a.get("title_zh") or a.get("title", ""),
            })

        headline_zh = lead.get("title_zh") or lead.get("title", "")
        summary_zh = lead.get("overview_zh") or ""
        if not summary_zh:
            summary_zh = f"（{lead.get('newspaper_zh', lead.get('code', ''))} 头条报道，详请点击右侧直达原文）"
        why_zh = lead.get("why_read_zh") or ""
        all_tags = []
        for a in items_sorted:
            for t in a.get("topic_tags", []) or []:
                if t not in all_tags:
                    all_tags.append(t)

        top_stories.append({
            "rank": rank,
            "story_key": _story_slug_base(lead) or lead.get("article_id", ""),
            "score": round(score, 2),
            "coverage_count": len(paper_refs),
            "article_count": len(items_sorted),
            "headline_zh": headline_zh,
            "headline_en": lead.get("title", ""),
            "summary_zh": summary_zh,
            "why_read_zh": why_zh,
            "topic_tags": all_tags[:4],
            "primary_article_id": lead.get("article_id", ""),
            "papers": paper_refs,
        })
    return top_stories


def _build_dynamic_profiles(
    articles: List[Dict[str, Any]],
    page_plans: List[Dict[str, Any]],
    top_stories: List[Dict[str, Any]],
    cfg: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """
    Build both dynamic newspaper profiles (`dynamic_profiles`) and per-paper
    curated article display lists (`per_paper_display`).
    """
    by_code_articles: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in articles:
        by_code_articles[a.get("code") or a.get("newspaper_en", "")].append(a)

    # Identify story keys covered by >=2 papers so we can highlight exclusives per paper
    story_paper_sets: Dict[str, Set[str]] = defaultdict(set)
    for a in articles:
        sk = _story_slug_base(a)
        if sk:
            story_paper_sets[sk].add(a.get("code", ""))

    profiles_list: List[Dict[str, Any]] = []
    per_paper_display: Dict[str, Dict[str, Any]] = {}

    for plan in page_plans:
        code = plan.get("code", "")
        pub_en = plan.get("publication", "")
        pub_zh = plan.get("zh", pub_en)
        prof = get_publication_profile(pub_en, profiles=cfg) or {}
        paper_arts = by_code_articles.get(code, [])

        # Group flagship columns found today with page numbers & sample title
        flagship_map: Dict[str, Dict[str, Any]] = {}
        for pg in plan.get("pages", []):
            if pg.get("decision") != "keep":
                continue
            pno = int(pg.get("page_1", 0))
            for col in pg.get("flagship_columns", []) or []:
                cname, czh, cpri = _col_meta(col)
                if not cname:
                    continue
                entry = flagship_map.setdefault(cname, {
                    "name": cname,
                    "zh": czh,
                    "priority": cpri,
                    "pages": [],
                    "articles": [],
                })
                if pno not in entry["pages"]:
                    entry["pages"].append(pno)

        for a in paper_arts:
            for col in a.get("flagship_columns", []) or []:
                cname, czh, cpri = _col_meta(col)
                if not cname:
                    continue
                entry = flagship_map.setdefault(cname, {
                    "name": cname,
                    "zh": czh,
                    "priority": cpri,
                    "pages": [],
                    "articles": [],
                })
                pno = int(a.get("source_pdf_page", 0))
                if pno and pno not in entry["pages"]:
                    entry["pages"].append(pno)
                if len(entry["articles"]) < 3:
                    entry["articles"].append({
                        "article_id": a.get("article_id", ""),
                        "title_zh": a.get("title_zh") or a.get("title", ""),
                        "title": a.get("title", ""),
                        "source_pdf_page": pno,
                    })

        active_flagships = sorted(
            flagship_map.values(),
            key=lambda x: (-int(x["priority"]), x["pages"][0] if x["pages"] else 999),
        )

        # Today's A1 leads
        a1_arts = sorted(
            [a for a in paper_arts if _is_front_page(a)],
            key=lambda a: (_article_base_score(a), int(a.get("word_count", 0))),
            reverse=True,
        )
        a1_focus = [
            {
                "article_id": a.get("article_id", ""),
                "title": a.get("title", ""),
                "title_zh": a.get("title_zh") or a.get("title", ""),
                "source_pdf_page": int(a.get("source_pdf_page", 1)),
            }
            for a in a1_arts[:3]
        ]

        # Exclusive / distinctive high-importance stories (only in 1 paper or flagship)
        exclusive_candidates = [
            a for a in paper_arts
            if (len(story_paper_sets.get(_story_slug_base(a), {code})) <= 1 or _is_flagship_article(a))
            and not _is_tabloid_gossip(a)
        ]
        exclusive_candidates.sort(
            key=lambda a: (_is_flagship_article(a), _article_base_score(a), int(a.get("word_count", 0))),
            reverse=True,
        )
        exclusive_highlights = [
            {
                "article_id": a.get("article_id", ""),
                "title": a.get("title", ""),
                "title_zh": a.get("title_zh") or a.get("title", ""),
                "section": a.get("section", ""),
                "source_pdf_page": int(a.get("source_pdf_page", 1)),
            }
            for a in exclusive_candidates[:3]
        ]

        total_words = sum(int(a.get("word_count", 0) or 0) for a in paper_arts)
        profiles_list.append({
            "code": code,
            "newspaper_en": pub_en,
            "newspaper_zh": pub_zh,
            "difficulty": prof.get("difficulty", plan.get("difficulty", "B2")),
            "strengths": prof.get("strengths", []),
            "kept_pages": int(plan.get("kept_count", len(plan.get("kept_pages", [])))),
            "total_pages": int(plan.get("total_pages", 0)),
            "article_count": len(paper_arts),
            "total_words": total_words,
            "a1_focus": a1_focus,
            "active_flagships": active_flagships[:5],
            "exclusive_highlights": exclusive_highlights,
        })

    return profiles_list, per_paper_display


def build_editorial_package(
    articles: List[Dict[str, Any]],
    page_plans: List[Dict[str, Any]],
    profiles: Optional[Dict[str, Any]] = None,
    max_other_cards_per_paper: int = 25,
) -> Dict[str, Any]:
    """
    Construct the full P6 editorial intelligence structure ready for P7 layout
    rendering and Obsidian Markdown report generation.
    """
    cfg = profiles if profiles is not None else load_profiles()
    top_stories = _build_top_stories(articles, top_n=10)
    dynamic_profiles, per_paper_display = _build_dynamic_profiles(articles, page_plans, top_stories, cfg)

    by_code_articles: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for a in articles:
        by_code_articles[a.get("code") or a.get("newspaper_en", "")].append(a)

    for plan in page_plans:
        code = plan.get("code", "")
        pub_en = plan.get("publication", "")
        pub_zh = plan.get("zh", pub_en)
        paper_arts = list(by_code_articles.get(code, []))

        featured: List[Dict[str, Any]] = []
        others: List[Dict[str, Any]] = []
        for a in paper_arts:
            if _is_front_page(a) or _is_flagship_article(a):
                featured.append(a)
            else:
                others.append(a)

        featured.sort(
            key=lambda a: (
                int(a.get("source_pdf_page", 999)),
                -_article_base_score(a),
                -int(a.get("word_count", 0)),
            )
        )
        others.sort(
            key=lambda a: (
                -_article_base_score(a),
                -int(a.get("word_count", 0)),
                int(a.get("source_pdf_page", 999)),
            )
        )

        selected_others = others[:max_other_cards_per_paper]
        overflow = others[max_other_cards_per_paper:]

        # Restore natural reading order (source page asc, top_y desc/y0 asc) within featured+selected cards
        # while clearly tagging featured tier so cards badge A1 / 王牌栏目.
        display_cards = featured + selected_others
        display_cards.sort(
            key=lambda a: (
                int(a.get("source_pdf_page", 999)),
                float((a.get("bbox_norm") or [0, 0, 0, 0])[1]),
                float((a.get("bbox_norm") or [0, 0, 0, 0])[0]),
            )
        )
        overflow.sort(
            key=lambda a: (
                int(a.get("source_pdf_page", 999)),
                -_article_base_score(a),
            )
        )

        # Organize section map from kept pages
        section_map: Dict[str, Dict[str, Any]] = {}
        for pg in plan.get("pages", []):
            if pg.get("decision") != "keep":
                continue
            sec = pg.get("section") or "General News"
            entry = section_map.setdefault(sec, {"section": sec, "pages": [], "flagship_names": []})
            pno = int(pg.get("page_1", 0))
            if pno and pno not in entry["pages"]:
                entry["pages"].append(pno)
            for col in pg.get("flagship_columns", []) or []:
                cname, czh, _ = _col_meta(col)
                label = czh or cname
                if label and label not in entry["flagship_names"]:
                    entry["flagship_names"].append(label)

        per_paper_display[code] = {
            "code": code,
            "newspaper_en": pub_en,
            "newspaper_zh": pub_zh,
            "total_articles": len(paper_arts),
            "featured_count": len(featured),
            "other_cards_count": len(selected_others),
            "overflow_count": len(overflow),
            "display_cards": display_cards,
            "overflow_articles": overflow,
            "sections": list(section_map.values()),
        }

    return {
        "top_stories": top_stories,
        "dynamic_profiles": dynamic_profiles,
        "per_paper_display": per_paper_display,
        "stats": {
            "total_papers": len(page_plans),
            "total_articles": len(articles),
            "top_stories_count": len(top_stories),
            "total_display_cards": sum(len(v["display_cards"]) for v in per_paper_display.values()),
            "total_overflow_rows": sum(len(v["overflow_articles"]) for v in per_paper_display.values()),
        },
    }

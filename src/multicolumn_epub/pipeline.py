"""
High-Level Editorial Clipping Orchestrator (`news.pipeline`).

Wires together P2–P8 modules cleanly:
  1. `prepare_editorial_workspace`:
       classify_batch -> extract_articles_for_batch -> apply_quality_gate
       -> prepare_synthesis_batches (generating JSONL batches for Flash subagents)
  2. `build_editorial_clipping`:
       validate_and_merge_synthesis -> build_editorial_package
       -> build_editorial_clipping_pdf -> build_editorial_markdown_digest
       -> deliver_to_obsidian_vault
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .article_ir import ArticleIR, build_article_ir
from .deep_classifier import classify_and_select_deep_articles, export_d1_candidates
from .deliver import build_editorial_markdown_digest, deliver_deep_epub_to_obsidian, deliver_to_obsidian_vault
from .editorial import build_editorial_package
from .epub_builder import _PATH_LEAK_RE, build_deep_reading_epub, build_deep_reading_markdown, validate_epub
from .page_classifier import classify_batch
from .proofread import export_proofread_batches, merge_proofread_batches
from .quality_gate import apply_quality_gate
from .release_gate import publish_no_clobber, validate_formal_articles
from .segmenter import extract_articles_for_batch
from .synthesis import prepare_synthesis_batches, validate_and_merge_synthesis

import os as _os
EREADER_PUSH_CMD = _os.environ.get("EREADER_PUSH_CMD", "").strip()


def prepare_editorial_workspace(
    target_dir: Path,
    date_label: str,
    work_dir: Optional[Path] = None,
    suppress_nyti_if_nyt: bool = True,
    max_per_batch: int = 20,
) -> Dict[str, Any]:
    """
    Execute P2 (Dynamic Classifier) + P3 (Dual-Tier Segmenter) + P4 (Quality Gate)
    and stage pending P5 Gemini 3.8 Flash synthesis batches under `<work_dir>/synthesis`.
    """
    target_dir = Path(target_dir)
    out_dir = Path(work_dir) if work_dir else target_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    pdfs = sorted(
        p for p in target_dir.glob("*.pdf")
        if "剪报" not in p.name and not p.name.startswith(".")
    )
    items = [{"pdf_path": p} for p in pdfs]
    cache_dir = out_dir / "ocr_cache"

    plans = classify_batch(
        items,
        cache_dir=cache_dir,
        out_plan_path=out_dir / f"page_plans_{date_label}.json",
    )

    if suppress_nyti_if_nyt:
        has_domestic_nyt = any(p.get("code") == "NYT" and p.get("kept_count", 0) > 0 for p in plans)
        if has_domestic_nyt:
            plans = [p for p in plans if p.get("code") != "NYTI"]
            (out_dir / f"page_plans_{date_label}.json").write_text(
                json.dumps(plans, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    raw_articles = extract_articles_for_batch(plans, cache_dir=cache_dir)
    gated = apply_quality_gate(raw_articles)
    gated_path = out_dir / f"articles_gated_{date_label}.json"
    gated_path.write_text(
        json.dumps({"articles": gated["articles"], "stats": gated["stats"]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    syn_dir = out_dir / "synthesis"
    syn_prep = prepare_synthesis_batches(gated["articles"], syn_dir, max_per_batch=max_per_batch)

    return {
        "target_dir": str(target_dir),
        "work_dir": str(out_dir),
        "plans_path": str(out_dir / f"page_plans_{date_label}.json"),
        "gated_path": str(gated_path),
        "papers_count": len(plans),
        "kept_pages": sum(p.get("kept_count", 0) for p in plans),
        "gate_stats": gated["stats"],
        "synthesis_prep": syn_prep,
    }


def _resolve_index_json(w_dir: Path, date_label: str, index_json: Optional[Path]) -> Path:
    if index_json:
        p = Path(index_json)
        if not p.is_file():
            raise FileNotFoundError(f"Article index JSON not found: {p}")
        return p
    for cand in (
        w_dir / f"articles_index_{date_label}剪报.json",
        w_dir / f"articles_index_{date_label}.json",
        w_dir / f"articles_gated_{date_label}.json",
    ):
        if cand.is_file():
            return cand
    matches = sorted(w_dir.glob("articles_index_*.json")) or sorted(w_dir.glob("articles_gated_*.json"))
    if matches:
        return matches[0]
    raise FileNotFoundError(f"No articles_index_*.json or articles_gated_*.json found in {w_dir}")


def build_deep_epub_bundle(
    target_dir: Path,
    date_label: str,
    work_dir: Optional[Path] = None,
    index_json: Optional[Path] = None,
    d1_decisions_path: Optional[Path] = None,
    out_epub: Optional[Path] = None,
    out_md: Optional[Path] = None,
    use_local_search: bool = True,
    extract_figures: bool = True,
    deliver: bool = True,
    force_deliver: bool = False,
    push_boox: bool = False,
    target_min: int = 15,
    target_max: int = 80,
    export_proofread_dir: Optional[Path] = None,
    proofread_dir: Optional[Path] = None,
    allowed_codes: Optional[Tuple[str, ...]] = ("NYT", "WAPO", "WSJ", "FT"),
    include_all_columns: bool = True,
    strict_release: bool = False,
) -> Dict[str, Any]:
    """
    Classify deep features & flagship columns, build validated ArticleIR items with
    re-hydrated continuation bodies & cropped figures, package EPUB3 + Obsidian MD,
    and optionally enforce strict v0.2.0 deterministic release gates and atomic no-clobber
    publication.
    """
    from .config import CLIPPINGS_DIR, ensure_external_storage

    target_dir = Path(target_dir)
    w_dir = Path(work_dir) if work_dir else target_dir
    ensure_external_storage(create_subdirs=True)

    idx_path = _resolve_index_json(w_dir, date_label, index_json)
    raw_payload = json.loads(idx_path.read_text(encoding="utf-8"))
    if strict_release and isinstance(raw_payload, dict) and raw_payload.get("date_label") not in (None, date_label):
        raise ValueError("Article index belongs to a different batch")
    articles = raw_payload.get("articles", []) if isinstance(raw_payload, dict) else raw_payload

    plans_path = w_dir / f"page_plans_{date_label}.json"
    plans = json.loads(plans_path.read_text(encoding="utf-8")) if plans_path.is_file() else []

    d1_decisions = None
    if d1_decisions_path and Path(d1_decisions_path).is_file():
        d1_decisions = json.loads(Path(d1_decisions_path).read_text(encoding="utf-8"))

    selection = classify_and_select_deep_articles(
        articles=articles,
        date_label=date_label,
        d1_decisions=d1_decisions,
        use_local_search=use_local_search,
        target_min=target_min,
        target_max=target_max,
        allowed_codes=allowed_codes,
        include_all_columns=include_all_columns,
    )

    if strict_release:
        if export_proofread_dir is None and proofread_dir is None:
            raise ValueError("Strict release mode requires --proofread-dir")
        if not selection["selected"]:
            raise ValueError("No articles selected for deep reading")

    sel_path = w_dir / f"deep_selection_{date_label}.json"
    sel_serializable = {
        "date_label": date_label,
        "stats": selection["stats"],
        "local_search_status": selection["local_search_status"],
        "selected": [
            {
                "article_id": a.get("article_id"),
                "code": a.get("code"),
                "newspaper_zh": a.get("newspaper_zh"),
                "section": a.get("section"),
                "source_pdf_page": a.get("source_pdf_page"),
                "merged_pages": a.get("merged_pages"),
                "title": a.get("title"),
                "title_zh": a.get("title_zh"),
                "word_count": a.get("word_count"),
                "deep_category": a.get("deep_category"),
                "deep_score": a.get("deep_score"),
                "deep_tier": a.get("deep_tier"),
                "deep_signals": a.get("deep_signals"),
                "decision_source": a.get("decision_source"),
                "continuity_note": a.get("continuity_note", ""),
            }
            for a in selection["selected"]
        ],
    }
    if strict_release:
        if sel_path.is_symlink():
            raise FileExistsError("Selection must be a regular local file")
        if sel_path.exists():
            try:
                previous = json.loads(sel_path.read_text(encoding="utf-8"))
                old_ids = [x.get("article_id") for x in previous.get("selected", [])]
                new_ids = [x.get("article_id") for x in sel_serializable["selected"]]
            except Exception as exc:
                raise ValueError(f"Invalid previous selection: {sel_path}") from exc
            if (
                old_ids != new_ids
                or previous.get("date_label") != date_label
                or any(
                    a.get(key) != b.get(key)
                    for a, b in zip(previous["selected"], sel_serializable["selected"])
                    for key in ("code", "source_pdf_page", "title", "merged_pages")
                )
            ):
                raise FileExistsError(f"Existing selection record differs from current stable article IDs: {sel_path}")
        else:
            with sel_path.open("x", encoding="utf-8") as stream:
                json.dump(sel_serializable, stream, ensure_ascii=False, indent=2)
    else:
        sel_path.write_text(json.dumps(sel_serializable, ensure_ascii=False, indent=2), encoding="utf-8")

    cache_dir = (w_dir / "ocr_cache") if (w_dir / "ocr_cache").is_dir() else w_dir
    img_dir = w_dir / f"_deep_images_{date_label}"
    articles_ir: List[ArticleIR] = [
        build_article_ir(
            art,
            source_dir=target_dir,
            plans=plans,
            cache_dir=cache_dir,
            img_dir=img_dir,
            extract_figures=extract_figures,
        )
        for art in selection["selected"]
    ]

    if export_proofread_dir is not None:
        exp_res = export_proofread_batches(
            articles_ir=articles_ir,
            out_dir=Path(export_proofread_dir),
            source_dir=target_dir,
            plans=plans,
        )
        return {
            "mode": "export_proofread",
            "export_proofread": exp_res,
            "selection_json_path": str(sel_path),
            "selection_stats": selection["stats"],
            "local_search_status": selection["local_search_status"],
        }

    proofread_stats = None
    release_audit = None
    if strict_release:
        proofread_stats = merge_proofread_batches(articles_ir, Path(proofread_dir), strict=True)  # type: ignore[arg-type]
        release_audit = validate_formal_articles(articles_ir)
    elif proofread_dir is not None:
        proofread_stats = merge_proofread_batches(articles_ir, Path(proofread_dir), strict=False)

    epub_name = f"{date_label}_深度报道与专栏.epub"
    epub_dest = Path(out_epub) if out_epub else (w_dir / epub_name)
    md_dest = Path(out_md) if out_md else (w_dir / f"deep_reading_{date_label}.md")
    papers_cnt = len(plans) or len({a.get("code") for a in articles if a.get("code")})

    if strict_release:
        if epub_dest.exists() or epub_dest.is_symlink() or md_dest.exists() or md_dest.is_symlink():
            existing = epub_dest if (epub_dest.exists() or epub_dest.is_symlink()) else md_dest
            raise FileExistsError(f"Refusing to overwrite existing formal deliverable: {existing}")
        epub_dest.parent.mkdir(parents=True, exist_ok=True)
        md_dest.parent.mkdir(parents=True, exist_ok=True)
        epub_stage = epub_dest.with_name(f".{epub_dest.stem}.{uuid.uuid4().hex}.staging.epub")
        md_stage = md_dest.with_name(f".{md_dest.stem}.{uuid.uuid4().hex}.staging.md")
        try:
            epub_res = build_deep_reading_epub(
                articles_ir=articles_ir,
                date_label=date_label,
                out_epub=epub_stage,
                img_root_dir=img_dir,
                total_source_articles=len(articles),
                source_papers_count=papers_cnt,
            )
            validation = validate_epub(epub_stage)
            if not validation.get("valid"):
                raise RuntimeError(f"Formal deep EPUB validation failed: {validation.get('errors', [])}")
            epub_res["validation"] = validation
            md_text = build_deep_reading_markdown(
                articles_ir=articles_ir,
                date_label=date_label,
                epub_filename=epub_dest.name,
                stats=selection["stats"],
            )
            if _PATH_LEAK_RE.search(md_text):
                raise ValueError("Local path leak detected in generated Markdown")
            md_stage.write_text(md_text, encoding="utf-8")
            publish_no_clobber(epub_stage, epub_dest)
            try:
                publish_no_clobber(md_stage, md_dest)
            except BaseException:
                epub_dest.unlink(missing_ok=True)
                raise
            epub_res["output_epub"] = str(epub_dest)
        finally:
            epub_stage.unlink(missing_ok=True)
            md_stage.unlink(missing_ok=True)
        epub_res["formal_release_audit"] = release_audit
    else:
        epub_res = build_deep_reading_epub(
            articles_ir=articles_ir,
            date_label=date_label,
            out_epub=epub_dest,
            img_root_dir=img_dir,
            total_source_articles=len(articles),
            source_papers_count=papers_cnt,
        )
        validation = validate_epub(epub_dest)
        if not validation.get("valid"):
            raise RuntimeError(f"Generated EPUB validation failed: {validation.get('errors', [])}")
        epub_res["validation"] = validation
        md_text = build_deep_reading_markdown(
            articles_ir=articles_ir,
            date_label=date_label,
            epub_filename=epub_dest.name,
            stats=selection["stats"],
        )
        md_dest.parent.mkdir(parents=True, exist_ok=True)
        md_dest.write_text(md_text, encoding="utf-8")

    clipping_copy = None
    vault_dst = None
    if deliver:
        if not any(m in str(epub_dest) for m in ("/tmp/", "/private/tmp/", "/var/folders/")):
            clip_dir = CLIPPINGS_DIR / date_label
            clip_dir.mkdir(parents=True, exist_ok=True)
            clipping_copy = clip_dir / epub_dest.name
            if clipping_copy.resolve() != epub_dest.resolve():
                shutil.copy2(epub_dest, clipping_copy)
            clip_md = clip_dir / md_dest.name
            if clip_md.resolve() != md_dest.resolve():
                shutil.copy2(md_dest, clip_md)

        stats_line = (
            f"{epub_res['articles_count']} 篇深度特稿/专栏 · ~{epub_res['total_words']:,} 词 · "
            f"{epub_res['figures_count']} 张配图"
        )
        vault_dst = deliver_deep_epub_to_obsidian(
            work_dir=w_dir,
            date_label=date_label,
            epub_path=epub_dest,
            md_path=md_dest,
            selection_json=sel_path,
            stats_line=stats_line,
            force_deliver=force_deliver,
        )

    boox_res = None
    if push_boox and EREADER_PUSH_CMD:
        proc = subprocess.run(
            shlex.split(EREADER_PUSH_CMD) + [str(epub_dest)],
            capture_output=True,
            text=True,
            check=False,
        )
        boox_res = {
            "returncode": proc.returncode,
            "stdout": proc.stdout[-400:],
            "stderr": proc.stderr[-400:],
        }

    return {
        "epub_result": epub_res,
        "epub_path": str(epub_dest),
        "clipping_epub_path": str(clipping_copy) if clipping_copy else None,
        "md_path": str(md_dest),
        "selection_json_path": str(sel_path),
        "obsidian_dir": str(vault_dst) if vault_dst else None,
        "selection_stats": selection["stats"],
        "local_search_status": selection["local_search_status"],
        "proofread_stats": proofread_stats,
        "boox_push": boox_res,
    }


def export_d1_candidates_for_dir(
    target_dir: Path,
    date_label: str,
    out_path: Path,
    work_dir: Optional[Path] = None,
    index_json: Optional[Path] = None,
    max_items: int = 40,
    allowed_codes: Optional[Tuple[str, ...]] = ("NYT", "WAPO", "WSJ", "FT"),
) -> Path:
    """Export sanitized borderline articles from a batch for UACH local d1 review."""
    w_dir = Path(work_dir) if work_dir else Path(target_dir)
    idx_path = _resolve_index_json(w_dir, date_label, index_json)
    raw = json.loads(idx_path.read_text(encoding="utf-8"))
    articles = raw.get("articles", []) if isinstance(raw, dict) else raw
    return export_d1_candidates(articles, out_path=out_path, max_items=max_items, allowed_codes=allowed_codes)


def build_editorial_clipping(
    target_dir: Path,
    date_label: str,
    work_dir: Optional[Path] = None,
    out_pdf: Optional[Path] = None,
    out_md: Optional[Path] = None,
    deliver: bool = True,
    force_deliver: bool = False,
    require_full_synthesis: bool = False,
    max_other_cards_per_paper: int = 25,
    build_deep_epub: bool = False,
    skip_pdf: bool = False,
) -> Dict[str, Any]:
    """
    Merge validated Gemini 3.8 Flash synthesis outputs -> run P6 Editorial Curation
    -> build P7 Lossless Editorial PDF + Companion Markdown -> deliver to Obsidian.
    """
    target_dir = Path(target_dir)
    w_dir = Path(work_dir) if work_dir else target_dir

    plans_path = w_dir / f"page_plans_{date_label}.json"
    gated_path = w_dir / f"articles_gated_{date_label}.json"
    if not plans_path.is_file() or not gated_path.is_file():
        raise FileNotFoundError(f"Missing precomputed plans/gated articles in {w_dir}; run prepare_editorial_workspace first.")

    plans = json.loads(plans_path.read_text(encoding="utf-8"))
    gated_articles = json.loads(gated_path.read_text(encoding="utf-8")).get("articles", [])

    syn_dir = w_dir / "synthesis"
    syn_res = validate_and_merge_synthesis(gated_articles, syn_dir)
    if require_full_synthesis and syn_res["missing_ids"]:
        raise RuntimeError(
            f"Incomplete Flash synthesis: {len(syn_res['missing_ids'])} articles missing Chinese overview "
            f"(first 5: {syn_res['missing_ids'][:5]})."
        )

    articles_syn = syn_res["articles"]
    idx_out_path = w_dir / f"articles_index_{date_label}剪报.json"
    idx_out_path.write_text(
        json.dumps(
            {
                "date_label": date_label,
                "articles": articles_syn,
                "total_articles": len(articles_syn),
                "matched_synthesis_count": syn_res["matched_count"],
                "missing_ids": syn_res["missing_ids"],
                "rejected_synthesis": syn_res["rejected"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    editorial_pkg = build_editorial_package(
        articles_syn,
        plans,
        max_other_cards_per_paper=max_other_cards_per_paper,
    )
    ed_path = w_dir / f"editorial_{date_label}.json"
    ed_path.write_text(json.dumps(editorial_pkg, ensure_ascii=False, indent=2), encoding="utf-8")

    pdf_dest = Path(out_pdf) if out_pdf else (w_dir / f"{date_label}剪报.pdf")
    from .config import CLIPPINGS_DIR
    if skip_pdf:
        pdf_res = {
            "output_pdf": "",
            "front_matter_pages": 0,
            "body_original_pages": 0,
            "total_pages": 0,
            "manifest_pages": [],
            "newspapers_count": len(plans),
            "total_articles_count": len(articles_syn),
            "total_words_count": sum(int(a.get("word_count") or 0) for a in articles_syn),
        }
    else:
        raise RuntimeError("Lossless PDF clipping builder is omitted in standalone EPUB release; pass skip_pdf=True.")
        pdf_res = dict(
            date_label=date_label,
            out_pdf=pdf_dest,
            page_plans=plans,
            articles=articles_syn,
            editorial_pkg=editorial_pkg,
            archive_dir=CLIPPINGS_DIR if deliver else None,
        )

    md_text = build_editorial_markdown_digest(
        date_label=date_label,
        pdf_result=pdf_res,
        editorial_pkg=editorial_pkg,
        page_plans=plans,
    )
    md_dest = Path(out_md) if out_md else (w_dir / f"study_clipping_{date_label}.md")
    md_dest.write_text(md_text, encoding="utf-8")

    vault_dst = None
    if deliver:
        stats_line = (
            f"{pdf_res['newspapers_count']} 份大报 · {pdf_res['body_original_pages']} 无损原页 · "
            f"{pdf_res['total_articles_count']} 篇文章 (~{pdf_res['total_words_count']:,} 词)"
        )
        vault_dst = deliver_to_obsidian_vault(
            target_dir=w_dir,
            date_label=date_label,
            pdf_path_str="" if skip_pdf else str(pdf_dest),
            out_p=md_dest,
            full_md_text=md_text,
            stats_line=stats_line,
            force_deliver=force_deliver,
        )

    deep_epub_res = None
    if build_deep_epub:
        deep_epub_res = build_deep_epub_bundle(
            target_dir=target_dir,
            date_label=date_label,
            work_dir=w_dir,
            index_json=idx_out_path,
            deliver=deliver,
            force_deliver=force_deliver,
        )

    return {
        "pdf_result": pdf_res,
        "md_path": str(md_dest),
        "index_json_path": str(idx_out_path),
        "editorial_json_path": str(ed_path),
        "obsidian_dir": str(vault_dst) if vault_dst else None,
        "deep_epub_result": deep_epub_res,
        "synthesis_matched": syn_res["matched_count"],
        "synthesis_missing": len(syn_res["missing_ids"]),
        "synthesis_rejected": len(syn_res["rejected"]),
    }

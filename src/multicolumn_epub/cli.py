"""Command-line interface (`mc-pdf2epub`) for Multi-Column PDF to EPUB 3.3."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .deep_classifier import BIG_FOUR_CODES
from .deep_extractor import audit_article_text
from .epub_builder import validate_epub
from .pipeline import (
    build_deep_epub_bundle,
    build_editorial_clipping,
    export_d1_candidates_for_dir,
    prepare_editorial_workspace,
)


def cmd_extract(args: argparse.Namespace) -> int:
    target_dir = Path(args.dir)
    work_dir = Path(args.work_dir) if args.work_dir else target_dir
    date_label = args.date or target_dir.name
    prep = prepare_editorial_workspace(
        target_dir=target_dir,
        date_label=date_label,
        work_dir=work_dir,
        max_per_batch=args.batch_size,
    )
    print(
        f"Extracted: {prep['papers_count']} PDFs · {prep['kept_pages']} kept pages · "
        f"{prep['gate_stats']['kept_count']} gated articles (pending synthesis: {prep['synthesis_prep']['pending_count']})"
    )
    if args.json:
        print(json.dumps(prep, ensure_ascii=False, indent=2))
    return 0


def cmd_classify(args: argparse.Namespace) -> int:
    target_dir = Path(args.dir)
    work_dir = Path(args.work_dir) if args.work_dir else target_dir
    date_label = args.date or target_dir.name
    raw_papers = (args.papers or "NYT,WAPO,WSJ,FT").strip()
    allowed_codes = (
        None
        if raw_papers.upper() == "ALL"
        else tuple(p.strip().upper() for p in raw_papers.split(",") if p.strip())
    )
    out_path = Path(args.out) if args.out else (work_dir / f"d1_candidates_{date_label}.json")
    exported = export_d1_candidates_for_dir(
        target_dir=target_dir,
        date_label=date_label,
        out_path=out_path,
        work_dir=work_dir,
        index_json=Path(args.index) if args.index else None,
        max_items=args.max_items,
        allowed_codes=allowed_codes,
    )
    print(f"Exported borderline d1 candidates -> {exported}")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    target_dir = Path(args.dir)
    work_dir = Path(args.work_dir) if args.work_dir else target_dir
    date_label = args.date or target_dir.name

    if args.merge_synthesis:
        build_editorial_clipping(
            target_dir=target_dir,
            date_label=date_label,
            work_dir=work_dir,
            deliver=False,
            skip_pdf=True,
        )

    raw_papers = (args.papers or "NYT,WAPO,WSJ,FT").strip()
    allowed_codes = (
        None
        if raw_papers.upper() == "ALL"
        else tuple(p.strip().upper() for p in raw_papers.split(",") if p.strip())
    )

    res = build_deep_epub_bundle(
        target_dir=target_dir,
        date_label=date_label,
        work_dir=work_dir,
        index_json=Path(args.index) if args.index else None,
        d1_decisions_path=Path(args.d1_decisions) if args.d1_decisions else None,
        out_epub=Path(args.out_epub) if args.out_epub else None,
        out_md=Path(args.out_md) if args.out_md else None,
        use_local_search=not args.no_local_search,
        extract_figures=not args.no_figures,
        deliver=not args.no_deliver,
        target_max=args.max_articles,
        export_proofread_dir=Path(args.export_proofread) if args.export_proofread else None,
        proofread_dir=Path(args.proofread_dir) if args.proofread_dir else None,
        allowed_codes=allowed_codes,
        include_all_columns=not args.capped,
        strict_release=bool(getattr(args, "strict_release", False)),
    )
    if res.get("mode") == "export_proofread":
        exp = res["export_proofread"]
        print(
            f"Exported proofread batches: {len(exp['batch_files'])} batches "
            f"({exp['total_articles']} articles, ends_clean={exp['ends_clean_count']}/{exp['total_articles']}, "
            f"needs_proofread={exp['needs_proofread_count']}) -> {exp['in_dir']}"
        )
        return 0

    er = res["epub_result"]
    st = res["selection_stats"]
    print(f"EPUB 3.3: {res['epub_path']}")
    print(f"Markdown: {res['md_path']}")
    print(
        f"Stats:    {er['articles_count']} articles · {er['total_words']:,} words · "
        f"{er['figures_count']} figures · valid={er['validation']['valid']} "
        f"(d1_applied={st['d1_applied_count']}, continuity={st['continuity_tagged_count']})"
    )
    if res.get("proofread_stats"):
        ps = res["proofread_stats"]
        print(
            f"Proofread Merged: applied={ps['applied']}/{ps['matched']}, "
            f"rejected={len(ps['rejected'])}, ends_clean_final={ps['ends_clean_final']}/{ps['total_articles']}"
        )
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    ok_all = True
    if args.epub:
        ev = validate_epub(Path(args.epub))
        print(f"EPUB validation: valid={ev['valid']} xml={ev['xml_files_checked']} errors={ev['errors']}")
        if not ev["valid"]:
            ok_all = False

    if args.md:
        import re

        md_txt = Path(args.md).read_text(encoding="utf-8")
        chunks = re.split(r"\n### (?:\d+\.\s*)?", md_txt)
        clean = 0
        total = max(0, len(chunks) - 1)
        for idx, ch in enumerate(chunks[1:], 1):
            m = re.search(r"#### .*?\n(.*?)(?:\n---|\n## Part |\Z)", ch, re.S)
            body = m.group(1).strip() if m else ""
            aud = audit_article_text(body)
            if aud["ends_clean"] and aud["broken_word_count"] == 0 and not aud["chrome_bleed_hits"]:
                clean += 1
            else:
                ok_all = False
                print(f"MD issue #{idx} ({ch.splitlines()[0]}): {aud}")
        print(f"Markdown audit: {clean}/{total} articles passed zero-defect gate.")

    return 0 if ok_all else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mc-pdf2epub",
        description="Zero-defect Multi-Column PDF to EPUB 3.3 & Obsidian Markdown reflow engine.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_ext = sub.add_parser("extract", help="Stage 1: Layout detection, dual-tier extraction & synthesis prep")
    p_ext.add_argument("--dir", required=True, help="Directory of source multi-column PDFs")
    p_ext.add_argument("--date", help="Batch label (default: directory name)")
    p_ext.add_argument("--work-dir", help="Optional working directory")
    p_ext.add_argument("--batch-size", type=int, default=20, help="Articles per synthesis batch")
    p_ext.add_argument("--json", action="store_true", help="Print full JSON summary")

    p_cls = sub.add_parser("classify", help="Stage 2: Export borderline candidates for local d1 advisory scoring")
    p_cls.add_argument("--dir", required=True, help="Working/batch directory")
    p_cls.add_argument("--date", help="Batch label")
    p_cls.add_argument("--index", help="Explicit path to articles_index JSON")
    p_cls.add_argument("--work-dir", help="Optional working directory")
    p_cls.add_argument("--out", help="Output candidates JSON path")
    p_cls.add_argument("--papers", default="ALL", help="Comma-separated publication codes or ALL")
    p_cls.add_argument("--max-items", type=int, default=40, help="Maximum borderline candidates")

    p_bld = sub.add_parser("build", help="Stage 3-5: Proofread export/merge & build EPUB 3.3 + Markdown")
    p_bld.add_argument("--dir", required=True, help="Source PDF & index directory")
    p_bld.add_argument("--date", help="Batch label")
    p_bld.add_argument("--index", help="Explicit path to articles_index JSON")
    p_bld.add_argument("--work-dir", help="Optional working directory")
    p_bld.add_argument("--d1-decisions", help="Optional local d1 decisions JSON")
    p_bld.add_argument("--out-epub", help="Custom output EPUB 3.3 path")
    p_bld.add_argument("--out-md", help="Custom output Markdown path")
    p_bld.add_argument("--papers", default=",".join(BIG_FOUR_CODES), help="Publication codes (default: NYT,WAPO,WSJ,FT or ALL)")
    p_bld.add_argument("--max-articles", type=int, default=80, help="Article cap (default: 80)")
    p_bld.add_argument("--capped", action="store_true", help="Use legacy 15-25 balanced cap instead of full-column mode")
    p_bld.add_argument("--merge-synthesis", action="store_true", help="Merge synthesis/out/*.jsonl before building")
    p_bld.add_argument("--export-proofread", help="Export full texts for mandatory proofreading and exit")
    p_bld.add_argument("--proofread-dir", help="Merge validated proofread_out/batch_*.json files")
    p_bld.add_argument("--no-local-search", action="store_true", help="Disable optional local semantic continuity search")
    p_bld.add_argument("--no-figures", action="store_true", help="Disable figure cropping")
    p_bld.add_argument("--no-deliver", action="store_true", help="Skip Obsidian/clippings delivery copies")
    p_bld.add_argument(
        "--strict-release",
        action="store_true",
        help="Enforce deterministic release gate, source-SHA256-bound strict proofreading, and atomic no-clobber publication",
    )

    p_aud = sub.add_parser("audit", help="Run zero-defect structural EPUB3 and text-fidelity audits")
    p_aud.add_argument("--epub", help="Path to generated EPUB 3.3 file")
    p_aud.add_argument("--md", help="Path to generated Markdown file")

    args = parser.parse_args(argv)
    if args.command == "extract":
        return cmd_extract(args)
    if args.command == "classify":
        return cmd_classify(args)
    if args.command == "build":
        return cmd_build(args)
    if args.command == "audit":
        return cmd_audit(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())

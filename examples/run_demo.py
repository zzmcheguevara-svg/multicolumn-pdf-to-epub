"""End-to-end runnable academic demo on the copyright-free synthetic broadsheet PDF."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from examples.generate_synthetic_broadsheet import generate_synthetic_broadsheet
from multicolumn_epub.article_ir import ArticleIR, BlockIR, reflow_blocks, validate_article_ir
from multicolumn_epub.deep_classifier import classify_and_select_deep_articles
from multicolumn_epub.deep_extractor import audit_article_text, extract_complete_article_text
from multicolumn_epub.epub_builder import build_deep_reading_epub, build_deep_reading_markdown, validate_epub
from multicolumn_epub.segmenter import make_article_id


def main() -> int:
    out_dir = ROOT / "examples" / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = generate_synthetic_broadsheet(out_dir / "synthetic_broadsheet.pdf")

    # 1. Extract targeted multi-column passages using charbox boundaries
    feat_art = {
        "source_pdf_page": 1,
        "title": "Local-First Document Engines Cut Reflow Errors in Archival Publishing",
        "bbox_norm": [0.06, 0.11, 0.60, 0.19],
    }
    body_feat, pages_feat = extract_complete_article_text(feat_art, source_pdf=pdf_path)

    op_art = {
        "source_pdf_page": 1,
        "title": "Preserving Standards In Longform Archives",
        "bbox_norm": [0.64, 0.18, 0.94, 0.28],
    }
    body_op, pages_op = extract_complete_article_text(op_art, source_pdf=pdf_path)

    ana_art = {
        "source_pdf_page": 2,
        "title": "Why Faithfulness Gates Matter in Scholarly AI Reflow Pipelines",
        "bbox_norm": [0.06, 0.08, 0.62, 0.14],
    }
    body_ana, pages_ana = extract_complete_article_text(ana_art, source_pdf=pdf_path)
    print(f"Extracted synthetic PDF: feat={len(body_feat.split())}w, op={len(body_op.split())}w, ana={len(body_ana.split())}w")

    # 3. Assemble candidate articles (including digest & sports negatives to verify filtering)
    candidates = [
        {
            "article_id": make_article_id("OAC", 1, "Local-First Document Engines Cut Reflow Errors"),
            "code": "OAC",
            "newspaper_en": "The Open Academic Chronicle",
            "newspaper_zh": "开放学术纪事",
            "source_pdf_page": 1,
            "merged_pages": [1],
            "section": "Economics & Technology",
            "page_type": "feature",
            "flagship_columns": ["Special Report"],
            "title": "Local-First Document Engines Cut Reflow Errors in Archival Publishing",
            "byline": "By Ada Lovelace Research Group",
            "title_zh": "本地优先文档引擎显著降低多栏文献重排差错率",
            "overview_zh": "该合成演示报道展示几何字符框聚类与结构化保真门禁如何消除多栏大报转换中的串栏与断词问题。",
            "key_points_zh": ["基于 charbox 精确切分三栏版面", "本地小模型低成本过滤快讯", "EPUB 3.3 标准无路径泄露封装"],
            "takeaway_zh": "学术与长文深度阅读需要兼顾排版保真与零幻觉验证。",
            "full_text": body_feat,
            "word_count": len(body_feat.split()),
            "importance": 5,
        },
        {
            "article_id": make_article_id("OAC", 1, "Preserving Standards In Longform Archives"),
            "code": "OAC",
            "newspaper_en": "The Open Academic Chronicle",
            "newspaper_zh": "开放学术纪事",
            "source_pdf_page": 1,
            "merged_pages": [1],
            "section": "Opinion",
            "page_type": "opinion",
            "flagship_columns": ["Editorial Board"],
            "title": "Preserving Standards In Longform Archives",
            "byline": "By Editorial Board",
            "title_zh": "评论：数字人文工具须坚守原文忠实度底线",
            "overview_zh": "社评强调精读产品中导读摘要应独立于原文之外，不得以改写替代核验后的新闻与学术原文。",
            "key_points_zh": ["导读卡片与完整正文双层分离", "开源基准推动可复现评测"],
            "takeaway_zh": "忠实度校验是连接 AI 辅助阅读与严谨出版的桥梁。",
            "full_text": body_op,
            "word_count": len(body_op.split()),
            "importance": 4,
        },
        {
            "article_id": make_article_id("OAC", 2, "Why Faithfulness Gates Matter in Scholarly AI Reflow Pipelines"),
            "code": "OAC",
            "newspaper_en": "The Open Academic Chronicle",
            "newspaper_zh": "开放学术纪事",
            "source_pdf_page": 2,
            "merged_pages": [2],
            "section": "Science & Technology Analysis",
            "page_type": "analysis",
            "flagship_columns": ["Science Policy"],
            "title": "Why Faithfulness Gates Matter in Scholarly AI Reflow Pipelines",
            "byline": "By Dr. Grace Hopper Fellowship",
            "title_zh": "科技解析：为什么学术型 AI 管线必须设置忠实度门禁",
            "overview_zh": "分析指出通过词重叠、断词零容忍与 BYOC 版权隔离架构，可同时满足学术可复现性与法律合规。",
            "key_points_zh": ["以矢量字符流作为真实基准", "BYOC 架构彻底规避版权内容分发风险"],
            "takeaway_zh": "清晰的工程边界使开源工具能够健康持续发展。",
            "full_text": body_ana,
            "word_count": len(body_ana.split()),
            "importance": 4,
        },
        {
            "article_id": make_article_id("OAC", 1, "WORLD BRIEFING"),
            "code": "OAC",
            "newspaper_en": "The Open Academic Chronicle",
            "newspaper_zh": "开放学术纪事",
            "source_pdf_page": 1,
            "section": "Briefs",
            "page_type": "news",
            "title": "World Briefing",
            "full_text": "Geneva brief text. Tokyo brief text.",
            "word_count": 60,
        },
        {
            "article_id": make_article_id("OAC", 2, "NBA & NCAA SCOREBOARD"),
            "code": "OAC",
            "newspaper_en": "The Open Academic Chronicle",
            "newspaper_zh": "开放学术纪事",
            "source_pdf_page": 2,
            "section": "Sports",
            "page_type": "news",
            "title": "NBA & NCAA Scoreboard Playoffs",
            "full_text": "Playoffs roundup quarterback three touchdown passes after halftime. " * 12,
            "word_count": 260,
        },
    ]

    sel = classify_and_select_deep_articles(
        candidates,
        date_label="demo_edition",
        use_local_search=False,
        allowed_codes=None,
        include_all_columns=True,
        target_max=20,
    )
    print("Classifier stats:", json.dumps(sel["stats"], ensure_ascii=False))
    assert sel["stats"]["selected_count"] == 3, f"Expected 3 kept articles, got {sel['stats']}"

    articles_ir = []
    for art in sel["selected"]:
        blocks = reflow_blocks(art["full_text"], art["merged_pages"]) or [
            BlockIR(id="b001", kind="paragraph", text=art["full_text"].strip(), source_page=art["source_pdf_page"])
        ]
        ir = ArticleIR(
            article_id=art["article_id"],
            category=art["deep_category"],
            newspaper_en=art["newspaper_en"],
            newspaper_zh=art["newspaper_zh"],
            code=art["code"],
            section=art["section"],
            source_pages=art["merged_pages"],
            title=art["title"],
            title_zh=art["title_zh"],
            byline=art.get("byline", ""),
            overview_zh=art["overview_zh"],
            key_points_zh=art["key_points_zh"],
            why_read_zh=art["takeaway_zh"],
            word_count=sum(len(b.text.split()) for b in blocks),
            blocks=blocks,
        )
        validate_article_ir(ir)
        articles_ir.append(ir)

    epub_path = out_dir / "demo_deep_reading.epub"
    md_path = out_dir / "deep_reading_demo.md"

    epub_res = build_deep_reading_epub(
        articles_ir=articles_ir,
        date_label="demo_edition",
        out_epub=epub_path,
    )
    md_text = build_deep_reading_markdown(
        articles_ir=articles_ir,
        date_label="demo_edition",
        epub_filename=epub_path.name,
        stats=sel["stats"],
    )
    md_path.write_text(md_text, encoding="utf-8")

    ev = validate_epub(epub_path)
    assert ev["valid"], f"EPUB invalid: {ev}"
    for ir in articles_ir:
        txt = "\n\n".join(b.text for b in ir.blocks)
        aud = audit_article_text(txt, title=ir.title, source_pages=ir.source_pages)
        assert aud["ends_clean"] and aud["broken_word_count"] == 0 and not aud["chrome_bleed_hits"], aud

    print(f"Demo EPUB3 built & validated -> {epub_path} ({ev['size_bytes']} bytes)")
    print(f"Demo Markdown written -> {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

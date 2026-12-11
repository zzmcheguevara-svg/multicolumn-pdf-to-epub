"""Standalone unit & integration test suite for `multicolumn-pdf-to-epub`."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from benchmark.evaluate_fidelity import evaluate
from examples.generate_synthetic_broadsheet import generate_synthetic_broadsheet
from multicolumn_epub import (
    ArticleIR,
    BIG_FOUR_CODES,
    BlockIR,
    audit_article_text,
    build_deep_reading_epub,
    build_deep_reading_markdown,
    classify_and_select_deep_articles,
    detect_page_columns,
    export_proofread_batches,
    merge_proofread_batches,
    reflow_blocks,
    validate_article_ir,
    validate_epub,
    validate_proofread_record,
)
from multicolumn_epub.deep_classifier import enrich_candidates_with_local_search
from multicolumn_epub.deep_extractor import fix_broken_pdf_words, reattach_drop_caps


class MultiColumnEpubTests(unittest.TestCase):
    def test_soft_hyphen_and_drop_cap_restoration(self):
        broken = "Officials reviewed the fi\n\nnal draft on en\ufffetitled grants for muni\u00adcipal rails."
        fixed = fix_broken_pdf_words(broken)
        self.assertNotIn("\ufffe", fixed)
        self.assertNotIn("\u00ad", fixed)
        self.assertIn("final", fixed)
        self.assertIn("entitled", fixed)
        self.assertIn("municipal", fixed)

        lines = [
            {"x0": 0.05, "x1": 0.09, "y0": 0.20, "y1": 0.24, "w": 0.04, "h_pt": 22.0, "text": "H"},
            {"x0": 0.095, "x1": 0.30, "y0": 0.202, "y1": 0.214, "w": 0.205, "h_pt": 9.5, "text": "istory demonstrates"},
        ]
        merged, used = reattach_drop_caps(lines, med_body_h=9.5)
        self.assertEqual(used, {0})
        self.assertEqual(merged[1]["text"], "History demonstrates")

    def test_ir_validation_and_path_redaction(self):
        ir = ArticleIR(
            article_id="OAC-P1-12345678",
            category="deep_feature",
            newspaper_en="Open Academic Chronicle",
            newspaper_zh="开放学术纪事",
            code="OAC",
            section="Economics",
            source_pages=[1],
            title="Synthetic Archive <Test>",
            word_count=60,
            blocks=[BlockIR(id="b001", kind="paragraph", text="Path /home/researcher/secret/file.pdf stays clean. " * 6)],
        )
        validate_article_ir(ir)
        with tempfile.TemporaryDirectory() as tmp:
            epub_p = Path(tmp) / "test.epub"
            build_deep_reading_epub([ir], "demo", epub_p)
            ev = validate_epub(epub_p)
            self.assertTrue(ev["valid"], ev)

    def test_big_four_full_column_and_exclusions(self):
        topics = [
            "tariff", "monetary", "semiconductor", "antitrust", "biotech", "housing", "transit",
            "nuclear", "airline", "banking", "treasury", "freight", "shipping", "robotics",
        ]
        pool = [
            {"article_id": "OTHER-P1-1111", "code": "OTHER", "page_type": "opinion", "title": "Filtered", "word_count": 700, "full_text": "opinion " * 140},
            {"article_id": "WAPO-P7-2222", "code": "WAPO", "title": "NOTICE TO THE PUBLIC OF A PETITION", "word_count": 700, "full_text": "legal notice " * 100},
            {"article_id": "NYT-P20-3333", "code": "NYT", "title": "Woods faces Hero World Challenge", "word_count": 880, "full_text": "Tiger Woods golf " * 120},
        ]
        for i, kw in enumerate(topics):
            code = BIG_FOUR_CODES[i % 4]
            pool.append({
                "article_id": f"{code}-P{15 + i // 4}-col{i:04d}",
                "code": code,
                "source_pdf_page": 15 + i // 4,
                "section": "Opinion & Review",
                "page_type": "opinion",
                "flagship_columns": ["Review & Outlook"],
                "title": f"Distinct {kw.title()} Column {i}",
                "byline": f"By Analyst {i}",
                "word_count": 320,
                "full_text": f"Analysis of {kw} capital allocation regulatory framework " * 45,
            })

        res = classify_and_select_deep_articles(
            pool,
            date_label="demo",
            use_local_search=False,
            allowed_codes=BIG_FOUR_CODES,
            include_all_columns=True,
        )
        sel_ids = {a["article_id"] for a in res["selected"]}
        self.assertEqual(len(sel_ids), 14)
        self.assertNotIn("OTHER-P1-1111", sel_ids)
        self.assertNotIn("WAPO-P7-2222", sel_ids)
        self.assertNotIn("NYT-P20-3333", sel_ids)

    def test_local_search_hybrid_timeout_fallback(self):
        candidates = [{"title": "Archival Semiconductor Supply Chains", "deep_score": 82}]
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "local-search"
            fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

            def _fake_run(cmd, **kwargs):
                if "--mode" not in cmd:
                    raise subprocess.TimeoutExpired(cmd=cmd, timeout=12)
                return sp_ok(cmd)

            def sp_ok(cmd):
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=0,
                    stdout=json.dumps({
                        "groups": [{"source": "hybrid", "hits": [{"path": "US_Newspapers/2026-12-08/deep_reading.md"}]}]
                    }),
                    stderr="",
                )

            with patch("multicolumn_epub.deep_classifier.subprocess.run", side_effect=_fake_run):
                st = enrich_candidates_with_local_search(candidates, "2026-12-10", enabled=True, local_search_bin=fake_bin)
            self.assertEqual(st["continuity_hits"], 1)
            self.assertEqual(st["fallback_queries"], 1)
            self.assertEqual(st["errors"], [])

    def test_proofread_faithfulness_gate(self):
        orig = "Economists reviewed the advan\n\ntages of longform archival publishing today. " * 6
        good = "Economists reviewed the advantages of longform archival publishing today. " * 6
        self.assertTrue(validate_proofread_record(orig, good)[0])

        bad_trunc = good.rstrip(". ")
        self.assertFalse(validate_proofread_record(orig, bad_trunc)[0])
        bad_halluc = ("Asteroids collided near Jupiter yesterday during a fictional expedition. " * 6).strip()
        self.assertFalse(validate_proofread_record(orig, bad_halluc)[0])
        self.assertFalse(validate_proofread_record(orig, bad_halluc, removed_bleed=True)[0])

        with tempfile.TemporaryDirectory() as tmp:
            pr_dir = Path(tmp) / "pr"
            ir = ArticleIR(
                article_id="TEST-1",
                category="deep_feature",
                newspaper_en="Chronicle",
                newspaper_zh="纪事",
                code="OAC",
                section="Feature",
                source_pages=[1],
                title="Old Headline",
                subtitle="Bro ken sub",
                word_count=50,
                blocks=[BlockIR(id="b001", kind="paragraph", text=orig)],
            )
            export_proofread_batches([ir], pr_dir)
            (pr_dir / "proofread_out" / "batch_01.json").write_text(
                json.dumps({
                    "articles": [{
                        "article_id": "TEST-1",
                        "verified_title": "Verified Headline",
                        "verified_subtitle": "Clean subtitle",
                        "proofread_text": good,
                    }]
                }),
                encoding="utf-8",
            )
            mres = merge_proofread_batches([ir], pr_dir)
            self.assertEqual(mres["applied"], 1)
            self.assertEqual(ir.title, "Verified Headline")
            self.assertEqual(ir.subtitle, "Clean subtitle")

    def test_end_to_end_synthetic_broadsheet_benchmark(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            pdf_p = generate_synthetic_broadsheet(tdir / "broadsheet.pdf")
            cols = detect_page_columns(
                [
                    {"x0": 0.06, "x1": 0.30, "y0": 0.20, "y1": 0.22, "h_pt": 9.5, "text": "Column one body line"},
                    {"x0": 0.35, "x1": 0.60, "y0": 0.20, "y1": 0.22, "h_pt": 9.5, "text": "Column two body line"},
                    {"x0": 0.66, "x1": 0.92, "y0": 0.20, "y1": 0.22, "h_pt": 9.5, "text": "Column three body line"},
                ]
            )
            self.assertEqual(len(cols), 3)

            body = (
                "CAMBRIDGE — Printing archives preserve decades of historical reporting cleanly. "
                "Every extracted passage is checked against terminal punctuation."
            )
            ir = ArticleIR(
                article_id="OAC-P1-abcdef01",
                category="deep_feature",
                newspaper_en="The Open Academic Chronicle",
                newspaper_zh="开放学术纪事",
                code="OAC",
                section="Feature",
                source_pages=[1],
                title="Local-First Document Engines",
                title_zh="本地优先文档重排引擎",
                overview_zh="演示合成报刊在无版权样本下的零缺陷重构与 EPUB 3.3 打包流程。",
                key_points_zh=["几何分栏", "忠实度门禁"],
                why_read_zh="零断词零泄露输出。",
                word_count=len(body.split()),
                blocks=reflow_blocks(body, [1]),
            )
            epub_p = tdir / "demo.epub"
            md_p = tdir / "demo.md"
            build_deep_reading_epub([ir], "demo", epub_p)
            md_p.write_text(build_deep_reading_markdown([ir], "demo", "demo.epub"), encoding="utf-8")

            report = evaluate(md_p, epub_p)
            self.assertTrue(report["passed"], report)
            self.assertEqual(report["markdown"]["broken_word_count"], 0)
            self.assertEqual(report["markdown"]["chrome_bleed_count"], 0)
            self.assertEqual(report["epub"]["local_path_leak_count"], 0)
            self.assertEqual(audit_article_text(body)["broken_word_count"], 0)


if __name__ == "__main__":
    unittest.main()

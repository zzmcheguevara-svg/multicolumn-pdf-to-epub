"""Standalone unit & integration test suite for `multicolumn-pdf-to-epub`."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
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
    publish_no_clobber,
    reflow_blocks,
    validate_article_ir,
    validate_epub,
    validate_formal_articles,
    validate_proofread_record,
)
from multicolumn_epub.deep_classifier import enrich_candidates_with_local_search
from multicolumn_epub.deep_extractor import fix_broken_pdf_words, reattach_drop_caps
from multicolumn_epub.pipeline import build_deep_epub_bundle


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

    def _make_ir(self, article_id: str, text: str, pages: list[int] | None = None) -> ArticleIR:
        return ArticleIR(
            article_id=article_id,
            category="deep_feature",
            newspaper_en="The Open Academic Chronicle",
            newspaper_zh="开放学术纪事",
            code="OAC",
            section="Feature",
            source_pages=pages or [1],
            title=f"Title for {article_id}",
            title_zh=f"导读标题 {article_id}",
            overview_zh="中文导读卡片概述该文章的核心论点与研究背景。",
            key_points_zh=["要点一：几何分栏保真", "要点二：原文逐字未删减"],
            why_read_zh="精读价值在于观察长难句与论证结构。",
            word_count=len(text.split()),
            blocks=reflow_blocks(text, pages or [1]),
        )

    def test_validate_formal_articles_gate(self):
        clean_a = (
            "Archival researchers verified every column boundary across the multi-page broadsheet today. "
            "Deterministic checks confirmed complete sentences from opening lead to final conclusion. "
        ) * 3
        clean_b = (
            "Independent typographic evaluation showed zero split ligatures in the synthetic test corpus. "
            "Readers received full verbatim prose alongside structured editorial guidance. "
        ) * 3
        res = validate_formal_articles([self._make_ir("OAC-P1-a", clean_a), self._make_ir("OAC-P2-b", clean_b, [2])])
        self.assertEqual(res["articles"], 2)
        self.assertEqual(res["unique_bodies"], 2)
        self.assertGreater(res["total_words"], 80)

        with self.assertRaises(ValueError):
            validate_formal_articles([])

        dup_a = self._make_ir("OAC-P1-dup1", clean_a)
        dup_b = self._make_ir("OAC-P1-dup2", "   ".join(clean_a.upper().split()))
        with self.assertRaisesRegex(ValueError, "duplicate article body"):
            validate_formal_articles([dup_a, dup_b])

        with self.assertRaisesRegex(ValueError, "broken words"):
            validate_formal_articles([
                self._make_ir("OAC-P1-lig", "Officials reviewed the fi nal archival draft carefully today. " * 4)
            ])

        with self.assertRaisesRegex(ValueError, "unresolved jump or truncation"):
            validate_formal_articles([
                self._make_ir("OAC-P1-jmp", "Reporting continued across the section. Continued on Page A14")
            ])

        with self.assertRaisesRegex(ValueError, "unresolved jump or truncation"):
            validate_formal_articles([
                self._make_ir("OAC-P1-note", "Archival paragraph text ends here. [注：原报此处缺失]")
            ])

        with self.assertRaisesRegex(ValueError, "incomplete ending"):
            validate_formal_articles([
                self._make_ir("OAC-P1-inc", "This sentence abruptly stops without terminal punctuation")
            ])

    def test_publish_no_clobber(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            staged = tdir / ".staged.epub"
            dest = tdir / "out" / "final.epub"
            staged.write_bytes(b"formal-epub-v1")
            publish_no_clobber(staged, dest)
            self.assertFalse(staged.exists())
            self.assertEqual(dest.read_bytes(), b"formal-epub-v1")

            staged2 = tdir / ".staged2.epub"
            staged2.write_bytes(b"formal-epub-v2")
            with self.assertRaises(FileExistsError):
                publish_no_clobber(staged2, dest)
            self.assertFalse(staged2.exists())
            self.assertEqual(dest.read_bytes(), b"formal-epub-v1")

    def test_strict_proofread_merge_and_source_sha256(self):
        orig = "Economists reviewed the advan\n\ntages of longform archival publishing today. " * 6
        clean = "Economists reviewed the advantages of longform archival publishing today. " * 6
        ok_note, errs_note = validate_proofread_record(orig, clean.rstrip() + " [注：原报此处缺失]")
        self.assertFalse(ok_note)
        self.assertIn("untrusted_editorial_ending_annotation", errs_note)

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            pdf_p = generate_synthetic_broadsheet(tdir / "open_academic_chronicle.pdf")
            plans = [{"code": "OAC", "source_path": str(pdf_p)}]
            ir = self._make_ir("OAC-P1-sha1", orig, [1])
            pr_dir = tdir / "proofread"

            exp = export_proofread_batches([ir], pr_dir, source_dir=tdir, plans=plans)
            self.assertEqual(exp["total_articles"], 1)
            in_payload = json.loads((pr_dir / "proofread_in" / "batch_01.json").read_text(encoding="utf-8"))
            expected_sha = hashlib.sha256(pdf_p.read_bytes()).hexdigest()
            self.assertEqual(in_payload["articles"][0]["source_sha256"], expected_sha)

            # Re-exporting a changed article into the same directory must fail no-clobber check
            ir_changed = self._make_ir("OAC-P1-other", clean, [1])
            with self.assertRaises(FileExistsError):
                export_proofread_batches([ir_changed], pr_dir, source_dir=tdir, plans=plans)

            out_file = pr_dir / "proofread_out" / "batch_01.json"
            base_rec = {
                "article_id": "OAC-P1-sha1",
                "verified_title": ir.title,
                "proofread_text": clean,
                "removed_bleed": False,
                "appended_missing_ending": False,
                "source_verified": True,
                "full_body_verified": True,
                "continuations_verified": True,
                "input_truncated": False,
            }

            # Reject input_truncated=True
            out_file.write_text(
                json.dumps({"articles": [{**base_rec, "input_truncated": True}]}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "incomplete_review"):
                merge_proofread_batches([self._make_ir("OAC-P1-sha1", orig, [1])], pr_dir, strict=True)

            # Reject source_verified=False
            out_file.write_text(
                json.dumps({"articles": [{**base_rec, "source_verified": False}]}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "incomplete_review"):
                merge_proofread_batches([self._make_ir("OAC-P1-sha1", orig, [1])], pr_dir, strict=True)

            # Reject modified PDF hash
            out_file.write_text(json.dumps({"articles": [base_rec]}), encoding="utf-8")
            orig_pdf_bytes = pdf_p.read_bytes()
            pdf_p.write_bytes(orig_pdf_bytes + b"\n%modified")
            with self.assertRaisesRegex(ValueError, "source_edition_changed"):
                merge_proofread_batches([self._make_ir("OAC-P1-sha1", orig, [1])], pr_dir, strict=True)

            # Restore PDF hash -> strict merge passes
            pdf_p.write_bytes(orig_pdf_bytes)
            ir_pass = self._make_ir("OAC-P1-sha1", orig, [1])
            mres = merge_proofread_batches([ir_pass], pr_dir, strict=True)
            self.assertEqual(mres["applied"], 1)
            self.assertEqual(mres["rejected"], [])
            self.assertEqual(mres["ends_clean_final"], 1)

    def test_strict_release_pipeline_and_bilingual_uncut_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            pdf_p = generate_synthetic_broadsheet(tdir / "open_academic_chronicle.pdf")
            plans = [{"code": "OAC", "source_path": str(pdf_p)}]
            (tdir / "page_plans_demo.json").write_text(json.dumps(plans), encoding="utf-8")

            aid = "OAC-P1-bilingual1"
            index_payload = {
                "date_label": "demo",
                "articles": [{
                    "article_id": aid,
                    "code": "OAC",
                    "newspaper_en": "The Open Academic Chronicle",
                    "newspaper_zh": "开放学术纪事",
                    "source_pdf_page": 1,
                    "merged_pages": [1],
                    "bbox_norm": [0.06, 0.11, 0.60, 0.19],
                    "section": "Opinion",
                    "page_type": "opinion",
                    "flagship_columns": ["Editorial Board"],
                    "byline": "By Ada Lovelace Research Group",
                    "title": "Local-First Document Engines Cut Reflow Errors in Archival Publishing",
                    "title_zh": "保留多栏原版英文全文与中文导读的双层结构",
                    "overview_zh": "中文导读卡片提供主题脉络与背景提示，下方正文完整保留英文原版措辞。",
                    "key_points_zh": ["双语导读卡片置于篇首", "英文正文百分之百未删减"],
                    "why_read_zh": "对比导读结构与原版句法细节。",
                    "full_text": "",
                    "word_count": 320,
                    "importance": 5,
                }],
            }
            idx_path = tdir / "articles_index_demo.json"
            idx_path.write_text(json.dumps(index_payload, ensure_ascii=False), encoding="utf-8")

            pr_dir = tdir / "proofread"
            exp_res = build_deep_epub_bundle(
                target_dir=tdir,
                date_label="demo",
                index_json=idx_path,
                use_local_search=False,
                extract_figures=False,
                deliver=False,
                allowed_codes=None,
                export_proofread_dir=pr_dir,
                strict_release=True,
            )
            self.assertEqual(exp_res["mode"], "export_proofread")

            exported = json.loads((pr_dir / "proofread_in" / "batch_01.json").read_text(encoding="utf-8"))
            exported_art = exported["articles"][0]
            self.assertTrue(exported_art.get("source_sha256"))
            uncut_english = exported_art["raw_text"].strip()
            self.assertGreaterEqual(len(uncut_english.split()), 80)

            (pr_dir / "proofread_out" / "batch_01.json").write_text(
                json.dumps({
                    "articles": [{
                        "article_id": aid,
                        "verified_title": "Local-First Document Engines Cut Reflow Errors in Archival Publishing",
                        "proofread_text": uncut_english,
                        "source_verified": True,
                        "full_body_verified": True,
                        "continuations_verified": True,
                        "input_truncated": False,
                    }]
                }),
                encoding="utf-8",
            )

            out_epub = tdir / "out" / "demo_strict.epub"
            out_md = tdir / "out" / "demo_strict.md"
            res = build_deep_epub_bundle(
                target_dir=tdir,
                date_label="demo",
                index_json=idx_path,
                out_epub=out_epub,
                out_md=out_md,
                use_local_search=False,
                extract_figures=False,
                deliver=False,
                allowed_codes=None,
                proofread_dir=pr_dir,
                strict_release=True,
            )
            self.assertEqual(res["epub_result"]["formal_release_audit"]["articles"], 1)
            self.assertTrue(res["epub_result"]["validation"]["valid"])

            # Strict release refuses overwriting existing deliverables
            with self.assertRaises(FileExistsError):
                build_deep_epub_bundle(
                    target_dir=tdir,
                    date_label="demo",
                    index_json=idx_path,
                    out_epub=out_epub,
                    out_md=out_md,
                    use_local_search=False,
                    extract_figures=False,
                    deliver=False,
                    allowed_codes=None,
                    proofread_dir=pr_dir,
                    strict_release=True,
                )

            md_text = out_md.read_text(encoding="utf-8")
            self.assertIn("保留多栏原版英文全文与中文导读的双层结构", md_text)
            self.assertIn("中文导读卡片提供主题脉络与背景提示", md_text)
            for para in [p.strip() for p in uncut_english.split("\n\n") if p.strip()]:
                self.assertIn(para, md_text)

            with zipfile.ZipFile(out_epub) as zf:
                xhtml_blob = "\n".join(
                    zf.read(n).decode("utf-8")
                    for n in zf.namelist()
                    if n.startswith("OEBPS/text/art_") and n.endswith(".xhtml")
                )
            self.assertIn("guide-card", xhtml_blob)
            self.assertIn("保留多栏原版英文全文与中文导读的双层结构", xhtml_blob)
            self.assertIn("双语导读卡片置于篇首", xhtml_blob)
            for para in [p.strip() for p in uncut_english.split("\n\n") if p.strip()]:
                self.assertIn(para, xhtml_blob)


if __name__ == "__main__":
    unittest.main()

# Multi-Column PDF to EPUB (`multicolumn-pdf-to-epub`)

> **A zero-defect, faithfulness-gated layout reflow and knowledge-curation engine converting multi-column broadsheets, academic journals, and archival print PDFs into clean EPUB 3.3 editions and Obsidian Markdown notes.**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](./pyproject.toml)
[![EPUB 3.3 Validated](https://img.shields.io/badge/EPUB-3.3%20Verified-2ea44f.svg)](./docs/ARCHITECTURE.md)
[![Citation](https://img.shields.io/badge/Citation-CITATION.cff-orange.svg)](./CITATION.cff)

[中文文档 (Chinese README)](./README_ZH.md) · [Architecture](./docs/ARCHITECTURE.md) · [Portable Agent Skill](./skills/multicolumn-pdf-to-epub/SKILL.md) · [Promotion & Sustainability](./docs/PROMOTION_AND_FUNDING.md)

---

## Abstract & Motivation

Dense multi-column publications (broadsheets, double-column scholarly proceedings, historical archives) are notoriously brittle under naive PDF-to-EPUB or raw LLM pipelines:
- Text extraction merges across column gutters into unreadable prose;
- Soft hyphens (`U+FFFE`, `U+00AD`) and split ligatures (`fi`, `fl`, `ffi`) break search and e-ink rendering;
- Adjacent sidebar briefs, market tables, and navigation chrome contaminate main features;
- Front-page stories truncate mid-sentence instead of chasing inside-page continuations (`A1 -> A14`).

**`multicolumn-pdf-to-epub`** decouples **geometric vector/OCR layout recovery** from **lightweight local semantic triage**, **faithfulness-gated proofreading**, and **deterministic release certification**:
1. **Bilingual Editorial Guide Cards + 100% Uncut Verbatim English Prose**: Localized/Chinese editorial guide cards (`title_zh`, `overview_zh`, `key_points_zh`, `why_read_zh`) sit strictly above each article; the original English article bodies are preserved 100% uncut and verbatim—never summarized, truncated, dropped, or switched to English-only—and audited deterministically (`validate_proofread_record`).
2. **v0.2.0 Deterministic Release Gate & Source-SHA256-Bound Proofreading**: Strict proofreading (`strict=True`) binds `proofread_in`/`proofread_out` records to source PDF SHA-256 digests (`_sha256_file`), enforces 100% `article_id` and `raw_text` parity, rejects `input_truncated=True`, `source_verified=False`, and untrusted `[注：原报...]` truncation annotations, and runs `validate_formal_articles()` before atomic no-clobber publication (`publish_no_clobber()`).
3. **Local-First Hybrid Intelligence & Zero Heavy Runtimes**: Combines deterministic typographic scoring with optional compact local decision models and local semantic continuity indexing, compiling standards-compliant **EPUB 3.3** + **Obsidian Markdown** in pure Python stdlib with strict `ArticleIR` schema validation and host-path leak redaction.

---

## Comparison with Naive Reflow Pipelines

| Failure Mode | Naive PDF → EPUB / Raw OCR | `multicolumn-pdf-to-epub` |
| :--- | :--- | :--- |
| Cross-gutter line merging | Frequent (`col1 + col2` glued) | Geometric `detect_page_columns()` + tight `max_gap` gutter isolation |
| Broken words & ligatures | `advan tages`, `offcer`, `\ufffe` | Automated soft-hyphen & ligature join + `broken_word_count == 0` gate |
| Drop-cap initial loss | `istory shows...` | Layout-aware drop-cap merge (`History shows...`) |
| Adjacent brief / box bleed | World briefs & stock tables mixed in | Multi-column per-column `stop_y[col]` bounds + chrome stripping |
| Mid-sentence truncated endings | Stops at page bottom or jump box | Jump-page chasing + `clean_ending_rate == 1.000` + `[注：原报...]` rejection |
| Silent source drift / clobbering | Unverified batch edits or overwrites | Source PDF SHA-256 binding (`strict=True`) + atomic `os.link` no-clobber publish |
| Hallucinated paraphrasing | Unbounded LLM rewrite | Strict content-word overlap & faithfulness validator + `validate_formal_articles` |

---

## Pipeline Architecture

```mermaid
flowchart LR
    A["Multi-Column PDFs (BYOC)"] --> B["Tier-1 Vector Charbox / Tier-2 Local OCR"]
    B --> C["Hybrid Triage: Deterministic + Optional Local 2B Model + Continuity Search"]
    C --> D["Full-Column ArticleIR Extraction & Audit"]
    D --> E["Mandatory Verbatim Proofreading & Faithfulness Gate"]
    E --> F["Pure-Python EPUB 3.3 + Obsidian Markdown"]
    F --> G["Zero-Defect Benchmark (broken=0, bleed=0, leaks=0)"]
```

---

## Quickstart (Copyright-Free Synthetic Demo)

Run the included self-contained 2-page, 3-column academic broadsheet demo with **zero external copyrighted files**:

```bash
git clone https://github.com/zzmcheguevara-svg/multicolumn-pdf-to-epub.git
cd multicolumn-pdf-to-epub
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1. Run full unit test suite
PYTHONPATH=src python3 -B -m unittest discover -s tests -v

# 2. Generate synthetic broadsheet PDF -> classify -> reflow -> build EPUB 3.3 & MD
PYTHONPATH=src python3 -B examples/run_demo.py

# 3. Evaluate academic fidelity metrics
PYTHONPATH=src python3 -B benchmark/evaluate_fidelity.py \
  --md examples/output/deep_reading_demo.md \
  --epub examples/output/demo_deep_reading.epub
```

---

## CLI Usage (`mc-pdf2epub`)

Install locally (`pip install -e .`) or run via `PYTHONPATH=src python3 -m multicolumn_epub.cli`:

```bash
# Stage 1: Extract layout & stage optional synthesis batches
mc-pdf2epub extract --dir ./my_pdfs --date 2026-12-10

# Stage 2: Export borderline candidates for lightweight local decision scoring
mc-pdf2epub classify --dir ./my_pdfs --date 2026-12-10 --papers ALL

# Stage 3: Export full texts for mandatory verbatim proofreading
mc-pdf2epub build --dir ./my_pdfs --date 2026-12-10 --papers ALL --export-proofread ./my_pdfs/proofread

# Stage 4: Merge validated proofread outputs & compile EPUB 3.3 + Markdown
# (Use --strict-release for v0.2.0 SHA-256 source binding, formal release gate, and atomic no-clobber publish)
mc-pdf2epub build --dir ./my_pdfs --date 2026-12-10 --papers ALL --proofread-dir ./my_pdfs/proofread --strict-release

# Stage 5: Audit EPUB3 XML validity, path privacy, broken words, and endings
mc-pdf2epub audit --epub ./output/clippings/2026-12-10/2026-12-10_深度报道与专栏.epub \
                  --md ./output/vault/US_Newspapers/2026-12-10/deep_reading_2026-12-10.md
```

Configure optional integrations via environment variables (`MC_EPUB_OUTPUT_DIR`, `OBSIDIAN_VAULT_DIR`, `LOCAL_SEARCH_BIN`, `OCR_VENV_PYTHON`). No hardcoded user paths exist anywhere in the codebase.

---

## Portable Agent Skill

Equip AI coding/research agents (Antigravity, Claude Code, Cursor) with the complete 5-stage workflow by copying [skills/multicolumn-pdf-to-epub/](./skills/multicolumn-pdf-to-epub/SKILL.md) into your workspace or global `.agent/skills/` directory.

---

## Academic Ethics & Bring-Your-Own-Content (BYOC) Notice

This repository is strictly an **open-source document engineering tool and research framework**.
- It contains **zero copyrighted newspapers, magazines, books, API keys, or third-party scraping channels**.
- Users must supply their own lawfully acquired PDFs, open-access academic publications, or public-domain historical archives.

---

## Academic Citation

If you use `multicolumn-pdf-to-epub` or its reflow fidelity benchmark in scholarly work, please cite via [CITATION.cff](./CITATION.cff):

```bibtex
@software{multicolumn_pdf_to_epub_2026,
  author       = {zzmcheguevara-svg},
  title        = {Multi-Column PDF to EPUB: A Faithfulness-Gated Layout Reflow and Curation Engine},
  year         = {2026},
  version      = {0.2.0},
  license      = {Apache-2.0},
  url          = {https://github.com/zzmcheguevara-svg/multicolumn-pdf-to-epub}
}
```

---

## Sustainability & Sponsorship

Core layout recovery, fidelity gates, and EPUB 3.3 packaging are open-source under **Apache-2.0**. If this toolkit saves your research group or reading workflow hours of cleanup:
- Star or cite the repository for academic exchange;
- Support ongoing benchmark expansion and layout rule maintenance via GitHub Sponsors (`.github/FUNDING.yml`);
- See [docs/PROMOTION_AND_FUNDING.md](./docs/PROMOTION_AND_FUNDING.md) for custom institutional layout-rule consulting and reproducible starter kits.

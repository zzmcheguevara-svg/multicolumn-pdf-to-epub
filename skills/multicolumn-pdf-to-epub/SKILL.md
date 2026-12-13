---
name: multicolumn-pdf-to-epub
description: Portable 5-stage workflow and zero-defect text fidelity gate for converting multi-column periodicals, broadsheets, and academic journals into EPUB 3.3 compendiums and Obsidian Markdown notes with local small-model triage and mandatory verbatim proofreading.
---

# Multi-Column PDF to EPUB (`multicolumn-pdf-to-epub`) Skill

## 1. Core Design Principle (Zero-Defect Text Fidelity)
Never ship unproofread raw multi-column PDF dumps. Every generated EPUB 3.3 and companion Markdown reading edition MUST pass four deterministic gates:
1. **Zero Broken / Split Words (`broken_word_count = 0`)**: Join soft-hyphenation markers (`\ufffe`, `\u00ad`) and broken ligatures (`fi`, `fl`, `ff`, `ffi`, `ffl`) cleanly.
2. **Column Integrity & Drop-Cap Restoration**: Respect multi-column gutters via `detect_page_columns()`, isolate columns using independent per-column `stop_y[col]` bounds, restore dropped initial capitals, and deduplicate split headline/kicker fragments via same-page body-fingerprint overlap.
3. **Complete Openings & Clean Sentence Endings (`clean_ending_rate = 1.000`)**: Track cross-page jumps (`From Page A1` / `Continued on Page ...`) and strip neighboring briefs, mastheads, scoreboards, and ad chrome.
4. **Bilingual Editorial Cards + 100% Uncut English Prose (`validate_proofread_record`)**: Localized Chinese editorial guide cards sit strictly above the body text (`title_zh`, `overview_zh`, `key_points_zh`, `why_read_zh`); they must NEVER be dropped, and the original English article body must NEVER be summarized or truncated—staying 100% verbatim against the source PDF vector stream / OCR (`>= 0.78` token overlap or `>= 0.50` when stripping bleed, zero fabricated or paraphrased prose, and rejecting untrusted `[注：原报...]` truncation annotations).
5. **v0.2.0 Deterministic Release Gate & Atomic No-Clobber Publication (`--strict-release`)**: Source PDF SHA-256 hashes are bound into `proofread_in/batch_*.json` via `_atomic_write()`; `merge_proofread_batches(..., strict=True)` enforces 100% ID and `raw_text` parity, rejects `input_truncated=True` or `source_verified=False`, runs `validate_formal_articles()`, verifies EPUB XML validity and zero host-path leaks on staged files, and installs final outputs atomically via `publish_no_clobber()`.

## 2. Standard 5-Stage Agent Workflow

1. **Stage 1 — Layout Extraction (`mc-pdf2epub extract`)**
   - Tier-1 vector charbox clustering (`pypdfium2`) prioritized cleanly; Tier-2 local OCR (`OCR_VENV_PYTHON`) optional for rasterized scans.
   - Outputs structured `articles_index_*.json` and synthesis prompt batches without copying verbatim English sentences into summaries.
2. **Stage 2 — Hybrid Classification & Continuity Enrichment (`mc-pdf2epub classify`)**
   - Full-column mode compiles **every** non-duplicate opinion, editorial, column, longform feature, and deep analysis across target flagship sources (`--papers` e.g. `NYT,WAPO,WSJ,FT` or `ALL`), while filtering sports boxes, legal/public notices, daily stock wraps, and short news digests.
   - Borderline items are exported for lightweight local small-model (`d1` / local LLM) advisory scoring; optional local semantic continuity search (`LOCAL_SEARCH_BIN`) detects multi-day or recurring research themes.
3. **Stage 3 — Proofread Batch Export (`mc-pdf2epub build --export-proofread ...`)**
   - Converts selected entries into validated `ArticleIR` trees, computes per-PDF `source_sha256` digests, writes `proofread_in/batch_NN.json` atomically with no-clobber consistency checks, and runs `audit_article_text()`.
4. **Stage 4 — Verbatim Proofreading & Faithfulness Gate (`proofread_in/*.json -> proofread_out/*.json`)**
   - Inspect flagged or truncated articles directly against source PDF charboxes or rendered page crops (`pypdfium2`).
   - Output `{"batch": N, "articles": [{"article_id", "verified_title", "verified_subtitle", "proofread_text", "removed_bleed", "appended_missing_ending", "source_verified": true, "full_body_verified": true, "continuations_verified": true, "input_truncated": false}]}` validated by `validate_proofread_record()`.
5. **Stage 5 — Strict Release Build & Audit (`mc-pdf2epub build ... --strict-release && mc-pdf2epub audit`)**
   - Compiles reflowable EPUB 3.3 + Obsidian Markdown to temp staging files, enforces `validate_formal_articles()`, `validate_epub()`, and zero path-leak checks, and publishes atomically via `publish_no_clobber()`.
   - Gate before shipping: `applied == total_articles`, `rejected == 0`, `valid=True`, `broken_word_count=0`, `chrome_bleed=0`, `local_path_leaks=0`.

## 3. Ethical & Bring-Your-Own-Content (BYOC) Boundary
This workflow processes ONLY user-supplied PDFs (lawfully licensed subscriptions, open-access academic journals, or public-domain historical broadsheets). Never bundle or redistribute copyrighted third-party periodicals.

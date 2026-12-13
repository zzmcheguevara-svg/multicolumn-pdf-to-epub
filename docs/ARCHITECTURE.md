# Architecture & Methodology (`multicolumn-pdf-to-epub`)

## 1. Why Multi-Column Print Breaks Naive PDF Converters

Broadsheets, academic multi-column journals, and archival periodicals are typeset for spatial paper efficiency rather than linear text extraction:
1. **Cross-gutter reading errors**: Naive text dumpers scan horizontally across multi-column rows.
2. **Broken hyphenation & ligatures**: `U+FFFE` / `U+00AD` soft hyphens and split `fi`/`fl`/`ffi` glyphs corrupt downstream NLP & e-reader typography.
3. **Floating boxes & neighbor bleed**: Pull-quotes, weather/digest boxes, stock tables, and adjacent articles sit inside rectangular bounding regions of adjacent columns.
4. **Cross-page continuations (`A1 -> A14`)**: Front-page features jump across disparate inside pages.

## 2. Five-Stage Pipeline Architecture

```
Source Multi-Column PDFs (BYOC)
   │
   ├─► [Stage 1] Tier-1 Vector Charbox Clustering (pypdfium2) / Tier-2 Optional Local OCR
   │        └─► Geometric column grids + font-size headline detection + ArticleID binding
   │
   ├─► [Stage 2] Hybrid Two-Stage Classifier + Continuity Search
   │        ├─► Deterministic scorer: sports / notices / market wraps / short briefs rejected
   │        ├─► Full-column mode preserves all non-duplicate columns & longform features
   │        └─► Optional Local Decision Model (2B advisory) + Local Semantic Continuity Search
   │
   ├─► [Stage 3] Structured Intermediate Representation (ArticleIR) & Initial Quality Audit
   │        └─► Bilingual guide cards (`*_zh`) + 100% uncut verbatim English blocks + HTML escaping
   │
   ├─► [Stage 4] Source-SHA256-Bound Strict Proofreading & Faithfulness Gate (`proofread.py`)
   │        ├─► Binds `proofread_in`/`proofread_out` batches to source PDF SHA-256 & `source_pages`
   │        ├─► Enforces 100% ID/raw_text parity, boolean flag typing, & `input_truncated=False`
   │        ├─► Rejects untrusted truncation annotations (`[注：原报...]`) & requires clean endings
   │        └─► Enforces content-word overlap floor (0.78 normal / 0.50 bleed-stripped)
   │
   └─► [Stage 5] v0.2.0 Deterministic Release Gate & Atomic No-Clobber Publication (`release_gate.py`)
            ├─► `validate_formal_articles()`: rejects empty/duplicate IDs, duplicate body SHA-256, `\ufffd/\ufffe/\u00ad`, broken words, bleed, jumps
            ├─► Staged EPUB 3.3 XML/ZIP validation (`validate_epub`) + zero-leak Markdown scan
            └─► `publish_no_clobber()`: atomic `os.link()` installation refusing to overwrite prior deliverables
```

## 3. Core Editorial & Quality Invariants

1. **Bilingual Editorial Guide Cards + 100% Uncut English Full Text**:
   Every curated article pairs localized Chinese editorial guide metadata (`title_zh`, `overview_zh`, `key_points_zh`, `why_read_zh`) strictly above the full, verbatim, uncut original English prose. Summaries never replace or truncate source paragraphs, and releases never fall back to English-only stripping of guide cards.
2. **Deterministic Release Gate (`release_gate.py`) & Source-SHA256 Binding (`proofread.py`)**:
   Under `--strict-release` (`strict_release=True`), `export_proofread_batches()` writes `batch_*.json` atomically (`_atomic_write` with `fsync` and symlink refusal) and records per-PDF SHA-256 digests (`_sha256_file`). `merge_proofread_batches(..., strict=True)` verifies source PDF hash parity, `raw_text` parity, verification booleans (`source_verified`, `full_body_verified`, `continuations_verified`), and `100%` clean endings before `validate_formal_articles()` and `publish_no_clobber()` commit the final EPUB 3.3 and Markdown deliverables.
3. **Core Quality Metrics (`benchmark/evaluate_fidelity.py`)**:
   - **`broken_word_rate`**: Count of soft-hyphen or ligature split tokens per article (target: `0.000`).
   - **`chrome_bleed_rate`**: Residual masthead, URL, circulation, or page-jump boilerplate hits (target: `0.000`).
   - **`clean_ending_rate`**: Fraction of articles terminating cleanly with valid closing punctuation (target: `1.000`).
   - **`epub3_validity` & `local_path_leak_count`**: Uncompressed `mimetype` first entry, valid XHTML/OPF/NCX serialization, and zero host path leakage.

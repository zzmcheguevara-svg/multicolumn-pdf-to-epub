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
   │        └─► Strict schema enforcement + HTML escaping + path leakage redaction
   │
   ├─► [Stage 4] Mandatory Proofreading & Faithfulness Gate (`validate_proofread_record`)
   │        ├─► Verifies verbatim alignment against source PDF charboxes/crops
   │        ├─► Enforces content-word overlap floor (0.78 normal / 0.50 bleed-stripped)
   │        └─► Requires 0 broken ligatures, 0 chrome markers, terminal punctuation
   │
   └─► [Stage 5] Pure-Python EPUB 3.3 Packager & Companion Markdown Generator
            └─► Zero external browser/Node dependencies; structural XML/ZIP validation (`validate_epub`)
```

## 3. Core Quality Metrics

Every build can be audited deterministically using `benchmark/evaluate_fidelity.py`:
- **`broken_word_rate`**: Count of soft-hyphen or ligature split tokens per article (target: `0.000`).
- **`chrome_bleed_rate`**: Residual masthead, URL, circulation, or page-jump boilerplate hits (target: `0.000`).
- **`clean_ending_rate`**: Fraction of articles terminating cleanly with valid closing punctuation (target: `1.000`).
- **`epub3_validity` & `local_path_leak_count`**: Uncompressed `mimetype` first entry, valid XHTML/OPF/NCX serialization, and zero host path leakage.

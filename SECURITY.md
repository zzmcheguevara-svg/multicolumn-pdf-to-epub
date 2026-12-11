# Security & Privacy Policy

## Design-Level Safeguards
- **Strict IR Validation (`ArticleIR`)**: Rejects unknown block kinds and directions; all XHTML output uses `html.escape(..., quote=True)`.
- **Host Path Redaction**: Both `ArticleIR` normalization and EPUB/Markdown builders redact local filesystem paths before packaging.
- **No Unaudited Cloud Uploads**: Layout parsing, deterministic filtering, local decision triage (`d1`), and fidelity verification execute locally.

## Reporting Issues
Please open a private GitHub Security Advisory on `zzmcheguevara-svg/multicolumn-pdf-to-epub` rather than filing a public issue if you discover an XML injection edge case, path leak, or unsafe parser bug.

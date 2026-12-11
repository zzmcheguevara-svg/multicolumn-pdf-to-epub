# Contributing to `multicolumn-pdf-to-epub`

Thank you for helping improve multi-column PDF layout recovery and digital humanities tooling!

## Contribution Guidelines
1. Keep all tests self-contained using synthetic PDFs (`reportlab`) or sanitized mock fixtures—**never** commit copyrighted newspapers, books, private Obsidian vault paths, host IPs, or API credentials.
2. Run the full test suite and benchmark before opening a PR:
   ```bash
   PYTHONPATH=src python3 -m unittest discover -s tests -v
   PYTHONPATH=src python3 examples/run_demo.py
   PYTHONPATH=src python3 benchmark/evaluate_fidelity.py \
     --md examples/output/deep_reading_demo.md \
     --epub examples/output/demo_deep_reading.epub
   ```
3. Maintain strict adherence to `validate_proofread_record` and `validate_epub` faithfulness invariants.

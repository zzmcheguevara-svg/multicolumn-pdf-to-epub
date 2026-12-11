"""Academic Reflow Fidelity Benchmark CLI (`benchmark/evaluate_fidelity.py`)."""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from multicolumn_epub.deep_extractor import audit_article_text
from multicolumn_epub.epub_builder import _PATH_LEAK_RE, validate_epub


def evaluate(md_path: Path | None, epub_path: Path | None) -> dict:
    report: dict = {"passed": True}

    if md_path:
        md_txt = md_path.read_text(encoding="utf-8")
        chunks = re.split(r"\n### (?:\d+\.\s*)?", md_txt)
        bodies = []
        for ch in chunks[1:]:
            m = re.search(r"#### .*?\n(.*?)(?:\n---|\n## Part |\Z)", ch, re.S)
            bodies.append((ch.splitlines()[0], m.group(1).strip() if m else ""))

        total = len(bodies)
        broken = 0
        bleed = 0
        clean_ends = 0
        issues = []
        for title, body in bodies:
            aud = audit_article_text(body)
            broken += int(aud["broken_word_count"])
            bleed += len(aud["chrome_bleed_hits"])
            if aud["ends_clean"]:
                clean_ends += 1
            if aud["broken_word_count"] > 0 or aud["chrome_bleed_hits"] or not aud["ends_clean"]:
                issues.append({"title": title, "audit": aud})

        md_leaks = len(_PATH_LEAK_RE.findall(md_txt))
        report["markdown"] = {
            "articles": total,
            "broken_word_count": broken,
            "broken_word_rate": round(broken / max(1, total), 4),
            "chrome_bleed_count": bleed,
            "chrome_bleed_rate": round(bleed / max(1, total), 4),
            "clean_ending_count": clean_ends,
            "clean_ending_rate": round(clean_ends / max(1, total), 4),
            "local_path_leak_count": md_leaks,
            "issues": issues,
        }
        if total == 0 or broken > 0 or bleed > 0 or clean_ends != total or md_leaks > 0:
            report["passed"] = False

    if epub_path:
        ev = validate_epub(epub_path)
        epub_leaks = 0
        with zipfile.ZipFile(epub_path) as zf:
            for name in zf.namelist():
                if name.endswith((".xhtml", ".opf", ".ncx", ".html", ".css")):
                    txt = zf.read(name).decode("utf-8", errors="ignore")
                    epub_leaks += len(_PATH_LEAK_RE.findall(txt))
        report["epub"] = {
            "valid": ev["valid"],
            "xml_files_checked": ev["xml_files_checked"],
            "errors": ev["errors"],
            "size_bytes": ev["size_bytes"],
            "local_path_leak_count": epub_leaks,
        }
        if not ev["valid"] or epub_leaks > 0:
            report["passed"] = False

    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate Multi-Column Reflow Fidelity metrics on Markdown & EPUB 3.3.")
    ap.add_argument("--md", type=Path, help="Path to generated Markdown note")
    ap.add_argument("--epub", type=Path, help="Path to generated EPUB 3.3 archive")
    args = ap.parse_args()
    res = evaluate(args.md, args.epub)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

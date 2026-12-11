"""Generate an original, copyright-free 2-page, 3-column synthetic broadsheet PDF for testing & demos."""

from __future__ import annotations

from pathlib import Path
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas


def generate_synthetic_broadsheet(pdf_path: Path) -> Path:
    pdf_path = Path(pdf_path)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(pdf_path), pagesize=letter)
    width, height = letter  # 612 x 792

    # --- Page 1: Masthead + Lead Feature (Cols 1-2) + Brief & Opinion (Col 3) ---
    c.setFont("Helvetica-Bold", 18)
    c.drawString(42, height - 42, "THE OPEN ACADEMIC CHRONICLE")
    c.setFont("Helvetica", 8.5)
    c.drawString(42, height - 56, "A1 | VOL. I, NO. 1 | PUBLIC-DOMAIN SYNTHETIC DEMO EDITION | ECONOMICS & TECHNOLOGY")
    c.line(42, height - 62, width - 42, height - 62)

    c.setFont("Helvetica-Bold", 18)
    c.drawString(42, height - 86, "Local-First Document Engines Cut")
    c.drawString(42, height - 106, "Reflow Errors in Archival Publishing")
    c.setFont("Helvetica-Oblique", 9)
    c.drawString(42, height - 120, "By Ada Lovelace Research Group")

    col1_x, col2_x, col3_x = 42, 220, 405
    col1_lines = [
        "CAMBRIDGE — Printing archives and",
        "multi-column periodicals preserve decades",
        "of historical reporting in dense vector",
        "and raster page layouts designed strictly",
        "for broadsheet paper rather than digital",
        "e-ink displays or knowledge bases.",
        "",
        "Conventional conversion scripts read",
        "text horizontally across column gutters,",
        "producing scrambled sentences, broken",
        "hyphenation splits, and intrusive",
        "page-header fragments across every page.",
        "",
        "Researchers now combine geometric",
        "charbox clustering with structured",
        "fidelity verification to restore clean",
        "paragraphs while retaining every word.",
        "",
        "Earlier attempts often discarded edge",
        "columns or hallucinated missing prose",
        "whenever a front-page story jumped onto",
        "an inside section of the newspaper.",
        "",
        "By keeping line coordinates normalized",
        "and sorting each column vertically before",
        "crossing gutters, reading order stays",
        "faithful to editorial design intent.",
        "",
        "Laboratory tests across digitized",
        "historical bulletins confirm that tight",
        "horizontal gutter thresholds prevent",
        "adjacent market tables from merging into",
        "analytical paragraphs nearby.",
    ]
    col2_lines = [
        "Keeping deterministic layout extraction",
        "separate from semantic classification lets",
        "hybrid architectures delegate filtering to",
        "compact local decision models running in",
        "tens of milliseconds on standard laptops.",
        "",
        "Every extracted passage is verified",
        "against terminal sentence punctuation,",
        "soft-hyphen rejoining rules, and strict",
        "content-word overlap bounds before",
        "entering a final EPUB 3.3 compendium.",
        "",
        "Quantitative audits confirm zero-defect",
        "compliance across multi-column pages",
        "without cloud transcription lock-in.",
        "",
        "Scholars working with archival prints",
        "or longform journalism gain portable",
        "ebooks and Markdown summaries with zero",
        "silent deletions or spurious sidebars.",
        "",
        "Open benchmarks ensure every layout rule",
        "can be inspected, reproduced, and tuned",
        "across diverse publishing conventions.",
        "",
        "Because guide cards remain separate from",
        "verified source prose, readers can review",
        "concise multilingual summaries alongside",
        "complete original texts on both e-ink",
        "tablets and academic knowledge vaults.",
    ]

    c.setFont("Helvetica", 8.5)
    y = height - 138
    for ln in col1_lines:
        if ln:
            c.drawString(col1_x, y, ln)
        y -= 10.5

    y = height - 138
    for ln in col2_lines:
        if ln:
            c.drawString(col2_x, y, ln)
        y -= 10.5

    # Col 3 top: WORLD BRIEFING (to verify exclusion)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(col3_x, height - 86, "WORLD BRIEFING")
    c.setFont("Helvetica", 8.5)
    y3 = height - 102
    for ln in [
        "Geneva: Central bank governors held",
        "a two-day seminar on liquidity rules.",
        "Tokyo: Harbor freight edged higher.",
    ]:
        c.drawString(col3_x, y3, ln)
        y3 -= 11

    # Col 3 lower: Opinion Column (16pt bold headline > 1.8x 8.5pt body)
    c.line(col3_x, y3 - 6, width - 42, y3 - 6)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(col3_x, y3 - 26, "Preserving Standards")
    c.drawString(col3_x, y3 - 44, "In Longform Archives")
    c.setFont("Helvetica-Oblique", 8.5)
    c.drawString(col3_x, y3 - 58, "By Editorial Board")
    c.setFont("Helvetica", 8.5)
    y3 -= 74
    for ln in [
        "Durable digital humanities tools must",
        "respect the integrity of original prose.",
        "Automated summaries belong in a front",
        "guide card, never replacing verified",
        "source paragraphs inside the archive.",
        "",
        "When open engines pair local small",
        "models with reproducible benchmarks,",
        "scholars gain trustworthy editions",
        "built to endure for decades ahead.",
        "",
        "Readers deserve typography that honors",
        "both the writer and the printed column.",
    ]:
        if ln:
            c.drawString(col3_x, y3, ln)
        y3 -= 10.5

    c.showPage()

    # --- Page 2: Scholarly Analysis Feature (Cols 1-2, >=380 words) + Sports Box (Col 3) ---
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(42, height - 40, "A2 | SCIENCE & TECHNOLOGY ANALYSIS | THE OPEN ACADEMIC CHRONICLE")
    c.line(42, height - 48, width - 42, height - 48)

    c.setFont("Helvetica-Bold", 16)
    c.drawString(42, height - 74, "Why Faithfulness Gates Matter in")
    c.drawString(42, height - 94, "Scholarly AI Reflow Pipelines")
    c.setFont("Helvetica-Oblique", 9)
    c.drawString(42, height - 108, "By Dr. Grace Hopper Fellowship")

    p2_col1 = [
        "As language models enter library",
        "digitization workflows, silent omissions",
        "and fabricated connective sentences pose",
        "a subtle threat to archival accuracy.",
        "",
        "A principled pipeline treats the",
        "original typography vector stream as",
        "ground truth. Post-processing gates",
        "measure word-overlap floors, reject",
        "residual navigation chrome, and flag",
        "truncated column endings automatically.",
        "",
        "Instead of trusting unconstrained text",
        "rewriting, every edited passage must",
        "prove lexical continuity against the",
        "source PDF character boxes before",
        "packaging can proceed to release.",
        "",
        "In empirical evaluations of longform",
        "broadsheets and two-column monographs,",
        "soft-hyphen artifacts and broken glyph",
        "ligatures account for over sixty percent",
        "of downstream search failures when files",
        "are exported naively from legacy tools.",
        "",
        "Rejoining split words before validation",
        "restores clean searchable indices across",
        "scientific and historical collections.",
        "",
        "Equally important, isolating sidebar",
        "summaries via geometric stop bounds",
        "prevents cross-topic drift between",
        "distinct columns sharing one page.",
        "",
        "Every paragraph receives a deterministic",
        "identifier tied to page geometry so",
        "subsequent proofreading merges remain",
        "order-invariant under editing passes.",
        "",
        "Archival curators can further audit",
        "every published bundle automatically by",
        "verifying broken-word zero tolerance,",
        "chrome bleed rejection, clean sentence",
        "endings, and host-path stripping before",
        "distributing any educational edition.",
        "",
        "Such end-to-end deterministic gates",
        "build lasting scholarly confidence",
        "across university libraries, think",
        "tanks, independent researchers, and",
        "digital archive curation pipelines.",
    ]
    p2_col2 = [
        "Equally vital is separating copyrighted",
        "document acquisition from the open",
        "reflow kernel itself. A Bring-Your-Own-",
        "Content architecture enables reproducible",
        "academic exchange while honoring publisher",
        "intellectual property rights worldwide.",
        "",
        "By publishing evaluation suites alongside",
        "clean EPUB 3.3 serializers, maintainers",
        "establish transparent quality guarantees",
        "for both researchers and e-reader users.",
        "",
        "Portable agent skills further package",
        "domain proofreading checklists into clear,",
        "auditable steps that any research team",
        "can verify and extend independently.",
        "",
        "Lightweight local decision models add a",
        "pragmatic balance between precision and",
        "compute cost: ambiguous borderline boxes",
        "receive sub-second semantic classification",
        "while clear boilerplate digests are pruned",
        "before any expensive processing begins.",
        "",
        "Local semantic continuity queries tie",
        "ongoing multi-day stories together into",
        "coherent knowledge graphs inside Obsidian",
        "or institutional markdown repositories.",
        "",
        "Finally, exporting standard EPUB 3.3",
        "packages without Node or browser bloat",
        "keeps memory overhead minimal and ensures",
        "long-term archival durability across",
        "e-ink devices, tablets, and desktops.",
        "",
        "Together, these engineering safeguards",
        "establish a verifiable baseline for",
        "zero-defect scholarly PDF reflow.",
        "",
        "Public benchmarks allow interdisciplinary",
        "researchers to compare column-tracking",
        "strategies transparently across historical",
        "archives, scientific monographs, and",
        "modern analytical periodicals alike.",
        "",
        "Open-source validation suites further",
        "encourage academic reproducibility across",
        "computational journalism and library",
        "preservation laboratories around the",
        " world, fostering transparent standards",
        "and verifiable document engineering",
        "practices for future digital editions,",
        "open-access repositories, academic",
        "journals, and scholarly fellowships",
        "worldwide without proprietary lock-in.",
    ]
    c.setFont("Helvetica", 8.5)
    y = height - 128
    for ln in p2_col1:
        if ln:
            c.drawString(col1_x, y, ln)
        y -= 10.5
    y = height - 128
    for ln in p2_col2:
        if ln:
            c.drawString(col2_x, y, ln)
        y -= 10.5

    c.setFont("Helvetica-Bold", 11)
    c.drawString(col3_x, height - 74, "NBA & NCAA SCOREBOARD")
    c.setFont("Helvetica", 8.5)
    y3 = height - 92
    for ln in [
        "Playoffs roundup: Quarterback threw",
        "three touchdown passes after halftime",
        "to clinch the conference series win.",
    ]:
        c.drawString(col3_x, y3, ln)
        y3 -= 11

    c.showPage()
    c.save()
    return pdf_path


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "output" / "synthetic_broadsheet.pdf"
    print("Generated synthetic demo PDF ->", generate_synthetic_broadsheet(out))

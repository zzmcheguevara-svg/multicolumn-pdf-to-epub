"""
Pure-Python EPUB 3.3 Compendium & Obsidian Deep-Reading Markdown Builder (`news.epub_builder`).

Produces two complementary, privacy-hardened reading artifacts from curated `ArticleIR` items:
  1. `<date>_深度报道与专栏.epub` — EPUB 3.3 reflowable compendium for e-ink (BOOX) and mobile readers,
     grouped into 3 parts with Chinese Editorial Guide Cards + full English body + cropped figures.
  2. `deep_reading_<date>.md` — Obsidian-optimized Markdown bundle with Callout guides + full prose.

Imitates `pdf2epub-ai`'s clean XHTML/OPF/nav packaging in Python 3.12 stdlib with zero Node/Vite
runtime overhead and zero template-injection risk.
"""

from __future__ import annotations

import html
import math
import posixpath
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .article_ir import ArticleIR, sanitize_text, validate_article_ir
from .deep_classifier import CATEGORY_META

ORDERED_PARTS: Tuple[str, ...] = ("deep_feature", "flagship_column", "deep_analysis")

_PATH_LEAK_RE = re.compile(r"(?:/" + "Volumes/|/" + "Users/|/home/)")

BOOK_CSS = """/* Adaptive EPUB3 stylesheet for e-ink (BOOX / KOReader) and mobile readers */
html {
  -webkit-text-size-adjust: 100%;
}
body {
  font-family: Georgia, "Times New Roman", "Songti SC", "Noto Serif CJK SC", serif;
  line-height: 1.65;
  margin: 0.8em 1em;
}
h1, h2, h3, .guide-title, .meta-line, .part-tag {
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Noto Sans CJK SC", sans-serif;
}
h1 {
  font-size: 1.45em;
  line-height: 1.25;
  margin: 0.4em 0 0.3em 0;
}
h2 {
  font-size: 1.15em;
  line-height: 1.3;
  margin: 1.2em 0 0.4em 0;
}
p {
  margin: 0.65em 0;
  text-align: left;
}
.cover-box {
  margin: 2em 0.5em;
  padding: 1.4em 1.2em;
  border-top: 3px solid currentColor;
  border-bottom: 2px solid currentColor;
}
.cover-kicker {
  font-size: 0.85em;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  opacity: 0.78;
}
.part-banner {
  margin: 1.5em 0 1em 0;
  padding: 1em;
  border-left: 4px solid currentColor;
  background-color: rgba(128, 128, 128, 0.08);
}
.part-tag {
  display: inline-block;
  font-size: 0.78em;
  letter-spacing: 0.04em;
  padding: 0.15em 0.5em;
  border: 1px solid rgba(128, 128, 128, 0.45);
  border-radius: 3px;
  margin-bottom: 0.4em;
}
.guide-card {
  margin: 0.8em 0 1.2em 0;
  padding: 0.85em 1em;
  border-left: 3.5px solid #2b5c8f;
  background-color: rgba(43, 92, 143, 0.07);
  border-radius: 0 4px 4px 0;
  font-size: 0.94em;
}
.guide-title {
  font-weight: 700;
  font-size: 1.05em;
  margin: 0 0 0.4em 0;
}
.guide-card ul {
  margin: 0.4em 0 0.5em 1.2em;
  padding: 0;
}
.guide-card li {
  margin: 0.25em 0;
}
.continuity-badge {
  font-weight: 600;
  font-size: 0.88em;
  margin: 0.3em 0;
}
.meta-line {
  font-size: 0.82em;
  opacity: 0.78;
  margin: 0.35em 0 0 0;
}
.subtitle {
  font-style: italic;
  opacity: 0.88;
  margin: 0.2em 0 0.4em 0;
}
.byline {
  font-size: 0.86em;
  opacity: 0.8;
  margin: 0 0 1em 0;
}
.article-figure {
  margin: 1em 0;
  text-align: center;
  page-break-inside: avoid;
}
.article-figure img {
  max-width: 100%;
  height: auto;
  border-radius: 2px;
}
.article-figure figcaption {
  font-size: 0.82em;
  opacity: 0.75;
  margin-top: 0.3em;
}
.toc-list {
  list-style: none;
  padding-left: 0;
}
.toc-list li {
  margin: 0.55em 0;
  padding-bottom: 0.45em;
  border-bottom: 1px solid rgba(128, 128, 128, 0.22);
}
.nav-footer {
  margin-top: 2em;
  padding-top: 0.8em;
  border-top: 1px solid rgba(128, 128, 128, 0.35);
  font-size: 0.85em;
}
"""


def _esc(val: Any) -> str:
    return html.escape(sanitize_text(val), quote=True)


def _xhtml_doc(title: str, body: str, lang: str = "zh-CN", css_href: str = "../styles/book.css") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" '
        f'xml:lang="{_esc(lang)}" lang="{_esc(lang)}">\n'
        "<head>\n"
        '<meta charset="UTF-8"/>\n'
        f"<title>{_esc(title)}</title>\n"
        f'<link rel="stylesheet" type="text/css" href="{_esc(css_href)}"/>\n'
        "</head>\n"
        "<body>\n"
        f"{body}\n"
        "</body>\n"
        "</html>\n"
    )


def _estimate_read_minutes(word_count: int) -> int:
    return max(1, math.ceil(max(1, word_count) / 220))


def _group_by_part(articles_ir: List[ArticleIR]) -> List[Tuple[str, Dict[str, str], List[ArticleIR]]]:
    grouped: Dict[str, List[ArticleIR]] = {k: [] for k in ORDERED_PARTS}
    for ir in articles_ir:
        cat = ir.category if ir.category in grouped else "deep_analysis"
        grouped[cat].append(ir)
    return [
        (cat, CATEGORY_META[cat], grouped[cat])
        for cat in ORDERED_PARTS
        if grouped[cat]
    ]


def _render_cover_xhtml(date_label: str, total_selected: int, total_words: int, total_source: int, papers_count: int) -> str:
    body = f"""<section class="cover-box" epub:type="cover">
  <p class="cover-kicker">US &amp; Global Quality Press · Deep Reading Compendium</p>
  <h1>{_esc(date_label)} 欧美报刊深度报道与王牌专栏</h1>
  <p class="subtitle">AI-Guided Reflowable EPUB3 Edition</p>
  <p class="meta-line">精选收录 <strong>{total_selected}</strong> 篇（从 {papers_count or '多'} 份大报 {total_source or total_selected} 篇文章中两阶段优选） · 合计约 <strong>{total_words:,}</strong> 英文词 · 预计精读 {max(1, math.ceil(total_words / 220))} 分钟</p>
  <p class="meta-line">每篇文章均附「中文编辑部导读卡片 + 完整重排英文正文」，支持电纸书及手机端自适应字号与暗黑模式。</p>
</section>"""
    return _xhtml_doc(f"{date_label} 欧美报刊深度报道与专栏", body, lang="zh-CN")


def _render_overview_xhtml(
    date_label: str,
    groups: List[Tuple[str, Dict[str, str], List[ArticleIR]]],
    art_href_map: Dict[str, str],
) -> str:
    sections: List[str] = [
        f"<h1>{_esc(date_label)} 本期精读总览</h1>",
        "<p class=\"meta-line\">按体裁分三卷编排，点击篇目即可直达中文导读卡与完整原文。</p>",
    ]
    for cat, meta, items in groups:
        sections.append(f"<h2>{_esc(meta['part_title'])}（{len(items)} 篇）</h2>")
        sections.append('<ul class="toc-list">')
        for ir in items:
            href = art_href_map[ir.article_id]
            min_read = _estimate_read_minutes(ir.word_count)
            zh_line = f"<strong>{_esc(ir.title_zh)}</strong><br/>" if ir.title_zh else ""
            pages_str = ",".join(str(p) for p in ir.source_pages)
            cont_badge = f" · {_esc(ir.continuity_note)}" if ir.continuity_note else ""
            sections.append(
                "<li>"
                f'<a href="{_esc(href)}">{zh_line}<span>{_esc(ir.title)}</span></a><br/>'
                f'<span class="meta-line">[{_esc(ir.newspaper_zh)}] {_esc(ir.section)} · P.{_esc(pages_str)} · ~{ir.word_count} words · ~{min_read} min{cont_badge}</span>'
                "</li>"
            )
        sections.append("</ul>")
    return _xhtml_doc("本期精读总览", "\n".join(sections), lang="zh-CN")


def _render_part_xhtml(
    meta: Dict[str, str],
    items: List[ArticleIR],
    art_href_map: Dict[str, str],
) -> str:
    li_rows: List[str] = []
    for ir in items:
        href = art_href_map[ir.article_id]
        label = f"{ir.title_zh} — {ir.title}" if ir.title_zh else ir.title
        li_rows.append(
            f'<li><a href="{_esc(href)}">{_esc(label)}</a> '
            f'<span class="meta-line">({_esc(ir.code)} · ~{ir.word_count}w)</span></li>'
        )
    body = (
        '<section class="part-banner">\n'
        f'  <span class="part-tag">{_esc(meta["zh"])}</span>\n'
        f'  <h1>{_esc(meta["part_title"])}</h1>\n'
        f'  <p class="subtitle">{_esc(meta["part_subtitle"])}</p>\n'
        '</section>\n'
        '<ul class="toc-list">\n'
        + "\n".join(li_rows)
        + "\n</ul>\n"
        '<p class="nav-footer"><a href="overview.xhtml">← 返回本期总览</a></p>'
    )
    return _xhtml_doc(meta["part_title"], body, lang="zh-CN")


def _render_article_xhtml(ir: ArticleIR, part_href: str) -> str:
    validate_article_ir(ir)
    meta = CATEGORY_META.get(ir.category, CATEGORY_META["deep_analysis"])
    pages_str = ",".join(str(p) for p in ir.source_pages)
    min_read = _estimate_read_minutes(ir.word_count)

    guide_parts: List[str] = [
        f'<div class="guide-title">{_esc(ir.title_zh or ir.title)}</div>'
    ]
    if ir.overview_zh:
        guide_parts.append(f"<p>{_esc(ir.overview_zh)}</p>")
    if ir.key_points_zh:
        items_html = "".join(f"<li>{_esc(kp)}</li>" for kp in ir.key_points_zh)
        guide_parts.append(f"<ul>{items_html}</ul>")
    if ir.why_read_zh:
        guide_parts.append(f"<p><em>精读看点：{_esc(ir.why_read_zh)}</em></p>")
    if ir.continuity_note:
        guide_parts.append(f'<p class="continuity-badge">🔗 {_esc(ir.continuity_note)}</p>')
    guide_parts.append(
        f'<p class="meta-line">{_esc(ir.newspaper_zh)} ({_esc(ir.code)}) · {_esc(meta["zh"])} · '
        f'{_esc(ir.section)} · 原报 P.{_esc(pages_str)} · ~{ir.word_count} words · ~{min_read} min</p>'
    )
    guide_html = '<aside class="guide-card">\n  ' + "\n  ".join(guide_parts) + "\n</aside>"

    header_parts: List[str] = [
        f'<span class="part-tag">{_esc(ir.newspaper_en)} · {_esc(ir.section)}</span>',
        f"<h1>{_esc(ir.title)}</h1>",
    ]
    if ir.subtitle and ir.subtitle != ir.byline:
        header_parts.append(f'<p class="subtitle">{_esc(ir.subtitle)}</p>')
    if ir.byline:
        header_parts.append(f'<p class="byline">{_esc(ir.byline)}</p>')
    header_html = "<header>\n  " + "\n  ".join(header_parts) + "\n</header>"

    fig_html_parts: List[str] = []
    for fig in ir.figures:
        alt = _esc(fig.alt or ir.title)
        cap_html = f"<figcaption>{_esc(fig.caption)}</figcaption>" if fig.caption else ""
        fig_html_parts.append(
            f'<figure class="article-figure"><img src="../{_esc(fig.rel_path)}" alt="{alt}"/>{cap_html}</figure>'
        )

    body_parts: List[str] = []
    for blk in ir.blocks:
        dir_attr = f' dir="{blk.direction}"' if blk.direction != "ltr" else ""
        if blk.kind == "subheading":
            body_parts.append(f"<h2{dir_attr}>{_esc(blk.text)}</h2>")
        elif blk.kind == "quote":
            body_parts.append(f"<blockquote{dir_attr}><p>{_esc(blk.text)}</p></blockquote>")
        elif blk.kind == "list":
            body_parts.append(f"<ul><li{dir_attr}>{_esc(blk.text)}</li></ul>")
        elif blk.kind == "page_marker":
            body_parts.append(f'<p class="meta-line">{_esc(blk.text)}</p>')
        else:
            body_parts.append(f"<p{dir_attr}>{_esc(blk.text)}</p>")

    if not body_parts:
        body_parts.append("<p><em>[Full body text unavailable in source extract; see original clipping page.]</em></p>")

    footer_html = (
        '<div class="nav-footer">'
        '<a href="overview.xhtml">← 返回本期总览</a> · '
        f'<a href="{_esc(part_href)}">返回本卷目录</a>'
        "</div>"
    )

    full_body = "\n".join([guide_html, header_html, *fig_html_parts, *body_parts, footer_html])
    return _xhtml_doc(ir.title, full_body, lang="en")


def _render_nav_xhtml(
    date_label: str,
    groups: List[Tuple[str, Dict[str, str], List[ArticleIR]]],
    art_href_map: Dict[str, str],
) -> str:
    part_lis: List[str] = [
        '<li><a href="text/cover.xhtml">封面 · Cover</a></li>',
        '<li><a href="text/overview.xhtml">本期精读总览 · Overview</a></li>',
    ]
    for cat, meta, items in groups:
        part_href = f"text/{meta['part_id']}.xhtml"
        sub_lis: List[str] = []
        for ir in items:
            lbl = ir.title_zh or ir.title
            sub_lis.append(f'<li><a href="text/{_esc(art_href_map[ir.article_id])}">[{_esc(ir.code)}] {_esc(lbl)}</a></li>')
        part_lis.append(
            f'<li><a href="{_esc(part_href)}">{_esc(meta["part_title"])}</a>\n'
            f'  <ol>\n    ' + "\n    ".join(sub_lis) + "\n  </ol>\n</li>"
        )
    body = (
        '<nav epub:type="toc" id="toc">\n'
        f'  <h1>{_esc(date_label)} 深度报道与专栏</h1>\n'
        "  <ol>\n    "
        + "\n    ".join(part_lis)
        + "\n  </ol>\n</nav>"
    )
    return _xhtml_doc("目录", body, lang="zh-CN", css_href="styles/book.css")


def _render_ncx(
    book_uuid: str,
    date_label: str,
    groups: List[Tuple[str, Dict[str, str], List[ArticleIR]]],
    art_href_map: Dict[str, str],
) -> str:
    play_order = 1
    nav_points: List[str] = []

    def _np(nid: str, title: str, src: str, children: str = "") -> str:
        nonlocal play_order
        po = play_order
        play_order += 1
        return (
            f'  <navPoint id="{_esc(nid)}" playOrder="{po}">\n'
            f"    <navLabel><text>{_esc(title)}</text></navLabel>\n"
            f'    <content src="{_esc(src)}"/>\n'
            f"{children}"
            "  </navPoint>"
        )

    nav_points.append(_np("np-cover", "封面", "text/cover.xhtml"))
    nav_points.append(_np("np-overview", "本期精读总览", "text/overview.xhtml"))
    for cat, meta, items in groups:
        part_id = meta["part_id"]
        sub_xml: List[str] = []
        for idx, ir in enumerate(items, 1):
            sub_xml.append(
                _np(f"np-{part_id}-{idx}", f"[{ir.code}] {ir.title_zh or ir.title}", f"text/{art_href_map[ir.article_id]}")
            )
        nav_points.append(_np(f"np-{part_id}", meta["part_title"], f"text/{part_id}.xhtml", "\n".join(sub_xml) + "\n"))

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
        "<head>\n"
        f'  <meta name="dtb:uid" content="urn:uuid:{_esc(book_uuid)}"/>\n'
        '  <meta name="dtb:depth" content="2"/>\n'
        '  <meta name="dtb:totalPageCount" content="0"/>\n'
        '  <meta name="dtb:maxPageNumber" content="0"/>\n'
        "</head>\n"
        f"<docTitle><text>{_esc(date_label)} 欧美报刊深度报道与专栏</text></docTitle>\n"
        "<navMap>\n"
        + "\n".join(nav_points)
        + "\n</navMap>\n"
        "</ncx>\n"
    )


def _render_opf(
    book_uuid: str,
    date_label: str,
    manifest_items: List[Tuple[str, str, str, Optional[str]]],
    spine_ids: List[str],
) -> str:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    m_lines = []
    for mid, href, mtype, props in manifest_items:
        p_attr = f' properties="{_esc(props)}"' if props else ""
        m_lines.append(f'    <item id="{_esc(mid)}" href="{_esc(href)}" media-type="{_esc(mtype)}"{p_attr}/>')
    s_lines = [f'    <itemref idref="{_esc(sid)}"/>' for sid in spine_ids]

    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id" xml:lang="zh-CN">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="pub-id">urn:uuid:{_esc(book_uuid)}</dc:identifier>\n'
        f"    <dc:title>{_esc(date_label)} 欧美报刊深度报道与王牌专栏</dc:title>\n"
        "    <dc:language>zh-CN</dc:language>\n"
        "    <dc:language>en</dc:language>\n"
        "    <dc:creator>Antigravity News Editorial</dc:creator>\n"
        f'    <meta property="dcterms:modified">{now_iso}</meta>\n'
        "  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(m_lines)
        + "\n  </manifest>\n"
        '  <spine toc="ncx">\n'
        + "\n".join(s_lines)
        + "\n  </spine>\n"
        "</package>\n"
    )


def validate_epub(epub_path: Path) -> Dict[str, Any]:
    """Validate EPUB 3.3 zip container structure, XML well-formedness, local links & privacy."""
    epub_path = Path(epub_path)
    errors: List[str] = []
    xml_checked = 0
    leaks: List[str] = []

    with zipfile.ZipFile(epub_path, "r") as zf:
        names = zf.namelist()
        if not names or names[0] != "mimetype":
            errors.append("first zip entry must be 'mimetype'")
        else:
            info = zf.getinfo("mimetype")
            if info.compress_type != zipfile.ZIP_STORED:
                errors.append("mimetype must use ZIP_STORED (uncompressed)")
            if zf.read("mimetype") != b"application/epub+zip":
                errors.append("mimetype content mismatch")

        name_set = set(names)
        for name in names:
            if name.endswith((".xml", ".xhtml", ".opf", ".ncx")):
                raw = zf.read(name).decode("utf-8")
                if _PATH_LEAK_RE.search(raw):
                    leaks.append(name)
                try:
                    root = ET.fromstring(raw)
                    xml_checked += 1
                except ET.ParseError as exc:
                    errors.append(f"XML parse error in {name}: {exc}")
                    continue

                # Check local href/src resolution relative to file directory
                base_dir = posixpath.dirname(name)
                for elem in root.iter():
                    for attr in ("href", "src"):
                        target = elem.attrib.get(attr)
                        if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                            continue
                        target_clean = target.split("#", 1)[0]
                        if not target_clean:
                            continue
                        resolved = posixpath.normpath(posixpath.join(base_dir, target_clean))
                        if resolved not in name_set:
                            errors.append(f"Broken link in {name}: {target} -> {resolved}")

    if leaks:
        errors.append(f"Local path leak found in: {', '.join(leaks)}")

    return {
        "valid": len(errors) == 0,
        "xml_files_checked": xml_checked,
        "errors": errors,
        "size_bytes": epub_path.stat().st_size,
    }


def build_deep_reading_epub(
    articles_ir: List[ArticleIR],
    date_label: str,
    out_epub: Path,
    img_root_dir: Optional[Path] = None,
    total_source_articles: int = 0,
    source_papers_count: int = 0,
) -> Dict[str, Any]:
    """Assemble and validate an EPUB 3.3 deep-reading compendium from ArticleIR objects."""
    if not articles_ir:
        raise ValueError("Cannot build EPUB from empty articles_ir list")

    out_epub = Path(out_epub)
    out_epub.parent.mkdir(parents=True, exist_ok=True)
    book_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"multicolumn-pdf-to-epub/deep-epub/{date_label}"))
    groups = _group_by_part(articles_ir)

    art_href_map: Dict[str, str] = {}
    ordered_items: List[Tuple[ArticleIR, str]] = []
    art_num = 0
    for _, meta, items in groups:
        part_href = f"{meta['part_id']}.xhtml"
        for ir in items:
            art_num += 1
            href = f"art_{art_num:03d}.xhtml"
            art_href_map[ir.article_id] = href
            ordered_items.append((ir, part_href))

    total_words = sum(max(0, ir.word_count) for ir in articles_ir)
    manifest_items: List[Tuple[str, str, str, Optional[str]]] = [
        ("nav", "nav.xhtml", "application/xhtml+xml", "nav"),
        ("ncx", "toc.ncx", "application/x-dtbncx+xml", None),
        ("css", "styles/book.css", "text/css", None),
        ("cover", "text/cover.xhtml", "application/xhtml+xml", None),
        ("overview", "text/overview.xhtml", "application/xhtml+xml", None),
    ]
    spine_ids: List[str] = ["cover", "overview"]

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    ).encode("utf-8")

    files_to_write: List[Tuple[str, bytes]] = [
        ("META-INF/container.xml", container_xml),
        ("OEBPS/styles/book.css", BOOK_CSS.encode("utf-8")),
        (
            "OEBPS/text/cover.xhtml",
            _render_cover_xhtml(
                date_label,
                total_selected=len(articles_ir),
                total_words=total_words,
                total_source=total_source_articles,
                papers_count=source_papers_count,
            ).encode("utf-8"),
        ),
        ("OEBPS/text/overview.xhtml", _render_overview_xhtml(date_label, groups, art_href_map).encode("utf-8")),
        ("OEBPS/nav.xhtml", _render_nav_xhtml(date_label, groups, art_href_map).encode("utf-8")),
        ("OEBPS/toc.ncx", _render_ncx(book_uuid, date_label, groups, art_href_map).encode("utf-8")),
    ]

    for _, meta, items in groups:
        pid = meta["part_id"]
        phref = f"text/{pid}.xhtml"
        manifest_items.append((pid, phref, "application/xhtml+xml", None))
        spine_ids.append(pid)
        files_to_write.append((f"OEBPS/{phref}", _render_part_xhtml(meta, items, art_href_map).encode("utf-8")))

    seen_imgs: set[str] = set()
    img_count = 0
    for idx, (ir, part_href) in enumerate(ordered_items, 1):
        ahref = f"text/{art_href_map[ir.article_id]}"
        aid_xml = f"art_{idx:03d}"
        manifest_items.append((aid_xml, ahref, "application/xhtml+xml", None))
        spine_ids.append(aid_xml)

        # Keep only figures whose image files exist on disk so XML link validation never breaks
        valid_figs = []
        if img_root_dir is not None:
            for fig in ir.figures:
                img_file = img_root_dir / Path(fig.rel_path).name
                if img_file.is_file():
                    valid_figs.append(fig)
                    if fig.rel_path not in seen_imgs:
                        seen_imgs.add(fig.rel_path)
                        img_count += 1
                        manifest_items.append((f"img_{img_count:03d}", fig.rel_path, "image/jpeg", None))
                        files_to_write.append((f"OEBPS/{fig.rel_path}", img_file.read_bytes()))
        ir.figures = valid_figs
        files_to_write.append((f"OEBPS/{ahref}", _render_article_xhtml(ir, part_href).encode("utf-8")))

    opf_xml = _render_opf(book_uuid, date_label, manifest_items, spine_ids)
    files_to_write.append(("OEBPS/content.opf", opf_xml.encode("utf-8")))

    tmp_epub = out_epub.with_suffix(".epub.tmp")
    with zipfile.ZipFile(tmp_epub, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        for arc_name, payload in files_to_write:
            zf.writestr(arc_name, payload, compress_type=zipfile.ZIP_DEFLATED)
    tmp_epub.replace(out_epub)

    validation = validate_epub(out_epub)
    if not validation["valid"]:
        raise RuntimeError(f"Generated EPUB failed validation: {validation['errors']}")

    return {
        "output_epub": str(out_epub),
        "articles_count": len(articles_ir),
        "total_words": total_words,
        "figures_count": img_count,
        "parts_count": len(groups),
        "validation": validation,
    }


def build_deep_reading_markdown(
    articles_ir: List[ArticleIR],
    date_label: str,
    epub_filename: str,
    stats: Optional[Dict[str, Any]] = None,
) -> str:
    """Build an Obsidian-native companion Markdown note with Chinese Callout guides & full English text."""
    groups = _group_by_part(articles_ir)
    total_words = sum(max(0, ir.word_count) for ir in articles_ir)
    total_figs = sum(len(ir.figures) for ir in articles_ir)
    stats = stats or {}

    lines: List[str] = [
        "---",
        f"tags: [外刊精选, 外刊精读, 深度报道, EPUB合集, US_Newspapers, {date_label}]",
        f"batch: {date_label}",
        f"epub: {epub_filename}",
        f"deep_articles: {len(articles_ir)}",
        f"total_words: {total_words}",
        "---",
        "",
        f"# 📖 {date_label} 欧美报刊深度报道与王牌专栏精读合集",
        "",
        f"- **配套电子书**：[[{epub_filename}]]（EPUB 3.3 自适应排版，含中文导读卡、完整英文正文与 `{total_figs}` 张裁剪配图）",
        f"- **精选规模**：共 **{len(articles_ir)}** 篇深度特稿/专栏/解析 · 合计 ~`{total_words:,}` 英文词（从 `{stats.get('total_input_articles', len(articles_ir))}` 篇原始报道两阶段优选）",
        f"- **辅助引擎**：Local Search 专题连续性校验 + UACH 本地 `d1` 语义辅助分类",
        "",
        "## 📑 快速目录",
        "",
    ]

    for _, meta, items in groups:
        lines.append(f"- **{sanitize_text(meta['part_title'])}**（{len(items)} 篇）")
        for ir in items:
            lbl = sanitize_text(ir.title_zh or ir.title)
            lines.append(f"  - `[{ir.code}]` {lbl} — *{sanitize_text(ir.title)}* (`~{ir.word_count}w`)")
    lines.append("")

    for _, meta, items in groups:
        lines.append(f"## {sanitize_text(meta['part_title'])}")
        lines.append("")
        for ir in items:
            pages_str = ",".join(str(p) for p in ir.source_pages)
            min_read = _estimate_read_minutes(ir.word_count)
            lines.append(f"### [{ir.code}] {sanitize_text(ir.title_zh or ir.title)}")
            lines.append("")
            lines.append(f"> [!summary] 导读卡片 · {sanitize_text(ir.newspaper_zh)} ({ir.section} · P.{pages_str} · ~{ir.word_count}词 · ~{min_read}分钟)")
            if ir.overview_zh:
                lines.append(f"> **核心导读**：{sanitize_text(ir.overview_zh)}")
            for kp in ir.key_points_zh:
                lines.append(f"> - {sanitize_text(kp)}")
            if ir.why_read_zh:
                lines.append(f"> - **精读看点**：{sanitize_text(ir.why_read_zh)}")
            if ir.continuity_note:
                lines.append(f"> - **专题延续**：{sanitize_text(ir.continuity_note)}")
            lines.append("")
            lines.append(f"#### {sanitize_text(ir.title)}")
            if ir.subtitle and ir.subtitle != ir.byline:
                lines.append(f"*{sanitize_text(ir.subtitle)}*")
            if ir.byline:
                lines.append(f"`{sanitize_text(ir.byline)}`")
            lines.append("")
            for blk in ir.blocks:
                if blk.kind == "subheading":
                    lines.append(f"**{sanitize_text(blk.text)}**")
                elif blk.kind == "quote":
                    lines.append(f"> {sanitize_text(blk.text)}")
                elif blk.kind == "list":
                    lines.append(f"- {sanitize_text(blk.text)}")
                else:
                    lines.append(sanitize_text(blk.text))
                lines.append("")

    return "\n".join(lines).rstrip() + "\n"

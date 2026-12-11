"""
Obsidian Vault & Local Delivery Module for US Newspaper Clippings.

Delivers lossless PDF clippings, companion Markdown reports, article index JSONs,
and Markdown notes to a user-configured Obsidian Vault (`OBSIDIAN_VAULT_DIR`)
and maintains the `外刊精选` symlink and index MOCs.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Optional

import os as _os
DEFAULT_VAULT_BASE = Path(_os.environ.get("OBSIDIAN_VAULT_DIR", "./output/vault"))


def _update_series_index(
    real_p: Path,
    date_label: str,
    stats_line: str = "",
) -> None:
    """Insert or update the latest batch card in 00_全美主流报刊总览.md and 00_外刊精读总目录.md."""
    index_md = real_p / "US_Newspapers" / "00_全美主流报刊总览.md"
    batch_marker = f"### 📦 批次：`{date_label}`"
    extra = f"\n- **本期概览**：{stats_line}" if stats_line else ""
    entry = f"""### 📦 批次：`{date_label}` (最新)
- **归档路径**：`外刊精读/US_Newspapers/{date_label}/`（或 `外刊精选/US_Newspapers/{date_label}/`）
- **无损剪报原件**：`{date_label}剪报.pdf`
- **文章导读笔记**：[[外刊精读/US_Newspapers/{date_label}/study_clipping_{date_label}.md|study_clipping_{date_label}]]{extra}

"""
    if index_md.is_file():
        content = index_md.read_text(encoding="utf-8")
        if batch_marker not in content:
            # Remove "(最新)" badge from prior latest entries when adding a new batch
            content = content.replace(" (最新)", "")
            pos = content.find("### 📦 批次：")
            if pos != -1:
                new_content = content[:pos] + entry + content[pos:]
            else:
                new_content = content + "\n\n" + entry
            index_md.write_text(new_content, encoding="utf-8")

    # Also keep master index 00_外刊精读总目录.md updated with latest US Newspaper link if present
    master_md = real_p / "00_外刊精读总目录.md"
    if master_md.is_file():
        m_content = master_md.read_text(encoding="utf-8")
        link_token = f"study_clipping_{date_label}"
        if link_token not in m_content:
            addition = f"- 📰 **{date_label} 欧美大报剪报**：[[外刊精读/US_Newspapers/{date_label}/study_clipping_{date_label}.md|{date_label} 剪报导读]] (`{date_label}剪报.pdf`)"
            marker = "## 📦 最新批次"
            if marker in m_content:
                idx = m_content.find(marker) + len(marker)
                next_nl = m_content.find("\n", idx)
                insert_at = next_nl + 1 if next_nl != -1 else len(m_content)
                m_content = m_content[:insert_at] + addition + "\n" + m_content[insert_at:]
            else:
                m_content = m_content.rstrip() + f"\n\n{marker}\n{addition}\n"
            master_md.write_text(m_content, encoding="utf-8")


def _should_skip_tmp_delivery(
    paths: list[str],
    vault_base: Optional[Path],
    force_deliver: bool,
) -> bool:
    if vault_base is not None or force_deliver:
        return False
    return any(
        marker in p
        for p in paths
        for marker in ("/tmp/", "/private/tmp/", "/var/folders/", "tmp_editorial_dev")
    )


def _ensure_vault_base(vault_base: Optional[Path]) -> Optional[Path]:
    base = vault_base or DEFAULT_VAULT_BASE
    if not base.exists():
        return None
    real_p = base / "外刊精读"
    symlink_p = base / "外刊精选"
    real_p.mkdir(parents=True, exist_ok=True)
    if not symlink_p.exists():
        try:
            symlink_p.symlink_to("外刊精读")
        except Exception:
            pass
    return real_p


def _copy_matching_assets(src_dir: Path, dst_dir: Path, patterns: tuple[str, ...]) -> None:
    for pattern in patterns:
        for item in src_dir.glob(pattern):
            if not item.is_file():
                continue
            dst_item = dst_dir / item.name
            if dst_item.resolve() != item.resolve():
                shutil.copy2(item, dst_item)


def deliver_to_obsidian_vault(
    target_dir: Path,
    date_label: str,
    pdf_path_str: str,
    out_p: Path,
    full_md_text: str,
    vault_base: Optional[Path] = None,
    stats_line: str = "",
    force_deliver: bool = False,
) -> Optional[Path]:
    """Permanent automated delivery of lossless newspaper clipping assets to local Obsidian vault."""
    check_paths = [str(target_dir), str(out_p), str(pdf_path_str or "")]
    if _should_skip_tmp_delivery(check_paths, vault_base, force_deliver):
        return None

    real_p = _ensure_vault_base(vault_base)
    if real_p is None:
        return None

    dst_dir = real_p / "US_Newspapers" / date_label
    dst_dir.mkdir(parents=True, exist_ok=True)

    # 1. Deliver Lossless PDF
    pdf_file = Path(pdf_path_str) if pdf_path_str and Path(pdf_path_str).is_file() else (target_dir / f"{date_label}剪报.pdf")
    if pdf_file.is_file():
        dst_pdf = dst_dir / pdf_file.name
        if dst_pdf.resolve() != pdf_file.resolve():
            shutil.copy2(pdf_file, dst_pdf)

    # 2. Deliver Articles Index, Editorial JSON, Deep Selection, Deep MD & EPUBs
    _copy_matching_assets(
        target_dir,
        dst_dir,
        ("articles_index_*.json", "editorial_*.json", "deep_selection_*.json", "deep_reading_*.md", "*.epub", "*.png"),
    )

    # 4. Deliver Sanitized Companion Markdown & README
    sanitized_txt = re.sub(r"file://[^\s\)]+/", "", full_md_text)
    sanitized_txt = re.sub(r"(?:/" + r"Volumes/|/" + r"Users/)[^\s\)>]+", "[local-path-redacted]", sanitized_txt)
    if not sanitized_txt.startswith("---"):
        header = f"---\ntags: [外刊精选, 外刊精读, 报刊剪报, US_Newspapers, {date_label}]\nbatch: {date_label}\n---\n\n"
        sanitized_txt = header + sanitized_txt
    elif "tags:" in sanitized_txt and "外刊精选" not in sanitized_txt:
        sanitized_txt = re.sub(r"(tags: \[.*?\])", r"\1, 外刊精选", sanitized_txt)

    dst_md = dst_dir / f"study_clipping_{date_label}.md"
    dst_md.write_text(sanitized_txt, encoding="utf-8")
    (dst_dir / "README.md").write_text(sanitized_txt, encoding="utf-8")

    # 5. Link in US_Newspapers Series Index & Master Index
    _update_series_index(real_p, date_label, stats_line=stats_line)
    return dst_dir


def deliver_deep_epub_to_obsidian(
    work_dir: Path,
    date_label: str,
    epub_path: Path,
    md_path: Path,
    selection_json: Optional[Path] = None,
    stats_line: str = "",
    vault_base: Optional[Path] = None,
    force_deliver: bool = False,
) -> Optional[Path]:
    """Deliver curated deep-reading EPUB3, Markdown, and selection metadata into Obsidian Vault."""
    check_paths = [str(work_dir), str(epub_path), str(md_path)]
    if _should_skip_tmp_delivery(check_paths, vault_base, force_deliver):
        return None

    real_p = _ensure_vault_base(vault_base)
    if real_p is None:
        return None

    dst_dir = real_p / "US_Newspapers" / date_label
    dst_dir.mkdir(parents=True, exist_ok=True)

    for src in (epub_path, md_path, selection_json):
        if src and Path(src).is_file():
            dst = dst_dir / Path(src).name
            if dst.resolve() != Path(src).resolve():
                shutil.copy2(src, dst)

    index_md = real_p / "US_Newspapers" / "00_全美主流报刊总览.md"
    epub_line = (
        f"- **深度精读合集（EPUB + MD）**：[[外刊精读/US_Newspapers/{date_label}/{Path(md_path).name}|{Path(md_path).stem}]]"
        f" · `{Path(epub_path).name}`"
        + (f"（{stats_line}）" if stats_line else "")
    )
    if index_md.is_file():
        content = index_md.read_text(encoding="utf-8")
        batch_marker = f"### 📦 批次：`{date_label}`"
        md_name = Path(md_path).name
        if md_name in content:
            existing_line_re = re.compile(rf"^- \*\*深度精读合集（EPUB \+ MD）\*\*：.*{re.escape(md_name)}.*$", re.M)
            if existing_line_re.search(content):
                content = existing_line_re.sub(epub_line, content, count=1)
                index_md.write_text(content, encoding="utf-8")
        else:
            if batch_marker in content:
                pos = content.find(batch_marker)
                next_batch = content.find("\n### 📦 批次：", pos + len(batch_marker))
                insert_at = next_batch if next_batch != -1 else len(content)
                block = content[pos:insert_at].rstrip() + "\n" + epub_line + "\n\n"
                content = content[:pos] + block + content[insert_at:].lstrip("\n")
            else:
                content = content.replace(" (最新)", "")
                deep_card = (
                    f"### 📦 批次：`{date_label}` (最新)\n"
                    f"- **归档路径**：`外刊精读/US_Newspapers/{date_label}/`（或 `外刊精选/US_Newspapers/{date_label}/`）\n"
                    f"- **交付模式**：纯深度精读（EPUB 3.3 + Obsidian Markdown）\n"
                    f"{epub_line}\n\n"
                )
                pos = content.find("### 📦 批次：")
                if pos != -1:
                    content = content[:pos] + deep_card + content[pos:]
                else:
                    content = content.rstrip() + "\n\n" + deep_card
            index_md.write_text(content, encoding="utf-8")

    master_md = real_p / "00_外刊精读总目录.md"
    if master_md.is_file():
        m_content = master_md.read_text(encoding="utf-8")
        md_name = Path(md_path).name
        epub_name = Path(epub_path).name
        if md_name not in m_content:
            deep_snippet = f" · [[外刊精读/US_Newspapers/{date_label}/{md_name}|深度精读]] (`{epub_name}`)"
            clip_line_re = re.compile(rf"^(.*study_clipping_{re.escape(date_label)}.*)$", re.M)
            if clip_line_re.search(m_content):
                m_content = clip_line_re.sub(rf"\1{deep_snippet}", m_content, count=1)
            else:
                addition = f"- 📖 **{date_label} 深度精读合集**：[[外刊精读/US_Newspapers/{date_label}/{md_name}|深度精读]] (`{epub_name}`)"
                marker = "## 📦 最新批次"
                if marker in m_content:
                    idx = m_content.find(marker) + len(marker)
                    next_nl = m_content.find("\n", idx)
                    insert_at = next_nl + 1 if next_nl != -1 else len(m_content)
                    m_content = m_content[:insert_at] + addition + "\n" + m_content[insert_at:]
                else:
                    m_content = m_content.rstrip() + f"\n\n{marker}\n{addition}\n"
            master_md.write_text(m_content, encoding="utf-8")

    return dst_dir


def build_editorial_markdown_digest(
    date_label: str,
    pdf_result: Dict[str, Any],
    editorial_pkg: Dict[str, Any],
    page_plans: List[Dict[str, Any]],
) -> str:
    """
    Build the rich companion Markdown note (`study_clipping_<date>.md` & `README.md`)
    containing 今日要闻 Top 10, dynamic paper profiles, interactive PDF jump references,
    and per-paper Chinese article overviews.
    """
    stats = editorial_pkg.get("stats", {})
    top_stories = editorial_pkg.get("top_stories", [])
    dynamic_profiles = editorial_pkg.get("dynamic_profiles", [])
    per_paper_display = editorial_pkg.get("per_paper_display", {})
    num_front = int(pdf_result.get("front_matter_pages", 0))
    total_body = int(pdf_result.get("body_original_pages", 0))
    total_pages = int(pdf_result.get("total_pages", num_front + total_body))
    manifest_lookup = {
        (m.get("code"), int(m.get("source_pdf_page", 0))): int(m.get("output_page", 1))
        for m in pdf_result.get("manifest_pages", [])
    }

    lines = [
        f"---",
        f"tags: [外刊精选, 外刊精读, 报刊剪报, US_Newspapers, {date_label}]",
        f"batch: {date_label}",
        f"papers: {len(page_plans)}",
        f"body_pages: {total_body}",
        f"articles: {stats.get('total_articles', 0)}",
        f"---",
        "",
        f"# 📰 {date_label} 欧美主流报刊无损剪报 · 今日要闻与深度导读",
        "",
        f"- **无损剪报 PDF**：`{date_label}剪报.pdf`（共 **{total_pages}** 页：开篇导读 `{num_front}` 页 + 原始无损正文 `{total_body}` 页）",
        f"- **收录规模**：`{len(page_plans)}` 份主流报刊 · `{stats.get('total_articles', 0)}` 篇质检文章",
        f"- **阅读说明**：PDF 内所有标题卡片、Top 10 要闻胶囊与文章表格均支持 `/XYZ` 精准坐标跳转；正文原报右上角附非破坏性 `<< Return Index` 返回锚点。",
        "",
        "## 🔥 今日要闻 Top 10（跨报共现聚合）",
        "",
    ]

    for st in top_stories:
        cov = st.get("coverage_count", 1)
        papers_str = " · ".join(
            f"`{p['code']} 原P.{p['source_pdf_page']} → 剪报P.{manifest_lookup.get((p['code'], int(p['source_pdf_page'])), '?')}`"
            for p in st.get("papers", [])[:5]
        )
        lines.append(f"### #{st.get('rank', 1):02d} [{cov}报联动] {st.get('headline_zh', '')}")
        lines.append(f"- **英文原题**：*{st.get('headline_en', '')}*")
        lines.append(f"- **核心摘要**：{st.get('summary_zh', '')}")
        if st.get("why_read_zh"):
            lines.append(f"- **精读价值**：{st['why_read_zh']}")
        lines.append(f"- **原报覆盖**：{papers_str}")
        lines.append("")

    lines.extend(["## 🏛️ 各报动态画像与今日王牌看点", ""])
    for dp in dynamic_profiles:
        code = dp["code"]
        raw_strengths = dp.get("strengths", "")
        strengths = raw_strengths if isinstance(raw_strengths, str) else "；".join(str(x) for x in list(raw_strengths or [])[:3])
        flag_str = "、".join(
            f"{fc['zh']}(P.{','.join(str(p) for p in fc.get('pages', []))})"
            for fc in dp.get("active_flagships", [])[:3]
        ) or "综合新闻与深度评论"
        a1_str = " / ".join(a.get("title_zh", "") for a in dp.get("a1_focus", [])[:2]) or "见头版"
        lines.extend([
            f"### {dp['newspaper_zh']} (`{code}` · 难度 {dp.get('difficulty', 'B2')})",
            f"- **媒体专长**：{strengths}",
            f"- **今日版面**：入选 `{dp['kept_pages']}/{dp['total_pages']}` 页 · 精选 `{dp['article_count']}` 篇（合计 ~`{dp['total_words']:,}` 词）",
            f"- **王牌栏目**：{flag_str}",
            f"- **头版关注**：{a1_str}",
            "",
        ])

    lines.extend(["## 📑 分报单篇文章精编导读目录", ""])
    for plan in page_plans:
        code = plan["code"]
        pdisp = per_paper_display.get(code, {})
        cards = pdisp.get("display_cards", [])
        overflow = pdisp.get("overflow_articles", [])
        if not cards and not overflow:
            continue
        lines.append(f"### {plan.get('zh', code)} (`{code}` — {len(cards)} 篇精编 + {len(overflow)} 篇速查)")
        lines.append("")
        for idx_c, art in enumerate(cards, 1):
            src_p = int(art.get("source_pdf_page", 1))
            out_p = manifest_lookup.get((code, src_p), "?")
            t_zh = art.get("title_zh") or ""
            title_head = f"**{t_zh}** (`{art.get('title', '')}`)" if t_zh else f"**{art.get('title', '')}**"
            lines.append(f"{idx_c}. {title_head} — 原报 P.{src_p} / 剪报 P.{out_p} · ~{art.get('word_count', 0)} 词")
            if art.get("overview_zh"):
                lines.append(f"   - {art['overview_zh']}")
        if overflow:
            lines.append("")
            lines.append("| 原报页 | 剪报页 | 文章标题 | 词数 |")
            lines.append("| :--- | :--- | :--- | ---: |")
            for oart in overflow:
                sp = int(oart.get("source_pdf_page", 1))
                op = manifest_lookup.get((code, sp), "?")
                lbl = (oart.get("title_zh") or oart.get("title") or "").replace("|", "/")
                lines.append(f"| P.{sp} | P.{op} | {lbl} | {oart.get('word_count', 0)} |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


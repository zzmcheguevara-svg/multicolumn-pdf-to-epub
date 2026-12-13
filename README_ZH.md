# Multi-Column PDF to EPUB（多栏印刷 PDF 零缺陷重排与知识策展引擎）

> **面向复杂多栏报刊、双栏学术期刊与历史印刷档案的本地优先、忠实度门禁重排引擎：输出合规 EPUB 3.3（墨水屏/手机精读）与 Obsidian 结构化精读笔记。**

[English README](./README.md) · [技术架构](./docs/ARCHITECTURE.md) · [可移植 Agent Skill](./skills/multicolumn-pdf-to-epub/SKILL.md) · [学术推广与持续资助方案](./docs/PROMOTION_AND_FUNDING.md)

---

## 核心解决的痛点

常规 PDF 转 EPUB 工具与纯 OCR 脚本面对三栏及以上印刷排版时，普遍存在四类致命缺陷：**跨栏串行、软连字符/连字损坏（`fi`/`fl` 断裂）、邻栏快讯与报表污染正文、跨页文章（`A1 -> A14`）断尾**。

**`multicolumn-pdf-to-epub`** 采用**确定性几何边界 + 本地轻量决策 + 强制原文对照精校门禁 + v0.2.0 确定性发布闸门**架构：
1. **双语导读卡片 + 100% 未删减英文原文**：每篇保留完整的中文编辑导读卡片（`title_zh`、`overview_zh`、`key_points_zh`、`why_read_zh`），与其下方 **100% 未删减、逐字忠实的原始英文正文**并存；严禁摘要缩水、严禁截断正文或退化为纯英文输出。
2. **v0.2.0 源文件 SHA-256 绑定与确定性发布门禁**：`strict=True` 校对合入校验源 PDF 的 SHA-256 哈希（`_sha256_file`）与页码一致性，要求 100% `article_id` 与 `raw_text` 对齐，拦截 `input_truncated=True`、`source_verified=False` 及 `[注：原报...]` 等不可信截断批注；随后由 `validate_formal_articles()` 校验去重指纹、断词与完整句尾，并通过 `publish_no_clobber()` 原子硬链接发布，严防覆盖既有成品。
3. **本地优先混合智能与零重型依赖合规交付**：Tier-1 原生矢量字符框聚类优先，纯 Python 标准库生成标准 EPUB 3.3 与 Obsidian Markdown，自动校验 XML 合规性并剥离任何本地宿主路径。

---

## CLI 严格发布流程（v0.2.0 `--strict-release`）

```bash
# 导出待校对批次（自动记录源 PDF SHA-256 与防覆盖校验）
mc-pdf2epub build --dir ./my_pdfs --date 2026-12-10 --papers ALL --export-proofread ./my_pdfs/proofread

# 合入全量校对结果并启用 v0.2.0 严格发布门禁与原子防覆盖发布
mc-pdf2epub build --dir ./my_pdfs --date 2026-12-10 --papers ALL --proofread-dir ./my_pdfs/proofread --strict-release
```

---

## 快速体验（零版权风险合成大报 Demo）

```bash
git clone https://github.com/zzmcheguevara-svg/multicolumn-pdf-to-epub.git
cd multicolumn-pdf-to-epub
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1. 运行全套单元测试
PYTHONPATH=src python3 -B -m unittest discover -s tests -v

# 2. 生成无版权合成三栏报刊 PDF -> 分类 -> 重排 -> 编译 EPUB 3.3 与 Markdown
PYTHONPATH=src python3 -B examples/run_demo.py

# 3. 运行零缺陷学术评测基准
PYTHONPATH=src python3 -B benchmark/evaluate_fidelity.py \
  --md examples/output/deep_reading_demo.md \
  --epub examples/output/demo_deep_reading.epub
```

---

## 学术合规声明（BYOC）

本开源项目严格定位于**通用排版重排工程与学术研究工具**：
- 仓库内**不包含任何受版权保护的第三方报刊/图书、外部频道源或个人敏感配置**；
- 使用者需仅处理自身合法订阅的文献、开放获取学术期刊或公有领域档案。

---

## 学术交流与持续维护支持

- **论文/工具引用**：请直接使用仓库根目录的 [CITATION.cff](./CITATION.cff) 生成 BibTeX 引用；
- **GitHub Sponsors**：配置于 `.github/FUNDING.yml`，用于资助开源版面规则扩展与公开评测集维护；
- **License**：[Apache License 2.0](./LICENSE)。

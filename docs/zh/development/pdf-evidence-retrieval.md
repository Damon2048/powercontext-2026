# 财报 PDF 全文解析与证据页检索

Q4.4（`source-03-pdf-retrieval`）要求从原始 PDF 得到完整物理页，再通过 scoped Memory 返回可精确回查的页级引用。
实现入口是 `powercontext.sources.pdf_pages`；数据流与示例见 [Memory 文档](memory-layer.md#采集-pdf-页级证据)。

## 合同与项目边界

PowerContext 将 Source、投影、Memory 和引用分别建模。PDF 接入沿用这些边界：

| 阶段 | 实现与约束 |
| --- | --- |
| 原始输入 | `PDFDocumentInput` 只接收非空文档 ID 和完整 PDF 字节；全文摘要由原始字节计算 |
| 全页解析 | `parse_pdf_document` 一次返回所有物理页，包括空白页；任一页解析失败则整个调用以 `ValueError` 失败 |
| 来源身份 | `PDFPageInput` 的文档 ID、完整 SHA-256、物理页码共同决定 Source 名称；修订不会覆盖原引用 |
| 标准投影 | `DOCUMENT_ID\nPAGE_TEXT`，metadata 恰好包含三个位置字段；CAPTURED Source 保留完整页输入 |
| 持久化 | Source observation 通过 Runtime ingestion 入库；固定 pipeline 将文本投影写入 Memory |
| 检索 | 仅使用公开 scoped Memory API；排名可离线计算，返回引用必须来自真实持久化条目 |
| 精确读取 | `memory.get` 验证返回引用的修订、条目及条目版本，保留原文档摘要与物理页来源 |

这些约束对应 [Source Definition RFC](../rfcs/1400_source_definition_and_observation_model.md) 和
[Memory RFC](../rfcs/0014_memory_layer_design.md)。PDF 字符修复属于来源解析；金融词形、缩写和标题识别属于
查询与排序，不能改写已保存正文。物理页码从 1 开始，与报告印刷页码无关。

## 解析策略

使用比赛环境提供的 pypdf，校验页树、内容流与压缩完整性后逐页抽取。空密码可以读取的权限文件是合法输入。
PDF 的 `/ActualText` 可以提供字形的替换文本；解析在副本上恢复这些内容，避免修改共享字体或 Form 资源。
普通提取产生逐字空格时，仅在字符和完整数字守恒的条件下尝试 layout 提取。没有可提取正文的页仍为空字符串。

PDF 的绝对字符定位、字体编码和表格缺少语义结构，会使视觉上相同的内容得到不同文本结构。这也是保留物理页边界、
对正文修复保持保守的原因，见 [pypdf 文本提取文档](https://pypdf.readthedocs.io/en/stable/user/extract-text.html)。
实现不进行 OCR、模型推理或在线补全文本。

## 检索策略

1. `memory.search` 获取当前 Memory 修订，`memory.list` 取得该 Scope 的所有活跃 PDF 页条目。
   先按页来源去重，避免全文检索的固定候选窗口遗漏长报表中的证据。
2. 通过文档标签及正文发行人标题识别问题涉及的公司；明确报告年份与指标年度分别处理。无法可靠识别时保留候选。
3. 融合原始词形 BM25、归一词形 BM25、滑动段落、金融短语和报表标题信号。
   金融缩写及复合指标展开为所需证据，例如 EBITDA 的营业利润和折旧摊销；只检索证据，不计算答案。
4. 在返回预算内覆盖不同财务输入，并适度降低重复页面的优先级；逐条精确回查后返回不同页的 `MemoryCitation`。

索引缓存以 Memory 对象、Scope 和精确修订为边界，限制保留词项和正文规模。首次查询或修订变化需要全量读取及构建，
每次查询仍为候选页评分，不能视为常数成本检索。选择 K 页需要 O(N K) 次词项集合比较，N 为候选页数。
这些派生统计不替代数据库中的权威条目。

## 公开实现的比较与取舍

以下均为公开源码中的实现思路，未找到能够独立核验的本题正式得分；不将它们视为质量达标的证明。

| 公开实现 | 可借鉴思路 | 本项目的取舍 |
| --- | --- | --- |
| [Point-yang/powercontext-competition，固定源码版本](https://github.com/Point-yang/powercontext-competition/blob/eea10e3568db51de8d0640742cf32c5618526b32/src/powercontext/sources/pdf_pages.py) | plain/layout 保守比较、压缩完整性校验、跨行财务报表标题 | 解析已有出处说明；标题匹配应容忍排版换行，同时排除目录与叙述性引用 |
| [solelyer/OceanBase-CowComing](https://github.com/solelyer/OceanBase-CowComing/blob/main/src/powercontext/sources/_pdf_retrieval.py) | 财务查询扩展、BM25、公司候选和报表标题 | 在同一 Scope 获取完整页候选，再进行离线排序，避免过早截断 |
| [Halcyon-Silvanus/OB_powercontext](https://github.com/Halcyon-Silvanus/OB_powercontext/blob/2026-competition/src/powercontext/sources/pdf_pages.py) | 全量 Memory listing、词形归一、多类证据融合 | 结合来源类型过滤、修订身份与页去重，按独立证据需求分配预算 |

不根据文档名称、问题 ID 或已知答案写死页面，不读取 gold、预解析正文或证据页清单。也不无条件加入相邻页、
给数字密集页最高分或固定预留大量报表席位，因为这些规则可能挤掉问题真正需要的直接证据。

## 验证方法与边界

产品回归使用构造的 PDF，通过公开接口验证解析、真实 SQLite 入库、重开 Runtime、Scope 隔离、修订及精确引用。
查询回归还覆盖公司消歧、数字条件、财务术语、长页和候选预算。公开比赛测试使用完整 PepsiCo 2022 10-K 的 503 页
和五个原始问题，执行命令为：

```bash
make -C competition test-pdf
PYTHONPATH=src competition/.venv/bin/python scripts/diagnose_pdf_retrieval.py \
  competition/challenges/source-03-pdf-retrieval/workload/public/cases.json \
  --output /tmp/pdf-audit.json
```

诊断器只读取原 PDF、文档 ID 和问题，检查重开后的正文与引用并输出逐页词项数及耗时。公开行为测试通过、引用全部可回查
或返回 20 页，均不能证明官方质量达标。每页词项数 90%–110%、证据词项召回 ≥0.95、标注全文 F1 ≥0.95、
公开与隐藏集 Recall@20 均 ≥0.70，需要组织方独立参考数据验证。实现没有从公开问题推导隐藏集分数。

官方环境、固定基线与提交要求见 [比赛说明](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/README.md)
及 [Q4.4 题面](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/challenges/source-03-pdf-retrieval/instruction.md)。

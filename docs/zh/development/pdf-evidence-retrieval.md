# 财报 PDF 全文解析与证据页检索

Q4.4（`source-03-pdf-retrieval`）从完整 PDF 字节生成页级 Source，再从 scoped Memory 返回可回查的精确引用。
入口为 `powercontext.sources.pdf_pages`。安装 `powercontext[pdf]` 可取得固定的 `pypdf==6.19.0`；
比赛环境已经提供该依赖。解析与检索均可离线运行，不需要模型或 OCR。

## 项目边界与接口

实现遵循 [Source Definition RFC](../rfcs/1400_source_definition_and_observation_model.md) 和
[Memory RFC](../rfcs/0014_memory_layer_design.md)：Source 保存权威原文，标准投影供处理管线消费，
Memory 保存版本化条目，citation 指向实际写入的修订、条目和正文版本。

```python
from powercontext.sources import SourceDefinitionRegistry, project_source_for_transport
from powercontext.sources.pdf_pages import (
    PDF_PAGE_SOURCE_DEFINITION,
    PDFDocumentInput,
    parse_pdf_document,
    search_pdf_pages,
)

pages = parse_pdf_document(PDFDocumentInput(document_id="annual-report", content=pdf_bytes))
registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
observations = [project_source_for_transport(registry, await registry.resolve(page)) for page in pages]
```

调用方注册 Definition manifest，将 observations 通过 Runtime ingestion 提交到指定 Scope，
配置将标准文本投影完整写入 Memory 的 pipeline，并完成处理。重新打开 Runtime 后可以调用：

```python
from powercontext.builtin.runtime import GetMemoryEntryRequest

memory = runtime.memory.for_scope(scope_id)
citations = await search_pdf_pages(memory, "How did operating cash flow change?", limit=20)
records = [await memory.get(GetMemoryEntryRequest(citation=citation)) for citation in citations]
```

`records` 保留原始 Source 引用。此函数只选择证据页，不计算财务答案。

## 完整解析与来源身份

- 一次解析全部物理页，返回按 1 开始编号的 tuple；空白页仍返回空正文。
- SHA-256 来自全部输入字节。Source 名称为无歧义编码的 `(document_id, document_sha256, page_number)`
  的 SHA-256，长度固定，不受文档 ID 长度或分隔符影响。文件修订产生新身份，旧引用继续指向旧内容。
- `pdf-page` Definition 版本为 `1`，Source 为 CAPTURED，`read` 返回完整 `PDFPageInput`。
  投影正文精确为 `DOCUMENT_ID\nPAGE_TEXT`；metadata 仅含 `document_id`、`document_sha256`、`page_number`。
- 校验页树、文本流和压缩完整性。空密码可读取的权限文件合法；损坏或不能完整抽取的文件整体以 `ValueError` 失败。
- 恢复 `/ActualText` 的替换文本时使用提取副本，保留字形宽度、Form 继承字体和共享资源。
  对明显逐字空格，仅在字符与完整数字守恒时采用 layout 提取。查询扩展不会写入正文。

完整页可能超过普通 Memory 条目的 8 KiB 上限。只有来源全部为 `pdf-page` 的正文采用 4 MiB 上限；
无来源或混合来源条目仍为 8 KiB。该规则由 Memory 服务及 canonical 编码统一执行，贯穿写入、哈希、
读回和索引重建，不改变原有内容哈希。超出页预算的内容明确拒绝，不截断或拆成无法回查的部分页。

## 离线检索

通过公开 `memory.search` 获取当前修订，通过 `memory.list` 取得该 Scope 的活跃页条目，
按真实 PDF Source 身份去重。全量候选避免长问题的 FTS 准入门槛或固定候选窗口提前丢掉证据。
仅接受单个 PDF 页来源的条目，排除混合来源和跨页聚合。

对候选融合原词与词形归一 BM25、页内滑动段落、通用会计短语和财务报表标题。
文档公司与明确报告年份参与识别；指标年度与报告年度分开处理。
复合指标拆为独立证据需求，例如经营现金流与资本支出，预算内兼顾相关性和证据覆盖。
每个结果通过 `memory.get` 回查，返回最多 `limit` 个不同页的真实 `MemoryCitation`。

派生索引按 Memory 对象、Scope 和精确修订缓存，并限制缓存词项及正文总量；修订变化后重建。
首次查询需要读取全部活跃条目并分词，每次查询仍扫描页级统计，选择 K 页需要 O(N K) 次集合比较。
这是面向本题千页规模的离线方案，不是常数成本检索，也不替代数据库中的权威记录。

## 公开资料与借鉴

[官方题面](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/challenges/source-03-pdf-retrieval/instruction.md)
及[官方运行环境](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/README.md)
定义完整解析、离线输入及精确回查要求。
[pypdf 文本提取说明](https://pypdf.readthedocs.io/en/6.19.0/user/extract-text.html)
说明 plain/layout、旋转文本及绝对定位表格的限制。

公开参赛代码提供了可比较的思路，不能据此推断官方得分：

- [solelyer/OceanBase-CowComing](https://github.com/solelyer/OceanBase-CowComing/blob/6df66b9b4001233c461539f1d6e6a8c18c28237c/src/powercontext/sources/_pdf_retrieval.py)：
  多路词法召回、公司识别、通用金融扩展及 BM25 重排。
- [Akechi-goro-crow/Powercontext2026](https://github.com/Akechi-goro-crow/Powercontext2026/blob/109d23033093e7a73c2be21a8d8e9948a48f09cd/src/powercontext/sources/pdf_pages.py)：
  真实 Memory listing、指标证据拆解、跨行报表标题及保守词边界恢复。
- [Point-yang/powercontext-competition](https://github.com/Point-yang/powercontext-competition/blob/eea10e3568db51de8d0640742cf32c5618526b32/src/powercontext/sources/pdf_pages.py)：
  plain/layout 保守比较和压缩流完整性校验；文本提取模块保留出处说明。

实现不读取答案、gold、预解析正文或证据页清单，不按具体报告或问题硬编码结果。

## 验证

```bash
uv run pytest -q tests/test_pdf_pages.py tests/test_pdf_actual_text.py tests/e2e/test_pdf_page_*.py
make -C competition test-pdf
PYTHONPATH=src competition/.venv/bin/python scripts/diagnose_pdf_retrieval.py \
  competition/challenges/source-03-pdf-retrieval/workload/public/cases.json \
  --output /tmp/pdf-audit.json
```

产品测试覆盖构造 PDF、真实 SQLite Runtime、重复提交、关闭重开、Scope 隔离、旧修订回查及不同页限额。
诊断脚本只使用原 PDF、文档 ID 和问题，输出全页词项数、持久化及检索耗时与可回查引用。
官方公开测试使用完整 503 页 PepsiCo 财报及 5 个问题。

本地 WSL、Python 3.12、pypdf 6.19.0 的一次诊断中，503 页全部保存为 503 条 Memory：
解析约 35.86 秒，摄取与处理约 17.61 秒；首次查询约 1.09 秒，其余四次约 0.68–0.86 秒。
整个进程约 67.88 秒，峰值 RSS 192.1 MiB。所有 100 条返回引用均完成精确读回。
这是未限制为比赛容器配额的本机测量，不是 1151 页完整评测或 OceanBase 后端性能结果。

公开自测不能验证未发布的质量 gold。全页词项数 90%–110%、证据词项召回 ≥0.95、整页 F1 ≥0.95，
以及公开和隐藏集分别 Recall@20 ≥0.70，仍须由组织方参考数据验证。

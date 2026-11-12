# 使用 Builtin Memory layer

Builtin Memory family 将可复用 entry 保存为不可变 Artifact revision。`builtin` extra 包含完整 runtime 和两种受支持的
database integration。远程应用应采用[远程访问文档](remote-access-implementation.md)说明的 Server API。

## 选择 database

安装内置实现：

```bash
uv add "powercontext[builtin]"
```

SQLite 是默认选择。`open_builtin_runtime()` 持有所选 database profile，并为两种 database 返回同一个
`BuiltinRuntime` interface：

```python
from powercontext.builtin.artifacts.memory import MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    RememberMemoryRequest,
    open_builtin_runtime,
)


async def save_note() -> None:
    config = BuiltinConfig(
        database=SQLiteConfig(url="sqlite+aiosqlite:///powercontext.db")
    )
    async with open_builtin_runtime(config) as runtime:
        result = await runtime.memory.for_scope("project-alpha").remember(
            RememberMemoryRequest(
                entries=(
                    MemoryEntryInput(
                        kind="decision",
                        text="Use one composition root for the process.",
                    ),
                )
            )
        )
        assert result.memory_ref.revision == 1
```

scope ID 在数据库中选择相互隔离的 Source journal、Memory lifecycle 和 Trigger cursor。

## 写入和演进 entry

`ScopedMemoryApplication.remember()` 接受显式的 `MemoryEntryInput`。基于 Source 的 extraction 使用另一条路径：
先 capture Source，再通过已经配置 candidate pipeline 的 Runtime flush 待处理 Source window。

result 包含新的不可变 Memory reference 和发生变化的 entry。后续 mutation 直接使用它的 citation：

```python
from powercontext.builtin.runtime import ReviseMemoryEntryRequest

memory = runtime.memory.for_scope("project-alpha")
entries = await memory.list()
current = entries.entries[0]
revised = await memory.revise(
    ReviseMemoryEntryRequest(
        citation=current.citation,
        kind=current.entry.kind,
        text="Use PowerContext as the only composition root.",
        reason="Clarify ownership.",
    )
)
```

`retire()` 将 entry 标记为 inactive，但不删除不可变 content。`changes()` 返回紧凑的 revision change。
expected revision 和 citation 保留 optimistic concurrency，调用方无需重新构造 reference。

## 容量与墓碑压缩

`await runtime.memory.for_scope(scope_id).capacity()` 返回当前版本的活跃条目数、清单条目总数、精确的规范化内容
字节数、可压缩墓碑数、预算和超限维度。直接调用 `await service.capacity(memory)` 则测量传入的精确版本。
远程调用使用 `POST /v1/memory/capacity`，请求体为 `{"scope_id": "project-alpha"}`；Python 客户端提供
`PowerContextClient.get_memory_capacity(GetMemoryCapacityRequest(scope_id="project-alpha"))`。
Scope 尚无 Memory 时返回 404，查询不会创建 Memory。
MCP 通过 `get_memory_capacity` 暴露相同的查询，并标记为只读、幂等。
墓碑资格检查除了读取目标版本，还可能加载配置的保留窗口内的完整清单（默认 10 个版本）；读取与解码开销随这些
清单的总大小增长。这不是固定开销的计数器，适合显式检查容量，不适合频繁轮询。

`RuntimeConfig` 提供以下部署级默认值：

| 配置项 | 默认值 |
| --- | --- |
| `memory_max_active_entries` | 5,000 |
| `memory_max_manifest_entries` | 10,000 |
| `memory_max_manifest_bytes` | 4,194,304 |
| `memory_compaction_enabled` | `False` |
| `memory_compaction_min_tombstone_revisions` | 10 |
| `memory_max_history_revisions` | 100 |

容量默认值约束每个版本的增长，不保证追加延迟，也不限制数据库总大小；保留的历史清单仍会持续累积。
部署时应结合对应后端的代表性测量调整预算。

活跃条目上限不得大于清单条目上限。显式写入、提取和通用 Artifact 管理共用预算。只有某维度既超过上限、又比
基础版本更大时才拒绝写入；错误维度按字节数、清单条目数、活跃条目数的固定顺序选择。HTTP 返回
`409 memory_capacity_exceeded`，详情包含 `dimension`、`limit` 和 `observed`，拒绝后不持久化内容。
`manifest_bytes` 计入完整规范化版本内容，包括变更记录及其原因。

超限时仍可执行 `forget()` 和 `organize()`；`reactivate()` 仅检查活跃条目数增长。压缩从当前清单移除达到保留
年龄且未绑定标签的非活跃条目。构造 Runtime 时设置 `RuntimeConfig(memory_compaction_enabled=True)`，允许显式
提交进程内压缩。该开关不会调度或自动触发压缩；调用 Scope 的 Runtime 入口预览，再用预览版本提交，避免处理
已发生变化的 head：

```python
scoped = runtime.memory.for_scope(scope_id)
preview = await scoped.compact(dry_run=True, limit=100)
result = await scoped.compact(limit=100, expected_revision=preview.memory.revision)
```

直接使用 service 的调用方可通过 `MemoryCompactionPolicy(enabled=True)` 构造 `MemoryService`，再以精确的
Memory 版本调用 `service.compact(memory, ...)`。当前没有 HTTP、MCP 或 CLI 压缩操作。

压缩关闭时仍可预览，预览不写入版本。年龄按已推进的版本数计算：默认保留 10 个版本时，在版本 2 停用的条目
从版本 12 起可压缩。重新激活并再次停用会重置保留窗口。资格检查只读取这一近期窗口。无变化的维护操作不会
推进版本；如果所有墓碑都过新，可显式配置 `memory_compaction_min_tombstone_revisions=0`，或使用
`MemoryCompactionPolicy(enabled=True, min_tombstone_revisions=0)`，先预览再立即压缩。零年龄只跳过保留窗口，
活跃条目和带标签墓碑仍受保护。除非需要立即恢复容量，否则建议保留默认窗口，因为压缩后无法重新激活条目。
标签会保护非活跃条目；压缩期间新增标签会使整个事务回滚并抛出
`CapabilityNotSupportedError("compaction-tag-conflict")`，调用方可重新预览。

压缩保留所有条目正文、历史版本和精确引用。被移除的条目无法重新激活，也不会出现在当前清单中。
每次移除都记录新增的 `compact` 变更类型；启用前应更新穷举变更类型的消费者。压缩仅提供进程内接口。
`reclaimed_bytes` 是完整规范化内容的有符号字节差；审计记录或较长原因可能抵消小规模清单缩减，因此该值可能
为负。后续版本不再携带本次压缩的变更记录。

`MemoryService.revisions(memory, since_revision=0, through_revision=None)` 读取区间
`(since_revision, through_revision]`，默认以当前 head 为上界。请求区间超过 `memory_max_history_revisions` 时，
在展开前抛出 `CapabilityNotSupportedError("history-window")`，不会静默截断结果。例如，历史超过 100 个版本时，
仍可用 `through_revision=1` 读取首个版本，用 `since_revision=100, through_revision=200` 读取后续 100 个版本。
在接近 4 MiB 字节预算时，默认 100 个版本已可能包含约 400 MiB 规范内容，尚未计入对象开销。这是读取展开次数
上限，不是内存硬上限；调低预算或执行补救操作后，版本也可能超过字节预算。只有调用方能承担完整快照开销时
才应提高历史读取上限。这一上限不为 `entries()` 或 `changes()` 提供分页。

## 检索、展开与引用

SQLite 和 OceanBase 都会初始化全文索引，因此不配置 embedding model 也可以检索：

```python
from powercontext.builtin.runtime import SearchMemoryRequest

result = await runtime.memory.for_scope("project-alpha").search(
    SearchMemoryRequest(query="composition root", mode="fts")
)
```

每个 hit 都包含参与排序的精确 Memory revision、entry identity 和 entry version。Runtime 的 list 和 exact-read
operation 返回相同的 citation 字段。

`mode="auto"` 会选择当前可用的最强模式，并可在 query embedding 暂时不可用时回退到 FTS。显式请求 `vector`
或 `hybrid` 时，如果 profile 没有提供相应能力，操作会失败。

## 启用 SQLite 向量检索

提供 embedding model 后，SQLite 会启用向量检索。`powercontext[builtin]` 已捆绑 `sqlite-vec`，无需配置 extension
路径或单独安装 native library：

```python
config = BuiltinConfig(
    database=SQLiteConfig(url="sqlite+aiosqlite:///powercontext.db")
)
async with open_builtin_runtime(
    config,
    embedding_model=embedding_model,
) as runtime:
    ...
```

SQLite profile 会组合 FTS5 和 sqlite-vec strategy，并通过 Memory capabilities 报告 `fts`、`vector` 和 `hybrid`。持久化
projection 与 query vector 必须使用同一个 `EmbeddingProfile`，包括 model name、dimension、distance 和
normalization。更换 profile 后，应先重建 projection，再恢复 vector search。

调用 `MemoryService.rebuild_projections()` 可以从权威 Memory revision 重建派生检索数据。revision 和 entry 表
始终是事实来源。

## 使用 OceanBase 持久化

使用 `OceanBaseConfig` 即可选择 OceanBase，不需要修改 Server 或 Runtime 代码：

```python
from pydantic import SecretStr

from powercontext.builtin.persistence.oceanbase import OceanBaseConfig
from powercontext.builtin.runtime import BuiltinConfig, open_builtin_runtime

config = OceanBaseConfig(
    url=SecretStr(
        "mysql+aoceanbase://user:password@127.0.0.1:2881/powercontext?charset=utf8mb4"
    )
)

async with open_builtin_runtime(
    BuiltinConfig(database=config),
    embedding_model=embedding_model,
) as runtime:
    memory = runtime.memory.for_scope("project-alpha")
```

OceanBase profile 与 SQLite 使用相同的 index 组合方式。全文 strategy 始终可用；提供 embedding model 后，会增加
`VECTOR` projection 和 HNSW strategy，并启用 `vector` 与 `hybrid` mode。SQLite FTS5 与 OceanBase FULLTEXT
服务于同一组 Runtime 和 Server search 调用，sqlite-vec 与 HNSW 也通过同一接口提供向量检索。

## 采集 PDF 页级证据

`powercontext.sources.pdf_pages` 通过环境提供的 `pypdf` 读取原始 PDF 字节。
合同、公开实现比较和验证边界见[PDF 证据检索设计](pdf-evidence-retrieval.md)：

```python
from powercontext.sources import SourceDefinitionRegistry, project_source_for_transport
from powercontext.sources.pdf_pages import (
    PDF_PAGE_SOURCE_DEFINITION, PDFDocumentInput, parse_pdf_document, search_pdf_pages,
)

pages = parse_pdf_document(PDFDocumentInput(document_id="company-annual-report", content=pdf_bytes))
registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
observations = tuple([
    project_source_for_transport(registry, await registry.resolve(page)) for page in pages
])
# 注册 Definition manifest，经 Runtime ingestion 提交 observation。
# 用配置的 Memory pipeline 处理标准 text-evidence 投影。
citations = await search_pdf_pages(runtime.memory.for_scope(scope_id), question, limit=20)
```

解析按顺序返回所有物理页，包括空白页，完成全文校验后才返回 tuple。损坏、不可读取或需要非空密码的输入以
`ValueError` 失败；提取前检查页树各层的声明页数，拒绝非法孩子、重复及循环节点。无需用户密码的权限标记可正常读取。
文本提取不做 OCR，会展开标准 Unicode 连字并使用 PDF 标记 Span 的替换文本，不截断页面或改变数值，也不改写共享页面及 Form 资源。
Form 恢复保留调用者已经选中的字体，即使局部资源复用同一字体名也不会覆盖它。
锁定 pypdf 支持的预定义复合字体编码无需内嵌字符映射即可使用替换文本。每个 CAPTURED
Source 保存文档 ID、完整原文件的 SHA-256、从 1 开始的物理页码和完整页文本。身份包含三项位置字段，修订文件
会产生新身份，旧证据继续可读。标准文本投影为文档 ID、换行和页文本，metadata 只包含 `document_id`、
`document_sha256`、`page_number`。

`search_pdf_pages` 通过公开的 scoped `memory.search`，以原始问题、`fts` 模式和 `limit=1` 取得当前
`memory_ref`，即使没有词项命中也读取该修订身份。首次查询或修订变化后，通过公开 `memory.list` 取得所有
仅引用一个 PDF Source 的活跃条目，直接构建完整页面候选池，保留存储中的修订及条目版本身份。即使 FTS
无法匹配文档标签或问题措辞，这些页面仍可参与离线归一化和排序。

弱引用缓存仅对同一 Memory 对象、Scope 和精确修订复用页面词项、文档频率及滑动段落。缓存最多保留四个
Memory 对象，合计预算为 500,000 次词项出现和 16 MiB 原始 UTF-8 条目正文。这些预算约束保留的语料输入，
不代表进程总内存上限。超限语料仍可正常检索，但不进入缓存，每次查询重新构建统计。缓存只保存派生数据，
Memory 始终是条目和引用的权威来源。

同一页的重复 Memory 条目在统计与排序前合并。排序融合原始词形、归一词形、局部段落、金融短语和有界章节分数，
在分词前展开 D&A、P&L、capex，并保留 unadjusted 等口径限定。局部段落的重复词项只计一次；近零 IDF 的普遍
样板文字不会被归一化放大。页级排序前，根据文档标签和公司身份标题确定发行人范围；正文明确声明的发行人可以补足
比较问题中仅使用 opaque ID 的公司文档。文档标签和正文声明统一按最长公司名消歧，只有问题独立提及短名称时才同时保留该公司。
问题明确提及多家公司时，
这些公司的文档共同保留，无法可靠识别时回退到完整语料。通用文件标识和普通主题词重叠不构成公司身份。
明确的申报或年报年份优先于指标所属财政年度；无法确认报告年份的 opaque 标识仍可参与检索。文档 ID 中的任意数字不视为
报告年份，只有与年报或 10-K 等报告标识关联的年份才用于该判断。数字查询词包括
单个数字均会保留，用于匹配金额、期限和到期日期；共享数字不能单独使主题不匹配的页面进入结果。标题不会被强制置顶。

报表标题允许跨两到三条相邻行，要求完整标题匹配，并排除叙述性引用。`investment` 保留为可检索的金融主题，
问题中的 `investment analyst` 职业短语单独视为角色背景。
最终页集合兼顾相关性、额外财务指标覆盖和文本重复程度，每次查询返回前都调用 `memory.get` 精确回查。
索引构建和存储随候选全文大小增长，每次查询仍需为候选页评分；选择 K 页时，保留各候选与已选页的最大相似度，
只对新入选页面更新，使用 O(N K) 次词项集合比较和 O(N) 个额外分数，N 为候选页数。实现不调用模型或外部服务。公开功能测试通过或引用有效
且非空，均不代表正式解析质量与证据召回率达到门槛。

可在已安装比赛依赖的环境中，从仓库根目录生成本地诊断：

```bash
PYTHONPATH=src competition/.venv/bin/python scripts/diagnose_pdf_retrieval.py \
  competition/challenges/source-03-pdf-retrieval/workload/public/cases.json \
  --output /tmp/pdf-audit.json
```

诊断器只读取文档 ID、原 PDF 路径和问题，不读取答案或证据标注。它在临时 SQLite 数据库中完成入库与重开，
输出每页词项数、解析和检索耗时、返回物理页、摘要及精确引用，并校验回查正文。临时数据库自动清理，JSON 报告
保留。该报告不计算官方词项覆盖、F1 或 Recall@20；这些指标需要独立评测参考，不能从引用数量推导。

## 使用 seekdb 混合候选查询

使用 `SeekDBConfig` 并配置匹配的 embedding model 后，Memory 的 `hybrid` 检索通过一条数据库语句取得全文和
向量候选。两个分支分别在 `UNION ALL` 前应用 Scope、Memory 身份、可选标签过滤及候选数量上限，返回独立的
通道排序，再沿用现有准入和倒数排名融合规则。全文分支使用原生文本索引，向量分支使用 HNSW 近似最近邻，
可选标签过滤在向量分支内部生效。`fts` 和 `vector` 请求继续使用原有路径。

候选查询复用调用方的 `AsyncConnection` 和现有投影表。当前 head 验证及向量完整性检查仍然执行，因此一条候选
语句不表示完整搜索只执行一条 SQL。未修改投影可以保留旧修订号，引用采用请求中已经验证的当前 Memory head。
追加、正文修订、停用和恢复继续使用现有事务投影更新及精确历史读取。

这一调整减少候选查询的数据库往返次数。完整搜索延迟与检索质量仍取决于工作负载和数据库，单条语句本身不能证明
端到端延迟有所改善。

## 按 Source 数量启动处理

配置原生生成 worker 后，可以通过 `RuntimeConfig` 分别启用两个处理族的数量触发：

```python
from powercontext.builtin.runtime import RuntimeConfig

policy = RuntimeConfig(
    memory_source_count_threshold=3,
    topic_memory_source_count_threshold=5,
    source_window_limit=1,
)
```

两个门槛默认均为 `None`。非空值必须是正整数，布尔值、字符串和浮点数均无效。
每个 Scope、每个处理族独立计算 journal 末尾与最后成功提交的 Source 游标之间的条目数。
重复 capture 和 receipt 信任升级保留原 journal 位置；只用于 lineage 的 Source 计入启动数量，但仍从生成证据中排除。

数量条件与已有时间条件任一满足即可接受处理调用。显式 Memory、Topic Memory `flush()` 均绕过数量门槛。
Memory 每次消费一窗，成功后按剩余数量重新判断。例如门槛 3、窗口上限 1 时，三个待处理 Source 只先消费一个，
剩余两个继续等待。Topic Memory 则完成已接受目标的后续窗口。已经接受的调用沿用原有重试规则，剩余数量低于
门槛也不会撤销；成功游标和调用意图持久化后可在数据库重开时继续使用。

启用数量条件的处理族通过元数据核对发现工作，与处理时间条件独立。每次核对遍历所有有 journal 的 Scope，
每页最多 100 个，批量读取游标，不读取 Source 正文，因此每轮工作量随 journal Scope 数量增长。
完整核对之间间隔一秒，执行仍受已有 worker 配额、退避和 fencing 约束。

## 撤回与恢复依赖证据

通过 `runtime.lifecycle.for_scope(scope_id)` 注册不可变依赖图。先采集 Source、创建 Memory 条目和 Topic Memory
修订，再注册它们的精确引用。父节点必须先注册，派生节点使用 `all` 或 `any` 判断整份正文是否仍有支持：

```python
from powercontext.builtin.runtime.source_lifecycle import SourceLifecycleEvent

lifecycle = runtime.lifecycle.for_scope(scope_id)
await lifecycle.register_source("source-a", source_ref, revision=3)
await lifecycle.register_memory("fact-a", citation, parents=("source-a",), policy="all")
await lifecycle.register_topic("topic-a", artifact_ref, parents=("fact-a",), policy="any")
active_ids = await lifecycle.apply(SourceLifecycleEvent(
    node_id="source-a", revision=3, sequence=1, available=False, reason="来源撤回"
))
audit_reference = await lifecycle.resolve("fact-a", purpose="audit")
```

每个 Source 独立保存生命周期版本和递增事件序号。同一事件重放幂等；旧序号、同序号不同内容或版本不匹配会失败。
使用更大序号及 `available=True` 恢复来源。注册时立即按父节点当前状态判断资格，撤回后新注册的内容也遵守该规则。
图与事件进度按 Scope 隔离，并在数据库重开后保留。

失去支持的 Memory 使用原生非活跃状态，恢复时保留原条目版本 ID。Topic 的资格过滤发生在全文及向量候选数量限制
之前，原始正文和检索投影仍保存。搜索与 Context 均反映可用状态。`generation` 用途拒绝不可用节点；`audit`
返回原始引用，允许精确读取历史正文。

一次注册或事件把图状态和原生 Memory 状态变更放入同一数据库事务。写入失败会整体回滚，修复故障后可重试同一
事件；成功重放不新增 Memory 修订。事件读取当前 Scope 的完整注册图及受控 Memory 的当前 manifest，工作量随
这些图和 manifest 的大小增长。Topic 资格查询通过 Scope/状态索引只读取不可用 Artifact 身份。
服务要求每个 Scope 单写者、注册后不改图，绑定期间不外部改写 Memory 正文版本。

## 按查询选择原文证据

设置 `PrepareContextRequest.evidence_selection=True`，为本轮查询选择 Memory 原文片段：

```python
from powercontext.builtin.runtime import PrepareContextRequest

prepared = await runtime.context.for_scope(scope_id).prepare(PrepareContextRequest(
    query="传感器校准温度",
    max_bytes=1400,
    evidence_selection=True,
))
```

Runtime 和 HTTP 请求中的该选项默认均为 `False`。开启后只使用 Memory 候选，并采用
`BEGIN_POWERCONTEXT_PREPARED_CONTEXT_V1` JSON envelope，即使同时提供 `assembly` 或 `include_code` 也如此。
关闭时保留普通 prepare 原有的格式和选择行为。

`PreparedContextBuilder.build_scopes_result()` 通过 `build.fragments` 返回选中的区间。每个片段包含精确的
带 Scope `MemoryEntryAddress`、半开 Python 字符坐标 `start`/`end`，以及原样的 `entry.text[start:end]`。
origins、片段和输出项逐一对应。每个 JSON 项包含原始带 Scope citation、`content`、`start` 和 `end`，
既有 trust policy 和 `untrusted_history` 标记保留。

选择使用局部词项统计、查询覆盖和词形归一化给句子排序，合并邻近区间，再用剩余空间补充相邻原文。
长句可以贡献围绕查询词的原文窗口。每次装包都测量完整 UTF-8 输出，包括 JSON 转义、引用、坐标、策略和
envelope；连引用都无法装入时可返回空结果。选择过程不调用模型或网络，不改变持久化 Memory 版本，也不用生成摘要
替换原文证据。

## 运行检查

对外提供服务前，应确认：

- 所选 profile 能够成功打开并完成初始化；
- 每个 tenant 或 project 映射到预期的 scope ID；
- 定时 extraction 已经配置 candidate pipeline；
- SQLite vector search 配置了匹配的 embedding model；
- OceanBase vector search 配置了匹配的 embedding model；
- capability response 与实际初始化的 index 一致；
- database 和 scheduler 资源会随进程生命周期关闭。

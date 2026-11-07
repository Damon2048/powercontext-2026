# 规有所依：MiniMax × seekdb × PowerContext

一个可从空目录运行的 SDD 上下文模块。输入开发任务，查询 seekdb 中的有效规格、业务代码、测试和初始数据；从 PowerContext 读取进展；把这些上下文交给 MiniMax 修改业务模块，再执行同一组功能与回归测试。

## 环境与安装

支持 Linux x86_64、Python 3.12，使用 `uv` 安装。所有直接和传递依赖固定在 `uv.lock`，不要依赖仓库其他分支或本机已有的 PowerContext 源码。

```bash
cd minimax
uv sync --locked --python 3.12
uv run --locked python -m sdd_context --help
```

实际接入方式：

| 技术 | 版本 | 本作品中的实际职责 |
| --- | --- | --- |
| MiniMax | 模型由 `MINIMAX_MODEL` 选择，实际请求及响应模型记入开发记录 | HTTPS OpenAI 兼容 Chat Completions，生成 `orders.py` 完整修改内容 |
| seekdb | `pylibseekdb==1.4.0.post2`；运行时版本可用 SQL `SELECT VERSION()` 获取 | Python binding 启动本地真实 seekdb，PyMySQL 1.2.0 执行工程资料写入和词项索引查询 |
| PowerContext | `powercontext[builtin]==1.2.0` | 进程内 Runtime/Memory SDK，用 SQLite 保存任务记录；后续 CLI 进程重新打开并读取使用 |
| HTTP / 测试 | `httpx==0.28.1` / `pytest==9.0.2` | 模型接入与固定测试执行 |

本地 seekdb 由 binding 管理生命周期，不需要额外部署远程数据库。它是真实数据库，不是 SQLite 模拟；PowerContext 自身使用的 SQLite 与工程资料数据库分开。

## 验证样例

业务工程是本作品原创的小型订单选择模块。任务、有效规格和必需来源见 [task.json](example/task.json) 与 [来源清单](example/sources.json)。

**要改什么：** 修复 `select_orders` 忽略 `status` 的问题：规范化字符串状态，检查合法值，按状态筛选，与 `customer_id` 条件取交集。

**必须保持：** 原有客户筛选、缺省与显式 None 行为、输入顺序、空输入、无匹配返回空列表，以及不修改输入数据。只允许改变业务 `orders.py`，测试、规格和初始数据不能随代码生成而改变。

| 必需来源 ID | 初始化后的真实文件 | 定位内容 |
| --- | --- | --- |
| ORD-STATUS | `project/specs/status.md` | 状态筛选与非法参数要求 |
| ORD-COMPAT | `project/specs/compatibility.md` | 兼容性约束 |
| CODE-ORDERS | `project/orders.py` | `select_orders` |
| TEST-STATUS | `project/tests/test_status.py` | 9 个参数展开后的目标用例 |
| TEST-REGRESSION | `project/tests/test_regression.py` | 6 个回归用例 |
| DATA-ORDERS | `project/data/orders.json` | 5 条原始订单 |

另有无关物流规格 `SHIP-ETA` 用于区分相关资料。本任务没有数据库驱动的业务层：业务工程保留纯 Python 列表输入，seekdb 服务于上下文模块。

预期：`pending` 返回 A1、A3；` PAID ` 返回 B1、A2；客户 alice 加 paid 仅返回 A2；alice 加 cancelled 返回空列表；非法状态抛 ValueError。修改前 9 个目标用例失败、6 个回归用例通过；正确修改后两组全部通过。

## 实际 MiniMax 开发

将 `.env.example` 的配置格式复制到本机 `.env`，填写自己的凭据；文件使用 `MINIMAX_API_KEY=实际密钥` 的形式。使用 `--env-file` 显式加载，已有环境变量优先；不要将真实密钥写入提交材料或命令行参数。

```bash
uv run --locked python scripts/validate.py --env-file .env --mode live --work .work/live
```

本次成功运行使用国内端点 `https://api.minimax.cn/v1` 和 `MiniMax-M3.1-Flash`，也是当前默认配置。国际站账号可通过 `MINIMAX_BASE_URL` 指定 `https://api.minimax.io/v1`，通过 `MINIMAX_MODEL` 选择账号支持的模型。使用 Token Plan 时请填写对应的订阅凭据。

完整流程在不同子进程中运行初始化、导入、测试、状态写入、恢复、MiniMax 修改、再次测试、状态复用和规格更新验证。脚本发生失败会返回非零退出码；没有凭据时拒绝生成，不产生伪造的模型记录。模型只返回允许文件的 JSON，模块不会执行模型提供的 shell 命令，也不保存私有思维链。

提交中的 [真实运行记录](evidence/README.md) 包含模型输入、代码输出、修改前后摘要及测试报告。MiniMax 返回的 [修改后快照](example/after/orders.py) 通过了全部 9 项目标测试和 6 项回归测试。修改前的 9 项目标测试因筛选行为缺失而失败，6 项回归测试通过。

评审可从空工作目录复现已记录的代码修改和后续验证。回放使用提交中的 MiniMax 输出快照和摘要，检索、测试和状态恢复均重新执行，适合没有模型凭据的评审环境。

```bash
uv run --locked python scripts/validate.py --mode replay --work .work/review
```

## 分步入口与输入输出

所有命令支持 `--work /absolute/path/to/new-directory`，默认工作目录为本项目的 `.work/`。同一工作目录只由一个 CLI 实例使用，不并发打开本地数据库。

```bash
uv run --locked sdd-context --work .work/manual init
uv run --locked sdd-context --work .work/manual ingest
uv run --locked sdd-context --work .work/manual context
uv run --locked sdd-context --work .work/manual verify --label before
uv run --locked sdd-context --work .work/manual state
uv run --locked sdd-context --env-file .env --work .work/manual generate
uv run --locked sdd-context --work .work/manual verify --label after
```

| 命令 | 输入与输出 |
| --- | --- |
| `init` | 从交付的 example 建立业务工程，拒绝覆盖已有 project |
| `ingest` | 读取 project/sources.json 和实际文件，在事务内替换当前 seekdb 工程快照，返回来源与摘要 |
| `context [--query TEXT]` | 默认读取 project/task.json 的任务；返回数据库选中的源内容、ID、相对路径、符号、行范围、摘要、历史进度与下一步动作 |
| `state [--file FILE]` | 不带文件时读取 PowerContext；带 JSON 文件时追加任务状态 Memory Revision，返回精确引用 |
| `generate` | 重新构造当前上下文并调用真实 MiniMax，输出受限文件修改及前后摘要 |
| `verify --label before/after` | 执行目标与回归测试，返回原始退出码、用例统计、代码与测试摘要；验证业务失败也会正常返回该报告，请检查报告中的 exit_code |

任务状态 JSON 示例（由完整验证脚本自动构造，无需手工填摘要）：

```json
{
  "status": "in_progress",
  "done": ["已导入工程资料", "已复现目标行为失败"],
  "todo": ["通过 MiniMax 修改 orders.py", "执行功能和回归测试"],
  "verification": {},
  "source_versions": {}
}
```

状态通过 PowerContext 的独立 Scope 和 Memory 保存，`context` 从数据库重新读取，输出中保留精确 Memory 引用。已验证状态只有在来源摘要完全匹配时才指导后续处理跳过重复修改；规格或代码变化时，保留历史记录，同时要求重新验证。直接写入的进度是调用方声明，是否完成必须结合验证证据判断。

## 规格更新与重置

编辑 `.work/manual/project/specs/status.md`，执行 `ingest`，再执行 `context`。返回的正文和摘要应更新；修改后未重新导入就查询会报错，避免默默提供旧规格。完整验证脚本会自动追加一条关于不注入辅助字段的规格并检查它被选入上下文，旧的 verified 状态不能证明新规格已经通过测试。

需要完全重置时，选择一个新的 `--work` 目录重新 `init`。初始化总是从交付的修改前快照创建，不读取上一轮数据库；保留旧目录便于核对日志。删除自己指定的工作目录也可重置，不要删除提交的 evidence 或 snapshots。

## 模块测试

```bash
uv run --locked python -m pytest -q tests
```

模块测试运行真实本地 seekdb 和 PowerContext，验证规格更新、撤下资料清理、跨进程任务恢复以及目标失败的性质，不会调用 MiniMax。业务目标测试的红转绿证据则由完整 live/replay 流程记录。

## 资料与限制

- 上下文采用词项倒排索引和 SQL 命中词数排序，清单中的领域词是显式索引元数据；正文来自实时导入文件。没有向量模型或在线 embedding 依赖。不是对任意大仓库的自动符号依赖分析器。
- 这是单工程、单任务的验证模块：来源由清单声明，每次导入全量替换工程快照；不声称增量性能或多用户服务能力。
- 示例词项以英文标识符和英文任务词为主，支持中文连续词项匹配，但没有中文语义切词。可编辑 task.json、sources.json 和实际工程资料进行其他局部任务验证。
- 模型输出将成为待测试代码；适用于本例的受控工程，不能据此声称能安全执行任意不可信项目。
- 工程、规格和测试为本作品原创。PowerContext、seekdb、PyMySQL、httpx、pytest 通过发布包复用，未复制或修改其源码，许可证与来源保留于对应依赖包。

[MiniMax 兼容接口](https://platform.minimax.cn/docs/api-reference/text-openai-api) · [seekdb Python binding](https://github.com/oceanbase/seekdb-bindings/tree/main/python) · [PowerContext v1.2.0](https://github.com/oceanbase/powercontext/tree/powercontext-v1.2.0)

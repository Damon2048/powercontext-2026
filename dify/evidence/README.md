# 实际运行证据

验证日期：2026-11-04（Asia/Shanghai）。JSON 中的执行时间使用 UTC，工作流和 Memory 引用保留实际返回值。没有模拟 Dify 工作流响应，也没有把直接调用后端当作 Dify 验收。

## 验证环境

官方 Dify 1.9.2 源码 API、真实 PostgreSQL 16.15、Redis 7.0.15、PowerContext 1.2.0 与 SQLite。Dify 产品源码没有修改，只提供本机环境配置；依赖及源码包摘要见 `environment.json`。

在隔离目录下载官方 Dify 源码、用其锁文件安装 API 依赖，运行官方 `flask db upgrade`，再启动官方 API。PostgreSQL 和 Redis 运行在回环地址上。后端通过提交的 uvicorn factory 启动，Dify 的两个 HTTP 节点实际访问它。

## 可核对的材料

| 材料 | 实际结果 |
| --- | --- |
| `import.json` | 官方 Console API 导入状态 `completed`，DSL 版本 `0.4.0`，发布 HTTP 200 |
| `live/summary.json` | 真实 `/v1/workflows/run` 接口执行 8 步，所有断言通过；包含实际 DSL 摘要 |
| `live/dify-runs.json` | 每步的输入、Dify Run ID、已发布 Workflow ID、状态、步数和完整回应 |
| `live/node-executions.json` | 对应 9 次运行的 52 条 Dify 原生节点执行记录，来自其真实 PostgreSQL 记录 |
| `live/powercontext.jsonl` | 相同玩家 Scope 的实际 Memory 读写、精确 Artifact Revision 与游戏状态 |
| `live/error-branch.json` | 通行证格式错误时走异常分支，返回未完成提示；该 Run 没有执行交易节点 |
| `module-tests.json` / `.log` | 测试命令、退出码、源码摘要和原始 pytest 输出 |

8 步体验的结果为：初始 0 币 → 雨报价 27（未成交）→ 成交后 27 币 → 新 Dify user 查到旧账 → 影子报价 28（含老客加价 2）→ 第二次成交后 55 币 → 花 30 币赎回雨后剩余 25 → 重开归零。

每步使用同一通行证、不同的 Dify `user`，没有传入 conversation_id。PowerContext 读取的上一轮余额、柜中物品和待确认报价实际决定本轮交易，不依赖 Dify 内存会话。

异常样例中，Dify 的 HTTP 节点在重试后以默认失败状态继续交给条件节点，运行结果为 `partial-succeeded`，最终输出为“本回合未完成”。这不是成交成功；节点记录可确认没有向 `/v1/turn` 发起交易。

## 复现方式与验证边界

按主 README 部署 Dify、导入 DSL、绑定环境变量和发布后，执行：

```bash
uv run --locked python scripts/verify_dify.py --output .work/verification
uv run --locked python -m pytest -q tests
```

工作流脚本自动使用新通行证，初始数据由后端创建，无需导入本机数据库或复制这些证据中的存档。节点记录可以在 Dify 的运行日志界面核对；PowerContext 审计文件位于配置的 `PAWNSHOP_DATA_DIR/memory.jsonl`。

Docker Compose 2.40.3 已对官方配置与交付覆盖文件执行 `config --quiet`，退出码为 0。当前环境没有 Docker daemon，因此没有执行镜像构建、Docker 网络或 Dify Web 前端验收。这里证明的是官方 Dify API 的真实导入、发布与整个工作流执行；浏览器入口和 Docker 部署步骤供评审环境复现，不将其标为本机已经执行。

认证头、Dify 应用 Key、后端 Key、管理员密码和会话 Cookie 未写入这些材料。`import.json` 只记录绑定了哪些环境变量，不包含它们的密钥值。

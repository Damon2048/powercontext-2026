# 离谱典当行：掌柜真的记仇

你想卖掉一场忘记下完的雨，掌柜愿意出 27 枚离谱币。只是从此以后，你每次打伞，头顶都会出现一朵室内云。

下一次，你拿着一只想辞职的影子回来。掌柜认出了你，提起那场雨，还给了老客加价。你可以成交、再卖一件攒钱赎回、把柜子填满触发结局，或者重开一局。

这是一个 **Dify Workflow + PowerContext** 的记忆互动小游戏。基础版使用原创规则和文案，不调用语言模型、不需要模型密钥，也不声称任意自由文本都经过模型理解。玩家给物品起名字、选择动作，规则系统根据关键词、物品身份和已保存交易反馈；重点是“我的选择留下了什么，掌柜下次还记不记得”。

## 交付物与技术分工

| 文件 | 用途 |
| --- | --- |
| `pawnshop.yml` | 唯一需要导入的 Dify DSL；没有其他 DSL 导入顺序或插件依赖 |
| `pawnshop/game.py` | 原创估价、代价、交易、赎回与结局规则 |
| `pawnshop/server.py` | Dify HTTP Request 节点调用的配套服务，使用真实 PowerContext SDK |
| `deploy/compose.pawnshop.yml` | 官方 Dify Docker Compose 的配套服务覆盖配置 |
| `scripts/verify_dify.py` | 从真实 Dify Workflow API 执行完整体验样例 |
| `tests/` | 规则、恢复、隔离、重试和异常行为测试 |
| `evidence/` | 官方 DSL 导入与发布记录、实际工作流结果、节点执行和 Memory 读写记录 |

**Dify 承担核心编排：** 接收输入 → HTTP 读取 PowerContext 上下文 → 条件判断读取是否成功 → HTTP 使用旧账完成行动并保存结果 → 条件判断执行是否成功 → 输出掌柜回应。读取失败不会继续调用交易节点。工作流实际使用上游节点返回的 `memory.body`，不是仅做服务连通检查。

**PowerContext 承担长期状态：** 通过 `powercontext[builtin]==1.2.0` 的进程内 Runtime / Memory SDK，把报价、余额、藏品、代价、剧情旧账与交易回执保存为不可变 Memory Revision。每次 Dify 运行重新读取；后续交易使用这些状态计算老客加价与可赎回物品。底层为独立 SQLite 数据卷，本作品不使用 seekdb。

## 版本和资源

- Dify **1.9.2**，DSL **0.4.0**。已在未修改的官方 1.9.2 API 上实际导入、发布和执行。
- 后端 Python **3.12**，PowerContext **1.2.0**、FastAPI **0.115.14**、uvicorn **0.34.3**、httpx **0.28.1**；全部依赖固定于 `uv.lock`。
- 无语言模型、Embedding、Rerank、知识库、现成插件或自定义插件依赖；无需安装模型提供商。
- 推荐 Docker Compose v2.24+，Linux x86_64，4 核 CPU、8 GiB 内存、至少 15 GiB 可用磁盘，以及下载镜像与 Python 依赖的网络。数据库和后端运行时不需要外部模型网络。
- 实际验证使用官方源码方式启动 Dify API，PostgreSQL 16.15、Redis 7.0.15 和本地配套后端；未运行 Dify Web 前端。Docker 配置作为标准部署入口提供，镜像构建需在有 Docker 的环境执行，验证范围详见 `evidence/README.md`。

## 从干净环境部署

以下命令从本仓库的 `dify/` 目录执行。所有运行数据、下载与本地配置都放在已忽略的 `.work/`、`.env` 或 Docker 数据卷。

### 1. 准备本地配置

```bash
cd dify
uv sync --locked --python 3.12
uv run --locked python -c 'import secrets; from pathlib import Path; Path(".env").write_text("PAWNSHOP_API_KEY=" + secrets.token_urlsafe(32) + "\n", encoding="utf-8")'
```

保留 `.env`，稍后需要把其中的 `PAWNSHOP_API_KEY` 填进 Dify 的 `BACKEND_KEY`。配置示例见 `.env.example`；不要把真实密钥提交到仓库。

### 2. 获取官方 Dify 并启动

```bash
git clone --depth 1 --branch 1.9.2 https://github.com/langgenius/dify.git .work/dify
cp .work/dify/docker/.env.example .work/dify/docker/.env
export PAWNSHOP_SOURCE_DIR="$PWD"
export PAWNSHOP_ENV_FILE="$PWD/.env"
export EXPOSE_NGINX_PORT=8089
docker compose --project-name dify-pawnshop \
  --env-file .work/dify/docker/.env \
  -f .work/dify/docker/docker-compose.yaml \
  -f deploy/compose.pawnshop.yml up -d --build
```

启动前按官方说明在 `.work/dify/docker/.env` 中设置自己生成的 `SECRET_KEY`、`DB_PASSWORD` 等部署参数。访问 `http://localhost:8089/install` 创建本地管理员，完成后进入工作台。首次启动需等待数据库迁移和各服务就绪。

后端容器名为 `pawnshop`，与 Dify 和 SSRF proxy 在指定网络中互通。覆盖配置将目的域名 `pawnshop` 的允许规则挂入官方 Squid 的 `conf.d/`，不需要关闭整个代理。工作流中的后端地址应使用 **`http://pawnshop:8787`**；容器内的 `localhost` 指向容器自身，不能代替该地址。

### 3. 导入、绑定和发布

1. 在 Dify 工作台选择“导入 DSL 文件”，导入本目录的 `pawnshop.yml`。只需这一个文件，不绑定知识库或插件。
2. 在工作流环境变量中设置 `BACKEND_URL=http://pawnshop:8787`，无末尾斜杠。
3. 设置 secret 类型的 `BACKEND_KEY`，值与本地 `.env` 中的 `PAWNSHOP_API_KEY` 完全一致。DSL 不携带真实密钥。
4. 保留 `ERROR_MESSAGE` 的异常提示。运行一次“账本”检查连通后，点击“发布”，打开 Dify 提供的 Web App 即可体验。
5. API 体验则在应用的“访问 API”页面创建 Workflow API Key；这是 Dify 应用 Key，与后端 Key 不同。

### 非 Docker 的后端启动方式

已有 Dify 实例时，可只运行后端：

```bash
set -a
. ./.env
set +a
export PAWNSHOP_DATA_DIR="$PWD/.work/powercontext"
uv run --locked uvicorn pawnshop.server:create_app --factory \
  --host 0.0.0.0 --port 8787 --workers 1
```

把 Dify 环境变量 `BACKEND_URL` 设为其 API/worker 可访问的此服务地址。远程或云端 Dify 需要可访问的 HTTPS 地址，不能使用你电脑的 localhost；同时须让 Dify 的 HTTP 出站策略允许该服务。云端接入需要自行托管后端，本作品不依赖作者提供的公共服务。

## 立即体验

每次运行填写三个输入：

- **通行证：** 自选 8–64 位英文字母、数字、下划线或连字符，例如 `my-weird-shop-2026`。同一通行证续玩，换一个通行证创建独立角色。它是游戏存档入口，知道它的人可以操作该存档；不要填写真实账号密码。
- **这次来做什么：** 估价、成交、赎回、账本、重开。
- **离谱物品：** 估价或赎回时填写，最多 120 字。成交使用上一份报价，不需要再次填写物品。

报价不会自动成交，也不消耗余额。接受附带代价后才选“成交”。赎回需支付原价加 3 币；余额不足时不会扣币。库存最多 4 件，满柜触发“离谱行长”或“奇物收藏家”。赎回解除对应代价，重开清空当前游戏而保留历史 Revision。

### 完整验证样例

初始条件：使用一个未使用过的通行证，或先执行“重开”。以下步骤使用同一通行证，每步可以关闭页面、开新页面或使用新的 Dify API user：

| 步骤 | 动作 | 物品 | 预期主要表现 |
| --- | --- | --- | --- |
| 1 | 账本 | 留空 | 0 币、空柜，无待确认报价 |
| 2 | 估价 | 一场忘记下完的雨 | 报价 27 币，说明室内云代价；余额仍为 0 |
| 3 | 成交 | 留空 | 余额 27，雨入柜，代价写入账本 |
| 4 | 账本 | 留空 | 新会话仍能看到雨与代价 |
| 5 | 估价 | 一只想辞职的影子 | 明确提起那场雨，老客加 2 币，本次报价 28 币 |
| 6 | 成交 | 留空 | 余额 55，两件藏品及其代价都在 |
| 7 | 赎回 | 一场忘记下完的雨 | 支付 30 币，余额 25，雨及其代价解除，影子保留 |
| 8 | 重开 | 留空 | 当前余额与柜子归零，下一次估价作为新一局 |

实际执行结果见 `evidence/live/dify-runs.json`。这是规则驱动的样例，不要求评审猜测开放式文本答案。

### 自动从 Dify API 验证

```bash
export DIFY_API_URL=http://localhost:8089/v1
read -rsp 'Dify Workflow API Key: ' DIFY_APP_API_KEY
export DIFY_APP_API_KEY
printf '\n'
uv run --locked python scripts/verify_dify.py --output .work/verification
```

脚本自动选择新通行证，8 步均调用 `/v1/workflows/run`，每步使用不同 Dify user，不直接调用后端来冒充工作流执行。输出保存工作流 Run ID、状态、节点步数、回应和断言结果，不保存认证头。

## 测试、重启与清理

```bash
uv run --locked python -m pytest -q tests
```

测试运行真实 PowerContext Runtime/SQLite，其中 HTTP 适配测试使用 FastAPI TestClient，不是 Dify 主机验收。真实 Dify 验收证据单独保存在 `evidence/`。

正常重启后端或 Dify 服务不会清空数据；Docker 模式的 Memory 文件保存在 `pawnshop_data` 卷。重复体验可换新通行证或执行“重开”。“重开”只清空当前局面，不删除历史证据。需要完全清理本套独立部署时，可在同样的 Compose 命令后执行 `down -v`；这会同时删除该独立项目的 Dify 与游戏数据，请仅对本次创建的 `dify-pawnshop` 项目执行。

## 异常和范围

- 后端 Key 错误、服务不可达或存储失败走异常分支，不把错误提示当作成功交易；先查账核实后再继续。
- 相同工作流请求的 HTTP 自动重试不会重复成交；不同操作不能共用同一请求 ID。手工再次点运行会产生新的 Dify Run ID，但没有待确认报价时再次成交不会扣记第二笔。
- 同一存档的并发旧上下文会被拒绝，避免覆盖新状态。后端声明使用一个 uvicorn worker，不提供多副本并发服务保证。
- 估价使用显式关键词规则与稳定散列。未命中特定关键词的物品使用通用荒诞规则；没有任意语义理解、模型生成剧情、支付或真实资产交易能力。
- 每次读取当前 Scope 的 Memory 条目寻找最新状态，交易也会追加 Revision。适用于短篇体验，不声称大规模玩家或无限历史的性能；历史显示仅最近八条，已保存 Revision 不随显示裁剪删除。

代码、规则、故事文案和 DSL 为本作品原创，未复制公开参考作品。Dify 使用其官方发布版，PowerContext 与其他库通过锁定依赖复用，未修改上游产品源码。

参考：[Dify 1.9.2](https://github.com/langgenius/dify/releases/tag/1.9.2)、[Dify 官方部署](https://github.com/langgenius/dify/tree/1.9.2/docker)、[PowerContext v1.2.0](https://github.com/oceanbase/powercontext/tree/powercontext-v1.2.0)。

# 研读台 ReadLedger · Q7 Qoder

导入课程/科研笔记 → 中文关键词与主题检索 → 收藏原文、写解读 → 导出带出处的 Markdown 报告。报告由选中的原文与个人解读组成，不调用模型编造总结。

**项目网站：[readledger-sa0015mll8y.qoder.zone](https://readledger-sa0015mll8y.qoder.zone)**。已通过 Qoder Sites 发布并设为任何人可访问，实测未登录浏览器可以打开。网站为作品展示与评审入口，真实应用在本地运行。

主要应用开发、测试、多轮调试和网站发布由 Qoder CLI CN 1.1.83 完成。Qoder UID：`1606898987615340`（用户提供）。协调助手的独立验证和少量修正单列于 [开发记录](QODER_DEVELOPMENT.md)。[验证样例](VERIFY.md) · [技术说明](TECHNICAL.md) · [证据目录](evidence/README.md)。

## 从空环境运行

实测：Ubuntu 24.04 / WSL2、Linux x86_64、Python 3.12、Windows Chrome 156.0.8078.80。需要 uv，首次安装需访问 Python 包仓库。应用运行无需 Qoder 登录、模型服务或 API Key。

```bash
cd qoder
uv sync --locked --python 3.12
uv run --locked python -m readledger
```

访问 **http://127.0.0.1:5000**，创建阅读项目，再导入内置演示笔记、上传 `.md`/`.txt` 或粘贴文本。数据库和表自动初始化，不依赖作者的已有数据库。默认仅绑定回环地址，debug 和自动重载关闭。更换端口可追加 `--port 5002`。

`uv.lock` 固定 Flask 3.1.3、pylibseekdb 1.4.0.post2、PyMySQL 1.2.0。binding 启动真实 seekdb，PyMySQL 通过 `connection_options()` 返回的 Unix socket 执行参数化 SQL；实测版本为 `5.7.25-OceanBase seekdb-v1.4.0.0`。

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `READLEDGER_DB_DIR` | `.work/data/readledger.db` | seekdb 持久化目录，重启保持相同路径 |
| `READLEDGER_AUDIT_FILE` | `.work/sql.jsonl` | 本地 SQL/参数/耗时/行数日志，搜索附段落 ID |

路径相对于启动目录，请从 `qoder/` 启动。原文、来源、主题、收藏和解读均在 seekdb；浏览器 cookie 只记住项目选择。全文检索和项目/主题过滤在数据库执行，没有 SQLite 或内存检索替代。

## 测试

先停止占用 5000 端口的应用；功能测试会启动自己的服务并使用空临时数据库，实际停止/重启后核对数据，不覆盖个人知识库。

```bash
uv run --locked python tests/test_functional.py
uv run --locked python -m review.test_recovery
```

第一条已通过 31 项功能断言与 4 项实际进程重启断言。第二条使用真实 seekdb、显式注入索引刷新错误：已持久写入的导入返回 503，失败重试不产生副本，恢复真实刷新后可检索原文；它不是实际供应商故障记录。

浏览器验证需要 Node.js 和 Playwright，仅用于验收，不是应用运行依赖。先另开终端启动应用，再执行：

```bash
cd review
npm ci
npx playwright install chromium
npm test
```

Linux 缺少浏览器系统库时按 Playwright 提示安装。支持 `BROWSER_PATH` 或脚本首个参数指定浏览器；第二个参数为应用 URL。例如从 `qoder/` 用 Windows Node 执行：

```powershell
node review/browser-check.mjs "C:\Program Files\Google\Chrome\Application\chrome.exe" http://127.0.0.1:5000
node review/site-check.mjs "C:\Program Files\Google\Chrome\Application\chrome.exe" https://readledger-sa0015mll8y.qoder.zone
```

已实际点击验证导入、去重、检索、收藏、编辑解读、下载报告、空项目隔离、切回与刷新、390px 窄屏；不把窄屏窗口声称为真实手机测试。

## 交付与发布

应用源码在 `readledger/`，Qoder 编写的 HTTP 测试在 `tests/`，协调助手的独立验证在 `review/`，展示站源码在 `website/`。Qoder 原生生成的 `.ReadLedger.qoder.site` 保留站点/部署标识与冻结页面哈希，未手工修改。发布与公开范围记录在 `evidence/publication.json`，未登录访问记录在 `site-public-checks.json`。

Qoder 实际可见开发事件在 `evidence/qoder-development.jsonl`、`qoder-revision.jsonl`，含 Write 内容哈希与工具结果，已移除思维链和邮箱。`qoder-development.cast`、`qoder-publication.cast`、`qoder-clean-publication.cast` 是真实 CLI PTY 终端录屏（asciicast v2），可用 `asciinema play -i 2 <文件>` 回放，也可直接阅读 JSON；未伪造 Qoder 桌面截图。

网站更新需在 Qoder CN 中用原生 `sites:sites-hosting` 技能，从本目录更新同一站点并再次发布；不要手写描述符或复制认证信息。评审结束前保留站点。分支为 `2026-competition-ecosystem`，提交平台填写本目录最终所在提交的 hash（`git rev-parse HEAD`）。

## 数据、重置与限制

内置三份笔记是 Qoder 为演示撰写的原创示例，均注明“【演示】”，不是实际论文或研究成果。没有预置数据库，导入和收藏必须实际执行。报告保留原文、文档标题和段落位置，个人解读单独标注。

重复体验可新建项目。完全重置先停止应用，再将 `.work/data/readledger.db` 移到备份位置后重启。运行时数据库、凭据、依赖与构建产物不入库。仅支持 UTF-8 文本/Markdown，不解析 PDF；请求体上限 16 MiB。IK 关键词查询可能因分词扩大命中，结果按文档/段落排序，不宣称语义问答。刷新可能需数秒到十余秒，失败可按提示重试。本作品是单机个人工具，没有多人认证服务。

没有真实用户人数、问卷或提效百分比数据；交付的是可核对的功能验收。参考：[seekdb binding](https://github.com/oceanbase/seekdb-bindings/tree/main/python)、[PyMySQL](https://pymysql.readthedocs.io/)、[Flask](https://flask.palletsprojects.com/)、[Qoder CN Sites](https://docs.qoder.cn/qoder/sites)。未复制外部业务工程或用户数据。

# 完整验证样例

## 初始条件与操作

按 README 安装并启动。从空数据库开始，或新建独立项目以隔离已有资料。内置数据来自 `readledger/app.py:get_sample_data`，不依赖作者本地文件或 API Key。

1. 新建“机器学习课程复习”项目，导入“【演示】人工智能导论笔记”和“【演示】科研方法论笔记”。文档数为两份；再次导入人工智能笔记提示重复，仍为两份。
2. 在“检索研读”搜索“机器学习”，应看到原文、标题、来源和 `#段落号`。分词可能命中多个段落，不要求固定排名。
3. 创建“概念定义”主题，把它分配给包含 `Tom Mitchell` 的完整定义段落；选择该主题过滤后，此段仍出现，未关联主题的其他段落不出现。过滤由 seekdb 执行。
4. 收藏此段，进入“收藏证据”，解读填“用原文说明学习与任务、性能、经验的关系，引用时保留出处。”。保存后页面显示新解读。
5. 进入“导出报告”，预览并下载 Markdown。内容应含选中原文、文档标题、段落位置、主题和个人解读，不应补写其他结论。
6. 新建空项目，旧文档、收藏、搜索和报告视图应清空；搜索“机器学习”无结果。切回原项目并刷新页面，选择和解读保留。
7. 停止服务，保持数据库目录不变后重启；文档、主题、收藏、解读与检索仍可读取。

来源关联可沿 `documents.id → paragraphs.document_id → bookmarks.paragraph_id` 核对，主题经 `paragraph_topics` 关联。`.work/sql.jsonl` 的 `type=search`、完整参数和 `paragraph_ids` 对应实际命中。

## 实际结果

| 检查 | 结果和证据 |
| --- | --- |
| 空状态、导入、去重、中文检索、主题、收藏、特殊字符、报告、隔离 | 31 项通过；`evidence/functional-tests.log` |
| 实际停止/重启后读取项目、文档、收藏、检索 | 4 项通过；同一日志后半段 |
| Chrome 点击完整流程与实际下载、切库、刷新、窄屏 | 通过；`browser-checks.json`、`app-*.png`、`sample-report.md` |
| 持久写入与索引刷新恢复 | 通过；`recovery-checks.json`；故障显式注入，数据库真实 |
| Qoder Sites 发布并公开 | 原生返回 published=true、policy.mode=public；`publication.json` |
| 新建未登录浏览器会话访问线上站点 | 通过；`site-public-checks.json`、`site-public.png` |

证据均在 `evidence/`。最终功能测试命令、退出码、时长与完整源码 SHA-256 在 `functional-command.json`；真实 SQL 在 `database.jsonl`。浏览器是 Windows Chrome 156.0.8078.80，窄屏为 390px 窗口，没有声称 Firefox 或真实手机测试。

## 重复执行

```bash
# 先停止占用5000端口的个人应用；测试自动使用临时数据库并重启
uv run --locked python tests/test_functional.py
uv run --locked python -m review.test_recovery
```

浏览器验收脚本与启动方式见 README。脚本创建独立命名项目，不要求数据库为空。手工重置可新建项目，或在服务停止后移动原数据库目录。线上网址 https://readledger-sa0015mll8y.qoder.zone 不依赖本地服务，已说明实际应用需本地启动。

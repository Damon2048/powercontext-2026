# 验证记录

2026 年 11 月 7 日的 `live/` 记录来自一次完整运行。MiniMax 国内 Chat Completions 接口返回 HTTP 200，响应模型为 `MiniMax-M3.1-Flash`，生成的 `orders.py` 原样保存在 [修改后快照](../example/after/orders.py)。

| 验收内容 | 核对文件 |
| --- | --- |
| 从空工作目录初始化、导入及调用各 CLI 入口 | `live/commands.json`、`live/summary.json` |
| seekdb 保存工程资料并查询六个必要来源 | `live/database.jsonl`、`live/initial-context.json` |
| MiniMax 使用检索结果和恢复的任务进度生成代码 | `live/minimax-request.json`、`live/minimax-response.json`、`live/minimax-edit.json`、`live/code.diff` |
| 固定目标测试由 9 项失败转为 9 项通过，前后各 6 项回归通过 | `live/before-verification.json`、`live/after-verification.json`、相应文本日志和 JUnit |
| PowerContext 从空状态保存进展，后续进程读取进展及已完成验证 | `live/powercontext.jsonl`、`live/resumed-context.json`、`live/final-context.json` |
| 重新导入后读取新规格，标记旧验证需要复核 | `live/changed-spec-context.json` |

对照 [修改前快照](../example/before/orders.py) 和修改后快照的 SHA-256，可核对模型输出、差异和测试结果对应同一次修改。前后报告还记录了测试与初始数据的相同摘要。日志与 JUnit 的行尾空白已整理。代码差异从两个快照生成。模型响应记录保留最终代码与用量统计。

从提交文件的干净副本安装依赖后，回放和 3 项模块测试均通过。[回放与模块测试记录](replay-verification.json)

`preflight/` 保存此前接口余额不足时的历史记录。当前验收以 `live/` 为准。复现命令见 [运行说明](../README.md)。

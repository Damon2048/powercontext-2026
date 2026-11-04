# 验证记录与当前验收状态

本目录保存实际执行的记录，不包含模型私有思维链、API Key 或认证头。当前 **尚未满足全部六项验收要求**，不能将该提交视为完整通过的参赛产物。

导出的日志与 JUnit 文件仅去除行尾空白，不改变测试结果或失败信息。

## 已执行的流程

- 从空工作目录初始化业务工程，使用真实本地 seekdb 导入规格、代码、测试和初始数据。
- SQL 查询返回六个必要来源，正文、文件、符号、行范围与摘要进入任务上下文；数据库实际版本查询及检索记录见 `preflight/database.jsonl`。
- 修改前目标测试有 9 个行为失败，无环境错误；6 个回归用例通过。命令、退出码、JUnit 与代码/测试/数据摘要保留于 `before-*` 文件。
- 将进行中的任务及测试结果写入 PowerContext Memory，重新启动 CLI 进程后读回，用于构造后续上下文；精确 Revision 见 `preflight/powercontext.jsonl` 和 `preflight/resumed-context.json`。
- 模块测试验证规格更新后重新导入、移除资料、跨进程状态使用及旧验证失效，实际结果见 `preflight/module-tests.log`。

## MiniMax 调用结果

实际向 MiniMax 提交了任务、数据库选出的上下文、固定测试及恢复的进度。请求正文见 `preflight/minimax-request.json`，其中不包含密钥。该请求返回 HTTP **402**，未返回代码修改；原始 HTTP 状态见 `preflight/minimax-error.json`。

脱敏诊断记录见 `preflight/provider-diagnostics.json`：国内生成接口返回 `insufficient balance (1008)`，国内额度接口返回 `no active token plan subscription`（2062）；国际站额度接口返回 `invalid api key`（2049）。这些是实际诊断请求的选定字段，不是完整原始响应。

因此未生成修改后快照、代码差异或通过的修改后测试，也未把失败调用当作 MiniMax 参与成功。总状态见 `preflight/status.json`。

## 完成验收所需操作

为对应账户激活 Token Plan 或提供有可用额度的凭据；国内、国际站的 Key 与 endpoint 需匹配。更新本机 `.env` 后，从 `minimax/` 执行：

```bash
uv run --locked python scripts/validate.py --env-file .env --mode live \
  --work .work/funded-live --export evidence/live
```

必须选择不存在的新工作目录。完整流程成功后，应将 `.work/funded-live/project/orders.py` 原样保留为 `example/after/orders.py`，与 `evidence/live/minimax-edit.json` 的输出摘要核对，再执行无需重新调用模型的复现：

```bash
uv run --locked python scripts/validate.py --mode replay \
  --work .work/replay --export evidence/replay
```

live 与 replay 均会检查测试及初始数据没有变化、目标行为由失败转为通过、回归通过，以及状态重启复用与规格更新。只有实际成功的流程和相应产物才能支持完整验收。

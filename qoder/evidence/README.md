# 实测证据

| 文件 | 内容 |
| --- | --- |
| `functional-command.json` | 最终测试命令、退出码、时长、完整应用源码 SHA-256 |
| `functional-tests.log` | 31 功能断言与 4 实际进程重启断言 |
| `database.jsonl` | 最终测试的真实 seekdb SQL、参数、耗时/行数；搜索附段落 ID |
| `browser-checks.json`、`browser-tests.log` | Chrome 真实点击流程、下载、隔离、刷新和窄屏 |
| `app-desktop.png`、`app-mobile.png`、`app-report.png` | 实际应用截图；窄屏不表示手机硬件测试 |
| `sample-report.md` | 浏览器实际下载报告，包含完整原文和出处 |
| `recovery-checks.json`、`recovery-tests.log` | 真实数据库、显式注入刷新错误的恢复验证，不是实际供应商故障 |
| `qoder-development.jsonl`、`qoder-revision.jsonl`、`qoder-record-index.json` | 实际可见开发记录及哈希，保留早期失败与修复 |
| `qoder-development.cast`、`qoder-publication.cast`、`qoder-clean-publication.cast` | 真实 CLI PTY 终端录屏；包含原站点干净版本更新，asciicast v2，可回放或读 JSON |
| `coordinator-fixes.patch` | 协调助手少量修正，区分于 Qoder 主要实现 |
| `publication.json` | 原生 Sites published=true 与公开访问策略 |
| `site-public-checks.json`、`site-public.png` | 新建未登录浏览器访问真实线上网址 |
| `site-local-checks.json`、`site-local.png` | 发布前本地展示站检查，与线上证据分开 |

全部资料来自原创演示数据，没有真实用户笔记、邮箱或密钥。JSONL 移除私有思维链；Write 用原始内容哈希定位，最终代码随仓库提交。`review/export_qoder_records.py` 说明导出方式，原始内部流日志留在忽略的 `.work/`，不是运行依赖。

网站源码 SHA-256 与原生描述符 indexSha256 一致，不把本地构建或上传当成发布。完整操作见上层 VERIFY.md。

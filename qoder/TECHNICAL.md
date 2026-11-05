# 技术说明：ReadLedger

**流程。** 把查笔记与整理阅读报告连起来：导入文本/Markdown，按中文关键词和主题检索，收藏原文并写解读，导出有出处的 Markdown。没有生成式总结或外部模型 API。

```mermaid
flowchart LR
  A[浏览器证据工作台] --> B[Flask API]
  B --> C[PyMySQL 参数化 SQL]
  C --> D[真实 seekdb：全文与项目主题过滤]
  D --> A
  E[Qoder CN：主要开发与调试] --> B
  E --> F[Qoder Sites：公开展示站]
```

**数据层。** pylibseekdb 1.4.0.post2 启动本地实例，PyMySQL 1.2.0 经 `connection_options()` 的 Unix socket 连接。实测 SQL 版本为 `5.7.25-OceanBase seekdb-v1.4.0.0`。六张表 `projects / documents / paragraphs / topics / paragraph_topics / bookmarks` 保存原文、来源位置、主题与证据解读。索引为 `FULLTEXT INDEX ft_paragraph_content(content) WITH PARSER ik`；`MATCH(p.content) AGAINST(%s)` 加项目 ID、可选主题关联在 seekdb 内执行，结果按文档/段落排序。

**一致性。** `(project_id, content_hash)` 唯一键去重，文档与段落原子提交；导入后显式刷新索引。写入已成功但刷新失败返回 503，重试刷新不产生副本。收藏和主题关联校验项目归属，RLock 保护复合写操作。cookie 仅记住项目选择，实际进程重启验证数据复用。

**交互。** 用户原文以纯文本转义；项目代次屏蔽旧项目响应，查询和报告各自的序号避免干扰其他界面刷新。报告逐行引用原文，文档标题与段落位置可核对，解读独立标记。主要 SQL 记录参数、耗时和行数，搜索附命中段落 ID。

**Qoder 分工。** 主要应用、测试、展示站与多轮修复由 Qoder CLI CN 1.1.83 完成，协调助手提供任务书、独立验收及单列的少量修正。最终网站由原生 Sites 技能发布并设公开，冻结页面哈希与源码一致。UID、会话事件、真实 PTY 终端录屏、发布状态和未登录访问记录随作品交付。

**实测。** Ubuntu 24.04/WSL2、Python 3.12；Windows Chrome 156.0.8078.80。31 功能 + 4 实际重启断言通过，浏览器导入至下载、切库、刷新、390px 窄屏与线上未登录访问通过。恢复测试使用真实数据库和显式注入的刷新错误。无真实用户人数或提效百分比。仅支持关键词全文检索、文本/Markdown与单机个人使用，不声明 PDF 解析、语义问答或多人鉴权。

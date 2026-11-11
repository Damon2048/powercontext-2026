---
title: Sources 与采集
description: 采集证据、查看 Source 记录并配置后续处理。
---

# Sources 与采集

Sources 在信息被筛选为知识之前保留证据。Content Source 保存采集的文本，其他 Source 类型可引用 Connector 提供的材料。
Work Contract 和 Task Outcome 也会保留 Source 证据。

## 采集与检查

1. 选择已有 Scope。[API Quick Start](../develop/api-quickstart.md)演示通过 `POST /v1/sources/content` 采集内容，
   并保留返回的 Source 引用。
2. 使用 `GET /v1/scopes/{scope_id}/sources` 浏览 Source journal，再通过
   `GET /v1/scopes/{scope_id}/sources/{source_type}/{source_id}` 读取选中的 Source。
3. 将符合条件的证据处理为 Memory，需要配置生成模型，并启用定时处理或显式执行 Memory flush。
   步骤见[启用提取与向量搜索](../get-started/configure-models.md)。

采集成功表示证据已保存，不表示提取成功，也不表示内容一定值得长期保留。
通过 Source 引用追溯生成结果的输入。不要在同一身份下修改内容并重试采集，将其当作新的观察。

## 选择采集入口

- Agent Prompt Hook：在[接入指南](../integrations/index.md)中选择宿主对应的采集开关。
- 文件与对象存储：使用 [OpenDAL Connector](ingest-text-files-with-opendal.md)。
- Scope Profile 的主体证据：按 [Scope Profile](use-profiles.md)写入。
- 应用或评测事件：使用应用对应适配器；[Bub 采集](../integrations/evaluation.md)需要显式启用。

Source 读写受所选 [Scope 与访问策略](scopes-and-access.md)约束。

## 完整 PDF 页证据

`powercontext.sources.pdf_pages` 提供离线全文解析和页级 Source Definition。每个物理页（包括空白页）保留原文档
SHA-256、从 1 开始的物理页码和完整可提取文本。注册 Definition 后，可以通过 Observation 入库，再由配置的
pipeline 写入 Memory。搜索返回真实 Memory 条目的精确 citation；公开样例的引用检查不代表解析质量或 Recall@20 达标。

普通 Memory 正文上限为 8,192 UTF-8 字节；全部直接 Source 引用均为 `pdf-page` 的正文上限为 4 MiB。超过预算时
写入明确失败，不截断页面。该规则用于写入、内容哈希校验和索引重建，既有短条目的编码和哈希不变。检索会读取当前
Scope 的页面清单并离线重排，成本随页数和总文本量增长；单页预算不限制整个 Scope 的存储或查询开销。

解析器按每个标记 Span 使用 PDF 内的 `/ActualText`，支持命名属性与 Form 调用，不改写全局字体映射或猜测缺字，
并将标准 Unicode 连字展开为对应字母。
原始 Source 不会被升级后的解析结果覆盖。同一文档、摘要和物理页的既有记录如与新提取结果不同，重新采集会报告身份
冲突；应保留旧证据，并在独立 Scope 中重新采集，不要自动改写历史引用。

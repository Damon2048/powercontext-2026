# Local Lens：浏览器端迷你知识库

输入文本文档，在浏览器 Worker 内完成 embedding，再把原文、向量和元数据写入真实 seekdb。查询也由浏览器生成向量；seekdb 在数据库内完成全文与向量融合，页面展示排序与原文。

**默认自动模式：WebGPU + FP16 优先，不可用时降级到 WASM + INT8。** FP32 用于对照实验。当前固定运行时的 INT8 图在 WebGPU 上存在数值一致性问题，因此显式选择 INT8 时使用 WASM；没有把能执行但质量错误的 GPU 结果当作优化成果。

## 环境

- 数据库与 Web 服务：Linux x86_64、Python 3.12、Node.js 22+、npm、uv、curl。实际后端运行于 Ubuntu 24.04 / WSL2。
- 用户浏览器：现代 Chrome / Edge。WebGPU 需要安全上下文，`http://localhost` 或 `http://127.0.0.1` 可用；远程访问需要 HTTPS。
- 本机至少建议 8 GiB 内存、2 GiB 可用磁盘；首次安装和模型获取需要访问 npm、PyPI、Hugging Face。运行阶段不调用云端推理服务。
- 实际浏览器验收为 Windows Chrome，物理 GPU 为 NVIDIA Ampere；数据库和 Node 服务在同一机器的 WSL2 内。结果与限制见 `TECHNICAL.md` 和 `evidence/`。

## 从干净环境启动

所有命令从本目录执行：

```bash
cd stepfun
npm ci
uv sync --project database --locked --python 3.12
npm run models
```

`npm run models` 从 `model.json` 的固定 Hugging Face commit 下载公开 ONNX 文件到 `public/models/`，记录每个文件的实际字节数与 SHA-256。文件不放入 Git；下载脚本、源版本与模型文件清单完整交付。脚本保留本地已下载文件；如要重新获取，先移走对应文件。

先在终端 A 启动数据库：

```bash
npm run database
```

看到 `Real seekdb ready on loopback MySQL port 2889` 后，在终端 B 启动 Web 应用：

```bash
npm start
```

访问 **http://127.0.0.1:8790**。默认不需要账户、API Key 或远程服务。`PORT` 可修改 Web 端口，`SEEKDB_PORT` 可修改本地数据库协议端口；两端需要一致。`SEEKDB_DATA_DIR` 可修改数据库目录。

数据库使用 `pylibseekdb==1.4.0.post2` 启动真实 seekdb 本地实例。其 Unix socket 通过一个只转发字节的本机 TCP 适配层暴露给 `seekdb@1.4.0` JavaScript SDK；适配层不实现 SQL、不保存另一份数据、不计算向量、不处理检索排序。所有数据和索引位于 seekdb。此方式规避部分 WSL 环境下 Node 原生嵌入式 binding 的 TLS/线程限制。

`npm ci` 的配置跳过不需要的 ONNX Runtime Node CUDA 下载；应用只在浏览器导入 Transformers.js，Node 服务不运行 embedding。

## 体验完整流程

1. 保留“自动 · FP16 / INT8”，点击“加载模型”。界面显示实际后端、实际精度；不具备 WebGPU 或 FP16 能力时提示降级原因。
2. 点击“试试 16 篇内置英文语料”，或选择多个 `.txt` / `.md` 文件，也可以粘贴文本并命名。进度条展示浏览器向量化进度。
3. 完成写入和索引刷新后，输入 `Why is Mars red?`，选择“混合检索”。应能看到火星相关原文。可切换仅向量、仅全文进行对照。
4. 新增笔记：`The orbital lantern repair code is LENS-482. Hold the copper switch for nine seconds to reset the orbital lantern.`，导入完成后查询 `LENS-482`，应看到新笔记。
5. 重复导入同一内容，片段数不增加。新建另一知识库，查询不应看到旧库资料；再切回原库即可继续检索。
6. 刷新页面，知识库和模式选择由浏览器保存；数据仍来自 seekdb。关闭并重新启动两个服务，已导入集合仍可用。

内置语料 `data/corpus.json` 与查询相关性标注 `data/queries.json` 为本作品原创；没有预先保存的向量，首次体验必须由浏览器计算。示例以英文为主，MiniLM 的中文语义效果有限，不把该英文小样本结果解释为通用中文质量。

## 模型、索引与状态

- 模型：`Xenova/all-MiniLM-L6-v2`，commit `751bff37182d3f1213fa05d7196b954e230abad9`，Apache-2.0。使用上游发布的 FP32、动态 INT8 和 FP16 ONNX 变体；mean pooling、L2 normalization、384 维、最大 256 tokens。
- 文本按最多 200 个 Unicode 字符切成原文片段，避免长段落越过模型输入预算；不以模型改写原文。相同文本按内容散列去重；同名文件内容变化作为新文档追加，不宣称文件原位替换。
- 每个知识库和精度使用独立 seekdb 集合 `browser_<name>_<precision>`，避免混合不一致的向量空间。元数据保存来源、标题、模型与版本、精度。
- `seekdb-js` 创建 384 维 cosine 向量索引及全文索引。混合检索调用 `collection.hybridSearch`，由 `DBMS_HYBRID_SEARCH` 在 seekdb 内生成融合 SQL、执行 RRF 排序；前端和 Node 都不自行拼接两路排名。
- 每批增量写入完成后执行 `CALL dbms_index_manager.refresh()`。只有刷新成功才确认导入完成；不把 SDK 的兼容性 no-op 当作刷新成功。
- Node 按顺序执行数据库操作，防止混合检索的会话变量被并发请求覆盖。页面忙碌时禁止切库，完成后按实际精度更新计数。
- 模型实例在 Worker 中复用；切换精度会释放旧模型。刷新页面会重新建立模型实例，浏览器缓存模型文件。

## 性能与质量复现

```bash
npx playwright install chromium
# Linux 缺少系统库时，可按 Playwright 官方步骤安装系统依赖：
# npx playwright install --with-deps chromium
npm run test:browser
```

使用本机已安装的 Chrome 时设置 `BROWSER_PATH`。Windows 可直接使用 Node 运行脚本并指定浏览器路径：

```powershell
node scripts/benchmark.mjs "C:\Program Files\Google\Chrome\Application\chrome.exe"
```

数据库和 Web 服务需要先启动。基准会创建独立 `bench...` 集合，固定 16 篇文档、8 个查询、每配置 3 次重复，并对两个量化/基线精度、批处理和刷新策略分别测量。它还启动禁用 WebGPU 的浏览器，实际验证 WASM 降级、两次增量写入和重复导入去重。全部推理均由页面的同一 Worker 执行。

`evidence/benchmark-raw.json` 保留逐次时间与结果，`scripts/report.mjs` 汇总中位数、Recall@3、nDCG@3 及压缩比。首次模型加载、冷推理与预热后请求分开记录。脚本禁止浏览器访问本机以外的网络；运行中模型文件和 WASM 资源均从本地提供。

```bash
node scripts/report.mjs
npm run build
```

`build` 验证浏览器与 Worker 产物可打包；本地使用 `npm start`，它同时提供 API 与 Vite 页面。模型文件、数据库、依赖和构建产物都被 Git 忽略。

页面操作与持久化可单独复现：先运行 `node scripts/ui-test.mjs`，停止两个服务后按原目录重启，再运行 `node scripts/restart-check.mjs`。两个脚本也支持 `BROWSER_PATH` 或第一个参数指定 Chrome 路径。后一个脚本只查询此前导入的笔记，不重新写入数据；需在同一设备/后端下运行，以选择相同精度集合。

ONNX 量化图检查可用 `uv run --no-project --with onnx==1.18.0 python scripts/inspect_models.py`，只读取图结构，不执行服务器端推理。

## 重置与限制

- 界面支持创建和切换知识库；删除可通过 `DELETE /api/collections/<完整集合名>`，仅接受应用命名空间。重启不自动删除数据。
- 完全重置：先停止两个服务，再移走 `.work/store` 和 `.work/database`，重新启动；更稳妥的重复体验方式是创建新知识库。
- 服务仅绑定本机回环地址，不是多租户线上托管系统。浏览器 session/localStorage 只记住选择，不充当文档或向量数据库。
- FP16 需要 `shader-f16`；没有这个特性、WebGPU 初始化失败或不支持该模型时自动使用 INT8/WASM，并显示实际状态。INT8/WebGPU 在本次固定运行时未通过一致性核验，已禁用。
- 基准语料很小，性能和质量不能外推到大规模知识库或其他硬件；软件 WebGPU 的诊断不作为硬件加速结论。端到端计时为客户端检索入口到结果数据可展示，含查询推理、网络和数据库，不含人的输入时间。
- 首次运行模型文件来自网络下载，但不向网络推理 API 发送文档或查询。原文和向量会写入本机 seekdb，并非“数据从不离开浏览器”。

来源：[模型](https://huggingface.co/Xenova/all-MiniLM-L6-v2/tree/751bff37182d3f1213fa05d7196b954e230abad9)、[Transformers.js](https://huggingface.co/docs/transformers.js)、[seekdb-js](https://github.com/oceanbase/seekdb-js)、[seekdb Python binding](https://github.com/oceanbase/seekdb-bindings/tree/main/python)。应用代码与评测语料原创，未修改这些上游项目的源码。

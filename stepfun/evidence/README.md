# 实测证据

所有 embedding 结果均在提交应用的真实浏览器 Worker 中计算，数据库为真实 seekdb；没有云端推理、Node/Python embedding、预计算结果回放或内存检索替代。

| 文件 | 内容 |
| --- | --- |
| `model-files.json` | 固定模型版本的实际文件字节数、SHA-256、同口径总体积和压缩比 |
| `quantization.json` | 只检查 ONNX 图的算子与 initializer 类型，不执行模型推理 |
| `benchmark-raw.json` | 同一设备和 Chrome 的逐次实测；含首次加载、下载 ResourceTiming、冷推理、各阶段耗时、每个查询的结果和质量指标 |
| `summary.json` / `performance.md` | 原始数据的中位数/质量汇总，使用 `scripts/report.mjs` 生成 |
| `ui-checks.json` | 从实际页面按钮执行导入、检索、增量写入、去重、切库、页面刷新及窄屏检查 |
| `restart-check.json` | 停止并重启两个服务后，由新浏览器进程查询此前笔记的实际结果；记录中的知识库来自重启前的 UI 验证 |
| `gpu-compatibility.json` | 同设备的 WebGPU 数值一致性诊断，解释禁用 INT8/WebGPU 的依据 |
| `ui-desktop.png` / `ui-mobile.png` | 实际页面截图，窄屏截图是窗口尺寸测试，不冒充手机硬件性能 |
| `retrieval.jsonl` | 与固定基准集合对应的实际 seekdb-js 请求方式、查询、耗时和返回 ID |
| `database-info.json` | 应用连接的真实 seekdb 版本和模型配置 |
| `refresh-sql.jsonl` | 应用执行的实际索引刷新与版本查询日志；不是完整服务端审计日志 |

基准使用 Windows Chrome 156.0.8078.80、真实 NVIDIA Ampere WebGPU；FP32、INT8、FP16 的最终质量比较均在同一浏览器版本和设备上。运行时固定为 Transformers.js 3.8.1。所用 CPU、内存、特性、批大小、重复次数都保存在原始文件中。

默认自动模式的降级验证使用另一个 Chrome 进程，传入 `--disable-gpu --disable-blink-features=WebGPU` 真正禁用该浏览器能力，未修改 `navigator.gpu` 或伪造推理结果。其完整导入及检索仍通过；原始文件的 `fallback` 字段记录实际 WASM/INT8 结果和增量计数。

`blockedOrigins` 和 `browserErrors` 均为空。测试阻止任何非本机浏览器网络请求；所有文档和查询向量仍可生成。模型获取时从 Hugging Face 下载公开文件，与运行时的推理位置不同。

混合检索 Recall@3/nDCG@3 为 0.875，纯向量为 1.000；这不是完美的混合排序，报告没有隐藏该差异。FP16/INT8 与对应 FP32 的指标变化为 0。只有 8 个单相关文档查询，不能作为广泛语义检索的质量保证。

复现：先按主 README 启动数据库和应用，再运行 `npm run test:browser`（或为脚本指定本机 Chrome 路径），最后运行 `node scripts/report.mjs`。UI 体验验证可以运行 `node scripts/ui-test.mjs`，也可以按主 README 的样例手工操作。全部基准集合独立命名，不依赖作者已有数据库。

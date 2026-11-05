import { readFile, writeFile } from 'node:fs/promises';
const root=new URL('../',import.meta.url);
const raw=JSON.parse(await readFile(new URL('evidence/benchmark-raw.json',root)));
const model=JSON.parse(await readFile(new URL('evidence/model-files.json',root)));
const median=values=>{const a=[...values].sort((x,y)=>x-y);return a.length%2?a[(a.length-1)/2]:(a[a.length/2-1]+a[a.length/2])/2};
const mean=values=>values.reduce((a,b)=>a+b,0)/values.length;
const rows=raw.rows.map(row=>{
 const imports=row.trials.map(t=>t.import);const queries=row.trials.flatMap(t=>t.results);
 return {label:row.label,actualDtype:row.load.dtype,backend:row.load.backend,batch:row.batchSize,
  modelBytes:model.sizes[row.load.dtype],loadMs:row.load.loadMs,downloadMs:row.load.downloads.reduce((s,d)=>s+d.ms,0),coldEmbedMs:row.coldEmbeddingMs,
  embedMs:median(imports.map(x=>x.embedMs)),throughput:median(imports.map(x=>x.chunks*1000/x.embedMs)),
  writeMs:median(imports.map(x=>x.writeMs)),refreshMs:median(imports.map(x=>x.refreshMs)),
  queryEmbedMs:median(queries.map(x=>x.queryEmbedMs)),searchMs:median(queries.map(x=>x.searchMs)),endToEndMs:median(queries.map(x=>x.endToEndMs)),
  hybridRecall:mean(queries.map(x=>x.hybrid.recall)),hybridNdcg:mean(queries.map(x=>x.hybrid.ndcg)),
  vectorRecall:mean(queries.map(x=>x.vector.recall)),vectorNdcg:mean(queries.map(x=>x.vector.ndcg))};
});
if(!raw.fallback)throw new Error('Fallback validation is missing');
if(raw.blockedOrigins.length||raw.browserErrors.length)throw new Error('Unexpected external network or browser errors');
const summary={conditions:raw.conditions,modelBytes:model.sizes,compression:model.compression,rows,fallback:{backend:raw.fallback.first.info.backend,dtype:raw.fallback.first.info.dtype,reason:raw.fallback.first.info.fallbackReason,counts:[raw.fallback.first.count,raw.fallback.second.count,raw.fallback.repeated.count]},externalOrigins:raw.blockedOrigins};
await writeFile(new URL('evidence/summary.json',root),JSON.stringify(summary,null,2)+'\n');
const f=x=>x.toFixed(2);
const table=['| 配置 | 模型 MB | 吞吐 片段/s | 文档推理 ms | 写入 ms | 刷新 ms | 查询推理 ms | DB 检索 ms | 查询端到端 ms | 混合 R@3 / nDCG@3 | 向量 R@3 / nDCG@3 |','|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|',...rows.map(r=>`| ${r.label} | ${f(r.modelBytes/1e6)} | ${f(r.throughput)} | ${f(r.embedMs)} | ${f(r.writeMs)} | ${f(r.refreshMs)} | ${f(r.queryEmbedMs)} | ${f(r.searchMs)} | ${f(r.endToEndMs)} | ${r.hybridRecall.toFixed(3)} / ${r.hybridNdcg.toFixed(3)} | ${r.vectorRecall.toFixed(3)} / ${r.vectorNdcg.toFixed(3)} |`)];
let text='# 性能与质量实测\n\n'+table.join('\n')+'\n\n';
text+='同一设备、浏览器、16 篇原文、8 个查询；每配置 3 次导入与 24 个查询样本。时间使用中位数；质量是全部查询样本均值。MB = 1,000,000 字节。模型体积为一种权重加相同的分词器/配置文件。原始样本见 benchmark-raw.json。\n\n';
text+=`设备：${raw.conditions.cpu}，${raw.conditions.logicalCpus} 逻辑核，浏览器侧内存 ${f(raw.conditions.memoryBytes/2**30)} GiB；${raw.conditions.os}；Chrome ${raw.conditions.browser}；${raw.conditions.adapter?.vendor}/${raw.conditions.adapter?.architecture}。${raw.conditions.gpuNote}\n\n`;
text+='| 配置 | 首次加载 ms | 模型下载 ResourceTiming 合计 ms | 冷推理 ms |\n|---|---:|---:|---:|\n'+rows.map(r=>`| ${r.label} | ${f(r.loadMs)} | ${f(r.downloadMs)} | ${f(r.coldEmbedMs)} |`).join('\n')+'\n\n';
text+='下载时间为浏览器从本地 HTTP 服务取得模型文件的 ResourceTiming 合计（并行请求可能重叠），不是公网下载带宽；首次加载包含模型解析、运行时初始化与上述下载，不能把二者相加。冷推理是首次短句调用；表中其余推理已预热，复用 Worker 内模型实例。端到端为查询推理、HTTP 往返、数据库查询到可展示数据，不含人工输入。\n\n';
const batch=rows.find(r=>r.label==='q8-wasm-b4'),every=rows.find(r=>r.label==='q8-wasm-refresh-each');
text+=`相同 INT8/WASM、batch=4 下，统一刷新比逐片段刷新减少 ${f((1-batch.refreshMs/every.refreshMs)*100)}% 刷新时间；其他条件不变。批处理对比请比较 q8-wasm-b1 与 q8-wasm-b4，结果只适用于该小样本，不预设批越大越快。INT8 压缩比 ${f(model.compression.q8)}×，FP16 压缩比 ${f(model.compression.fp16)}×。\n\n`;
text+=`禁用 WebGPU 的独立浏览器实际选择 ${summary.fallback.backend}/${summary.fallback.dtype}；先导入 8 篇，再追加 8 篇，重复追加后计数依次为 ${summary.fallback.counts.join(' / ')}，并检索到新增的 Mars 原文。\n\n`;
text+='质量基准仅有 8 个单相关文档查询；同时报告纯向量与混合结果，避免全文命中掩盖 embedding 差异。未将检索结果或向量预计算在服务端供应用回放。\n';
await writeFile(new URL('evidence/performance.md',root),text);
console.log(table.join('\n'));

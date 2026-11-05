import { chromium } from 'playwright';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import os from 'node:os';
const base = process.env.APP_URL || 'http://127.0.0.1:8790';
const executablePath = process.env.BROWSER_PATH || process.argv[2];
const output = new URL('../evidence/',import.meta.url); await mkdir(output,{recursive:true});
const corpus=JSON.parse(await readFile(new URL('../data/corpus.json',import.meta.url)));
const queries=JSON.parse(await readFile(new URL('../data/queries.json',import.meta.url)));
const browser=await chromium.launch({...(executablePath?{executablePath}:{}),headless:true,args:['--no-sandbox','--enable-unsafe-webgpu',...(process.env.SOFTWARE_GPU==='1'?['--use-angle=swiftshader']:[])]});
const errors=[],blocked=[],requests=new Set(),rows=[];
const conditions={time:new Date().toISOString(),browser:browser.version(),os:os.platform()+' '+os.release(),cpu:os.cpus()[0].model,logicalCpus:os.cpus().length,memoryBytes:os.totalmem(),documents:corpus.length,queries:queries.length,repeats:3,threadLimit:4,model:JSON.parse(await readFile(new URL('../model.json',import.meta.url)))};
function metric(ids,relevant,k=3) { const got=ids.slice(0,k);const recall=relevant.filter(id=>got.includes(id)).length/relevant.length;const dcg=got.reduce((v,id,i)=>v+(relevant.includes(id)?1/Math.log2(i+2):0),0);const ideal=Array.from({length:Math.min(k,relevant.length)},(_,i)=>1/Math.log2(i+2)).reduce((a,b)=>a+b,0);return {recall,ndcg:dcg/ideal}; }
const configs=[
 {label:'fp32-wasm-b1',dtype:'fp32',backend:'wasm',batchSize:1},
 {label:'q8-wasm-b1',dtype:'q8',backend:'wasm',batchSize:1},
 {label:'q8-wasm-b4',dtype:'q8',backend:'wasm',batchSize:4},
 {label:'q8-wasm-refresh-each',dtype:'q8',backend:'wasm',batchSize:4,refreshEvery:true},
 {label:'fp32-webgpu-b4',dtype:'fp32',backend:'auto',batchSize:4},
 {label:'fp16-webgpu-b4',dtype:'fp16',backend:'auto',batchSize:4},
];
async function contextPage(owner) {
 const context=await owner.newContext({viewport:{width:1440,height:1000}});
 await context.route('**/*',async route=>{const url=new URL(route.request().url());if(!['127.0.0.1','localhost'].includes(url.hostname)){blocked.push(url.origin);await route.abort();}else{requests.add(url.pathname);await route.continue();}});
 const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));await page.goto(base);await page.waitForFunction(()=>window.lab);return {context,page};
}
try {
 const {context:probeContext,page:probe}=await contextPage(browser);
 conditions.adapter=await probe.evaluate(async()=>{const a=await navigator.gpu?.requestAdapter();return a?{vendor:a.info.vendor,architecture:a.info.architecture,device:a.info.device,description:a.info.description,features:[...a.features]}:null});
 conditions.gpuNote=conditions.adapter?.architecture==='swiftshader'?'Software WebGPU adapter; not hardware acceleration.':'Physical browser GPU adapter; see vendor/architecture/device.';
 const fp16=await probe.evaluate(()=>window.lab.inference({op:'load',dtype:'fp16',backend:'auto',batchSize:4}));
 conditions.fp16Attempt=fp16;
 await probeContext.close();
 for (let ci=0;ci<configs.length;ci++) {
  const config=configs[ci];const {context,page}=await contextPage(browser);
  const load=await page.evaluate(config=>window.lab.inference({op:'load',...config}),config);
  // Record the first cold inference separately; warm measurements never include model creation.
  const cold=await page.evaluate(config=>window.lab.inference({op:'embed',texts:['A short warm-up sentence.'],...config}),config);
  const row={...config,load,coldEmbeddingMs:cold.embedMs,trials:[]};
  for(let trial=0;trial<3;trial++) {
   const kb=`bench${Date.now().toString(36)}${ci}${trial}`;
   const imported=await page.evaluate(async({corpus,config,kb})=>window.lab.importDocuments(corpus,{...config,kb},config.refreshEvery||false),{corpus,config,kb});
   const results=[];
   for (const q of queries) {
    const result=await page.evaluate(async({q,config,kb})=>{
      const hybrid=await window.lab.search(q.query,{...config,kb},'hybrid',3);
      const vector=await window.lab.search(q.query,{...config,kb},'vector',3);
      return {hybrid,vector};
    },{q,config,kb});
    const hybridIds=result.hybrid.result.metadatas[0].map(m=>m.source);
    const vectorIds=result.vector.result.metadatas[0].map(m=>m.source);
    results.push({query:q.query,relevant:q.relevant,hybridIds,vectorIds,hybrid:metric(hybridIds,q.relevant),vector:metric(vectorIds,q.relevant),queryEmbedMs:result.hybrid.queryEmbedMs,searchMs:result.hybrid.searchMs,endToEndMs:result.hybrid.totalMs});
   }
   row.trials.push({kb,import:imported,results});
   console.log(config.label,'trial',trial,'import',Math.round(imported.totalMs),'ms');
   await writeFile(new URL('benchmark-raw.json',output),JSON.stringify({conditions,rows:[...rows,row],blockedOrigins:blocked,requestedPaths:[...requests],browserErrors:errors},null,2)+'\n');
  }
  rows.push(row);await context.close();
 }
 // Genuine no-WebGPU environment: separate browser launched with WebGPU disabled.
 const fallbackBrowser=await chromium.launch({...(executablePath?{executablePath}:{}),headless:true,args:['--no-sandbox','--disable-gpu','--disable-blink-features=WebGPU']});
 const {context,page}=await contextPage(fallbackBrowser);
 const fallback=await page.evaluate(async corpus=>{
  const config={kb:'fallback'+Date.now().toString(36),dtype:'auto',backend:'auto',batchSize:4};
  const first=await window.lab.importDocuments(corpus.slice(0,8),config);
  const second=await window.lab.importDocuments(corpus.slice(8),config);
  const repeated=await window.lab.importDocuments(corpus.slice(8),config);
  const result=await window.lab.search('Why is Mars red?',config,'hybrid',3);
  await window.lab.api('collections',{...config,dtype:second.info.dtype,kb:'isolated'+Date.now().toString(36)});
  return {config,first,second,repeated,result};
 },corpus);
 console.log('fallback',fallback.first.info.backend,fallback.first.count,fallback.second.count,fallback.repeated.count);
 if(fallback.first.info.backend!=='wasm'||fallback.second.count!==16||fallback.repeated.count!==16||!fallback.result.result.metadatas[0].some(m=>m.source==='mars'))throw new Error('Fallback/incremental/deduplication validation failed');
 await context.close();await fallbackBrowser.close();
 const report={conditions,rows,fallback,blockedOrigins:blocked,requestedPaths:[...requests],browserErrors:errors};
 await writeFile(new URL('benchmark-raw.json',output),JSON.stringify(report,null,2)+'\n');
 console.log('Benchmark complete; all inference ran in browser workers.');
} finally { await browser.close(); }

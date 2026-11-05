const modelInfo = await fetch('/api/info').then(r => r.json());
export { modelInfo };
let worker = null; let sequence = 0; const pending = new Map();
export let progressHandler = () => {};
export function onProgress(fn) { progressHandler = fn; }
export function resetWorker() { if (worker) worker.terminate(); worker = null; }
export function inference(args) {
  if (!worker) {
    worker = new Worker(new URL('./embedding.worker.js', import.meta.url), { type:'module' });
    worker.onmessage = ({ data }) => {
      if (data.id) { const request = pending.get(data.id); pending.delete(data.id); data.error ? request.reject(new Error(data.error)) : request.resolve(data.result); }
      else progressHandler(data);
    };
    worker.onerror = error => { for (const request of pending.values()) request.reject(new Error(error.message)); pending.clear(); };
  }
  const id = ++sequence;
  return new Promise((resolve,reject) => { pending.set(id,{resolve,reject}); worker.postMessage({id,...args}); });
}
export async function api(route, body, method='POST') {
  const response = await fetch('/api/' + route, { method, ...(body ? {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {}) });
  const data = await response.json(); if (!response.ok) throw new Error(data.error || '请求失败'); return data;
}
export function chunks(text) {
  const chars = Array.from(text); const out = [];
  for (let i=0; i<chars.length; i+=200) { const part = chars.slice(i,i+200).join('').trim(); if (part) out.push(part); }
  return out;
}
export async function importDocuments(documents, config, refreshEvery=false) {
  const prepared = [];
  for (const doc of documents) for (const [index,text] of chunks(doc.text).entries()) {
    const id = doc.id && chunks(doc.text).length === 1 ? doc.id : Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(doc.text+'\0'+index)))).map(x=>x.toString(16).padStart(2,'0')).join('');
    prepared.push({ id, text, title: doc.title, source:doc.id || doc.title });
  }
  const start = performance.now();
  const embedded = await inference({op:'embed',texts:prepared.map(d=>d.text),...config});
  const actual = {...config,dtype:embedded.info.dtype};
  let writeMs=0,refreshMs=0,count=0;
  for (let i=0; i<prepared.length; i+=100) {
    const result = await api('import',{...actual,entries:prepared.slice(i,i+100).map((entry,j)=>({...entry,vector:embedded.vectors[i+j]})),refreshEvery});
    writeMs+=result.writeMs;refreshMs+=result.refreshMs;count=result.count;
  }
  return { embedMs:embedded.embedMs, writeMs, refreshMs, count, chunks:prepared.length, totalMs:performance.now()-start, info:embedded.info };
}
export async function search(query, config, mode='hybrid',limit=5) {
  const start = performance.now();
  const embedded = await inference({op:'embed',texts:[query],...config,batchSize:1});
  const result = await api('search',{kb:config.kb,dtype:embedded.info.dtype,query,vector:embedded.vectors[0],mode,limit});
  return {...result,queryEmbedMs:embedded.embedMs,totalMs:performance.now()-start,info:embedded.info};
}
window.lab = { inference, resetWorker, importDocuments, search, api, modelInfo };

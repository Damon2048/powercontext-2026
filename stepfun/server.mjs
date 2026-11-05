import express from 'express';
import { createServer as createViteServer } from 'vite';
import { SeekdbClient } from 'seekdb';
import { mkdir, readFile, appendFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));
const work = path.resolve(process.env.SEEKDB_DATA_DIR || path.join(root, '.work/database'));
await mkdir(work, { recursive: true });
const model = JSON.parse(await readFile(path.join(root, 'model.json')));
const client = new SeekdbClient({ host: '127.0.0.1', port: Number(process.env.SEEKDB_PORT || 2889), user:'root', password:'', database: 'test' });
const execute = client.execute.bind(client);
client.execute = async (sql, params) => {
  const start = performance.now();
  try {
    const result = await execute(sql, params);
    await appendFile(path.join(work, 'sql.jsonl'), JSON.stringify({ sql, params, ms: performance.now() - start, rows: result?.length ?? 0 }) + '\n');
    return result;
  } catch (error) {
    await appendFile(path.join(work, 'sql.jsonl'), JSON.stringify({ sql, ms: performance.now() - start, error: error.message }) + '\n');
    throw error;
  }
};
const version = await client.execute('SELECT VERSION() AS version');
console.log('Real seekdb:', version);
let pending = Promise.resolve();
const serial = fn => { const result = pending.then(fn); pending = result.catch(() => {}); return result; };
function collectionName(kb, dtype) {
  if (!/^[a-z][a-z0-9_-]{0,31}$/.test(kb ?? '') || !['fp32','q8','fp16'].includes(dtype)) throw new Error('Invalid knowledge base or precision');
  return `browser_${kb}_${dtype}`;
}
function vector(value) {
  if (!Array.isArray(value) || value.length !== model.dimension || value.some(x => typeof x !== 'number' || !Number.isFinite(x))) throw new Error('A finite browser-generated 384D vector is required');
  const norm = Math.hypot(...value);
  if (Math.abs(norm - 1) > 0.02) throw new Error('Vectors must be L2-normalized');
  return value;
}
async function get(kb, dtype, create = false) {
  const options = { name: collectionName(kb, dtype), embeddingFunction: null };
  return create ? client.getOrCreateCollection({ ...options, configuration: { dimension: model.dimension, distance: 'cosine' } }) : client.getCollection(options);
}
const app = express();
app.use((req,res,next) => { res.set('Cross-Origin-Opener-Policy','same-origin'); res.set('Cross-Origin-Embedder-Policy','require-corp'); next(); });
app.use(express.json({ limit: '16mb' }));
app.use('/models', express.static(path.join(root, 'public/models')));
app.use('/ort', express.static(path.join(root, 'node_modules/onnxruntime-web/dist')));
app.get('/api/info', (req,res) => res.json({ model, version, inference: 'browser-only', fusion: 'seekdb DBMS_HYBRID_SEARCH' }));
app.get('/api/collections', async (req,res,next) => { try { res.json(await serial(async () => {
  const collections = await client.listCollections({ withEmbeddingFunction: false });
  return Promise.all(collections.filter(c => c.name.startsWith('browser_')).map(async c => ({ name: c.name, count: await c.count() })));
})); } catch(e) {next(e);} });
app.post('/api/collections', async (req,res,next) => { try { res.json(await serial(async () => {
  const c = await get(req.body.kb, req.body.dtype, true); return { name: c.name, count: await c.count() };
})); } catch(e) {next(e);} });
app.post('/api/import', async (req,res,next) => { try {
  const { kb, dtype, entries, refreshEvery = false } = req.body;
  if (!Array.isArray(entries) || !entries.length || entries.length > 500) throw new Error('Import 1–500 chunks at once');
  for (const e of entries) { vector(e.vector); if (typeof e.id !== 'string' || typeof e.text !== 'string' || !e.text || e.text.length > 2000 || typeof e.title !== 'string') throw new Error('Invalid document'); }
  res.json(await serial(async () => {
    const c = await get(kb, dtype, true); const start = performance.now(); let refreshMs = 0;
    const batches = refreshEvery ? entries.map(e => [e]) : [entries];
    for (const batch of batches) {
      await c.upsert({ ids: batch.map(e => e.id), documents: batch.map(e => e.text), embeddings: batch.map(e => e.vector), metadatas: batch.map(e => ({ title: e.title, source: e.source || e.id, model: model.id, revision: model.revision, dtype })) });
      if (refreshEvery) { const t = performance.now(); await client.execute('CALL dbms_index_manager.refresh();'); refreshMs += performance.now() - t; }
    }
    if (!refreshEvery) { const t = performance.now(); await client.execute('CALL dbms_index_manager.refresh();'); refreshMs += performance.now() - t; }
    // Refresh errors are surfaced; never acknowledge a best-effort no-op as a completed refresh.
    return { name: c.name, count: await c.count(), writeMs: performance.now() - start - refreshMs, refreshMs };
  }));
} catch(e) {next(e);} });
app.post('/api/search', async (req,res,next) => { try {
  const { kb, dtype, query, mode = 'hybrid', limit = 5 } = req.body;
  vector(req.body.vector);
  if (!['hybrid','vector','text'].includes(mode) || typeof query !== 'string' || !query.trim() || query.length > 1000 || !Number.isInteger(limit) || limit < 1 || limit > 20) throw new Error('Invalid search request');
  res.json(await serial(async () => {
    let c;
    try { c = await get(kb, dtype); }
    catch (error) {
      const name = collectionName(kb,dtype);
      // A newly selected precision may not have a collection yet. Confirm
      // absence in seekdb; connection/permission failures must still surface.
      if (await client.hasCollection(name)) throw error;
      return {result:{ids:[[]],distances:[[]],documents:[[]],metadatas:[[]]},searchMs:0,collection:name};
    }
    const start = performance.now();
    const result = mode === 'vector'
      ? await c.query({ queryEmbeddings: req.body.vector, nResults: limit, include: ['documents','metadatas'] })
      : await c.hybridSearch({ query: { whereDocument: { $contains: query } }, ...(mode === 'hybrid' ? { knn: { queryEmbeddings: req.body.vector, nResults: 20 }, rank: { rrf: { rankWindowSize: 20, rankConstant: 60 } } } : {}), nResults: limit, include: ['documents','metadatas'] });
    const searchMs = performance.now() - start;
    await appendFile(path.join(work,'retrieval.jsonl'),JSON.stringify({time:new Date().toISOString(),collection:c.name,mode,query,method:mode==='vector'?'seekdb.query':'seekdb.hybridSearch / DBMS_HYBRID_SEARCH',ids:result.ids,searchMs})+'\n');
    return { result, searchMs, collection: c.name };
  }));
} catch(e) {next(e);} });
app.delete('/api/collections/:name', async (req,res,next) => { try {
  if (!/^browser_[a-z][a-z0-9_-]*_(fp32|q8|fp16)$/.test(req.params.name)) throw new Error('Invalid collection');
  await serial(() => client.deleteCollection(req.params.name)); res.json({ deleted: req.params.name });
} catch(e) {next(e);} });
app.use('/data', express.static(path.join(root,'data')));
app.use((error,req,res,next) => res.status(400).json({ error: error.message }));
const vite = await createViteServer({ root, server: { middlewareMode: true }, appType: 'spa' });
app.use(vite.middlewares);
const server = app.listen(Number(process.env.PORT || 8790), '127.0.0.1', () => console.log('Local Knowledge: http://127.0.0.1:' + (process.env.PORT || 8790)));
for (const signal of ['SIGTERM','SIGINT']) process.on(signal, async () => { server.close(); await pending; await vite.close(); await client.close(); process.exit(0); });

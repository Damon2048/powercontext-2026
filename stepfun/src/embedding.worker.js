import { pipeline, env } from '@huggingface/transformers';
env.allowRemoteModels = false;
env.allowLocalModels = true;
env.localModelPath = '/models/';
env.useBrowserCache = true;
env.backends.onnx.wasm.wasmPaths = '/ort/';
env.backends.onnx.wasm.numThreads = Math.min(4, navigator.hardwareConcurrency || 1);
let extractor = null; let active = null; let chain = Promise.resolve();
const model = 'Xenova/all-MiniLM-L6-v2';

async function load({ dtype = 'auto', backend = 'auto' }) {
  const key = `${dtype}:${backend}`;
  if (extractor && active.key === key) return { ...active, cached: true, loadMs: 0 };
  if (extractor) { await extractor.dispose(); extractor = null; }
  const started = performance.now(); let device = 'wasm'; let reason = '';
  if (backend !== 'wasm' && dtype !== 'q8') {
    try {
      if (!navigator.gpu) throw new Error('浏览器未提供 WebGPU');
      const adapter = await navigator.gpu.requestAdapter();
      if (!adapter) throw new Error('没有可用的 WebGPU adapter');
      if (['auto','fp16'].includes(dtype) && !adapter.features.has('shader-f16')) throw new Error('设备不支持 shader-f16，使用 INT8/WASM');
      device = 'webgpu';
    } catch (error) { reason = error.message; }
  }
  if (dtype === 'q8' && backend === 'auto') reason = '当前 INT8 图的 WebGPU 数值一致性未达标，使用已验证的 WASM 路径';
  const actualDtype = dtype === 'auto' ? (device === 'webgpu' ? 'fp16' : 'q8') : device === 'wasm' && dtype === 'fp16' ? 'q8' : dtype;
  const options = { device, dtype: actualDtype, progress_callback: progress => postMessage({ progress }) };
  try { extractor = await pipeline('feature-extraction', model, options); }
  catch (error) {
    if (device !== 'webgpu') throw error;
    reason = `WebGPU 初始化失败：${error.message}`; device = 'wasm';
    // q8 WASM is the stable fallback for GPUs without FP16 or unsupported kernels.
    options.device = device; options.dtype = ['auto','fp16'].includes(dtype) ? 'q8' : dtype;
    extractor = await pipeline('feature-extraction', model, options);
  }
  const downloads = performance.getEntriesByType('resource').filter(r=>r.startTime >= started && r.name.includes('/models/')).map(r=>({file:new URL(r.name).pathname,ms:r.duration,bytes:r.encodedBodySize,transferBytes:r.transferSize}));
  active = { key, requestedDtype: dtype, dtype: options.dtype, backend: device, fallbackReason: reason, loadMs: performance.now() - started, downloads, threads: env.backends.onnx.wasm.numThreads };
  return { ...active, cached: false };
}

onmessage = event => { const { id, op, ...args } = event.data;
  chain = chain.then(async () => {
    try {
      const info = await load(args);
      if (op === 'load') { postMessage({ id, result: info }); return; }
      const start = performance.now(); const vectors = [];
      for (let i = 0; i < args.texts.length; i += args.batchSize) {
        const output = await extractor(args.texts.slice(i, i + args.batchSize), { pooling:'mean', normalize:true, truncation:true, max_length:256 });
        vectors.push(...output.tolist());
        postMessage({ embeddingProgress: { done: Math.min(i + args.batchSize,args.texts.length), total:args.texts.length } });
      }
      postMessage({ id, result: { vectors, embedMs: performance.now() - start, info } });
    } catch(error) { postMessage({ id, error: error.message }); }
  });
};

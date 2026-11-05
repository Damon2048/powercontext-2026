import { access, mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { createReadStream } from 'node:fs';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import path from 'node:path';

const spec = JSON.parse(await readFile(new URL('../model.json', import.meta.url)));
const root = new URL(`../public/models/${spec.id}/`, import.meta.url);
let expected = null;
try { expected = JSON.parse(await readFile(new URL('../evidence/model-files.json',import.meta.url))); }
catch (error) { if (error.code !== 'ENOENT') throw error; }
if (expected && expected.revision !== spec.revision) throw new Error('Model revision changed; update the reviewed file manifest explicitly');
const records = [];
for (const file of spec.files) {
  const destination = new URL(file, root);
  await mkdir(path.dirname(destination.pathname), { recursive: true });
  try { await access(destination); }
  catch {
    const url = `https://huggingface.co/${spec.id}/resolve/${spec.revision}/${file}`;
    console.log('Downloading', file);
    execFileSync('curl', ['--fail', '--location', '--retry', '3', '--silent', '--show-error', url, '--output', destination.pathname + '.part'], { stdio: 'inherit' });
    await rename(destination.pathname + '.part', destination);
  }
  const hash = createHash('sha256'); let bytes = 0;
  for await (const chunk of createReadStream(destination)) { bytes += chunk.length; hash.update(chunk); }
  const sha256 = hash.digest('hex');
  const known = expected?.files.find(item=>item.file===file);
  if (known && (known.sha256 !== sha256 || known.bytes !== bytes)) throw new Error(`Checksum mismatch: ${file}; remove the damaged local file and download again`);
  records.push({ file, bytes, sha256 });
}
const shared = records.filter(r => !r.file.startsWith('onnx/')).reduce((s,r) => s + r.bytes, 0);
const sizes = Object.fromEntries([['fp32','model.onnx'],['q8','model_quantized.onnx'],['fp16','model_fp16.onnx']].map(([dtype,name]) => [dtype, shared + records.find(r => r.file === `onnx/${name}`).bytes]));
await mkdir(new URL('../evidence/', import.meta.url), { recursive: true });
await writeFile(new URL('../evidence/model-files.json', import.meta.url), JSON.stringify({ ...spec, files: records, sizes, compression: { q8: sizes.fp32 / sizes.q8, fp16: sizes.fp32 / sizes.fp16 } }, null, 2) + '\n');
console.log('Models ready. Total bytes per precision:', sizes);

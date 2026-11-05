import { chromium } from 'playwright';
import { readFile, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';

// Run ui-test first, stop/restart both services, then run this fresh process.
const before = JSON.parse(await readFile(new URL('../evidence/ui-checks.json', import.meta.url)));
const kb = before.records.at(-1).restored;
const executablePath = process.env.BROWSER_PATH || process.argv[2];
const browser = await chromium.launch({
  ...(executablePath ? { executablePath } : {}),
  headless: true, args: ['--no-sandbox', '--enable-unsafe-webgpu'],
});
try {
  const page = await browser.newPage();
  await page.goto(process.env.APP_URL || 'http://127.0.0.1:8790');
  await page.waitForFunction(() => window.lab);
  const result = await page.evaluate(kb => window.lab.search('LENS-482', {
    kb, dtype: 'auto', backend: 'auto', batchSize: 4,
  }, 'hybrid', 5), kb);
  assert(result.result.metadatas[0].some(m => m.title === 'Orbital lantern note'));
  await writeFile(new URL('../evidence/restart-check.json', import.meta.url), JSON.stringify({
    time: new Date().toISOString(),
    procedure: 'Fresh browser retrieval of the previous UI sample; operator must restart both services before running this check',
    kb, backend: result.info.backend, dtype: result.info.dtype,
    collection: result.collection, ids: result.result.ids, sourcePresent: true,
  }, null, 2) + '\n');
  console.log('Persisted seekdb source retrieved by a fresh browser process');
} finally {
  await browser.close();
}

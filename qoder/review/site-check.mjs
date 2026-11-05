import { chromium } from 'playwright';
import assert from 'node:assert/strict';
import { writeFile } from 'node:fs/promises';
const executablePath = process.env.BROWSER_PATH || process.argv[2];
const url = process.argv[3] || 'http://127.0.0.1:5003';
const label = new URL(url).hostname === '127.0.0.1' ? 'local' : 'public';
const output = new URL('../evidence/', import.meta.url);
const browser = await chromium.launch({ ...(executablePath ? { executablePath } : {}), headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const response = await page.goto(url, { waitUntil: 'networkidle' });
  assert.equal(response.status(), 200);
  assert.match(await page.locator('h1').textContent(), /研读台/);
  for (const id of ['pain', 'workflow', 'features', 'architecture', 'run', 'repo']) assert.equal(await page.locator('#' + id).count(), 1);
  const body = await page.locator('body').textContent();
  assert(body.includes('本地启动') && body.includes('seekdb') && body.includes('Qoder CN'));
  const repo = 'https://github.com/Damon2048/powercontext-2026/tree/2026-competition-ecosystem/qoder';
  assert.equal(await page.locator('a.repo-link').getAttribute('href'), repo);
  assert(await page.evaluate(() => [...document.images].every(image => image.complete && image.naturalWidth > 0)));
  for (const file of ['prepare-input.json', 'access-input.json']) {
    const privateInput = await context.request.get(new URL(file, url.endsWith('/') ? url : url + '/').href);
    assert.equal(privateInput.status(), 404, 'Deployment input must not be public: ' + file);
  }
  await writeFile(new URL(`site-${label}.png`, output), await page.screenshot({ fullPage: true }));
  await page.setViewportSize({ width: 390, height: 844 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.equal(errors.length, 0);
  await writeFile(new URL(`site-${label}-checks.json`, output), JSON.stringify({
    time: new Date().toISOString(), browser: browser.version(), requestedUrl: url, finalUrl: page.url(), status: response.status(),
    freshBrowserContext: true, signedIn: false, projectVisible: true, requiredSections: 6, repositoryLink: repo,
    screenshotsLoaded: true, deploymentInputsAbsent: true, responsiveWidth: 390, browserErrors: errors,
  }, null, 2) + '\n');
  console.log('PASS: project website, screenshot, repository link and responsive layout; fresh unsigned browser context.');
} finally { await browser.close(); }

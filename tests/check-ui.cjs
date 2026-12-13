const path = require('node:path');
const fs = require('node:fs');

function loadPlaywright() {
  const candidates = [process.env.PLAYWRIGHT_MODULE, 'playwright'].filter(Boolean);
  for (const mod of candidates) {
    try {
      return require(mod);
    } catch {}
  }
  throw new Error('Playwright module not found. Install playwright or set PLAYWRIGHT_MODULE.');
}

const { chromium } = loadPlaywright();
const base = process.env.LAUNCHER_URL || 'http://127.0.0.1:8190';
const executablePath = process.env.CHROME_PATH || undefined;

(async () => {
  const out = path.resolve(__dirname, '../data/screenshots');
  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch({ headless: true, ...(executablePath ? { executablePath } : {}) });
  try {
    const page = await browser.newPage({ viewport: { width: 1360, height: 1000 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => {
      if (m.type() === 'error') errors.push(m.text());
    });
    await page.goto(base);
    await page.waitForFunction(() => document.querySelector('#connection').textContent.includes('本地已连接'));
    await page.waitForFunction(() => document.querySelector('#home-models').textContent.includes('个模型'));
    if (await page.locator('svg.lucide').count() < 20) throw new Error('Icons missing');

    const reports = [];
    for (const width of [1360, 768, 390]) {
      await page.setViewportSize({ width, height: 1100 });
      for (const name of ['home', 'models', 'nodes', 'gpu', 'environment', 'gallery', 'terminal']) {
        await page.locator(`[data-page="${name}"]`).click();
        await page.waitForTimeout(200);
        reports.push(await page.evaluate(
          pageName => ({ page: pageName, width: innerWidth, overflow: document.documentElement.scrollWidth > innerWidth }),
          name,
        ));
      }
    }

    await page.setViewportSize({ width: 1360, height: 1000 });
    await page.locator('[data-page="home"]').click();
    await page.locator('[data-page="models"]').click();
    await page.locator('#model-search').fill('definitely-no-model-123');
    await page.waitForTimeout(250);
    if (!await page.locator('#model-empty').isVisible()) throw new Error('Empty state failed');
    await page.locator('#model-search').fill('');
    await page.waitForTimeout(250);

    await page.locator('#import-model').click();
    await page.getByRole('dialog').waitFor();
    await page.locator('#cancel-import').click();

    await page.locator('#settings-button').click();
    await page.getByRole('dialog').waitFor();
    await page.locator('#cancel-settings').click();

    // Logs button now opens the embedded Terminal page on the ComfyUI output tab.
    await page.locator('#logs-button').click();
    await page.locator('#page-terminal').waitFor({ state: 'visible' });

    const runtimeErrors = [...errors];
    const http = await page.evaluate(async () => {
      const boot = await (await fetch('/api/bootstrap')).json();
      const denied = await fetch('/api/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      const traversal = await fetch('/api/reveal', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Launcher-Token': boot.token },
        body: JSON.stringify({ kind: 'model', path: '../../main.py' }),
      });
      return { withoutToken: denied.status, traversal: traversal.status };
    });
    console.log(JSON.stringify({ reports, errors: runtimeErrors, http }, null, 2));
    if (runtimeErrors.length || reports.some(r => r.overflow) || http.withoutToken !== 403 || http.traversal !== 400) {
      process.exitCode = 1;
    }
  } finally {
    await browser.close();
  }
})().catch(e => {
  console.error(e);
  process.exit(1);
});

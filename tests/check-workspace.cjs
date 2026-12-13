const assert = require('node:assert/strict');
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
const out = path.resolve(__dirname, '../data/screenshots');

(async () => {
  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch({ headless: true, ...(executablePath ? { executablePath } : {}) });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 810 } });
    const snapshot = await (await context.request.get(base + '/api/status')).json();
    const bootstrap = await (await context.request.get(base + '/api/bootstrap')).json();
    const liveOnline = Boolean(snapshot.service.online);

    async function fixtureEditor(target) {
      await target.route(bootstrap.editor_url + '/', route => route.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><html><body style="margin:0;background:#171717;color:white"><canvas width="1440" height="754" aria-label="Isolated node canvas"></canvas></body></html>',
      }));
    }

    const page = await context.newPage();
    if (!liveOnline) {
      await fixtureEditor(page);
      const fixtureStatus = JSON.parse(JSON.stringify(snapshot));
      fixtureStatus.service = { ...snapshot.service, online: true, state: 'running', queue_running: 0, queue_pending: 0 };
      await page.route(base + '/api/status', route => route.fulfill({ json: fixtureStatus }));
    }

    const errors = [];
    page.on('pageerror', error => {
      if (error.stack?.includes(':8190/')) errors.push(error.message);
    });
    page.on('console', message => {
      if (message.type() === 'error' && /Content Security Policy|Refused to frame/.test(message.text())) {
        errors.push(message.text());
      }
    });

    const response = await page.goto(base);
    await page.waitForFunction(() => document.querySelector('#connection').textContent.includes('本地已连接'));
    assert.equal(await page.locator('#comfy-frame').getAttribute('src'), null);

    await page.locator('#page-home [data-editor]').click();
    await page.locator('#editor-workspace').waitFor({ state: 'visible' });
    // Primary sidebar remains visible while .workspace hides in editor mode.
    assert(await page.locator('.workspace').isHidden());
    assert(await page.locator('.sidebar').isVisible());

    const editorUrl = await page.locator('#comfy-frame').getAttribute('src');
    assert(response.headers()['content-security-policy'].includes(`frame-src ${new URL(editorUrl).origin}`));
    const frame = page.frameLocator('#comfy-frame');
    await frame.locator('canvas').first().waitFor({ state: 'visible', timeout: 60000 });
    if (liveOnline) await frame.locator('#splash-loader').waitFor({ state: 'hidden', timeout: 60000 });
    await page.locator('#editor-cover').waitFor({ state: 'hidden' });

    const editorFrame = await page.locator('#comfy-frame').contentFrame();
    await editorFrame.locator('body').evaluate(body => { body.dataset.launcherPersistence = 'kept'; });

    await page.locator('#editor-back').click();
    assert(await page.locator('.workspace').isVisible());
    await page.locator('.sidebar [data-page="editor"]').click();
    assert.equal(
      await frame.locator('body').getAttribute('data-launcher-persistence'),
      'kept',
      'Switching pages must keep the same iframe and node canvas',
    );

    await page.locator('#editor-fullscreen').click();
    await page.waitForFunction(() => document.fullscreenElement?.id === 'editor-workspace');
    await page.getByRole('button', { name: '退出全屏', exact: true }).click();
    await page.waitForFunction(() => !document.fullscreenElement);

    for (const width of [1440, 768, 390]) {
      await page.setViewportSize({ width, height: 810 });
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
      assert(!overflow, `Workspace overflow at ${width}px`);
    }

    const after = await (await context.request.get(base + '/api/status')).json();
    assert.equal(after.service.online, snapshot.service.online);
    assert.equal(after.service.pid, snapshot.service.pid, 'Read-only workspace checks must preserve the live ComfyUI process');
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ ok: true, liveOnline, errors }, null, 2));
    await context.close();
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});

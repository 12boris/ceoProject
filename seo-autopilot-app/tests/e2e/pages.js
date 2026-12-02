// Открывает страницы в Chromium и собирает ошибки JS/консоли и 404 ресурсов.
const { chromium } = require('playwright');
(async () => {
  const base = process.argv[2], pages = process.argv.slice(3);
  const browser = await chromium.launch();
  for (const path of pages) {
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
    const errs = [], bad = [];
    page.on('pageerror', e => errs.push('pageerror: ' + e.message));
    page.on('console', m => { if (m.type() === 'error') errs.push('console: ' + m.text()); });
    page.on('response', r => { if (r.status() >= 400) bad.push(r.status() + ' ' + r.url()); });
    const t0 = Date.now();
    await page.goto(base + path, { waitUntil: 'load' });
    await page.waitForTimeout(2500);
    const info = await page.evaluate(() => ({ three: typeof window.THREE, canvases: document.querySelectorAll('canvas').length,
      fonts: [...document.fonts].filter(f => f.status === 'loaded').length, title: document.title }));
    console.log(JSON.stringify({ path, ms: Date.now() - t0, ...info, errs: errs.slice(0, 6), bad: bad.slice(0, 6) }));
    await page.close();
  }
  await browser.close();
})();

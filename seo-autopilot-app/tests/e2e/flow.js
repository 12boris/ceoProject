// Путь клиента: бесплатная проверка → регистрация → кабинет (пробный период).
const { chromium } = require('playwright');
const base = process.argv[2], site = process.argv[3], shots = process.argv[4];
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1366, height: 900 }, deviceScaleFactor: 1 });
  const errs = [];
  page.on('pageerror', e => errs.push(e.message));
  const step = (n, ok, extra = '') => console.log((ok ? 'OK   ' : 'FAIL ') + n + (extra ? ' — ' + extra : ''));

  await page.goto(base + '/');
  await page.fill('form[action="/check"] input[name=url]', site);
  await page.click('form[action="/check"] button');
  await page.waitForURL(/\/check\?url=/);
  await page.waitForSelector('#out:not([hidden])', { timeout: 60000 });
  const score = await page.textContent('#score');
  step('экспресс-аудит с лендинга', /^\d+$/.test(score), 'балл ' + score);
  await page.screenshot({ path: shots + '/check.png', fullPage: true });

  await page.click('#reg');
  await page.waitForURL(/\/dashboard\?signup=1/);
  await page.waitForTimeout(800);
  step('форма регистрации открыта', await page.isVisible('#signupForm'));
  step('пробный период показан', /дней тарифа PRO/.test(await page.textContent('#signupTrial')));
  await page.fill('#signupEmail', 'e2e@example.com');
  await page.fill('#signupPw', 'e2e-password-1');
  await page.click('#signupForm button[type=submit]');
  const blocked = await page.textContent('#signupMsg');
  step('без согласия не регистрирует (браузерная проверка)', !/Готово/.test(blocked));
  await page.check('#signupConsent');
  await page.click('#signupForm button[type=submit]');
  await page.waitForFunction(() => document.querySelector('#accEmail').textContent.includes('@'), null, { timeout: 10000 });
  await page.waitForTimeout(1500);
  step('после регистрации — главная с аудитом', await page.isVisible('#url'));
  step('сайт из проверки подставлен в аудит', (await page.inputValue('#url')) === site);
  await page.click('.nav a[data-view=cab]');
  await page.waitForTimeout(800);
  step('кабинет открыт', await page.isVisible('#accountCard'), await page.textContent('#accEmail'));
  step('тариф PRO (пробный)', /PRO/.test(await page.textContent('#billTariff')), await page.textContent('#billTariff'));
  step('карточка уведомлений видна', await page.isVisible('#notifyCard'));
  step('подвал с документами', await page.isVisible('.seoap-legal'));
  await page.screenshot({ path: shots + '/dashboard.png', fullPage: false });

  const r = await page.evaluate(async () => (await fetch('/api/auth/me')).json());
  step('API видит пользователя', r.email === 'e2e@example.com' && r.trial === true);
  step('ошибок JS нет', errs.length === 0, errs.join(' | '));
  await browser.close();
})().catch(e => { console.log('FAIL exception — ' + e.message); process.exit(1); });

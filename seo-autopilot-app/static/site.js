/* site.js — общее для лендинга и кабинета: ссылки на юридические документы
   в подвале и уведомление о cookie (только необходимые cookie, без трекеров). */
(function () {
  var KEY = 'seoap_consent';
  var css = '.seoap-legal{display:flex;flex-wrap:wrap;gap:6px 16px;justify-content:center;' +
    'padding:14px 16px 22px;font:12px/1.5 system-ui,-apple-system,"Segoe UI",Arial,sans-serif;opacity:.75}' +
    '.seoap-legal a{color:inherit}' +
    '.seoap-cookie{position:fixed;left:16px;right:16px;bottom:16px;z-index:9999;max-width:560px;margin:0 auto;' +
    'background:#141414;color:#f2f2f2;border-radius:8px;padding:14px 16px;display:flex;gap:14px;align-items:center;' +
    'font:13px/1.45 system-ui,-apple-system,"Segoe UI",Arial,sans-serif;box-shadow:0 10px 30px rgba(0,0,0,.25)}' +
    '.seoap-cookie a{color:#ff7a5c}.seoap-cookie button{flex:none;border:0;border-radius:6px;padding:8px 14px;' +
    'background:#F04A32;color:#fff;font:inherit;cursor:pointer}';
  var st = document.createElement('style');
  st.textContent = css;
  document.head.appendChild(st);

  var nav = document.createElement('nav');
  nav.className = 'seoap-legal';
  nav.innerHTML = '<a href="/legal/offer">Оферта</a><a href="/legal/privacy">Политика ПДн</a>' +
    '<a href="/legal/cookies">Cookie</a><a href="/legal/requisites">Реквизиты</a>' +
    '<a href="/pricing">Тарифы</a>';
  document.body.appendChild(nav);

  try { if (localStorage.getItem(KEY)) return; } catch (e) { return; }
  var b = document.createElement('div');
  b.className = 'seoap-cookie';
  b.setAttribute('role', 'dialog');
  b.innerHTML = '<div>Мы используем только необходимые cookie — для входа в кабинет и ' +
    'настроек интерфейса. Подробнее — в <a href="/legal/cookies">политике cookie</a>.</div>' +
    '<button type="button">Понятно</button>';
  b.querySelector('button').onclick = function () {
    try { localStorage.setItem(KEY, new Date().toISOString()); } catch (e) {}
    b.remove();
  };
  document.body.appendChild(b);
})();

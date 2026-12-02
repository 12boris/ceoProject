# -*- coding: utf-8 -*-
"""
legal_engine.py — юридические страницы сервиса: оферта, политика ПДн,
политика cookie, реквизиты (/legal/...).

Тексты — шаблоны в папке legal/ с подстановкой реквизитов из keys.env
(SELLER_*, SITE_URL). Это рабочие черновики: перед запуском продаж их
должен проверить юрист под вашу форму бизнеса и налоговый режим.

LEGAL_VERSION — дата редакции; она же сохраняется в кабинете пользователя
вместе с моментом согласия (152-ФЗ требует уметь доказать согласие).
"""

import html

import config
import invoice_engine
import tariffs

LEGAL_VERSION = "2026-12-02"
DIR = config.APP_DIR / "legal"
DOCS = {"offer": "Публичная оферта", "privacy": "Политика обработки персональных данных",
        "cookies": "Политика cookie", "requisites": "Реквизиты"}


def _e(s: str) -> str:
    return html.escape(s or "")


def _requisites_html() -> str:
    s = invoice_engine.seller()
    rows = [("Наименование", s["SELLER_NAME"]), ("ИНН", s["SELLER_INN"]),
            ("КПП", s["SELLER_KPP"]), ("ОГРН / ОГРНИП", s["SELLER_OGRN"]),
            ("Адрес", s["SELLER_ADDRESS"]), ("Банк", s["SELLER_BANK"]),
            ("БИК", s["SELLER_BIK"]), ("Расчётный счёт", s["SELLER_ACCOUNT"]),
            ("Корр. счёт", s["SELLER_CORR"]), ("Email", s["SELLER_EMAIL"]),
            ("Телефон", s["SELLER_PHONE"])]
    rows = [(k, v) for k, v in rows if v]
    if not rows:
        return "<p class='warn'>Реквизиты ещё не заполнены администратором сервиса.</p>"
    return "<table>" + "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in rows) \
        + "</table>"


def _prices_html() -> str:
    head = "".join(f"<th>{m} мес.{f' (−{d}%)' if d else ''}</th>"
                   for m, d in tariffs.PERIOD_DISCOUNTS.items())
    body = ""
    for tid, p in tariffs.public_prices().items():
        cells = "".join(f"<td>{p['periods'][m]['rub']:,} ₽</td>".replace(",", " ")
                        for m in tariffs.PERIOD_DISCOUNTS)
        body += f"<tr><th>{_e(p['name'])}</th>{cells}</tr>"
    free = tariffs.TARIFFS["free"]["name"]
    return (f"<table><tr><th>Тариф</th>{head}</tr>{body}</table>"
            f"<p>{_e(free)} — бесплатно, без ограничения срока.</p>")


def _vars() -> dict:
    s = invoice_engine.seller()
    rate = invoice_engine.vat_rate()
    return {
        "SELLER_NAME": _e(s["SELLER_NAME"] or "[наименование исполнителя — заполните SELLER_NAME]"),
        "SELLER_INN": _e(s["SELLER_INN"] or "[ИНН]"),
        "SELLER_OGRN_LINE": f", ОГРН {_e(s['SELLER_OGRN'])}" if s["SELLER_OGRN"] else "",
        "SELLER_ADDRESS": _e(s["SELLER_ADDRESS"] or "[адрес]"),
        "SELLER_EMAIL": _e(s["SELLER_EMAIL"] or "[email для обращений]"),
        "SITE_URL": _e(config.env("SITE_URL") or "[адрес сайта]"),
        "LEGAL_VERSION": LEGAL_VERSION,
        "VAT_LINE": f"Цены включают НДС {rate}%." if rate else "НДС не облагается.",
        "PRICES": _prices_html(),
        "REQUISITES": _requisites_html(),
    }


_STYLE = (":root{--bg:#f5f5f4;--card:#fff;--ink:#121212;--mut:#6b6b6b;--line:#e3e1df;--acc:#d6331f}"
          "@media(prefers-color-scheme:dark){:root{--bg:#121212;--card:#181818;--ink:#ececec;"
          "--mut:#9b9b9b;--line:#ffffff22}}"
          "*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);"
          "font:15px/1.6 system-ui,-apple-system,'Segoe UI',Arial,sans-serif;padding:0 16px}"
          "main{max-width:820px;margin:0 auto;padding:28px 0 48px}"
          "nav{max-width:820px;margin:0 auto;padding:18px 0 0;font-size:13px}"
          "nav a{color:var(--mut);margin-right:14px}a{color:var(--acc)}"
          "h1{font-size:24px;line-height:1.25}h2{font-size:17px;margin-top:26px}"
          ".meta{color:var(--mut);font-size:13px}.warn{color:var(--acc)}"
          "table{border-collapse:collapse;width:100%;margin:10px 0;font-size:14px}"
          "th,td{border:1px solid var(--line);padding:6px 9px;text-align:left;vertical-align:top}"
          "th{background:var(--card)}")


def render(doc: str) -> str:
    if doc not in DOCS:
        raise KeyError(doc)
    if doc == "requisites":
        body = f"<h1>Реквизиты</h1>{_requisites_html()}"
    else:
        body = (DIR / f"{doc}.html").read_text(encoding="utf-8")
        for k, v in _vars().items():
            body = body.replace("{{" + k + "}}", v)
    nav = "".join(f"<a href='/legal/{k}'>{_e(v)}</a>" for k, v in DOCS.items())
    return ("<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            f"<title>{_e(DOCS[doc])} — SEO-Автопилот</title><style>{_STYLE}</style></head>"
            f"<body><nav><a href='/'>← на главную</a>{nav}</nav><main>{body}</main></body></html>")


def info() -> dict:
    return {"version": LEGAL_VERSION, "docs": {k: f"/legal/{k}" for k in DOCS},
            "seller_configured": invoice_engine.configured()}

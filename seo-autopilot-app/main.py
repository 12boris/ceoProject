# -*- coding: utf-8 -*-
"""
main.py — сервер прототипа «SEO-Автопилот» на FastAPI.

Что умеет:
  GET /                      → UI (форма аудита + отчёт) в стиле демо-конфигуратора
  GET /api/audit?url=...     → ПОЛНЫЙ РЕАЛЬНЫЙ аудит сайта в JSON
      &competitors=site1.ru,site2.ru  → gap-анализ конкурентов (тоже реальный)
      в ответе также блок "ai" — LLM-улучшения (title/description, alt,
      schema.org, кластеры ключей); без ключей работает локальный генератор
  POST /api/zipfix           → ZIP-режим (этап B): статический сайт архивом,
      &domain=site.ru (Form) — вернёт отчёт + ссылку на исправленный архив
  GET  /api/zipfix/{id}/download → скачивание исправленного ZIP (живёт 1 час)
  POST /api/pdf              → white-label PDF из готового отчёта (этап C)
  GET  /api/monitor          → список сайтов под мониторингом + статус планировщика
  POST /api/monitor/add      → добавить сайт (JSON: url, interval_h, competitors) и
                               сразу сделать первый прогон
  POST /api/monitor/check    → проверить сейчас (JSON: id)
  POST /api/monitor/remove   → убрать сайт (JSON: id)
  GET  /api/monitor/digest   → дайджест за неделю (JSON)
  GET  /api/monitor/digest.eml → дайджест готовым письмом (.eml)
  POST /api/monitor/digest/send → отправить дайджест по SMTP (нужны SMTP_* ключи)
  POST /api/brand           → сохранить бренд агентства на сервере (этап K, админ):
                              витрина в кабинете клиента + дефолт white-label PDF
  GET  /api/brand           → бренд агентства (видит любой пользователь, этап K)
  POST /api/notify/test     → тестовый пуш в Telegram/email по реальным ключам (этап K)
  POST /api/billing/change  → смена тарифа клиентом: Free сразу и бесплатно (этап K)
  POST /api/auth/2fa/qr     → PNG QR-кода для приложения-аутентификатора (этап L)
  WS   /ws/alerts           → живая лента алертов (cookie-сессия, этап L)
  GET  /api/alerts/export.csv → алерты в CSV: админ — все, клиент — свои (этап L)
  GET  /api/monitor/events  → алерты по дням/уровням для графика (этап M)
  POST /api/webhooks/add    → подписать URL на события, секрет один раз (этап M)
  GET  /api/webhooks        → список подписок со статусами доставки (этап M)
  POST /api/webhooks/delete → отмена подписки (JSON: id) (этап M)
  POST /api/webhooks/test   → подписанный тестовый POST всем приёмникам (этап M)
  GET  /status/{token}      → публичная read-only страница статуса (этап N)
  POST /api/status/toggle   → включить/выключить публичную ссылку (JSON: on) (этап N)
  GET  /api/status/info     → состояние публичной ссылки + просмотры (этап O)
GET  /api/audit_log       → бортовой журнал аудита, свежие сверху (этап O, админ)
GET  /api/audit_log.csv   → журнал в CSV для Excel (этап O, админ)
  POST /api/monitor/crawl     → полный обход сайта сейчас (JSON: id) — кап по
                                тарифу владельца, дифф-алерты (этап G)
  POST /api/monitor/crawl_mode → еженедельный обход вкл/выкл (JSON: id, on)
  GET /api/health            → проверка, что сервер жив, ключи PSI и LLM

Этап D — кабинеты и оплата:
  POST /api/auth/login       → вход (JSON: email, password) → cookie-сессия;
                                при 2FA — {"need_2fa", tmp}; при принудительном
                                режиме и 2FA ещё нет — {"need_2fa_setup", tmp,
                                secret, otpauth} (этапы H+J)
  POST /api/auth/login/2fa   → второй шаг (JSON: tmp, code — из приложения или
                                код восстановления) → cookie-сессия
  POST /api/auth/login/2fa_setup → обязательное подключение 2FA при входе
                                (JSON: tmp, code) → сессия + recovery-коды (этап J)
  GET  /api/auth/2fa/state   → 2FA текущего пользователя (enabled, recovery_left, enforced)
  GET  /api/auth/2fa/setup   → новый секрет + otpauth://-ссылка (до включения)
  POST /api/auth/2fa/enable  → включить (JSON: code) → 8 кодов восстановления
  POST /api/auth/2fa/disable → выключить (JSON: code); при принудительном
                                режиме клиенту запрещено (этап J)
  POST /api/auth/2fa/enforce → «2FA обязательна для всех» (JSON: on, только админ)
  POST /api/pdf              → white-label PDF аудита (этап C)
  POST /api/crawl/pdf        → white-label PDF по обходу из готового отчёта (этап I)
  POST /api/monitor/pdf      → white-label PDF по последнему обходу сайта
                                мониторинга (JSON: id, brand) — с графиком недель (этап I)
  POST /api/auth/logout      → выход
  GET  /api/auth/me          → кто я (401, если не вошёл)
  POST /api/auth/password    → сменить пароль (JSON: old, new)
  GET  /api/users            → список пользователей (только админ)
  POST /api/users            → создать клиента (JSON: email, password, tariff)
  POST /api/users/assign     → прикрепить сайт клиенту (JSON: email, site_id)
  POST /api/users/remove     → удалить пользователя (админ; встроенный admin@local — нельзя)
  GET  /api/billing/status   → тариф, лимиты, настроенные провайдеры оплаты
  POST /api/billing/checkout → ссылка на оплату тарифа (Stripe или ЮKassa, 30 дней)
  GET  /api/billing/confirm?ref=… → подтверждение платежа (polling статуса у API)
  POST /api/billing/webhook/stripe → webhook для продакшн-сервера (проверка подписи)
  POST /api/billing/webhook/yookassa → уведомление ЮKassa: мгновенная активация (этап P)
  POST /api/webmaster/token → сохранить OAuth-токен Вебмастера (этап P, админ)
  GET  /api/webmaster/hosts → сайты из Вебмастера (этап P, админ)
  POST /api/webmaster/iks → ИКС выбранного сайта (этап P, админ)
  POST /api/webmaster/quota → остаток квоты переобхода (этап P, админ)
  POST /api/webmaster/recrawl → массовый переобход: до 60 ссылок (этап P, админ)
  POST /api/semantic → живые подсказки Яндекса → интент-кластеры (этап Q)

Этап E — продакшн-упаковка:
  POST /api/auth/forgot      → «забыли пароль?» (JSON: email) → письмо со ссылкой
                               (нужны SMTP_* ключи; ответ не раскрывает, есть ли email)
  POST /api/auth/reset       → смена пароля по одноразовой ссылке (JSON: token, new)
  POST /api/users/setpw      → админ назначает клиенту новый пароль (JSON: email, password)
  * рекуррент: STRIPE_PRICE_PRO / STRIPE_PRICE_AGENCY → подписки Stripe,
    продление/отмена — webhook'ами invoice.paid / customer.subscription.deleted
  * развёртывание на VPS: deploy/ (Dockerfile + docker-compose.yml + Caddy, auto-HTTPS)

Этап F — полный обход сайта:
  GET  /api/crawl?url=…&pages=N → same-origin BFS-краулер: лёгкий on-page-чек
                               каждой страницы (title/description/H1/canonical/
                               noindex/статус), дубли меты, битые страницы,
                               robots.txt уважается. Кап страниц по тарифу
                               (free 5 / pro 15 / agency 50)

Запуск:  ./run.sh   или   uvicorn main:app --port 8000
"""

import asyncio
import csv
import io
import os
import html
import re
import secrets
import time
from pathlib import Path

from fastapi import (FastAPI, File, Form, HTTPException, Query, Request,
                     UploadFile, WebSocket)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               Response)
from pydantic import BaseModel, Field

import httpx

import logging

import backup
import config
import netguard
import tenancy
import reports_engine
import yandex_oauth
import ratelimit
import invoice_engine
import legal_engine
import audit_engine
import ai_engine
import auth_engine
import billing_engine
import crawl_engine
import monitor_engine
import semantic_engine
import yandex_engine
import pdf_engine
import tariffs
import tg_engine
import webhook_engine
import ws_engine
import zip_engine
import pos_engine
import index_engine
import regions

# Ключи можно задать через keys.env (читает config при импорте) или в окружении.
audit_engine.PSI_API_KEY = os.getenv("PSI_API_KEY", "").strip()
audit_engine.DFS_API_KEY = os.getenv("DFS_API_KEY", "").strip()
# LLM-контур (этап A): Groq — основной (бесплатный tier), OpenAI — запасной.
ai_engine.GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
ai_engine.OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()

import logging_setup
logging_setup.setup()
log = logging.getLogger("seoap")
APP_VERSION = "4.0"                     # и в /api/health, и в шапке UI (этап Q)
app = FastAPI(title="SEO-Автопилот API", version=APP_VERSION)


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП M: график событий по дням, вебхуки с HMAC, тёмная тема (тема — в UI)
# ══════════════════════════════════════════════════════════════════════════════
@app.get("/api/monitor/events")
def api_monitor_events(request: Request, days: int = Query(30, ge=7, le=90)):
    """Агрегат алертов по дням и уровням (этап M) для SVG-графика в кабинете:
    админ видит все сайты, клиент — свои. Уровни вне bad/warn/ok считаются warn."""
    user = require_user(request)
    per: dict = {}
    total = 0
    for s in monitor_engine._load()["sites"]:
        if not tenancy.may_see_owner(user, s.get("owner", "")):
            continue
        for a in s.get("alerts", []):
            d = (a.get("ts") or "")[:10]
            if not d:
                continue
            lv = a.get("level") if a.get("level") in ("bad", "warn", "ok") else "warn"
            cell = per.setdefault(d, {"bad": 0, "warn": 0, "ok": 0})
            cell[lv] += 1
            total += 1
    tail = sorted(per)[-days:]
    return JSONResponse({"days": [{"d": d, **per[d]} for d in tail], "total": total})


def _require_hooks(request: Request) -> dict:
    """Вебхуки: админ платформы (свои — на все сайты) и агентства (на свои сайты)."""
    user = require_user(request)
    if not tenancy.can_manage_clients(user):
        raise HTTPException(status_code=403,
                            detail="Вебхуки доступны администратору и агентствам на тарифе Agency.")
    return user


def _hook_owner(user: dict) -> str:
    return "" if tenancy.is_admin(user) else user["email"]


class WebhookAdd(BaseModel):
    url: str = Field(..., min_length=12, max_length=300)
    secret: str = Field("", max_length=120)


@app.post("/api/webhooks/add")
async def api_webhook_add(request: Request, body: WebhookAdd):
    """Подписка URL на события (этап M, только админ): секрет возвращается
    один раз — приёмник проверяет X-SEOAP-Signature (HMAC-SHA256 от тела)."""
    user = _require_hooks(request)
    try:
        await netguard.check_url(body.url.strip())       # SSRF: только публичные приёмники
        row = webhook_engine.subscribe(body.url, body.secret, owner=_hook_owner(user))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return JSONResponse({"ok": True, "id": row["id"], "url": row["url"],
                         "secret": row["secret"],
                         "hint": "Сохраните секрет: он показывается один раз. "
                                 "Приёмник проверяет hex(hmac_sha256(секрет, тело))."})


@app.get("/api/webhooks")
def api_webhook_list(request: Request):
    """Список подписок (этап M, только админ): секрет замаскирован, виден
    статус последней доставки."""
    user = _require_hooks(request)
    return JSONResponse({"hooks": webhook_engine.list_all(_hook_owner(user))})


class WebhookDel(BaseModel):
    id: str = Field(..., max_length=32)


@app.post("/api/webhooks/delete")
def api_webhook_delete(request: Request, body: WebhookDel):
    """Отмена подписки (этап M, только админ)."""
    user = _require_hooks(request)
    if not webhook_engine.delete(body.id, _hook_owner(user)):
        raise HTTPException(status_code=404, detail="Такой подписки нет.")
    return JSONResponse({"ok": True})


@app.post("/api/webhooks/test")
async def api_webhook_test(request: Request):
    """Тестовая доставка (этап M, только админ): подписанный POST во все
    активные приёмники; ответы/ошибки видны сразу и в списке подписок."""
    user = _require_hooks(request)
    results = await webhook_engine.dispatch(
        {"kind": "test", "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
         "text": "Тестовое событие: вебхуки работают."}, only_owner=_hook_owner(user))
    if not results:
        raise HTTPException(status_code=400, detail="Нет активных подписок — сначала добавьте URL.")
    return JSONResponse({"ok": True, "results": results})


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП N: публичная read-only страница статуса (ссылка с токеном без входа)
# ══════════════════════════════════════════════════════════════════════════════
class StatusToggle(BaseModel):
    on: bool


# ── защита публичной страницы (этап O): 60 запросов в минуту на токен ──
_STATUS_LIMIT = 60
_STATUS_HITS: dict = {}


def _status_rate_ok(token: str) -> bool:
    now = time.time()
    if len(_STATUS_HITS) > 1000:                     # гигиена памяти
        for k in [k for k, v in _STATUS_HITS.items() if not v or now - v[-1] > 60]:
            _STATUS_HITS.pop(k, None)
    hits = [t for t in _STATUS_HITS.get(token, []) if now - t < 60]
    ok = len(hits) < _STATUS_LIMIT
    if ok:
        hits.append(now)
    _STATUS_HITS[token] = hits
    return ok


def _status_views(token: str, inc: bool = False) -> int:
    key = f"status_views:{token}"
    n = int(auth_engine.get_setting(key, "0") or 0) + (1 if inc else 0)
    if inc:
        auth_engine.set_setting(key, str(n))
    return n


@app.post("/api/status/toggle")
def api_status_toggle(request: Request, body: StatusToggle):
    """Включает/выключает публичную страницу статуса (этап N) для текущего
    пользователя: админ — все сайты, клиент — свои. Токен хранится в
    settings; выключение удаляет его — ссылка умирает мгновенно."""
    user = require_session(request)
    key = f"status:{user['email']}"
    if not body.on:
        tok = auth_engine.get_setting(key)
        auth_engine.delete_setting(key)
        if tok:
            auth_engine.delete_setting(f"status_views:{tok}")   # счётчик тоже (этап O)
        return JSONResponse({"ok": True, "on": False})
    tok = auth_engine.get_setting(key) or secrets.token_hex(12)
    auth_engine.set_setting(key, tok)
    return JSONResponse({"ok": True, "on": True, "url": f"/status/{tok}"})


@app.get("/api/status/info")
def api_status_info(request: Request):
    """Текущее состояние публичной ссылки + просмотры (этап O) для карточки."""
    user = require_user(request)
    tok = auth_engine.get_setting(f"status:{user['email']}")
    return JSONResponse({"on": bool(tok), "url": f"/status/{tok}" if tok else "",
                         "views": _status_views(tok) if tok else 0})


def _status_html(sites: dict, views: int = 0) -> str:
    """Рендер публичной страницы: только чтение, без email владельцев и
    внутренней кухне; светлый/тёмный вид по системной схеме."""
    rows = []
    for s in sites["sites"]:
        score = s.get("last_score")
        cls = ("na" if score is None else "ok" if score >= 80
               else "warn" if score >= 60 else "bad")
        alerts = "".join(
            f'<li class="{html.escape(a.get("level", "warn"))}">'
            f'{html.escape((a.get("ts") or "")[5:16].replace("T", " "))} — {html.escape(a.get("text", ""))}</li>'
            for a in (s.get("alerts") or [])[-5:])
        rows.append(
            '<div class="sc"><div class="hd"><span class="u">' + html.escape(s["url"]) +
            f'</span><span class="sc-num {cls}">{score if score is not None else "—"}</span></div>'
            '<div class="mt">последняя проверка: ' +
            html.escape((s.get("last_run") or "—").replace("T", " ")) + ' UTC</div>' +
            (f'<ul>{alerts}</ul>' if alerts else '<div class="mt">алертов нет</div>') +
            '</div>')
    sched = "работает" if sites["scheduler"].get("running") else "остановлен"
    return ("<!doctype html><html lang='ru'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<meta http-equiv='refresh' content='60'>"
            "<title>Статус сайтов</title><style>"
            ":root{--bg:#f5f5f4;--card:#fff;--ink:#121212;--mut:#717171;--line:#e7e5e4;"
            "--bad:#d64545;--warn:#d99a2b;--ok:#219653;--acc:#f84022}"
            "@media(prefers-color-scheme:dark){:root{--bg:#121212;--card:#161616;"
            "--ink:#f2f2f2;--mut:#9b9b9b;--line:#ffffff1f}}"
            "*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);"
            "font:15px/1.5 system-ui,-apple-system,'Segoe UI',Arial,sans-serif;padding:0 16px}"
            "header{max-width:760px;margin:0 auto;padding:28px 0 8px}"
            "h1{margin:0 0 4px;font-size:22px}h1::before{content:'● ';color:var(--acc)}"
            ".sub{color:var(--mut);font-size:12.5px}"
            "main{max-width:760px;margin:0 auto;padding:16px 0 40px}"
            ".sc{background:var(--card);border:1px solid var(--line);border-radius:10px;"
            "padding:14px 16px;margin-top:12px}"
            ".hd{display:flex;justify-content:space-between;align-items:baseline;gap:12px}"
            ".u{font-weight:600;font-size:15px;word-break:break-all}"
            ".sc-num{font-size:22px;font-weight:700}.sc-num.ok{color:var(--ok)}"
            ".sc-num.warn{color:var(--warn)}.sc-num.bad{color:var(--bad)}.sc-num.na{color:var(--mut)}"
            ".mt{color:var(--mut);font-size:12.5px;margin-top:6px}"
            "ul{list-style:none;margin:10px 0 0;padding:0}"
            "li{font-size:13px;padding:5px 0 5px 14px;border-top:1px solid var(--line);position:relative}"
            "li::before{content:'';position:absolute;left:0;top:11px;width:7px;height:7px;border-radius:50%}"
            "li.bad::before{background:var(--bad)}li.warn::before{background:var(--warn)}"
            "li.ok::before{background:var(--ok)}"
            "footer{max-width:760px;margin:0 auto;padding:0 0 28px;color:var(--mut);font-size:11.5px}"
            "</style></head><body><header><h1>Статус сайтов</h1>"
            f"<div class='sub'>только чтение · обновляется автоматически раз в 60 секунд · планировщик: {sched}</div>"
            "</header><main>" + ("".join(rows) or "<div class='sc mt'>Сайтов пока нет.</div>") +
            "</main><footer>страница подготовлена SEO-Автопилотом; ссылка секретная — "
            f"выключить можно в кабинете · просмотров: {views}</footer></body></html>")


@app.get("/status/{token}", response_class=HTMLResponse)
def public_status(token: str):
    """Публичная страница (этап N): без входа, по несекретному URL не найти —
    только по токену 24 hex. Админ видит все сайты, клиент — свои.
    Защита (этап O): не чаще 60 запросов в минуту на токен, иначе 429;
    каждый показ увеличивает счётчик просмотров."""
    owner = auth_engine.find_setting_by_value(token)
    if not owner:
        raise HTTPException(status_code=404, detail="Страница статуса выключена или ссылка неверна.")
    if not _status_rate_ok(token):
        raise HTTPException(status_code=429, detail="Слишком часто: не более 60 показов в минуту.",
                            headers={"Retry-After": "30"})
    views = _status_views(token, inc=True)
    row = auth_engine.user_row(owner)
    if not row:
        raise HTTPException(status_code=404, detail="Страница статуса выключена или ссылка неверна.")
    sites = monitor_engine.list_sites(tenancy.owners_for(auth_engine.user_info(row)))
    return HTMLResponse(_status_html(sites, views),
                        headers={"Cache-Control": "no-store",
                                 "X-Robots-Tag": "noindex"})


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП O: бортовой журнал аудита — что проверялось и когда (только админ)
# ══════════════════════════════════════════════════════════════════════════════
@app.get("/api/audit_log")
def api_audit_log(request: Request, limit: int = Query(100, ge=1, le=500)):
    """Последние записи журнала: аудиты из лендинга и свайпы мониторинга.
    Свежие сверху. Журнал общий (не по кабинетам) — это инструмент админа."""
    require_admin(require_user(request))
    return JSONResponse({"rows": audit_engine.log_read(limit)})


@app.get("/api/audit_log.csv")
def api_audit_log_csv(request: Request, limit: int = Query(500, ge=1, le=500)):
    """Журнал в CSV (этап O): UTF-8 с BOM для Excel, как и выгрузка алертов."""
    require_admin(require_user(request))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ts", "kind", "url", "score", "mode"])
    for r in audit_engine.log_read(limit):
        w.writerow([r.get("ts", ""), r.get("kind", ""), r.get("url", ""),
                    r.get("score", ""), r.get("mode", "")])
    return Response("\ufeff" + buf.getvalue(),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=seo-journal.csv"})

# CORS: по умолчанию выключен — интерфейс отдаётся этим же сервером (same-origin),
# чужим сайтам доступ к API с cookie пользователя не нужен. Если интерфейс живёт
# на другом домене — перечислите его: CORS_ORIGINS=https://seo.example.ru
_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",")
            if o.strip() and o.strip() != "*"]
if _origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins, allow_methods=["*"], allow_headers=["*"],
        allow_credentials=True,
    )


app.add_middleware(GZipMiddleware, minimum_size=1024)      # HTML/JS/JSON сжимаются в 4–6 раз


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    """Неожиданная ошибка: полный traceback — в журнал (и Sentry), клиенту —
    короткий ответ без внутренностей сервера."""
    log.exception("Необработанная ошибка %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Внутренняя ошибка сервера — мы уже знаем о ней."}, status_code=500)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Базовые защитные заголовки — даже если перед приложением нет Caddy.
    Статика с хэшем в имени (vendor/, fonts/) кэшируется браузером на год."""
    resp = await call_next(request)
    p = request.url.path
    if p.startswith(("/static/vendor/", "/static/fonts/")):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif p.startswith("/static/"):
        resp.headers.setdefault("Cache-Control", "public, max-age=3600")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp

UI = Path(__file__).with_name("ui.html")            # рабочий дашборд 2.0 → /dashboard
LANDING = Path(__file__).with_name("index.html")    # лендинг 2.0 (демо-центр) → /
MASCOT_PAGE = Path(__file__).with_name("mascot.html")  # живой маскот ВОКС → /mascot
DEMO_PAGE = Path(__file__).with_name("demo.html")   # офлайн-демо v1.x → /demo

# Готовые архивы ZIP-режима: папка рядом с приложением, файлы чистятся раз в час.
_OUT = config.data_path("_out")
_OUT.mkdir(exist_ok=True)
_ZIP_TTL = 3600           # сек, сколько живёт скачанный архив

# Порядок аудитов не важен, но сервер один — конкуренция за CPU низкая,
# поэтому просто ограничиваем число одновременных аудитов (защита хостинга).
_SEM = asyncio.Semaphore(2)


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП D: сессии и гейтинг доступа
# ══════════════════════════════════════════════════════════════════════════════
API_RATE_PER_HOUR = 1000           # запросов в час на один API-ключ


def _api_key_from(request: Request) -> str:
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return request.headers.get("x-api-key", "").strip()


def current_user(request: Request) -> dict | None:
    """Пользователь по cookie сессии (браузер) или по API-ключу (интеграции)."""
    key = _api_key_from(request)
    if key:
        user = auth_engine.api_key_user(key)
        if user and not ratelimit.allow(f"apikey:{auth_engine._key_hash(key)[:16]}",
                                        API_RATE_PER_HOUR, 3600):
            raise HTTPException(status_code=429, detail="Лимит API: 1000 запросов в час на ключ.",
                                headers={"Retry-After": "600"})
        if user:
            user = user | {"via_api_key": True}
        return user
    return auth_engine.validate_session(request.cookies.get("sid", ""))


def require_user(request: Request) -> dict:
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Требуется вход.")
    return user


def require_session(request: Request) -> dict:
    """Как require_user, но только браузерная сессия: пароль, 2FA, удаление
    кабинета и ключи нельзя менять API-ключом (утёкший ключ ≠ захват кабинета)."""
    user = require_user(request)
    if user.get("via_api_key"):
        raise HTTPException(status_code=403, detail="Это действие доступно только из кабинета (не по API-ключу).")
    return user


def require_admin(user: dict) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Только для администратора.")
    return user


def _own_site(user: dict, site_id: str) -> dict:
    """Сайт мониторинга, к которому у пользователя есть доступ, иначе 404/403."""
    site = monitor_engine.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Такого сайта нет в мониторинге.")
    if not tenancy.may_see_owner(user, site.get("owner", "")):
        raise HTTPException(status_code=403, detail="Это сайт другого клиента.")
    return site


def _list_for(user: dict) -> dict:
    return monitor_engine.list_sites(tenancy.owners_for(user))


@app.get("/", include_in_schema=False)
def index():
    """Лендинг 2.0 (полная версия). Рабочий кабинет — /dashboard"""
    return FileResponse(LANDING, media_type="text/html")


@app.get("/dashboard", include_in_schema=False)
def dashboard():
    """Рабочий дашборд 2.0: аудит, обход, семантика, мониторинг, отчёты, кабинет"""
    return FileResponse(UI, media_type="text/html")


@app.get("/mascot", include_in_schema=False)
def mascot_page():
    """Живой маскот ВОКС"""
    return FileResponse(MASCOT_PAGE, media_type="text/html")


@app.get("/demo", include_in_schema=False)
def demo_page():
    """Офлайн-демо проекта (v1.x) — работает без сервера"""
    return FileResponse(DEMO_PAGE, media_type="text/html")


@app.post("/api/zipfix")
async def api_zipfix(request: Request, file: UploadFile = File(...), domain: str = Form("")):
    """ZIP-режим: статический сайт архивом → аудит HTML → инъекция правок → новый ZIP.

    Безопасность: вход по сессии; лимит 25 МБ проверяется до обработки;
    zip-slip, ZIP-бомбы и CMS/PHP архивы отклоняются (см. zip_engine.validate_archive).
    """
    require_user(request)
    raw = await file.read()
    if len(raw) > zip_engine.MAX_ZIP_BYTES:
        raise HTTPException(status_code=413,
                            detail=f"Архив {len(raw) // 1024 // 1024} МБ — лимит 25 МБ.")
    try:
        report, out_bytes = await zip_engine.optimize(raw, domain.strip()[:100])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Обработка не удалась: {type(e).__name__}")

    # сохраняем результат + подчищаем архивы старше часа (гигиена диска)
    now = time.time()
    for old in _OUT.glob("*.zip"):
        try:
            if old.stat().st_mtime < now - _ZIP_TTL:
                old.unlink()
        except OSError:
            pass
    rid = secrets.token_hex(8)
    (_OUT / f"{rid}.zip").write_bytes(out_bytes)
    report["download"] = f"/api/zipfix/{rid}/download"
    return JSONResponse(report)


@app.post("/api/zipanalyze")
async def api_zipanalyze(request: Request, file: UploadFile = File(...), domain: str = Form("")):
    """V3.3 · диагностика ZIP без правок: по каждому HTML — title/description/H1/viewport/
    lang/alt/og/schema.org/mixed-http. Файлы не переписываются, LLM не тратится."""
    require_user(request)
    raw = await file.read()
    if len(raw) > zip_engine.MAX_ZIP_BYTES:
        raise HTTPException(status_code=413,
                            detail=f"Архив {len(raw) // 1024 // 1024} МБ — лимит 25 МБ.")
    try:
        rep = await zip_engine.analyze(raw, domain.strip()[:100])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Диагностика не удалась: {type(e).__name__}")
    return JSONResponse(rep)


@app.get("/api/ssl")
async def api_ssl(request: Request, host: str = Query("")):
    """V3.3 · живая проверка TLS-сертификата: срок, издатель, SAN. Stdlib, без ключей."""
    require_user(request)
    host = (host or "").strip().lower().replace("https://", "").replace("http://", "")
    host = host.split("/")[0].split(":")[0]
    if not host or "." not in host:
        raise HTTPException(status_code=400, detail="укажите домен, например site.ru")
    import socket
    import ssl as _ssl
    from datetime import datetime, timezone
    ctx = _ssl.create_default_context()
    try:
        addrs = await netguard.check_host(host, 443)     # SSRF: только публичные адреса
    except netguard.Blocked as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        # соединяемся с уже проверенным адресом (без повторного DNS — нет rebinding)
        with socket.create_connection((addrs[0], 443), timeout=8) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ss:
                cert = ss.getpeercert()
    except Exception as e:
        return JSONResponse({"ok": False, "host": host,
                             "error": f"{type(e).__name__}: рукопожатие не удалось "
                                      f"(нет SSL/порт закрыт/неверный домен)"})
    na = cert.get("notAfter")
    try:
        exp = datetime.strptime(na, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
        days = (exp - datetime.now(timezone.utc)).days
        not_after = exp.strftime("%Y-%m-%d")
    except Exception:
        days, not_after = -1, (na or "")
    issuer = ""
    for r in cert.get("issuer", ()):
        d = dict(r)
        if d.get("organizationName"):
            issuer = d["organizationName"]; break
        if d.get("commonName"):
            issuer = d["commonName"]
    return JSONResponse({"ok": True, "host": host, "not_after": not_after,
                         "days_left": days, "issuer": issuer or "неизвестен",
                         "sans": len(cert.get("subjectAltName", ()))})


@app.get("/api/index")
async def api_index(request: Request, host: str = Query("")):
    """V3.5 · раздел «ИНДЕКСАЦИЯ»: robots.txt + sitemap.xml + живая проба URL из карты.
    Всё на реальных ответах сервера, без API-ключей — как в разделе SSL."""
    require_user(request)
    host = (host or "").strip().lower().replace("https://", "").replace("http://", "")
    host = host.split("/")[0].split(":")[0]
    if not host or "." not in host:
        raise HTTPException(status_code=400, detail="укажите домен, например site.ru")
    return JSONResponse(await index_engine.analyze_index(host))


@app.get("/api/recrawl/links")
async def api_recrawl_links(request: Request, url: str = Query(""), limit: int = Query(50)):
    """V3.6 · «Переобход»: адрес сайта или подраздела → готовые ссылки списком.
    Источник — живой sitemap.xml (резерв — ссылки с самой страницы), без ключей."""
    require_user(request)
    return JSONResponse(await index_engine.collect_links(url, limit))


@app.get("/api/zipfix/{rid}/download", include_in_schema=False)
def zipfix_download(rid: str):
    """Скачивание исправленного архива. id валидируется — произвольные пути исключены."""
    if not re.fullmatch(r"[0-9a-f]{16}", rid):
        raise HTTPException(status_code=404, detail="Такого архива нет.")
    p = _OUT / f"{rid}.zip"
    if not p.exists():
        raise HTTPException(status_code=404, detail="Архив истёк или уже удалён (хранится 1 час).")
    return FileResponse(p, media_type="application/zip", filename="seo-autopilot-fixed.zip")


@app.get("/api/health")
def health():
    db_ok = True
    try:
        con = auth_engine._conn()
        con.execute("SELECT 1")
        con.close()
    except Exception:
        log.exception("База недоступна")
        db_ok = False
    return {"ok": db_ok, "db": db_ok,
            "version": APP_VERSION,               # UI показывает у логотипа (этап N)
            "psi_key": bool(audit_engine.PSI_API_KEY),
            "llm": ai_engine.provider_name(),
            "monitor": monitor_engine.scheduler_status(),
            "push": tg_engine.push_status(),          # Telegram/email (этап K)
            "ws": ws_engine.count()}                  # открытые живые ленты (этап L)


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП L: QR-код 2FA, WebSocket-лента алертов, CSV-выгрузка
# ══════════════════════════════════════════════════════════════════════════════
class QrReq(BaseModel):
    tmp: str = Field("", max_length=80)      # для подключения при входе (need_2fa_setup)
    uri: str = Field("", max_length=300)     # otpauth:// для добровольной настройки


@app.post("/api/auth/2fa/qr")
def api_2fa_qr(request: Request, body: QrReq):
    """PNG QR-кода для приложения-аутентификатора (этап L). Без библиотеки
    qrcode — честный 501: ключ остаётся доступен для ручного ввода."""
    try:
        import qrcode
    except ImportError:
        raise HTTPException(status_code=501,
                            detail="Библиотека qrcode не установлена (pip install 'qrcode[pil]') — "
                                   "введите ключ вручную, он показан рядом.")
    if body.tmp:
        email = auth_engine.token_peek("2fa_setup", body.tmp)
        if not email:
            raise HTTPException(status_code=400, detail="Ссылка для настройки устарела — войдите заново.")
        secret = auth_engine.twofa_state(email)["secret"]
        if not secret:
            raise HTTPException(status_code=400, detail="Ключ уже подтверждён — войдите заново.")
        uri = auth_engine.otpauth_uri(email, secret)
    else:
        user = require_user(request)
        if not body.uri.startswith("otpauth://totp/"):
            raise HTTPException(status_code=400, detail="Некорректная otpauth-ссылка.")
        uri = body.uri
    buf = io.BytesIO()
    qrcode.make(uri).save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png")


@app.websocket("/ws/alerts")
async def ws_alerts(ws: WebSocket):
    """Живая лента алертов (этап L): та же cookie-сессия, что и у API;
    без валидной sid — соединение закрывается с кодом 1008."""
    user = auth_engine.validate_session(ws.cookies.get("sid", ""))
    if not user:
        await ws.close(code=1008)
        return
    await ws.accept()
    await ws_engine.register(ws, user)


@app.get("/api/alerts/export.csv")
def api_alerts_csv(request: Request):
    """Выгрузка алертов в CSV (этап L): админ — все сайты, клиент — свои.
    UTF-8 с BOM, чтобы Excel открывал кириллицу без танцев."""
    user = require_user(request)
    rows = [["ts", "site", "level", "text"]]
    for s in monitor_engine._load()["sites"]:
        if not tenancy.may_see_owner(user, s.get("owner", "")):
            continue
        for a in s.get("alerts", []):
            rows.append([a.get("ts", ""), s["url"], a.get("level", ""), a.get("text", "")])
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return Response("\ufeff" + buf.getvalue(),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=seo-alerts.csv"})


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП K: бренд на сервере (витрина клиента), пуш-алерты, смена тарифа
# ══════════════════════════════════════════════════════════════════════════════
def _brand_out(user: dict | None = None) -> dict:
    """Бренд платформы (админ) или агентства (агентство и его клиенты)."""
    p = tenancy.brand_prefix(user) if user else ""
    return {"name": auth_engine.get_setting(f"{p}brand_name"),
            "domain": auth_engine.get_setting(f"{p}brand_domain"),
            "color": auth_engine.get_setting(f"{p}brand_color")}


class BrandSave(BaseModel):
    name: str = Field("", max_length=60)
    domain: str = Field("", max_length=80)
    color: str = Field("", max_length=7)


@app.post("/api/brand")
def api_brand_save(request: Request, body: BrandSave):
    """Бренд агентства на сервере (этап K): витрина в кабинете клиента и
    дефолт для white-label PDF. Хранится в auth.db (таблица settings)."""
    user = require_user(request)
    if not tenancy.can_manage_clients(user):
        raise HTTPException(status_code=403, detail="Бренд задаёт администратор или агентство (тариф Agency).")
    if body.color.strip() and not re.fullmatch(r"#[0-9a-fA-F]{6}", body.color.strip()):
        raise HTTPException(status_code=400, detail="Цвет — в формате #RRGGBB.")
    p = tenancy.brand_prefix(user)
    auth_engine.set_setting(f"{p}brand_name", body.name.strip())
    auth_engine.set_setting(f"{p}brand_domain", body.domain.strip())
    auth_engine.set_setting(f"{p}brand_color", body.color.strip())
    return JSONResponse({"ok": True, "brand": _brand_out(user)})


@app.get("/api/brand")
def api_brand_get(request: Request):
    """Бренд агентства — видит любой пользователь (клиенту он рисует витрину)."""
    return JSONResponse(_brand_out(require_user(request)))


@app.post("/api/notify/test")
async def api_notify_test(request: Request):
    """Тестовый пуш: админ проверяет каналы агентства (keys.env), клиент — свои
    каналы из карточки «Уведомления»."""
    user = require_user(request)
    if user["role"] != "admin":
        _rate_guard(f"notify-test:{user['email']}", 5, 3600, "Не больше 5 тестов в час.")
        return JSONResponse({"ok": True, "results": await tg_engine.test_client(user["email"])})
    if not tg_engine.tg_configured() and not tg_engine.email_configured():
        raise HTTPException(status_code=400,
                            detail="Пуши не настроены: добавьте TELEGRAM_BOT_TOKEN/"
                                   "TELEGRAM_CHAT_ID или SMTP_* + SMTP_TO в keys.env.")
    results = await tg_engine.notify_site(
        "тест SEO-Автопилота",
        [{"level": "ok", "text": "Это тестовый пуш — уведомления настроены и работают."}])
    await ws_engine.broadcast({"kind": "test", "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                               "level": "ok",
                               "text": "Тестовое событие: лента живых алертов работает."},
                              only=user["email"])
    wh = await webhook_engine.dispatch({"kind": "test", "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                        "text": "Тестовое событие: вебхуки работают."})
    return JSONResponse({"ok": True, "results": results or ["Каналы не настроены."],
                         "webhooks": wh})


class ChangeTariff(BaseModel):
    tariff: str = Field(..., max_length=12)


@app.post("/api/billing/change")
def api_billing_change(request: Request, body: ChangeTariff):
    """Смена тарифа клиентом (этап K): Free — сразу и бесплатно; платные
    тарифы оформляются кнопкой оплаты (checkout → confirm)."""
    user = require_user(request)
    if user["role"] == "admin" or user.get("managed"):
        raise HTTPException(status_code=400, detail="Тариф этого кабинета задаёт агентство.")
    if body.tariff not in tariffs.TARIFFS:
        raise HTTPException(status_code=400, detail="Такого тарифа нет.")
    if body.tariff != "free":
        raise HTTPException(status_code=400,
                            detail="Платный тариф оформляется кнопкой оплаты (Pro/Agency ниже).")
    auth_engine.set_tariff(user["email"], "free")
    return JSONResponse({"ok": True, "tariff": "free",
                         "message": "Тариф Free включён — лимит 1 сайт. Сайты сверх лимита не удаляются."})


@app.on_event("startup")
async def start_scheduler():
    """Админ по умолчанию + фоновые задачи: мониторинг и ретраи вебхуков
    (этапы C, D и N)."""
    auth_engine.bootstrap_admin()
    asyncio.create_task(monitor_engine.scheduler_loop())
    asyncio.create_task(webhook_engine.retry_loop())
    asyncio.create_task(billing_engine.autopay_loop())
    asyncio.create_task(tg_engine.link_loop())
    asyncio.create_task(pos_engine.track_loop())
    asyncio.create_task(reports_engine.reports_loop())
    asyncio.create_task(backup.backup_loop())


@app.get("/api/audit")
async def api_audit(
    request: Request,
    url: str = Query(..., description="Адрес сайта, например https://site.ru"),
    competitors: str = Query("", description="Домены конкурентов через запятую"),
):
    """Реальный аудит: живая страница + PSI + битые ссылки + конкуренты + AI-улучшения."""
    require_user(request)
    comps = [c.strip() for c in competitors.split(",") if c.strip()][:3]
    async with _SEM:
        try:
            report = await audit_engine.audit_site(url, comps)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Сайт недоступен: {type(e).__name__}")
        # AI-контур (этап A): генерация по фактам аудита. Поломка AI не роняет
        # аудит — внутри improve() уже есть fallback, здесь страховочный пояс.
        try:
            report["ai"] = await ai_engine.improve(report)
        except Exception as e:
            report["ai"] = {"source": "off", "error": type(e).__name__}
    audit_engine.log_entry("аудит", url, report.get("score"), "кнопка в лендинге")  # журнал (этап O)
    return JSONResponse(report)


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП C: white-label PDF + мониторинг
# ══════════════════════════════════════════════════════════════════════════════
class Brand(BaseModel):
    name: str = Field("", max_length=60)
    domain: str = Field("", max_length=80)
    color: str = Field("", max_length=7)


class PdfIn(BaseModel):
    report: dict
    brand: Brand = Brand()


@app.post("/api/pdf")
async def api_pdf(request: Request, body: PdfIn):
    """White-label PDF из уже собранного отчёта (без повторных запросов к сайту)."""
    require_user(request)
    if not body.report or not (body.report.get("target") or {}).get("final_url"):
        raise HTTPException(status_code=400, detail="В теле должен быть отчёт аудита (report=…).")
    try:
        data = pdf_engine.build_pdf(body.report, body.brand.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    host = pdf_engine.short_host((body.report["target"]).get("final_url", ""))
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="seo-report-{host or "site"}.pdf"'})


class CrawlPdfIn(BaseModel):
    rep: dict
    brand: Brand = Brand()


@app.post("/api/crawl/pdf")
def api_crawl_pdf(request: Request, body: CrawlPdfIn):
    """White-label PDF по обходу из уже собранного отчёта (этап I) —
    без повторного обхода: PDF всегда совпадает с тем, что на экране."""
    require_user(request)
    rep = body.rep
    if not rep.get("pages") or not (rep.get("target") or {}).get("url"):
        raise HTTPException(status_code=400, detail="В теле должен быть отчёт обхода (rep=…).")
    try:
        data = pdf_engine.build_crawl_pdf(rep, body.brand.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    host = pdf_engine.short_host((rep["target"]).get("url", ""))
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="crawl-report-{host or "site"}.pdf"'})


class SiteIn(BaseModel):
    url: str = Field(..., max_length=200)
    interval_h: int = Field(24, ge=6, le=168)
    competitors: list[str] = Field(default_factory=list, max_length=3)
    crawl_weekly: bool = False          # еженедельный полный обход (этап G)


class SiteId(BaseModel):
    id: str = Field(..., max_length=12)


class SiteCrawlMode(BaseModel):
    id: str = Field(..., max_length=12)
    on: bool


@app.get("/api/monitor")
def api_monitor_list(request: Request):
    user = require_user(request)
    return JSONResponse(_list_for(user))


@app.post("/api/monitor/add")
async def api_monitor_add(request: Request, body: SiteIn):
    """Добавляет сайт и сразу делает первый реальный прогон (база для сравнений)."""
    user = require_user(request)
    # лимит тарифа: у клиента не больше limit сайтов под мониторингом (админ — без лимита)
    max_owned, pool = None, None
    if user["role"] != "admin":
        limit = auth_engine.active_tariff(user)
        pool, n = tenancy.pool_for(user)
        max_owned = n
        if monitor_engine.owned_count(pool) >= n:
            who = "агентства" if user.get("managed") or user.get("is_agency") else "тарифа"
            raise HTTPException(status_code=402,
                                detail=f"Лимит {who} {limit.upper()}: {n} сайт(ов). "
                                       + ("Обратитесь к вашему агентству." if user.get("managed")
                                          else "Обновите тариф в карточке «Тариф и оплата»."))
    url = body.url.strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    owner = "" if user["role"] == "admin" else user["email"]
    async with _SEM:
        try:
            site = await monitor_engine.add_site(url, body.interval_h, body.competitors,
                                                 owner, crawl_weekly=body.crawl_weekly,
                                                 max_owned=max_owned, pool=pool)
        except monitor_engine.LimitError as e:
            raise HTTPException(status_code=402, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Сайт недоступен: {type(e).__name__}")
    return JSONResponse(_list_for(user) | {"added": site["id"]})


@app.post("/api/monitor/check")
async def api_monitor_check(request: Request, body: SiteId):
    """Ручная внеплановая проверка «сейчас»."""
    user = require_user(request)
    _own_site(user, body.id)
    async with _SEM:
        try:
            await monitor_engine.check_site(body.id)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Проверка не удалась: {type(e).__name__}")
    return JSONResponse(_list_for(user))


@app.post("/api/monitor/crawl")
async def api_monitor_crawl(request: Request, body: SiteId):
    """Полный обход сайта «сейчас» (этап G): BFS-краулер с капом по тарифу
    владельца и дифф-алертами против прошлого обхода."""
    user = require_user(request)
    _own_site(user, body.id)
    async with _SEM:
        try:
            rep = await monitor_engine.run_crawl(body.id)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Обход не удался: {type(e).__name__}")
    s = rep["summary"]
    return JSONResponse(_list_for(user) | {"crawl": s | {
        "dups": len(rep.get("duplicates") or []), "cap": rep["target"]["pages_cap"]}})


@app.post("/api/monitor/crawl_mode")
def api_monitor_crawl_mode(request: Request, body: SiteCrawlMode):
    """Включить/выключить еженедельный автоматический обход сайта."""
    user = require_user(request)
    _own_site(user, body.id)
    monitor_engine.set_crawl_weekly(body.id, body.on)
    return JSONResponse(_list_for(user))


class MonitorPdfIn(BaseModel):
    id: str = Field(..., max_length=12)
    brand: Brand = Brand()


@app.post("/api/monitor/pdf")
def api_monitor_pdf(request: Request, body: MonitorPdfIn):
    """White-label PDF по последнему обходу сайта мониторинга (этап I):
    сводка, график «битые страницы по неделям», проблемные страницы, алерты."""
    user = require_user(request)
    site = next((s for s in monitor_engine._load()["sites"] if s["id"] == body.id), None)
    if not site:
        raise HTTPException(status_code=404, detail="Такого сайта нет в мониторинге.")
    if user["role"] != "admin" and site.get("owner") != user["email"]:
        raise HTTPException(status_code=403, detail="Это сайт другого клиента.")
    rep = site.get("last_crawl_report")
    if not rep:
        raise HTTPException(status_code=400, detail="Обход ещё не делался — нажмите «обойти» и повторите.")
    try:
        data = pdf_engine.build_crawl_pdf(
            rep, body.brand.model_dump(),
            alerts=site.get("alerts", []), weeks=monitor_engine.crawl_weeks(site))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    host = pdf_engine.short_host(site.get("url", ""))
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="crawl-report-{host or "site"}.pdf"'})


@app.post("/api/monitor/remove")
def api_monitor_remove(request: Request, body: SiteId):
    user = require_user(request)
    if user["role"] != "admin":
        site = next((s for s in monitor_engine._load()["sites"] if s["id"] == body.id), None)
        if not site or site.get("owner") != user["email"]:
            raise HTTPException(status_code=403, detail="Это сайт другого клиента.")
    if not monitor_engine.remove_site(body.id):
        raise HTTPException(status_code=404, detail="Такого сайта нет в мониторинге.")
    return JSONResponse(_list_for(user))


@app.get("/api/monitor/digest")
def api_monitor_digest(request: Request):
    user = require_user(request)
    return JSONResponse(monitor_engine.weekly_digest(tenancy.owners_for(user)))


@app.get("/api/monitor/digest.eml")
def api_monitor_digest_eml(request: Request):
    user = require_user(request)
    d = monitor_engine.weekly_digest(tenancy.owners_for(user))
    to = "" if user["role"] == "admin" else user["email"]
    return Response(monitor_engine.digest_eml(d, to), media_type="message/rfc822",
                    headers={"Content-Disposition": 'attachment; filename="seo-digest.eml"'})


@app.post("/api/monitor/digest/send")
def api_monitor_digest_send(request: Request):
    user = require_user(request)
    try:
        d = monitor_engine.weekly_digest(tenancy.owners_for(user))
        return {"ok": True, "result": monitor_engine.send_digest_smtp(d)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"SMTP не принял письмо: {type(e).__name__}")


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП D: кабинеты (auth + управление клиентами) и оплата тарифов
# ══════════════════════════════════════════════════════════════════════════════
class LoginIn(BaseModel):
    email: str = Field(..., max_length=120)
    password: str = Field(..., max_length=120)


class PasswordIn(BaseModel):
    old: str = Field(..., max_length=120)
    new: str = Field(..., max_length=120)


class UserIn(BaseModel):
    email: str = Field(..., max_length=120)
    password: str = Field(..., max_length=120)
    tariff: str = Field("free", max_length=12)


class UserEmail(BaseModel):
    email: str = Field(..., max_length=120)


class AssignIn(BaseModel):
    email: str = Field(..., max_length=120)
    site_id: str = Field(..., max_length=12)


class CheckoutIn(BaseModel):
    tariff: str = Field(..., max_length=12)
    months: int = Field(1, ge=1, le=12)
    autopay: bool = False


class EmailIn(BaseModel):
    email: str = Field(..., max_length=120)


class ResetIn(BaseModel):
    token: str = Field(..., max_length=64)
    new: str = Field(..., max_length=120)


class SetPwIn(BaseModel):
    email: str = Field(..., max_length=120)
    password: str = Field(..., max_length=120)


class TwoFaIn(BaseModel):
    tmp: str = Field(..., max_length=80)
    code: str = Field(..., max_length=20)


class TwoFaCodeIn(BaseModel):
    code: str = Field(..., max_length=20)


# попытки ввода кода на один tmp-токен (в памяти; лимит сбрасывается перезапуском)
_2FA_TRIES: dict[str, int] = {}
_2FA_MAX_TRIES = 5


def _session_response(request: Request, email: str, extra: dict | None = None) -> JSONResponse:
    """Общая выдача сессии: обычный вход, второй шаг 2FA и настройка 2FA."""
    token = auth_engine.session_new(email)
    payload = {"ok": True, "user": auth_engine.validate_session(token)}
    if extra:
        payload.update(extra)
    resp = JSONResponse(payload)
    resp.set_cookie("sid", token, httponly=True, samesite="lax",
                    max_age=auth_engine.SESSION_DAYS * 86400,
                    # Secure — только на HTTPS (за Caddy с --proxy-headers схема честная)
                    secure=request.url.scheme == "https")
    return resp


LOGIN_MAX_FAILS_EMAIL = 5          # неверных паролей на один email за окно
LOGIN_MAX_FAILS_IP = 20            # неверных паролей с одного IP за окно
LOGIN_WINDOW_S = 15 * 60


def client_ip(request: Request) -> str:
    """IP клиента (за Caddy uvicorn с --proxy-headers подставляет реальный)."""
    return (request.client.host if request.client else "") or "unknown"


def _rate_guard(bucket: str, limit: int, window_s: int, msg: str) -> None:
    if not ratelimit.allow(bucket, limit, window_s):
        raise HTTPException(status_code=429, detail=msg,
                            headers={"Retry-After": str(window_s)})


@app.post("/api/auth/login")
def api_auth_login(request: Request, body: LoginIn):
    email = auth_engine._norm(body.email)
    ip = client_ip(request)
    b_email, b_ip = f"login-fail:{email}", f"login-fail-ip:{ip}"
    if (ratelimit.hits(b_email, LOGIN_WINDOW_S) >= LOGIN_MAX_FAILS_EMAIL
            or ratelimit.hits(b_ip, LOGIN_WINDOW_S) >= LOGIN_MAX_FAILS_IP):
        raise HTTPException(status_code=429,
                            detail="Слишком много неудачных попыток входа — подождите 15 минут "
                                   "или восстановите пароль.",
                            headers={"Retry-After": str(LOGIN_WINDOW_S)})
    if not auth_engine.check_credentials(body.email, body.password):
        ratelimit.add(b_email)
        ratelimit.add(b_ip)
        raise HTTPException(status_code=401, detail="Неверный email или пароль.")
    ratelimit.clear(b_email)
    if not auth_engine.is_verified(email):
        raise HTTPException(status_code=403,
                            detail="Email ещё не подтверждён — откройте ссылку из письма "
                                   "(или запросите письмо заново).",
                            headers={"X-Need-Verify": "1"})
    # 2FA (этап H): сессия выдаётся только после кода из приложения
    if auth_engine.twofa_enabled(email):
        return JSONResponse({"need_2fa": True, "tmp": auth_engine.token_new("2fa", email, 5)})
    # принудительный режим (этап J): 2FA обязательна, но ещё не подключена —
    # выдаём ключ прямо во входе и не пускаем дальше, пока код не подтверждён
    if auth_engine.twofa_enforced():
        secret = auth_engine.totp_secret_new()
        auth_engine.set_2fa(email, secret, False)      # pending до подтверждения кодом
        return JSONResponse({"need_2fa_setup": True, "tmp": auth_engine.token_new("2fa_setup", email, 15),
                             "secret": secret, "otpauth": auth_engine.otpauth_uri(email, secret)})
    return _session_response(request, email)


@app.post("/api/auth/login/2fa_setup")
def api_auth_login_2fa_setup(request: Request, body: TwoFaIn):
    """Обязательное подключение 2FA при входе (этап J): код из приложения —
    и 2FA включается, выдаётся сессия и 8 кодов восстановления (один раз)."""
    tmp = body.tmp.strip()
    email = auth_engine.token_peek("2fa_setup", tmp)
    if not email:
        raise HTTPException(status_code=401, detail="Настройка истекла (15 минут) — войдите заново.")
    st = auth_engine.twofa_state(email)
    if not st["secret"] or not auth_engine.totp_verify(st["secret"], body.code):
        raise HTTPException(status_code=401, detail="Код не подошёл — проверьте ключ и время в приложении.")
    auth_engine.set_2fa(email, st["secret"], True)
    codes = auth_engine.recovery_generate(email)
    auth_engine.token_take("2fa_setup", tmp)
    return _session_response(request, email, {"recovery": codes})


@app.post("/api/auth/login/2fa")
def api_auth_login_2fa(request: Request, body: TwoFaIn):
    """Второй фактор (этап H): код из приложения-аутентификатора или
    одноразовый код восстановления. Попытки на tmp-токен ограничены."""
    tmp = body.tmp.strip()
    email = auth_engine.token_peek("2fa", tmp)
    if not email:
        raise HTTPException(status_code=401, detail="Второй шаг истёк — войдите заново.")
    if _2FA_TRIES.get(tmp, 0) >= _2FA_MAX_TRIES:
        auth_engine.token_take("2fa", tmp)
        _2FA_TRIES.pop(tmp, None)
        raise HTTPException(status_code=429, detail="Слишком много неверных кодов — войдите заново.")
    secret = auth_engine.twofa_state(email)["secret"]
    ok = auth_engine.totp_verify(secret, body.code) \
        or auth_engine.recovery_take(email, body.code)
    if not ok:
        _2FA_TRIES[tmp] = _2FA_TRIES.get(tmp, 0) + 1
        raise HTTPException(status_code=401, detail="Неверный код.")
    _2FA_TRIES.pop(tmp, None)
    auth_engine.token_take("2fa", tmp)          # tmp сжигается после успеха
    return _session_response(request, email)


@app.get("/api/auth/2fa/state")
def api_2fa_state(request: Request):
    """Состояние 2FA текущего пользователя (этап J: у любой роли свой второй фактор)."""
    user = require_user(request)
    return JSONResponse({"enabled": auth_engine.twofa_enabled(user["email"]),
                         "recovery_left": auth_engine.recovery_left(user["email"]),
                         "enforced": auth_engine.twofa_enforced()})


@app.get("/api/auth/2fa/setup")
def api_2fa_setup(request: Request):
    """Готовит подключение: новый секрет + otpauth://-ссылка (2FA ещё выключена)."""
    user = require_session(request)
    if auth_engine.twofa_enabled(user["email"]):
        raise HTTPException(status_code=400, detail="2FA уже включена — сначала выключите её.")
    secret = auth_engine.totp_secret_new()
    auth_engine.set_2fa(user["email"], secret, False)      # pending до подтверждения кодом
    return JSONResponse({"secret": secret,
                         "otpauth": auth_engine.otpauth_uri(user["email"], secret)})


@app.post("/api/auth/2fa/enable")
def api_2fa_enable(request: Request, body: TwoFaCodeIn):
    """Включает 2FA после проверки кода из приложения; наружу один раз —
    8 кодов восстановления."""
    user = require_session(request)
    st = auth_engine.twofa_state(user["email"])
    if not st["secret"]:
        raise HTTPException(status_code=400, detail="Сначала запросите ключ («подключить»).")
    if not auth_engine.totp_verify(st["secret"], body.code):
        raise HTTPException(status_code=401, detail="Код не подошёл — проверьте ключ и время в приложении.")
    auth_engine.set_2fa(user["email"], st["secret"], True)
    return JSONResponse({"ok": True, "recovery": auth_engine.recovery_generate(user["email"])})


@app.post("/api/auth/2fa/disable")
def api_2fa_disable(request: Request, body: TwoFaCodeIn):
    """Выключает 2FA; подтверждение — действующий код из приложения.
    При принудительном режиме клиенту запрещено (только админ снимает требование)."""
    user = require_session(request)
    st = auth_engine.twofa_state(user["email"])
    if not st["enabled"]:
        raise HTTPException(status_code=400, detail="2FA и так выключена.")
    if auth_engine.twofa_enforced() and user["role"] != "admin":
        raise HTTPException(status_code=400,
                            detail="2FA обязательна для всех кабинетов — её выключает только администратор.")
    if not auth_engine.totp_verify(st["secret"], body.code):
        raise HTTPException(status_code=401, detail="Код не подошёл.")
    auth_engine.set_2fa(user["email"], "", False)
    return JSONResponse({"ok": True})


class EnforceIn(BaseModel):
    on: bool


@app.post("/api/auth/2fa/enforce")
def api_2fa_enforce(request: Request, body: EnforceIn):
    """«Требовать 2FA для всех кабинетов» (этап J): любой вход без подключённой
    2FA начинается с подключения. Флаг хранится в auth.db (таблица settings)."""
    user = require_session(request)
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Режим задаёт администратор.")
    auth_engine.set_setting("2fa_enforce", "1" if body.on else "0")
    return JSONResponse({"ok": True, "enforced": body.on})


@app.post("/api/auth/logout")
def api_auth_logout(request: Request):
    token = request.cookies.get("sid", "")
    if token:
        auth_engine.logout(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("sid")
    return resp


@app.get("/api/auth/me")
def api_auth_me(request: Request):
    user = current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Не выполнен вход.")
    return JSONResponse(user)


@app.post("/api/auth/password")
def api_auth_password(request: Request, body: PasswordIn):
    user = require_session(request)
    try:
        auth_engine.set_password(user["email"], body.old, body.new)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # остальные сессии (другие устройства) завершаются, текущая остаётся
    auth_engine.drop_sessions(user["email"], keep=request.cookies.get("sid", ""))
    return {"ok": True, "message": "Пароль изменён. Остальные устройства разлогинены."}


@app.post("/api/auth/forgot")
def api_auth_forgot(request: Request, body: EmailIn):
    """«Забыли пароль». Ответ всегда одинаковый — не раскрываем, есть ли email в базе.

    Проверка SMTP идёт ДО проверки существования email: иначе честный 400 про
    «SMTP не настроен» выдавал бы, какие адреса зарегистрированы.
    Без SMTP — 400 с подсказкой: попросите админа сменить пароль («Клиенты» → setpw).
    """
    if not os.getenv("SMTP_HOST", "").strip():
        raise HTTPException(status_code=400,
                            detail="Восстановление по email не настроено: задайте SMTP_HOST/"
                                   "SMTP_PORT/SMTP_USER/SMTP_PASS в keys.env. Пока админ может "
                                   "назначить вам пароль (карточка «Клиенты» → POST /api/users/setpw).")
    email = body.email.strip().lower()
    _rate_guard(f"forgot-ip:{client_ip(request)}", 5, 3600,
                "Слишком много запросов на восстановление — попробуйте через час.")
    if not ratelimit.allow(f"forgot:{email}", 3, 3600) or not auth_engine.user_exists(email):
        return {"ok": True,
                "message": "Если такой email зарегистрирован, письмо со ссылкой отправлено."}
    token = auth_engine.token_new("reset", email, ttl_min=60)
    base = str(request.base_url).rstrip("/")
    link = f"{base}/dashboard?reset={token}"
    try:
        monitor_engine.send_email(
            email, "Смена пароля — SEO-Автопилот",
            "Здравствуйте!\n\nКто-то (надеемся, вы) запросил смену пароля в «SEO-Автопилот».\n"
            f"Ссылка для смены (живёт 60 минут, одноразовая):\n{link}\n\n"
            "Если это были не вы — просто удалите письмо, пароль не изменился.")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"SMTP не принял письмо: {type(e).__name__}")
    return {"ok": True,
            "message": "Если такой email зарегистрирован, письмо со ссылкой отправлено."}


@app.post("/api/auth/reset")
def api_auth_reset(request: Request, body: ResetIn):
    """Смена пароля по одноразовой ссылке. Эндпоинт открытый — токен сам является ключом."""
    _rate_guard(f"reset-ip:{client_ip(request)}", 20, 3600,
                "Слишком много попыток — попробуйте через час.")
    email = auth_engine.token_take("reset", body.token)
    if not email:
        raise HTTPException(status_code=400,
                            detail="Ссылка недействительна или истекла (живёт 60 минут). "
                                   "Запросите письмо ещё раз.")
    try:
        auth_engine.set_password_direct(email, body.new)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "message": "Пароль изменён — войдите с новым паролем.",
            "email": email}


def _require_manager(request: Request) -> dict:
    """Управление кабинетами: админ платформы или агентство на тарифе Agency."""
    user = require_user(request)
    if not tenancy.can_manage_clients(user):
        raise HTTPException(status_code=403,
                            detail="Кабинеты клиентов создают администратор и агентства на тарифе Agency.")
    return user


def _managed_or_404(user: dict, email: str) -> str:
    email = auth_engine._norm(email)
    if not auth_engine.user_exists(email) or not tenancy.manages(user, email):
        raise HTTPException(status_code=404, detail="Такого пользователя нет.")
    return email


@app.get("/api/users")
def api_users_list(request: Request):
    """Админ — все кабинеты; агентство — кабинеты своих клиентов."""
    user = _require_manager(request)
    rows = auth_engine.list_users() if tenancy.is_admin(user) else \
        [u for u in auth_engine.list_users() if u.get("agency") == user["email"]]
    return JSONResponse({"users": [u | {"sites": monitor_engine.owned_count(u["email"])} for u in rows],
                         "max_clients": None if tenancy.is_admin(user) else tenancy.MAX_CLIENTS_PER_AGENCY})


@app.post("/api/users")
def api_users_create(request: Request, body: UserIn):
    """Новый кабинет клиента. Админ может выдать тариф (грант на 30 дней);
    агентство заводит своих клиентов — они живут на тарифе агентства."""
    user = _require_manager(request)
    admin = tenancy.is_admin(user)
    if not admin and len(tenancy.clients_of(user["email"])) >= tenancy.MAX_CLIENTS_PER_AGENCY:
        raise HTTPException(status_code=402,
                            detail=f"У агентства уже {tenancy.MAX_CLIENTS_PER_AGENCY} клиентских кабинетов.")
    tariff = body.tariff if admin else "free"
    try:
        auth_engine.create_user(body.email, body.password, "client", tariff)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    email = body.email.strip().lower()
    if not admin:
        auth_engine.update_user(email, agency=user["email"])
    elif tariff != "free":
        auth_engine.mark_paid(email, tariff)
    return {"ok": True, "email": email}


@app.post("/api/users/assign")
def api_users_assign(request: Request, body: AssignIn):
    """Передать сайт клиенту (или себе — email пустой)."""
    user = _require_manager(request)
    site = _own_site(user, body.site_id)
    target = ""
    if body.email:
        target = _managed_or_404(user, body.email)
    elif not tenancy.is_admin(user):
        target = user["email"]                       # агентство забирает сайт себе
    if not monitor_engine.assign_site(site["id"], target):
        raise HTTPException(status_code=404, detail="Такого сайта нет в мониторинге.")
    return {"ok": True, "site_id": body.site_id, "owner": target}


@app.post("/api/users/remove")
def api_users_remove(request: Request, body: UserEmail):
    user = _require_manager(request)
    email = _managed_or_404(user, body.email)
    try:
        removed = auth_engine.remove_user(email)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not removed:
        raise HTTPException(status_code=404, detail="Такого пользователя нет.")
    for c in tenancy.clients_of(email):              # удалили агентство — клиенты становятся самостоятельными
        auth_engine.update_user(c, agency="")
    # сайты клиента возвращаются агентству (у админа — в пул «без владельца»)
    if tenancy.is_admin(user):
        monitor_engine.unassign_owner(email)
    else:
        for s in monitor_engine.list_sites(email)["sites"]:
            monitor_engine.assign_site(s["id"], user["email"])
    return {"ok": True}


@app.post("/api/users/setpw")
def api_users_setpw(request: Request, body: SetPwIn):
    """Назначить клиенту новый пароль (например, пока не настроен SMTP)."""
    require_session(request)
    user = _require_manager(request)
    email = _managed_or_404(user, body.email)
    try:
        auth_engine.set_password_direct(email, body.password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "message": f"Пароль для {email} назначен."}


@app.get("/api/crawl")
async def api_crawl(request: Request, url: str = Query(..., max_length=200),
                    pages: int = Query(0, ge=0, le=100)):
    """Полный обход сайта (этап F): same-origin BFS до N страниц, лёгкий чек
    каждой страницы и сводка проблем. Кап — по тарифу; pages=0 → весь тарифный
    лимит, pages больше лимита честно обрезается (в отчёте limits.truncated)."""
    user = require_user(request)
    tariff_cap = tariffs.crawl_pages_for(auth_engine.active_tariff(user))
    cap = min(pages or tariff_cap, tariff_cap)
    async with _SEM:
        try:
            return JSONResponse(await crawl_engine.crawl(url.strip(), cap))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Обход не удался: {type(e).__name__}")


@app.get("/api/billing/status")
def api_billing_status(request: Request):
    user = require_user(request)
    return {"user": user,
            "owned": monitor_engine.owned_count(tenancy.pool_for(user)[0]),
            "providers": billing_engine.configured(),
            "subscription_mode": billing_engine.subscription_mode(),
            "tariffs": tariffs.TARIFFS,
            "prices": tariffs.public_prices(),
            "autopay": billing_engine.autopay_state(user["email"]),
            "invoices": invoice_engine.configured(),
            "legal": legal_engine.info()}


@app.post("/api/billing/checkout")
async def api_billing_checkout(request: Request, body: CheckoutIn):
    user = require_user(request)
    if user["role"] == "admin":
        raise HTTPException(status_code=400, detail="Админу оплачивать не нужно.")
    if user.get("managed"):
        raise HTTPException(status_code=400, detail="Ваш тариф оплачивает агентство.")
    try:
        base = str(request.base_url).rstrip("/")
        return await billing_engine.checkout(body.tariff, user["email"], base,
                                             months=body.months, autopay=body.autopay)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Платёжный провайдер недоступен: {type(e).__name__}")


@app.get("/api/billing/confirm")
async def api_billing_confirm(request: Request, ref: str = Query(..., max_length=64)):
    user = require_user(request)
    try:
        return await billing_engine.confirm(ref, user)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Провайдер не ответил: {type(e).__name__}")


@app.post("/api/billing/webhook/stripe")
async def api_billing_webhook_stripe(request: Request):
    """Для продакшн-сервера с публичным HTTPS; локально работает polling через confirm."""
    payload = await request.body()
    try:
        return await billing_engine.handle_stripe_webhook(payload,
                                                          request.headers.get("stripe-signature", ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/billing/webhook/yookassa")
async def api_billing_webhook_yookassa(request: Request):
    """Уведомление ЮKassa (этап P): payment.succeeded мгновенно активирует тариф.
    Без авторизации (ЮKassa не знает наши сессии), статус платежа проверяется
    вторым походом в API — подделать нельзя; без ключей webhook отключён."""
    try:
        event = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Ожидается JSON уведомление ЮKassa.")
    return JSONResponse(await billing_engine.yookassa_webhook(event))


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП P: Яндекс.Вебмастер (необязательная интеграция) — ИКС и переобход страниц
# ══════════════════════════════════════════════════════════════════════════════
class WmToken(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)


class WmRecrawl(BaseModel):
    host_id: str = Field(..., max_length=80)
    urls: list[str] = Field(..., max_length=60)


def _wm_token() -> str:
    try:
        return yandex_engine._token()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _wm_guard(e: Exception):
    """Единый ответ на ошибки интеграции Вебмастера."""
    if isinstance(e, ValueError):
        raise HTTPException(status_code=400, detail=str(e))
    raise HTTPException(status_code=502, detail=f"Яндекс недоступен: {type(e).__name__}")


@app.post("/api/webmaster/token")
async def api_wm_token(request: Request, body: WmToken):
    """Сохранить OAuth-токен Вебмастера (только админ). Токен сразу проверяется
    запросом GET /v4/user — битый не сохранится."""
    require_admin(require_user(request))
    try:
        d = await yandex_engine.verify_token(body.token.strip())
    except Exception as e:
        _wm_guard(e)
    import secretbox
    auth_engine.set_setting("wm_token", secretbox.seal(body.token.strip()))
    return JSONResponse({"ok": True, "user_id": d.get("user_id")})


@app.get("/api/webmaster/hosts")
async def api_wm_hosts(request: Request):
    """Сайты из Вебмастера (только админ): id, имя, подтверждён ли."""
    require_admin(require_user(request))
    tok = _wm_token()                      # 400 с подсказкой, если токена нет
    try:
        return JSONResponse({"hosts": await yandex_engine.list_hosts(tok)})
    except Exception as e:
        _wm_guard(e)


@app.post("/api/webmaster/iks")
async def api_wm_iks(request: Request, body: dict):
    """ИКС (качество сайта) для выбранного хоста (этап P)."""
    require_admin(require_user(request))
    host_id = (body.get("host_id") or "").strip()
    if not host_id:
        raise HTTPException(status_code=400, detail="Выберите сайт из списка.")
    tok = _wm_token()                      # 400 с подсказкой, если токена нет
    try:
        return JSONResponse(await yandex_engine.iks(tok, host_id))
    except Exception as e:
        _wm_guard(e)


@app.post("/api/webmaster/quota")
async def api_wm_quota(request: Request, body: dict):
    """Остаток суточной квоты переобхода (этап P)."""
    require_admin(require_user(request))
    host_id = (body.get("host_id") or "").strip()
    if not host_id:
        raise HTTPException(status_code=400, detail="Выберите сайт из списка.")
    tok = _wm_token()
    try:
        return JSONResponse(await yandex_engine.recrawl_quota(tok, host_id))
    except Exception as e:
        _wm_guard(e)


@app.post("/api/webmaster/recrawl")
async def api_wm_recrawl(request: Request, body: WmRecrawl):
    """Массовый переобход: до 60 ссылок за запрос (этап P). Яндекс принимает
    по одной — гоняем по списку, 429 останавливает по суточной квоте."""
    require_admin(require_user(request))
    tok = _wm_token()
    try:
        return JSONResponse(await yandex_engine.recrawl(tok, body.host_id, body.urls))
    except Exception as e:
        _wm_guard(e)


# ══════════════════════════════════════════════════════════════════════════════
# ЭТАП Q: живая семантика — подсказки Яндекса → интент-кластеры
# ══════════════════════════════════════════════════════════════════════════════
class SemanticReq(BaseModel):
    seed: str = Field("", max_length=100)
    url: str = Field("", max_length=300)
    lr: int | None = Field(None, ge=0, le=1000000)


def _seed_from_title(html: str) -> str:
    """Seed из title страницы: обрезаем по разделителям и лишние слова."""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if not m:
        return ""
    t = re.sub(r"\s+", " ", m.group(1)).strip()
    t = re.split(r"\s*[—–|·:;]\s*", t)[0]
    return t.strip().lower()[:60]


@app.post("/api/semantic")
async def api_semantic(request: Request, body: SemanticReq):
    """Живые подсказки Яндекса (этап Q): 2 уровня от seed → дедуп →
    интент-кластеры. Публичный сервис подсказок — без внешних ключей.
    Для вошедших (клиент и админ); гостям 401."""
    require_user(request)
    seed = (body.seed or "").strip()
    if not seed and body.url.strip():
        u = body.url.strip()
        u = u if u.startswith(("http://", "https://")) else "https://" + u
        try:
            await netguard.check_url(u)
            async with netguard.client(follow_redirects=True, timeout=20) as cli:
                res = await audit_engine.fetch_page(cli, u)
            seed = _seed_from_title(res.get("html", "")) if res.get("status") == 200 else ""
        except netguard.Blocked as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502,
                                detail=f"Сайт недоступен: {type(e).__name__}")
        if not seed:
            raise HTTPException(status_code=422,
                                detail="У страницы нет <title> — задайте seed-запрос вручную.")
    try:
        return JSONResponse(await semantic_engine.collect(seed, body.lr))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ══════════════════════════════════════════════════════════════════════════════
# V3.4: ПОЗИЦИИ — позиции по региону (Search API Яндекса, ключ пользователя)
# и ИКС-мониторинг (динамика замеров). Полный список регионов — /api/regions.
# ══════════════════════════════════════════════════════════════════════════════
class PosKey(BaseModel):
    key: str = Field(min_length=8, max_length=200)


class PosCheck(BaseModel):
    host: str = Field(min_length=3, max_length=120)
    query: str = Field(min_length=1, max_length=200)
    lr: int = Field(default=225, ge=1, le=1000000)
    depth: int = Field(default=50, ge=10, le=100)


class IcsAdd(BaseModel):
    host: str = Field(min_length=3, max_length=120)
    value: float = Field(ge=0, le=10000)


@app.get("/api/regions")
def api_regions(request: Request):
    """V3.4 · полный список регионов поиска Яндекса (lr) для выпадающих меню."""
    require_user(request)
    return JSONResponse({"regions": regions.REGIONS})


@app.post("/api/pos/key")
def api_pos_key(request: Request, body: PosKey):
    """V3.4 · сохранить ключ Search API кабинета (BYOK: ключ пользователя,
    хранится в positions.json рядом с monitor.json)."""
    user = require_user(request)
    mask = pos_engine.set_key(user["email"], body.key)
    return JSONResponse({"ok": True, "mask": mask})


@app.get("/api/pos/key")
def api_pos_key_get(request: Request):
    """V3.4 · есть ли ключ и его маска (сам ключ не отдаётся)."""
    user = require_user(request)
    k = pos_engine.get_key(user["email"])
    return JSONResponse({"has": bool(k),
                         "mask": (k[:4] + "…" + k[-3:]) if len(k) > 9 else ""})


@app.post("/api/pos/check")
async def api_pos_check(request: Request, body: PosCheck):
    """V3.4 · позиция домена по запросу в выбранном регионе (до топ-100).
    Страницы выдачи запрашиваются до первого нахождения домена; лимит —
    30 проверок в сутки на кабинет (экономия бесплатной квоты Search API)."""
    user = require_user(request)
    if pos_engine.quota_left(user["email"]) <= 0:
        raise HTTPException(status_code=429,
                            detail="Суточный лимит проверок (30) исчерпан — продолжите завтра.")
    key = pos_engine.get_key(user["email"])
    if not key:
        raise HTTPException(status_code=400,
                            detail="Сначала сохраните ключ Search API (бесплатный, aistudio.yandex.ru → Search API) в поле ниже.")
    try:
        res = await pos_engine.check(key, body.lr, body.query, body.host, body.depth)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502,
                            detail=f"Search API недоступен: {type(e).__name__}")
    pos_engine._spend(user["email"])
    try:
        pos_engine.add_pos(user["email"], body.host, body.lr, body.query,
                           res.get("rank"), body.depth)
    except Exception:
        pass
    res["history"] = pos_engine.pos_history(user["email"], body.host, body.lr, body.query)
    res["quota_left"] = pos_engine.quota_left(user["email"])
    return JSONResponse(res)


@app.get("/api/pos/history")
def api_pos_history(request: Request, host: str = Query(..., min_length=3),
                    query: str = Query(..., min_length=1), lr: int = Query(225)):
    """V3.4 · история замеров позиции для спарклайна."""
    user = require_user(request)
    return JSONResponse({"entries": pos_engine.pos_history(user["email"], host, lr, query)})


@app.post("/api/ics/add")
def api_ics_add(request: Request, body: IcsAdd):
    """V3.4 · записать замер ИКС. Значение публикует только Яндекс Вебмастер
    (его API требует OAuth), поэтому замер вносит пользователь — сервис
    хранит динамику и предупреждает о падении ≥20%."""
    user = require_user(request)
    try:
        return JSONResponse(pos_engine.add_ics(user["email"], body.host, body.value))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/ics/history")
def api_ics_history(request: Request, host: str = Query(..., min_length=3)):
    """V3.4 · история ИКС по домену: замеры, дельта, флаг падения."""
    user = require_user(request)
    return JSONResponse(pos_engine.ics_history(user["email"], host))


@app.get("/api/ics/hosts")
def api_ics_hosts(request: Request):
    """V3.4 · домены, по которым ведётся ИКС-мониторинг в кабинете."""
    user = require_user(request)
    return JSONResponse({"hosts": pos_engine.ics_hosts(user["email"])})


# ══════════════════════════════════════════════════════════════════════════════
# 4.0: ДЕНЬГИ И ЗАКОН — история платежей, автопродление, счета юрлицам,
# юридические страницы, выгрузка и удаление своих данных (152-ФЗ)
# ══════════════════════════════════════════════════════════════════════════════
app.mount("/static", StaticFiles(directory=str(config.APP_DIR / "static")), name="static")


@app.get("/legal/{doc}", response_class=HTMLResponse, include_in_schema=False)
def legal_page(doc: str):
    try:
        return HTMLResponse(legal_engine.render(doc))
    except KeyError:
        raise HTTPException(status_code=404, detail="Такого документа нет.")


@app.get("/api/legal")
def api_legal():
    """Публично: версии документов и ссылки (для подвала и формы регистрации)."""
    return legal_engine.info()


_PAY_FIELDS = ("ref", "provider", "tariff", "kind", "status", "created", "months",
               "amount", "paid_at", "email")


@app.get("/api/billing/history")
def api_billing_history(request: Request):
    """История платежей: клиент — свои, админ — все."""
    user = require_user(request)
    rows = auth_engine.payments_list(None if user["role"] == "admin" else user["email"])
    return {"payments": [{k: r.get(k) for k in _PAY_FIELDS} for r in rows],
            "invoices": invoice_engine.list_for(None if user["role"] == "admin" else user["email"])}


class AutopayIn(BaseModel):
    on: bool


@app.post("/api/billing/autopay")
def api_billing_autopay(request: Request, body: AutopayIn):
    """Отключить автопродление (включается галочкой при оплате картой)."""
    user = require_session(request)
    if body.on:
        raise HTTPException(status_code=400,
                            detail="Автопродление включается при оплате: отметьте «продлевать "
                                   "автоматически» и оплатите тариф.")
    billing_engine.autopay_disable(user["email"])
    return {"ok": True, "autopay": billing_engine.autopay_state(user["email"])}


class InvoiceIn(BaseModel):
    tariff: str = Field(..., max_length=12)
    months: int = Field(1, ge=1, le=12)
    company: str = Field(..., max_length=200)
    inn: str = Field(..., max_length=14)
    kpp: str = Field("", max_length=12)
    address: str = Field("", max_length=300)


class InvoiceId(BaseModel):
    id: int


def _invoice_for(user: dict, iid: int) -> dict:
    inv = invoice_engine.get(iid)
    if not inv or (user["role"] != "admin" and inv["email"] != user["email"]):
        raise HTTPException(status_code=404, detail="Такого счёта нет.")
    return inv


@app.post("/api/billing/invoice")
def api_invoice_create(request: Request, body: InvoiceIn):
    """Счёт на оплату для юрлица/ИП: тариф активирует админ после поступления денег."""
    user = require_user(request)
    if user["role"] == "admin":
        raise HTTPException(status_code=400, detail="Админу оплачивать не нужно.")
    if user.get("managed"):
        raise HTTPException(status_code=400, detail="Ваш тариф оплачивает агентство.")
    _rate_guard(f"invoice:{user['email']}", 10, 86400, "Не больше 10 счетов в сутки.")
    try:
        inv = invoice_engine.create(user["email"], body.tariff, body.months, body.company,
                                    body.inn, body.kpp, body.address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    _notify_admin_mail(f"Новый счёт № {inv['number']}",
                       f"{inv['company']} (ИНН {inv['inn']}, {inv['email']}) запросил счёт "
                       f"№ {inv['number']} на {inv['amount']} ₽: тариф {inv['tariff']}, "
                       f"{inv['months']} мес. После поступления денег отметьте его оплаченным "
                       "в кабинете («Клиенты» → «Счета»).")
    return {"ok": True, "invoice": inv, "pdf": f"/api/billing/invoice/{inv['id']}.pdf"}


@app.get("/api/billing/invoices")
def api_invoice_list(request: Request):
    user = require_user(request)
    return {"invoices": invoice_engine.list_for(None if user["role"] == "admin" else user["email"]),
            "enabled": invoice_engine.configured()}


@app.get("/api/billing/invoice/{iid}.pdf")
def api_invoice_pdf(request: Request, iid: int):
    inv = _invoice_for(require_user(request), iid)
    try:
        data = invoice_engine.build_pdf(inv, "invoice")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="invoice-{inv["number"]}.pdf"'})


@app.get("/api/billing/invoice/{iid}/act.pdf")
def api_invoice_act(request: Request, iid: int):
    inv = _invoice_for(require_user(request), iid)
    try:
        data = invoice_engine.build_pdf(inv, "act")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="act-{inv["number"]}.pdf"'})


@app.post("/api/billing/invoice/mark_paid")
def api_invoice_paid(request: Request, body: InvoiceId):
    """Админ: деньги по счёту пришли → тариф клиента на оплаченный период."""
    require_admin(require_user(request))
    try:
        inv = invoice_engine.mark_paid(body.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    billing_engine._mail(inv["email"], f"Счёт № {inv['number']} оплачен",
                         f"Оплата получена, тариф {inv['tariff'].upper()} активен до "
                         f"{inv['until'][:10]}. Акт доступен в кабинете («Тариф и оплата»).")
    return {"ok": True, "invoice": inv}


@app.post("/api/billing/invoice/cancel")
def api_invoice_cancel(request: Request, body: InvoiceId):
    require_admin(require_user(request))
    try:
        return {"ok": True, "invoice": invoice_engine.cancel(body.id)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _notify_admin_mail(subject: str, text: str) -> None:
    to = config.env("ADMIN_NOTIFY_EMAIL") or config.env("SMTP_TO")
    if to:
        billing_engine._mail(to, subject, text)


# ── 152-ФЗ: пользователь может выгрузить и удалить свои данные ──────────────
@app.get("/api/account/export")
def api_account_export(request: Request):
    """Все данные пользователя одним JSON-файлом."""
    user = require_user(request)
    email = user["email"]
    row = auth_engine.user_row(email) or {}
    row.pop("autopay_method", None)                  # служебный id ЮKassa — не нужен
    sites = [s for s in monitor_engine._load()["sites"] if s.get("owner") == email]
    for s in sites:
        s.pop("last_report", None)
        s.pop("last_crawl_report", None)
    pos = pos_engine.load()["users"].get(email, {})
    pos.pop("apikey", None)
    data = {"exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "account": row, "payments": auth_engine.payments_list(email),
            "invoices": invoice_engine.list_for(email), "monitor_sites": sites,
            "positions": pos}
    import json as _json
    return Response(_json.dumps(data, ensure_ascii=False, indent=1),
                    media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="my-data.json"'})


class DeleteAccountIn(BaseModel):
    password: str = Field(..., max_length=120)


@app.post("/api/account/delete")
def api_account_delete(request: Request, body: DeleteAccountIn):
    """Клиент удаляет свой кабинет: сайты мониторинга, позиции, сессии.
    Платежи и счета остаются (бухгалтерский учёт, 5 лет), без пароля."""
    user = require_session(request)
    if user["role"] == "admin":
        raise HTTPException(status_code=400, detail="Встроенного администратора удалить нельзя.")
    if not auth_engine.check_credentials(user["email"], body.password):
        raise HTTPException(status_code=401, detail="Пароль не подошёл.")
    email = user["email"]
    for s in [s for s in monitor_engine._load()["sites"] if s.get("owner") == email]:
        monitor_engine.remove_site(s["id"])
    pos_engine.forget(email)
    billing_engine.autopay_disable(email)
    auth_engine.remove_user(email)
    resp = JSONResponse({"ok": True, "message": "Кабинет и данные сайтов удалены."})
    resp.delete_cookie("sid")
    return resp


# ══════════════════════════════════════════════════════════════════════════════
# 4.0: РОСТ — регистрация с пробным периодом, бесплатный экспресс-аудит,
# витрина тарифов, уведомления каждому клиенту
# ══════════════════════════════════════════════════════════════════════════════
def _smtp_ready() -> bool:
    return bool(config.env("SMTP_HOST"))


def registration_open() -> bool:
    return config.env_bool("REGISTRATION_OPEN", True)


def trial_conf() -> tuple[str, int]:
    t = config.env("TRIAL_TARIFF", "pro")
    return (t if t in tariffs.TARIFFS and t != "free" else ""), config.env_int("TRIAL_DAYS", 14)


class RegisterIn(BaseModel):
    email: str = Field(..., max_length=120)
    password: str = Field(..., max_length=120)
    consent: bool = False


def _send_verify(request: Request, email: str) -> None:
    token = auth_engine.token_new("verify", email, ttl_min=60 * 48)
    link = f"{str(request.base_url).rstrip('/')}/dashboard?verify={token}"
    monitor_engine.send_email(
        email, "Подтвердите email — SEO-Автопилот",
        "Здравствуйте!\n\nВы зарегистрировались в «SEO-Автопилот». Подтвердите адрес, "
        f"открыв ссылку (действует 48 часов):\n{link}\n\n"
        "Если вы не регистрировались — просто удалите письмо.")


@app.get("/api/auth/register")
def api_register_info():
    """Публично: открыта ли регистрация и какой пробный период."""
    t, d = trial_conf()
    return {"open": registration_open(), "trial_tariff": t, "trial_days": d if t else 0,
            "verify_email": _smtp_ready(), "legal": legal_engine.info()}


@app.post("/api/auth/register")
def api_register(request: Request, body: RegisterIn):
    """Регистрация клиента: согласие с офертой и политикой ПДн обязательно.
    С SMTP — подтверждение email ссылкой, без SMTP — вход сразу."""
    if not registration_open():
        raise HTTPException(status_code=403, detail="Регистрация закрыта — обратитесь к администратору.")
    if not body.consent:
        raise HTTPException(status_code=400,
                            detail="Нужно согласие с офертой и политикой обработки персональных данных.")
    ip = client_ip(request)
    _rate_guard(f"register-ip:{ip}", 5, 3600, "Слишком много регистраций с вашего адреса — попробуйте через час.")
    t, d = trial_conf()
    verify = _smtp_ready()
    try:
        auth_engine.register(body.email, body.password, ip, verified=not verify,
                             trial_tariff=t, trial_days=d)
    except ValueError as e:
        msg = str(e)
        if "уже зарегистрирован" in msg:
            msg = "Этот email уже зарегистрирован — войдите или восстановите пароль."
        raise HTTPException(status_code=400, detail=msg)
    email = auth_engine._norm(body.email)
    _notify_admin_mail("Новая регистрация", f"Зарегистрировался {email} (IP {ip}).")
    if verify:
        try:
            _send_verify(request, email)
        except Exception as e:
            log.warning("Письмо подтверждения %s не ушло: %r", email, e)
            auth_engine.update_user(email, verified=1)      # не запираем человека снаружи
            return _session_response(request, email, {"registered": True, "trial_days": d if t else 0})
        return JSONResponse({"ok": True, "registered": True, "need_verify": True,
                             "message": f"Мы отправили письмо на {email} — откройте ссылку, "
                                        "чтобы подтвердить адрес и войти."})
    return _session_response(request, email, {"registered": True, "trial_days": d if t else 0})


class TokenIn(BaseModel):
    token: str = Field(..., max_length=80)


@app.post("/api/auth/verify")
def api_verify(request: Request, body: TokenIn):
    email = auth_engine.token_take("verify", body.token.strip())
    if not email:
        raise HTTPException(status_code=400, detail="Ссылка устарела — запросите письмо заново.")
    auth_engine.update_user(email, verified=1)
    return _session_response(request, email, {"verified": True})


@app.post("/api/auth/verify/resend")
def api_verify_resend(request: Request, body: EmailIn):
    email = auth_engine._norm(body.email)
    _rate_guard(f"verify-resend-ip:{client_ip(request)}", 5, 3600, "Слишком часто — попробуйте через час.")
    if _smtp_ready() and auth_engine.user_exists(email) and not auth_engine.is_verified(email) \
            and ratelimit.allow(f"verify-resend:{email}", 3, 3600):
        try:
            _send_verify(request, email)
        except Exception as e:
            log.warning("Письмо подтверждения %s не ушло: %r", email, e)
    return {"ok": True, "message": "Если адрес ожидает подтверждения, мы отправили письмо ещё раз."}


# ── бесплатный экспресс-аудит без входа (лид-магнит) ─────────────────────────
PUBLIC_AUDIT_PER_IP = 3            # проверок в сутки с одного IP
PUBLIC_AUDIT_PER_DAY = 300         # всего бесплатных проверок в сутки (защита бюджета)
_PUBLIC_CACHE: dict = {}           # host → (ts, ответ) на час


def _public_view(rep: dict) -> dict:
    """Урезанный отчёт: балл, главные проблемы и факты — полный план в кабинете."""
    fixes = rep.get("fixes") or []
    op = rep.get("onpage") or {}
    tgt = rep.get("target") or {}
    return {"url": tgt.get("final_url") or tgt.get("url"), "score": rep.get("score"),
            "https": tgt.get("https"), "http_status": tgt.get("http_status"),
            "title": op.get("title", ""), "title_len": op.get("title_len", 0),
            "description_len": op.get("description_len", 0), "h1_count": op.get("h1_count"),
            "dead_links": len(rep.get("dead_links") or []),
            "issues_total": len(fixes),
            "top": [{k: f.get(k) for k in ("priority", "category", "what", "evidence")}
                    for f in fixes[:5]],
            "hidden": max(0, len(fixes) - 5)}


@app.get("/api/public/audit")
async def api_public_audit(request: Request, url: str = Query(..., max_length=200)):
    """Экспресс-аудит для гостей: 3 проверки в сутки с IP, кэш на час по домену,
    без AI и конкурентов. Полный отчёт, PDF и мониторинг — после регистрации."""
    u = url.strip()
    u = u if u.startswith(("http://", "https://")) else "https://" + u
    host = (httpx.URL(u).host or "").lower()
    now = time.time()
    hit = _PUBLIC_CACHE.get(host)
    if hit and now - hit[0] < 3600:
        return JSONResponse(hit[1] | {"cached": True})
    ip = client_ip(request)
    if ratelimit.hits(f"public-audit:{ip}", 86400) >= PUBLIC_AUDIT_PER_IP:
        raise HTTPException(status_code=429,
                            detail="Бесплатный лимит — 3 проверки в сутки. Зарегистрируйтесь: "
                                   "пробный период без ограничений на проверки.")
    if not ratelimit.allow("public-audit-total", PUBLIC_AUDIT_PER_DAY, 86400):
        raise HTTPException(status_code=429, detail="Сегодня бесплатные проверки закончились — "
                                                    "зарегистрируйтесь, чтобы проверить сайт.")
    ratelimit.add(f"public-audit:{ip}")
    async with _SEM:
        try:
            rep = await audit_engine.audit_site(u, [])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Сайт недоступен: {type(e).__name__}")
    audit_engine.log_entry("экспресс", u, rep.get("score"), "гость")
    out = _public_view(rep)
    if len(_PUBLIC_CACHE) > 500:
        _PUBLIC_CACHE.clear()
    _PUBLIC_CACHE[host] = (now, out)
    return JSONResponse(out)


@app.get("/api/public/prices")
def api_public_prices():
    t, d = trial_conf()
    return {"prices": tariffs.public_prices(), "free": tariffs.TARIFFS["free"],
            "discounts": tariffs.PERIOD_DISCOUNTS, "trial_tariff": t, "trial_days": d if t else 0,
            "invoices": invoice_engine.configured()}


@app.get("/check", include_in_schema=False)
def check_page():
    return FileResponse(config.APP_DIR / "static" / "check.html", media_type="text/html")


@app.get("/pricing", include_in_schema=False)
def pricing_page():
    return FileResponse(config.APP_DIR / "static" / "pricing.html", media_type="text/html")


class NotifySettingsIn(BaseModel):
    email: str = Field("", max_length=120)
    email_on: bool = True
    telegram_on: bool = True
    reports_on: bool = True


@app.get("/api/notify/settings")
def api_notify_settings(request: Request):
    user = require_user(request)
    return tg_engine.client_settings(user["email"])


@app.post("/api/notify/settings")
def api_notify_settings_save(request: Request, body: NotifySettingsIn):
    """Каналы клиента: email для алертов (по умолчанию — email кабинета) и
    вкл/выкл Telegram. Telegram привязывается через /api/notify/telegram/link."""
    user = require_user(request)
    em = body.email.strip().lower()
    if em and not auth_engine.EMAIL_RE.match(em):
        raise HTTPException(status_code=400, detail="Некорректный email.")
    auth_engine.update_user(user["email"], notify_email=em, notify_email_on=int(body.email_on),
                            notify_tg_on=int(body.telegram_on), reports_on=int(body.reports_on))
    return tg_engine.client_settings(user["email"])


@app.post("/api/notify/telegram/link")
async def api_notify_tg_link(request: Request):
    """Ссылка на бота с одноразовым кодом: клиент жмёт «Start» — чат привязан."""
    user = require_user(request)
    try:
        return await tg_engine.link_start(user["email"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/notify/telegram/unlink")
def api_notify_tg_unlink(request: Request):
    user = require_user(request)
    auth_engine.update_user(user["email"], tg_chat="")
    return tg_engine.client_settings(user["email"])


# ── API-ключи для интеграций ────────────────────────────────────────────────
class ApiKeyIn(BaseModel):
    name: str = Field("", max_length=60)


class ApiKeyId(BaseModel):
    id: str = Field(..., max_length=20)


def _require_api_access(request: Request) -> dict:
    user = require_user(request)
    if user.get("via_api_key"):
        raise HTTPException(status_code=403, detail="Ключами управляют из кабинета, а не через API.")
    if not tenancy.can_manage_clients(user):
        raise HTTPException(status_code=403, detail="API-ключи доступны на тарифе Agency.")
    return user


@app.get("/api/keys")
def api_keys_list(request: Request):
    user = _require_api_access(request)
    return {"keys": auth_engine.api_keys_list(user["email"]), "max": auth_engine.MAX_API_KEYS,
            "rate_per_hour": API_RATE_PER_HOUR}


@app.post("/api/keys")
def api_keys_create(request: Request, body: ApiKeyIn):
    """Новый ключ: показывается один раз. Использование:
    Authorization: Bearer seoap_…  — те же права, что у владельца кабинета."""
    user = _require_api_access(request)
    try:
        return auth_engine.api_key_new(user["email"], body.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/keys/delete")
def api_keys_delete(request: Request, body: ApiKeyId):
    user = _require_api_access(request)
    if not auth_engine.api_key_delete(user["email"], body.id):
        raise HTTPException(status_code=404, detail="Такого ключа нет.")
    return {"ok": True}


# ── отслеживание позиций по списку запросов (ежедневный съём) ───────────────
class TrackIn(BaseModel):
    host: str = Field(..., min_length=3, max_length=120)
    queries: list[str] = Field(..., min_length=1, max_length=500)
    lr: int = Field(225, ge=1, le=1000000)
    depth: int = Field(50, ge=10, le=100)


class TrackId(BaseModel):
    id: str = Field(..., max_length=20)


@app.get("/api/pos/tracked")
def api_pos_tracked(request: Request):
    user = require_user(request)
    limit = tariffs.positions_for(auth_engine.active_tariff(user))
    return {"items": pos_engine.track_list(user["email"]), "limit": limit,
            "has_key": bool(pos_engine.get_key(user["email"]))}


@app.post("/api/pos/tracked")
def api_pos_track_add(request: Request, body: TrackIn):
    """Запросы в ежедневный съём: лимит по тарифу (Free 10 / Pro 100 / Agency 500)."""
    user = require_user(request)
    limit = tariffs.positions_for(auth_engine.active_tariff(user))
    try:
        return pos_engine.track_add(user["email"], body.host, body.queries, body.lr, body.depth, limit)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/pos/tracked/delete")
def api_pos_track_del(request: Request, body: TrackId):
    user = require_user(request)
    if not pos_engine.track_remove(user["email"], body.id):
        raise HTTPException(status_code=404, detail="Такого запроса нет.")
    return {"ok": True}


@app.post("/api/pos/tracked/run")
async def api_pos_track_run(request: Request):
    """Проверить сейчас всё, что ещё не проверялось сегодня (не чаще 3 раз в сутки)."""
    user = require_user(request)
    if not pos_engine.get_key(user["email"]):
        raise HTTPException(status_code=400, detail="Сначала сохраните ключ Search API.")
    _rate_guard(f"track-run:{user['email']}", 3, 86400, "Не больше 3 ручных запусков в сутки.")
    return await pos_engine.track_run(user["email"])


@app.get("/api/pos/tracked.csv")
def api_pos_track_csv(request: Request):
    user = require_user(request)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["host", "query", "lr", "rank", "delta", "checked"])
    for t in pos_engine.track_list(user["email"]):
        w.writerow([t["host"], t["query"], t["lr"], t["rank"] or "", t["delta"] or "", t["checked"]])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=positions.csv"})


# ── Яндекс.Метрика и Вебмастер клиента (OAuth) ──────────────────────────────
@app.get("/api/yandex/status")
async def api_yandex_status(request: Request):
    user = require_user(request)
    out = {"available": yandex_oauth.configured(), "connected": False}
    tok = await yandex_oauth.token_for(user["email"]) if out["available"] else None
    if not tok:
        return out
    out.update(connected=True, since=yandex_oauth.connected_at(user["email"]))
    try:
        out["counters"] = await yandex_oauth.counters(tok)
    except Exception as e:
        out["counters_error"] = str(e) if isinstance(e, ValueError) else type(e).__name__
    try:
        out["hosts"] = await yandex_engine.list_hosts(tok)
    except Exception as e:
        out["hosts_error"] = str(e) if isinstance(e, ValueError) else type(e).__name__
    return out


@app.get("/api/yandex/oauth/start")
def api_yandex_start(request: Request):
    user = require_session(request)
    try:
        url = yandex_oauth.start_url(user["email"],
                                     str(request.base_url).rstrip("/") + "/api/yandex/oauth/callback")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"url": url}


@app.get("/api/yandex/oauth/callback", include_in_schema=False)
async def api_yandex_callback(code: str = Query("", max_length=200), state: str = Query("", max_length=80),
                              error: str = Query("", max_length=100)):
    """Яндекс возвращает клиента сюда; дальше — обратно в кабинет."""
    from fastapi.responses import RedirectResponse
    if error or not code:
        return RedirectResponse("/dashboard?yandex=denied", status_code=302)
    try:
        await yandex_oauth.finish(code, state)
    except Exception as e:
        log.warning("OAuth Яндекса не завершён: %r", e)
        return RedirectResponse("/dashboard?yandex=error", status_code=302)
    return RedirectResponse("/dashboard?yandex=ok", status_code=302)


@app.post("/api/yandex/disconnect")
def api_yandex_disconnect(request: Request):
    yandex_oauth.disconnect(require_session(request)["email"])
    return {"ok": True}


async def _ya_token(user: dict) -> str:
    tok = await yandex_oauth.token_for(user["email"])
    if not tok:
        raise HTTPException(status_code=400, detail="Подключите Яндекс в карточке «Метрика и Вебмастер».")
    return tok


@app.get("/api/yandex/metrika")
async def api_yandex_metrika(request: Request, counter: int = Query(..., ge=1),
                             days: int = Query(30, ge=7, le=90)):
    user = require_user(request)
    tok = await _ya_token(user)
    try:
        return await yandex_oauth.summary(tok, counter, days)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Метрика недоступна: {type(e).__name__}")


class YaHost(BaseModel):
    host_id: str = Field(..., max_length=80)


@app.post("/api/yandex/iks")
async def api_yandex_iks(request: Request, body: YaHost):
    user = require_user(request)
    tok = await _ya_token(user)
    try:
        d = await yandex_engine.iks(tok, body.host_id)
    except Exception as e:
        _wm_guard(e)
    if isinstance(d, dict) and d.get("iks") is not None:      # ИКС сам ложится в историю
        host = re.sub(r"^https?:|:\d+$", "", body.host_id).strip(":/")
        try:
            pos_engine.add_ics(user["email"], host, float(d["iks"]))
        except Exception:
            pass
    return d


@app.post("/api/yandex/recrawl")
async def api_yandex_recrawl(request: Request, body: WmRecrawl):
    user = require_user(request)
    tok = await _ya_token(user)
    try:
        return await yandex_engine.recrawl(tok, body.host_id, body.urls)
    except Exception as e:
        _wm_guard(e)

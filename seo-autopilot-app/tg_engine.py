# -*- coding: utf-8 -*-
"""
tg_engine.py — пуш-алерты в Telegram и на email.

Два уровня каналов:
  • канал агентства — TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID и SMTP_TO из
    keys.env: получает алерты по ВСЕМ сайтам (как раньше);
  • каналы клиента — свой email и свой Telegram-чат (кабинет → «Уведомления»):
    получает алерты только по своим сайтам. Telegram привязывается кнопкой:
    клиент открывает ссылку t.me/<бот>?start=<код>, бот получает /start <код>,
    сервер (опрос getUpdates) сохраняет chat_id — вводить ID руками не нужно.

Ничего не настроено — пуши просто не отправляются (проверка сайта это не
роняет). Ошибки отправки собираются в список результатов для кнопки «тест».
"""

import asyncio
import logging
import os
import secrets
import time

import httpx

import auth_engine

# база Bot API — переопределяется в тестах (локальный мок-сервер)
TG_BASE = "https://api.telegram.org"
log = logging.getLogger("seoap.notify")

LINK_TTL_S = 15 * 60
_LINKS: dict = {}          # код → (email, истекает)
_BOT = {"username": "", "offset": 0}


def _token() -> str:
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def bot_configured() -> bool:
    return bool(_token())


def tg_configured() -> bool:
    return bool(_token() and os.getenv("TELEGRAM_CHAT_ID", "").strip())


def smtp_configured() -> bool:
    return bool(os.getenv("SMTP_HOST", "").strip())


def email_configured() -> bool:
    return bool(smtp_configured() and os.getenv("SMTP_TO", "").strip())


def push_status() -> dict:
    """Для /api/health и подсказок в UI."""
    return {"telegram": tg_configured(), "email": email_configured(),
            "client_telegram": bot_configured(), "client_email": smtp_configured()}


def _alert_text(url: str, alerts: list) -> str:
    lines = [f"🚨 SEO-Автопилот · {url}"]
    for a in alerts[-10:]:
        mark = {"bad": "🔴", "warn": "🟡", "ok": "🟢"}.get(a.get("level"), "•")
        lines.append(f"{mark} {a.get('text', '')}")
    return "\n".join(lines)


async def send_telegram(text: str, chat: str | None = None) -> str:
    token = _token()
    chat = chat or os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        raise ValueError("Telegram не настроен: добавьте TELEGRAM_BOT_TOKEN и "
                         "TELEGRAM_CHAT_ID в keys.env.")
    async with httpx.AsyncClient(timeout=15) as cl:
        r = await cl.post(f"{TG_BASE}/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text[:4000]})
    if r.status_code != 200:
        raise ValueError(f"Telegram отказал: HTTP {r.status_code} — "
                         f"проверьте токен и chat_id.")
    return f"Отправлено в Telegram (chat {chat})"


# ── каналы клиента ───────────────────────────────────────────────────────────
def client_settings(email: str) -> dict:
    u = auth_engine.user_row(email) or {}
    return {"email": u.get("notify_email") or email, "email_on": bool(u.get("notify_email_on", 1)),
            "telegram_linked": bool(u.get("tg_chat")), "telegram_on": bool(u.get("notify_tg_on", 1)),
            "reports_on": bool(u.get("reports_on", 1)),
            "email_available": smtp_configured(), "telegram_available": bot_configured()}


async def _client_channels(owner: str, text: str, subject: str) -> list:
    out: list = []
    u = auth_engine.user_row(owner) if owner else None
    if not u or u.get("role") == "admin":
        return out
    if u.get("tg_chat") and u.get("notify_tg_on", 1) and bot_configured():
        try:
            out.append(await send_telegram(text, u["tg_chat"]))
        except Exception as e:
            out.append(f"Telegram клиента не удался: {e}")
    if u.get("notify_email_on", 1) and smtp_configured():
        import monitor_engine as me
        try:
            out.append(me.send_email(u.get("notify_email") or owner, subject, text))
        except Exception as e:
            out.append(f"Email клиента не удался: {e}")
    return out


async def notify_site(url: str, alerts: list, owner: str = "", agency: bool = True) -> list:
    """Пуш по новым алертам: канал агентства (все сайты) + каналы владельца
    сайта. Ошибки не роняют проверку — возвращаются строками."""
    if not alerts:
        return []
    text = _alert_text(url, alerts)
    out: list = []
    if agency and tg_configured():
        try:
            out.append(await send_telegram(text))
        except Exception as e:
            out.append(f"Telegram не удался: {e}")
    if agency and email_configured():
        import monitor_engine as me      # локальный импорт — без цикла модулей
        try:
            out.append(me.send_email(os.getenv("SMTP_TO", "").strip(),
                                     f"SEO-алерты: {url}", text))
        except Exception as e:
            out.append(f"Email не удался: {e}")
    out += await _client_channels(owner, text, f"SEO-алерты: {url}")
    ag = (auth_engine.user_row(owner) or {}).get("agency") if owner else ""
    if ag:                                       # агентство тоже узнаёт об алертах своих клиентов
        out += await _client_channels(ag, text, f"SEO-алерты клиента: {url}")
    return out


async def test_client(email: str) -> list:
    return await _client_channels(
        email, "🟢 SEO-Автопилот: тестовое уведомление — каналы настроены.",
        "Тестовое уведомление — SEO-Автопилот") or ["Каналы не подключены."]


# ── привязка Telegram-чата клиента через бота ────────────────────────────────
async def bot_username() -> str:
    if _BOT["username"]:
        return _BOT["username"]
    async with httpx.AsyncClient(timeout=15) as cl:
        r = await cl.get(f"{TG_BASE}/bot{_token()}/getMe")
    if r.status_code != 200:
        raise ValueError("Бот Telegram не отвечает — проверьте TELEGRAM_BOT_TOKEN.")
    _BOT["username"] = r.json().get("result", {}).get("username", "")
    return _BOT["username"]


async def link_start(email: str) -> dict:
    if not bot_configured():
        raise ValueError("Telegram-бот не подключён администратором (TELEGRAM_BOT_TOKEN).")
    code = secrets.token_urlsafe(9).replace("-", "").replace("_", "")[:12]
    now = time.time()
    for k in [k for k, (_, exp) in _LINKS.items() if exp < now]:
        _LINKS.pop(k, None)
    _LINKS[code] = (auth_engine._norm(email), now + LINK_TTL_S)
    name = await bot_username()
    return {"code": code, "url": f"https://t.me/{name}?start={code}", "bot": name,
            "expires_min": LINK_TTL_S // 60}


async def link_poll() -> int:
    """Один опрос getUpdates: /start <код> → chat_id сохраняется клиенту."""
    if not _LINKS or not bot_configured():
        return 0
    async with httpx.AsyncClient(timeout=20) as cl:
        r = await cl.get(f"{TG_BASE}/bot{_token()}/getUpdates",
                         params={"offset": _BOT["offset"], "timeout": 0,
                                 "allowed_updates": '["message"]'})
    if r.status_code != 200:
        return 0
    linked = 0
    for upd in r.json().get("result", []):
        _BOT["offset"] = max(_BOT["offset"], int(upd.get("update_id", 0)) + 1)
        msg = upd.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat = (msg.get("chat") or {}).get("id")
        if not text.startswith("/start ") or chat is None:
            continue
        code = text.split(" ", 1)[1].strip()
        entry = _LINKS.pop(code, None)
        if not entry or entry[1] < time.time():
            continue
        auth_engine.update_user(entry[0], tg_chat=str(chat), notify_tg_on=1)
        linked += 1
        try:
            await send_telegram("✅ Готово: алерты по вашим сайтам будут приходить сюда.", str(chat))
        except Exception:
            pass
    return linked


async def link_loop():
    """Фоновая задача: опрос бота, только пока есть незавершённые привязки."""
    while True:
        try:
            if _LINKS:
                await link_poll()
        except Exception:
            log.exception("Опрос Telegram-бота упал")
        await asyncio.sleep(3)

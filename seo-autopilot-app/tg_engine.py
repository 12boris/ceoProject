# -*- coding: utf-8 -*-
"""
tg_engine.py — пуш-алерты в Telegram и на email (этап K).

Когда проверка или обход сайта находят НОВЫЕ алерты (упал балл, битые
страницы, noindex…), приложение само шлёт сообщение:
  • в Telegram — если заданы TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID;
  • на email  — если заданы SMTP_* + SMTP_TO (используется send_email из
    monitor_engine — тот же канал, что у еженедельного дайджеста).

Ничего не настроено — пуши просто не отправляются (проверка сайта это не
роняет). Ошибки отправки честно собираются в список результатов, который
виден по кнопке «тест пуша» в интерфейсе.
"""

import os

import httpx

# база Bot API — переопределяется в тестах (локальный мок-сервер)
TG_BASE = "https://api.telegram.org"


def tg_configured() -> bool:
    return bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
                and os.getenv("TELEGRAM_CHAT_ID", "").strip())


def email_configured() -> bool:
    return bool(os.getenv("SMTP_HOST", "").strip()
                and os.getenv("SMTP_TO", "").strip())


def push_status() -> dict:
    """Для /api/health и подсказок в UI."""
    return {"telegram": tg_configured(), "email": email_configured()}


def _alert_text(url: str, alerts: list) -> str:
    lines = [f"🚨 SEO-Автопилот · {url}"]
    for a in alerts[-10:]:
        mark = {"bad": "🔴", "warn": "🟡", "ok": "🟢"}.get(a.get("level"), "•")
        lines.append(f"{mark} {a.get('text', '')}")
    return "\n".join(lines)


async def send_telegram(text: str) -> str:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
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


async def notify_site(url: str, alerts: list, owner: str = "") -> list:
    """Пуш по новым алертам во все настроенные каналы. Ошибки не роняют
    проверку сайта — возвращаются строками для честного показа в UI."""
    if not alerts:
        return []
    text = _alert_text(url, alerts)
    out: list = []
    if tg_configured():
        try:
            out.append(await send_telegram(text))
        except Exception as e:
            out.append(f"Telegram не удался: {e}")
    if email_configured():
        import monitor_engine as me      # локальный импорт — без цикла модулей
        try:
            out.append(me.send_email(os.getenv("SMTP_TO", "").strip(),
                                     f"SEO-алерты: {url}", text))
        except Exception as e:
            out.append(f"Email не удался: {e}")
    return out

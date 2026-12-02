# -*- coding: utf-8 -*-
"""
ws_engine.py — WebSocket-лента живых событий (этап L).

Клиентский кабинет и админка подписываются на /ws/alerts (та же cookie-сессия,
что у API). Когда мониторинг находит НОВЫЕ алерты — событие прилетает в
интерфейс сразу, без перезагрузки страницы. Канал работает и без ключей
пушей: это отдельная витрина событий, а не замена Telegram/email.

Ошибки доставки (закрытое окно, разрыв) не роняют проверку сайта: мёртвые
соединения вычищаются при следующей рассылке.
"""

import asyncio

# ws → {"email", "role"}: кому можно показывать какие события
_clients: dict = {}


def _may_see(viewer: dict, owner: str | None, only: str | None) -> bool:
    """Админ видит всё (кроме адресных событий другим); агентство — свои сайты
    и сайты своих клиентов; клиент — только свои. Сайт без владельца — админу."""
    if only is not None:
        return viewer.get("email") == only
    if viewer.get("role") == "admin":
        return True
    if not owner:
        return False
    if owner == viewer.get("email"):
        return True
    import tenancy                              # агентство видит события своих клиентов
    return viewer.get("is_agency") and tenancy.agency_of(owner) == viewer.get("email")


async def register(ws, user: dict | None = None) -> None:
    """Держит соединение открытым; клиент шлёт ping-строки для keepalive."""
    u = user or {}
    _clients[ws] = {"email": u.get("email", ""), "role": u.get("role", ""),
                    "is_agency": bool(u.get("is_agency"))}
    try:
        await ws.send_json({"kind": "hello", "text": "Лента подключена"})
        while True:
            await ws.receive_text()          # ping — просто ждём
    except Exception:
        pass
    finally:
        _clients.pop(ws, None)


async def broadcast(event: dict, owner: str | None = None, only: str | None = None) -> None:
    """Рассылка открытым лентам с учётом прав: owner — владелец сайта события,
    only — адресное событие одному пользователю (например, тест пуша)."""
    if not _clients:
        return
    dead = []
    for ws, viewer in list(_clients.items()):
        if not _may_see(viewer, owner, only):
            continue
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _clients.pop(ws, None)


def count() -> int:
    """Сколько лент сейчас слушает (для отладки и /api/health)."""
    return len(_clients)


async def alert_events(url: str, alerts: list, owner: str = "") -> None:
    """Прогоняет список алертов в ленту (kind='alert') — владельцу сайта и админу."""
    for a in alerts:
        await broadcast({"kind": "alert", "url": url, "ts": a.get("ts", ""),
                         "level": a.get("level", "warn"), "text": a.get("text", "")},
                        owner=owner)

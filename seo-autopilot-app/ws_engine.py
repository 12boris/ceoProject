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

_clients: set = set()


async def register(ws) -> None:
    """Держит соединение открытым; клиент шлёт ping-строки для keepalive."""
    _clients.add(ws)
    try:
        await ws.send_json({"kind": "hello", "text": "Лента подключена"})
        while True:
            await ws.receive_text()          # ping — просто ждём
    except Exception:
        pass
    finally:
        _clients.discard(ws)


async def broadcast(event: dict) -> None:
    """Рассылка всем открытым лентам; ошибки молча чистят мёртвые сокеты."""
    if not _clients:
        return
    dead = []
    for ws in list(_clients):
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _clients.discard(ws)


def count() -> int:
    """Сколько лент сейчас слушает (для отладки и /api/health)."""
    return len(_clients)


async def alert_events(url: str, alerts: list) -> None:
    """Прогоняет список алертов в ленту (kind='alert')."""
    for a in alerts:
        await broadcast({"kind": "alert", "url": url, "ts": a.get("ts", ""),
                         "level": a.get("level", "warn"), "text": a.get("text", "")})


# asyncio уже активен под uvicorn; broadcast безопасен и в тестах через asyncio.run
_ = asyncio

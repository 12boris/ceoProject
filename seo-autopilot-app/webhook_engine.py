# -*- coding: utf-8 -*-
"""
webhook_engine.py — webhook-режим для интеграций (этап M).

Админ подписывает URL своих CRM/скриптов: на каждое событие алертов (и на
тест) приёмник получает POST с JSON-телом и заголовком

    X-SEOAP-Signature: hex(hmac_sha256(секрет, тело_запроса))

Подпись позволяет приёмнику убедиться, что событие пришло именно из
приложения и не подменено по пути. Секрет генерируется автоматически и
показывается один раз при создании подписки.

Ошибки доставки не роняют мониторинг: у каждого URL свой таймаут, статус
последней попытки хранится в базе и виден в списке подписок. Неудачные
доставки ставятся в очередь ретраев (этап N): повтор с экспоненциальной
задержкой (60→120→240→480→960 с; переопределяется SEOAP_RETRY_DELAYS),
до 5 попыток, потом подписка помечается «не доставлено». Максимум 5
подписок и 50 записей в очереди — чтобы чужой сервер не превратился
в пуш-пушку.
"""

import config
import logging
import netguard
import hashlib
import hmac
import asyncio
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path

STORE = config.data_path("webhooks.db")
log = logging.getLogger("seoap.webhooks")
MAX_HOOKS = 5
MAX_QUEUE = 50
TIMEOUT_S = 8.0
HEADER = "X-SEOAP-Signature"

try:                                  # SEOAP_RETRY_DELAYS="20,40,80,160,320"
    DELAYS_S = [max(1, int(x)) for x in
                os.environ.get("SEOAP_RETRY_DELAYS", "60,120,240,480,960").split(",")]
except ValueError:
    DELAYS_S = [60, 120, 240, 480, 960]

_DDL = ("CREATE TABLE IF NOT EXISTS webhooks("
        "id TEXT PRIMARY KEY, url TEXT UNIQUE NOT NULL, secret TEXT NOT NULL,"
        "created TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,"
        "last_status TEXT NOT NULL DEFAULT '')",
        "CREATE TABLE IF NOT EXISTS retries("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, hook_id TEXT NOT NULL,"
        "payload TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,"
        "next_at TEXT NOT NULL)")


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(STORE)
    con.row_factory = sqlite3.Row
    for ddl in _DDL:
        con.execute(ddl)
    try:     # 4.0: подписки агентств — owner = email агентства, '' — платформа (админ)
        con.execute("ALTER TABLE webhooks ADD COLUMN owner TEXT NOT NULL DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    return con


def sign(secret: str, body: bytes) -> str:
    """HMAC-SHA256 секрета по телу запроса — ровно то, что проверяет приёмник."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def subscribe(url: str, secret: str = "", owner: str = "") -> dict:
    """Добавляет подписку; возвращает её вместе с секретом (показ один раз)."""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")) or len(url) < 12:
        raise ValueError("URL должен начинаться с http:// или https://")
    if " " in url:
        raise ValueError("URL не должен содержать пробелы.")
    con = _conn()
    if con.execute("SELECT 1 FROM webhooks WHERE url=?", (url,)).fetchone():
        con.close()
        raise ValueError("Этот URL уже подписан.")
    n = con.execute("SELECT COUNT(*) c FROM webhooks WHERE owner=?", (owner,)).fetchone()["c"]
    if n >= MAX_HOOKS:
        con.close()
        raise ValueError(f"Максимум {MAX_HOOKS} подписок — удалите лишнюю.")
    row = {"id": secrets.token_hex(6), "url": url,
           "secret": secret.strip() or secrets.token_hex(24),
           "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    con.execute("INSERT INTO webhooks(id, url, secret, created, owner) VALUES(?,?,?,?,?)",
                (row["id"], row["url"], row["secret"], row["created"], owner))
    con.commit()
    con.close()
    return row                                  # с секретом — только здесь


def list_all(owner: str = "") -> list:
    """Подписки владельца: секрет замаскирован, плюс число ожидающих
    ретраев (этап N)."""
    con = _conn()
    rows = con.execute("SELECT * FROM webhooks WHERE owner=? ORDER BY created", (owner,)).fetchall()
    pend = dict(con.execute(
        "SELECT hook_id, COUNT(*) c FROM retries GROUP BY hook_id").fetchall())
    con.close()
    return [{"id": r["id"], "url": r["url"], "created": r["created"],
             "active": bool(r["active"]),
             "secret": r["secret"][:6] + "…" + r["secret"][-4:],
             "pending": pend.get(r["id"], 0),
             "last_status": r["last_status"]} for r in rows]


def delete(hid: str, owner: str = "") -> bool:
    con = _conn()
    cur = con.execute("DELETE FROM webhooks WHERE id=? AND owner=?", (hid, owner))
    con.execute("DELETE FROM retries WHERE hook_id=?", (hid,))
    con.commit()
    con.close()
    return cur.rowcount > 0


def _set_status(hid: str, status: str) -> None:
    try:
        con = _conn()
        con.execute("UPDATE webhooks SET last_status=? WHERE id=?", (status, hid))
        con.commit()
        con.close()
    except Exception:
        log.warning("Вебхуки: служебная операция не удалась", exc_info=True)


async def dispatch(event: dict, site_agency: str | None = None,
                   only_owner: str | None = None) -> list:
    """POST события подпискам. Получатели: платформа (owner='') — всё;
    агентство — события своих сайтов (site_agency); only_owner — адресный
    тест одному владельцу. Ничего не бросает наружу: ошибка доставки —
    статус в базе, запись в очередь ретраев и строка в результате."""
    con = _conn()
    if only_owner is not None:
        rows = con.execute("SELECT * FROM webhooks WHERE active=1 AND owner=?",
                           (only_owner,)).fetchall()
    else:
        rows = con.execute("SELECT * FROM webhooks WHERE active=1 AND (owner='' OR owner=?)",
                           (site_agency or "\x00",)).fetchall()
    con.close()
    if not rows:
        return []
    import httpx
    body = json.dumps(event, ensure_ascii=False).encode()
    out = []
    async with netguard.client(timeout=TIMEOUT_S, follow_redirects=False) as cl:
        for r in rows:
            sig = sign(r["secret"], body)
            ok = False
            try:
                resp = await cl.post(r["url"], content=body, headers={
                    "Content-Type": "application/json", HEADER: sig})
                ok = 200 <= resp.status_code < 300
                status = f"HTTP {resp.status_code} · {time.strftime('%H:%M:%S')}"
            except Exception as e:
                status = f"ошибка: {type(e).__name__} · {time.strftime('%H:%M:%S')}"
            out.append({"url": r["url"], "status": status, "ok": ok})
            _set_status(r["id"], status)
            if not ok:
                _enqueue(r["id"], body)
    return out


# ── очередь ретраев (этап N): неудачная доставка повторяется с задержкой ──
def _enqueue(hook_id: str, body: bytes) -> None:
    try:
        con = _conn()
        dup = con.execute("SELECT 1 FROM retries WHERE hook_id=? AND payload=?",
                          (hook_id, body)).fetchone()
        if not dup:
            n = con.execute("SELECT COUNT(*) c FROM retries").fetchone()["c"]
            if n < MAX_QUEUE:
                nxt = time.strftime("%Y-%m-%dT%H:%M:%S",
                                    time.localtime(time.time() + DELAYS_S[0]))
                con.execute("INSERT INTO retries(hook_id, payload, attempt, next_at) "
                            "VALUES(?,?,0,?)", (hook_id, body, nxt))
        con.commit()
        con.close()
    except Exception:
        log.warning("Вебхуки: служебная операция не удалась", exc_info=True)


def pending_count() -> int:
    con = _conn()
    n = con.execute("SELECT COUNT(*) c FROM retries").fetchone()["c"]
    con.close()
    return n


async def retry_due() -> list:
    """Доставляет ретраи, у которых наступило время. Возвращает список
    строк результата; успех удаляет запись, исчерпание попыток — тоже
    (подписка помечается «не доставлено»)."""
    con = _conn()
    rows = con.execute(
        "SELECT rt.id rid, rt.payload, rt.attempt, rt.hook_id, "
        "w.url, w.secret FROM retries rt JOIN webhooks w ON w.id = rt.hook_id "
        "WHERE w.active=1 AND rt.next_at <= ?", (time.strftime("%Y-%m-%dT%H:%M:%S"),)
    ).fetchall()
    con.close()
    import httpx
    out = []
    async with netguard.client(timeout=TIMEOUT_S, follow_redirects=False) as cl:
        for rt in rows:
            attempt = rt["attempt"] + 1
            ok = False
            try:
                resp = await cl.post(rt["url"], content=rt["payload"], headers={
                    "Content-Type": "application/json",
                    HEADER: sign(rt["secret"], rt["payload"]),
                    "X-SEOAP-Retry": str(attempt)})
                ok = 200 <= resp.status_code < 300
                status = f"HTTP {resp.status_code} · ретрай {attempt} · {time.strftime('%H:%M:%S')}"
            except Exception as e:
                status = f"ошибка: {type(e).__name__} · ретрай {attempt} · {time.strftime('%H:%M:%S')}"
            out.append({"url": rt["url"], "status": status, "ok": ok, "attempt": attempt})
            if ok:
                _drop_retry(rt["rid"], status)
            elif attempt >= len(DELAYS_S):
                _drop_retry(rt["rid"], f"не доставлено после {attempt} попыток · {time.strftime('%H:%M:%S')}")
            else:
                nxt = time.strftime("%Y-%m-%dT%H:%M:%S",
                                    time.localtime(time.time() + DELAYS_S[attempt]))
                try:
                    con = _conn()
                    con.execute("UPDATE retries SET attempt=?, next_at=? WHERE id=?",
                                (attempt, nxt, rt["rid"]))
                    con.commit()
                    con.close()
                except Exception:
                    log.warning("Вебхуки: служебная операция не удалась", exc_info=True)
    return out


def _drop_retry(rid: int, status: str) -> None:
    try:
        con = _conn()
        hook = con.execute("SELECT hook_id FROM retries WHERE id=?", (rid,)).fetchone()
        con.execute("DELETE FROM retries WHERE id=?", (rid,))
        con.commit()
        con.close()
        if hook:
            _set_status(hook["hook_id"], status)
    except Exception:
        log.warning("Вебхуки: служебная операция не удалась", exc_info=True)


async def retry_loop():
    """Фоновая задача FastAPI (этап N): раз в 20 секунд разбор очереди."""
    while True:
        try:
            await retry_due()
        except Exception:
            log.exception("Очередь ретраев вебхуков упала")
        await asyncio.sleep(20)


def alert_event(url: str, alerts: list) -> dict:
    """Событие алертов мониторинга: один POST на проверку (batch)."""
    return {"kind": "alert", "url": url,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "alerts": [{"level": a.get("level", "warn"), "text": a.get("text", "")}
                       for a in alerts]}

#!/usr/bin/env python3
"""pos_engine.py — V3.4: позиции по региону (Search API Яндекса, BYOK-ключ)
и ИКС-мониторинг (трекер динамики).

Позиции: у Яндекса нет бесплатного публичного API позиций — используем
Search API (XML) с ключом пользователя: GET https://yandex.ru/search/xml
?apikey=…&lr=<регион>&query=…&page=N. Бесплатный тариф ограничен, поэтому:
  · страница выдачи запрашивается только до момента нахождения домена;
  · на кабинет — дневной лимит проверок (защита квоты пользователя).
ИКС: значение публично показывает только Яндекс Вебмастер, API требует
OAuth — поэтому сервис хранит замеры, внесённые пользователем, и строит
динамику с алертом падения (без выдуманных данных).

Хранение: positions.json рядом с модулем, раздел по email пользователя.
"""
from __future__ import annotations

import asyncio
import config
import secretbox
import json
import secrets
import threading
import re
import time
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import httpx

STORE = config.data_path("positions.json")
DAILY_LIMIT = 30          # проверок позиций на кабинет в сутки
XML_URL = "https://yandex.ru/search/xml"


# ── хранилище ────────────────────────────────────────────────────────────────
# load → изменить → save под одной блокировкой (sync-эндпоинты идут в пуле потоков)
_LOCK = threading.RLock()


def _empty() -> dict:
    return {"users": {}}


def load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except Exception:
        return _empty()


def save(data: dict) -> None:
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def user(email: str) -> dict:
    data = load()
    u = data["users"].setdefault(email, {})
    u.setdefault("apikey", "")
    u.setdefault("ics", {})           # host -> [{"ts","val"}]
    u.setdefault("pos", {})           # host -> {"lr:query": [{"ts","rank","depth"}]}
    u.setdefault("quota", {"day": "", "n": 0})
    return u


def _set_key_unlocked(email: str, key: str) -> str:
    u = user(email)
    plain = (key or "").strip()
    u["apikey"] = secretbox.seal(plain)            # ключ клиента хранится зашифрованным
    data = load()
    data["users"][email] = u
    save(data)
    return (plain[:4] + "…" + plain[-3:]) if len(plain) > 9 else "…"


def set_key(email: str, key: str) -> str:
    with _LOCK:
        return _set_key_unlocked(email, key)


def forget(email: str) -> None:
    """Удалить все данные позиций/ИКС пользователя (удаление кабинета)."""
    with _LOCK:
        data = load()
        data["users"].pop(email, None)
        save(data)


def get_key(email: str) -> str:
    return secretbox.open_((user(email).get("apikey") or "").strip())


def quota_left(email: str) -> int:
    u = user(email)
    today = date.today().isoformat()
    q = u.get("quota") or {}
    if q.get("day") != today:
        q = {"day": today, "n": 0}
        u["quota"] = q
    return max(0, DAILY_LIMIT - int(q.get("n", 0)))


def _spend_unlocked(email: str) -> None:
    u = user(email)
    today = date.today().isoformat()
    q = u.get("quota") or {}
    if q.get("day") != today:
        q = {"day": today, "n": 0}
        u["quota"] = q
    q["n"] = int(q.get("n", 0)) + 1
    data = load()
    data["users"][email] = u
    save(data)


def _spend(email: str) -> None:
    with _LOCK:
        return _spend_unlocked(email)


# ── история ──────────────────────────────────────────────────────────────────
def _norm_host(s: str) -> str:
    h = (s or "").strip().lower()
    h = re.sub(r"^https?://", "", h)
    h = h.split("/")[0].split(":")[0]
    return h[4:] if h.startswith("www.") else h


def _add_ics_unlocked(email: str, host: str, value: float) -> dict:
    u = user(email)
    h = _norm_host(host)
    if not h or "." not in h:
        raise ValueError("домен похож на опечатку — нужен вид site.ru")
    if not (0 <= value <= 10000):
        raise ValueError("ИКС — целое от 0 до 10000")
    lst = u["ics"].setdefault(h, [])
    lst.append({"ts": time.strftime("%Y-%m-%d %H:%M"), "val": round(float(value), 1)})
    data = load(); data["users"][email] = u; save(data)
    return ics_history(email, h)


def add_ics(email: str, host: str, value: float) -> dict:
    with _LOCK:
        return _add_ics_unlocked(email, host, value)


def ics_history(email: str, host: str) -> dict:
    u = user(email)
    entries = u["ics"].get(_norm_host(host), [])
    prev = entries[-2]["val"] if len(entries) >= 2 else None
    cur = entries[-1]["val"] if entries else None
    delta = None
    if prev not in (None, 0) and cur is not None:
        delta = round((cur - prev) / prev * 100.0, 1)
    return {"host": _norm_host(host), "entries": entries[-30:],
            "cur": cur, "prev": prev, "delta_pct": delta,
            "drop": bool(delta is not None and delta <= -20)}


def ics_hosts(email: str) -> list:
    u = user(email)
    out = []
    for h, lst in u["ics"].items():
        if lst:
            out.append({"host": h, "val": lst[-1]["val"], "ts": lst[-1]["ts"],
                        "n": len(lst)})
    return sorted(out, key=lambda x: x["host"])


def _add_pos_unlocked(email: str, host: str, lr: int, query: str, rank, depth: int) -> None:
    u = user(email)
    h = _norm_host(host)
    key = f"{int(lr)}:{(query or '').strip().lower()}"
    u["pos"].setdefault(h, {}).setdefault(key, []).append(
        {"ts": time.strftime("%Y-%m-%d %H:%M"), "rank": rank, "depth": depth})
    data = load(); data["users"][email] = u; save(data)


def add_pos(email: str, host: str, lr: int, query: str, rank, depth: int) -> None:
    with _LOCK:
        return _add_pos_unlocked(email, host, lr, query, rank, depth)


def pos_history(email: str, host: str, lr: int, query: str) -> list:
    u = user(email)
    key = f"{int(lr)}:{(query or '').strip().lower()}"
    return u["pos"].get(_norm_host(host), {}).get(key, [])[-30:]


# ── Search API (XML) ─────────────────────────────────────────────────────────
def _match(netloc: str, host: str) -> bool:
    n = netloc.lower()
    if n.startswith("www."):
        n = n[4:]
    return n == host or n.endswith("." + host)


async def check(apikey: str, lr: int, query: str, host: str, depth: int = 50) -> dict:
    """Позиция домена по запросу в регионе lr. Страницы запрашиваются по
    одной, до первого нахождения домена (экономия квоты Search API)."""
    host = _norm_host(host)
    if not apikey:
        raise ValueError("ключ Search API не задан")
    if not host or "." not in host:
        raise ValueError("домен похож на опечатку — нужен вид site.ru")
    q = (query or "").strip()
    if not q:
        raise ValueError("пустой поисковый запрос")
    pages = max(1, min(10, (depth + 9) // 10))
    seen: list[str] = []
    total = None
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as cli:
        for page in range(pages):
            r = await cli.get(XML_URL, params={
                "apikey": apikey, "lr": str(int(lr)), "query": q,
                "page": str(page), "l10n": "ru"})
            if r.status_code != 200:
                raise ValueError(f"Search API ответил HTTP {r.status_code} — "
                                 "проверьте ключ и лимиты тарифа")
            try:
                import xml.etree.ElementTree as ET
                root = ET.fromstring(r.text)
            except ET.ParseError:
                raise ValueError("Search API вернул не-XML ответ (капча или "
                                 "ошибка тарифа) — попробуйте позже")
            err = root.find(".//error")
            if err is not None:
                code = err.get("code", "")
                raise ValueError(f"Search API: ошибка {code} — {(err.text or '').strip()[:140]}")
            if total is None:
                f = root.find(".//found")
                if f is not None and f.text and f.text.strip().isdigit():
                    total = int(f.text.strip())
            urls = [el.text.strip() for el in root.iter("url") if el.text]
            for i, u in enumerate(urls):
                rank = page * 10 + i + 1
                netloc = urlparse(u if "//" in u else "https://" + u).netloc
                if _match(netloc, host):
                    top = [s for s in seen[:3]]
                    return {"ok": True, "rank": rank, "total": total,
                            "pages": page + 1, "depth": depth,
                            "top": top, "host": host, "query": q, "lr": int(lr)}
                seen.append(u)
            if len(seen) >= depth:
                break
    return {"ok": True, "rank": None, "total": total, "pages": pages,
            "depth": depth, "top": seen[:3], "host": host, "query": q, "lr": int(lr)}


# ══════════════════════════════════════════════════════════════════════════════
# 4.0: ОТСЛЕЖИВАНИЕ ЗАПРОСОВ — ежедневный съём позиций по списку
# ══════════════════════════════════════════════════════════════════════════════
def _tracked(u: dict) -> list:
    return u.setdefault("tracked", [])


def track_add(email: str, host: str, queries: list, lr: int, depth: int, limit: int) -> dict:
    """Добавить запросы в ежедневный съём. limit — по тарифу (сколько всего запросов)."""
    h = _norm_host(host)
    if not h or "." not in h:
        raise ValueError("домен похож на опечатку — нужен вид site.ru")
    qs = []
    for q in queries:
        q = re.sub(r"\s+", " ", (q or "").strip().lower())[:200]
        if q and q not in qs:
            qs.append(q)
    if not qs:
        raise ValueError("добавьте хотя бы один запрос (по одному в строке)")
    with _LOCK:
        data = load()
        u = data["users"].setdefault(email, {})
        tr = _tracked(u)
        have = {(t["host"], t["lr"], t["query"]) for t in tr}
        new = [q for q in qs if (h, int(lr), q) not in have]
        if len(tr) + len(new) > limit:
            raise ValueError(f"Лимит тарифа — {limit} запросов в отслеживании "
                             f"(сейчас {len(tr)}, добавляете {len(new)}).")
        for q in new:
            tr.append({"id": secrets.token_hex(5), "host": h, "query": q,
                       "lr": int(lr), "depth": int(depth), "added": time.strftime("%Y-%m-%d")})
        save(data)
    return {"added": len(new), "skipped": len(qs) - len(new), "total": len(tr)}


def track_remove(email: str, tid: str) -> bool:
    with _LOCK:
        data = load()
        tr = _tracked(data["users"].setdefault(email, {}))
        keep = [t for t in tr if t["id"] != tid]
        if len(keep) == len(tr):
            return False
        data["users"][email]["tracked"] = keep
        save(data)
        return True


def track_list(email: str) -> list:
    u = load()["users"].get(email, {})
    out = []
    for t in _tracked(u):
        hist = u.get("pos", {}).get(t["host"], {}).get(f"{t['lr']}:{t['query']}", [])
        cur = hist[-1] if hist else None
        prev = hist[-2] if len(hist) >= 2 else None
        delta = None
        if cur and prev and cur.get("rank") and prev.get("rank"):
            delta = prev["rank"] - cur["rank"]           # + — выросли
        out.append(t | {"rank": cur.get("rank") if cur else None,
                        "checked": cur.get("ts") if cur else "", "delta": delta,
                        "history": [{"ts": x["ts"], "rank": x.get("rank")} for x in hist[-30:]]})
    return out


def _due(t: dict, u: dict, today: str) -> bool:
    hist = u.get("pos", {}).get(t["host"], {}).get(f"{t['lr']}:{t['query']}", [])
    return not hist or not hist[-1]["ts"].startswith(today)


async def track_run(email: str, max_checks: int = 1000) -> dict:
    """Проверить все запросы пользователя, ещё не проверенные сегодня."""
    u = load()["users"].get(email, {})
    key = secretbox.open_((u.get("apikey") or "").strip())
    if not key:
        return {"checked": 0, "error": "нет ключа Search API"}
    today = time.strftime("%Y-%m-%d")
    done, errors = 0, []
    for t in [t for t in _tracked(u) if _due(t, u, today)][:max_checks]:
        try:
            res = await check(key, t["lr"], t["query"], t["host"], t["depth"])
            add_pos(email, t["host"], t["lr"], t["query"], res.get("rank"), t["depth"])
            done += 1
        except Exception as e:                       # одна ошибка не останавливает остальные
            errors.append(f"{t['query']}: {e}")
            if "HTTP 4" in str(e):                   # ключ/лимиты — дальше нет смысла
                break
        await asyncio.sleep(0.3)                     # бережём лимиты Search API
    return {"checked": done, "errors": errors[:5]}


async def track_sweep() -> list:
    out = []
    for email, u in load()["users"].items():
        if _tracked(u) and (u.get("apikey") or "").strip():
            out.append({"email": email, **await track_run(email)})
    return out


async def track_loop():
    """Фоновая задача: раз в час — запросы, не проверенные сегодня
    (фактически один съём в сутки на запрос)."""
    import logging
    log = logging.getLogger("seoap.positions")
    while True:
        try:
            await track_sweep()
        except Exception:
            log.exception("Съём позиций упал")
        await asyncio.sleep(3600)

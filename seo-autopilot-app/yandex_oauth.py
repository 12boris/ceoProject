# -*- coding: utf-8 -*-
"""
yandex_oauth.py — каждый клиент подключает свои Яндекс.Метрику и Вебмастер.

Поток OAuth 2.0 (code flow):
  1. /api/yandex/oauth/start → ссылка на oauth.yandex.ru с одноразовым state;
  2. клиент разрешает доступ → Яндекс возвращает его на
     /api/yandex/oauth/callback?code=…&state=… ;
  3. сервер меняет code на access/refresh-токены и хранит их (шифрованно,
     см. secretbox) в таблице yandex_tokens; токен обновляется сам.

Что нужно один раз администратору: зарегистрировать приложение на
oauth.yandex.ru (права «Яндекс.Метрика: получение статистики» и
«Яндекс.Вебмастер: webmaster:api», Redirect URI —
https://ваш-домен/api/yandex/oauth/callback) и положить в keys.env
YANDEX_CLIENT_ID и YANDEX_CLIENT_SECRET.

Метрика: визиты, посетители, отказы и визиты из поиска за 30 дней.
Вебмастер: сайты клиента и ИКС — тем же кодом yandex_engine, но с токеном
клиента.
"""

import time
from datetime import date, timedelta
from urllib.parse import urlencode

import httpx

import auth_engine
import config
import secretbox

OAUTH = "https://oauth.yandex.ru"
METRIKA = "https://api-metrika.yandex.net"


def configured() -> bool:
    return bool(config.env("YANDEX_CLIENT_ID") and config.env("YANDEX_CLIENT_SECRET"))


def _conn():
    con = auth_engine._conn()
    con.execute("CREATE TABLE IF NOT EXISTS yandex_tokens(email TEXT PRIMARY KEY, "
                "access TEXT NOT NULL, refresh TEXT NOT NULL DEFAULT '', expires REAL NOT NULL, "
                "connected TEXT NOT NULL)")
    return con


def start_url(email: str, redirect_uri: str) -> str:
    if not configured():
        raise ValueError("Подключение Яндекса не настроено администратором "
                         "(YANDEX_CLIENT_ID / YANDEX_CLIENT_SECRET в keys.env).")
    state = auth_engine.token_new("ya_oauth", email, ttl_min=10)
    return f"{OAUTH}/authorize?" + urlencode({
        "response_type": "code", "client_id": config.env("YANDEX_CLIENT_ID"),
        "redirect_uri": redirect_uri, "state": state, "force_confirm": "yes"})


def _save(email: str, d: dict) -> None:
    con = _conn()
    old = con.execute("SELECT refresh FROM yandex_tokens WHERE email=?", (email,)).fetchone()
    refresh = d.get("refresh_token") or (secretbox.open_(old["refresh"]) if old else "")
    con.execute("INSERT INTO yandex_tokens(email, access, refresh, expires, connected) "
                "VALUES(?,?,?,?,?) ON CONFLICT(email) DO UPDATE SET access=excluded.access, "
                "refresh=excluded.refresh, expires=excluded.expires",
                (email, secretbox.seal(d["access_token"]), secretbox.seal(refresh),
                 time.time() + int(d.get("expires_in", 3600 * 24 * 180)) - 60,
                 time.strftime("%Y-%m-%dT%H:%M:%S")))
    con.commit()
    con.close()


async def _token_request(data: dict) -> dict:
    async with httpx.AsyncClient(timeout=20) as cli:
        r = await cli.post(f"{OAUTH}/token", data=data | {
            "client_id": config.env("YANDEX_CLIENT_ID"),
            "client_secret": config.env("YANDEX_CLIENT_SECRET")})
    if r.status_code != 200 or "access_token" not in r.json():
        raise ValueError(f"Яндекс не выдал токен: HTTP {r.status_code}")
    return r.json()


async def finish(code: str, state: str) -> str:
    """code + state → токены сохранены, возвращает email клиента."""
    email = auth_engine.token_take("ya_oauth", state)
    if not email:
        raise ValueError("Ссылка подключения устарела — начните заново из кабинета.")
    _save(email, await _token_request({"grant_type": "authorization_code", "code": code}))
    return email


def disconnect(email: str) -> None:
    con = _conn()
    con.execute("DELETE FROM yandex_tokens WHERE email=?", (email,))
    con.commit()
    con.close()


async def token_for(email: str) -> str | None:
    """Действующий access-токен клиента (обновляется по refresh, если истёк)."""
    con = _conn()
    row = con.execute("SELECT * FROM yandex_tokens WHERE email=?", (email,)).fetchone()
    con.close()
    if not row:
        return None
    if row["expires"] > time.time():
        return secretbox.open_(row["access"])
    refresh = secretbox.open_(row["refresh"])
    if not refresh:
        return None
    d = await _token_request({"grant_type": "refresh_token", "refresh_token": refresh})
    _save(email, d)
    return d["access_token"]


def connected_at(email: str) -> str:
    con = _conn()
    row = con.execute("SELECT connected FROM yandex_tokens WHERE email=?", (email,)).fetchone()
    con.close()
    return row["connected"] if row else ""


# ── Метрика ──────────────────────────────────────────────────────────────────
def _hdr(tok: str) -> dict:
    return {"Authorization": f"OAuth {tok}"}


async def counters(tok: str) -> list:
    async with httpx.AsyncClient(timeout=20, headers=_hdr(tok)) as cli:
        r = await cli.get(f"{METRIKA}/management/v1/counters", params={"per_page": 100})
    if r.status_code != 200:
        raise ValueError(f"Метрика недоступна: HTTP {r.status_code}")
    return [{"id": c["id"], "name": c.get("name", ""), "site": c.get("site", "")}
            for c in r.json().get("counters", [])]


async def summary(tok: str, counter_id: int, days: int = 30) -> dict:
    """Визиты/посетители/отказы по дням + визиты из поиска за N дней."""
    d2 = date.today()
    d1 = d2 - timedelta(days=days - 1)
    base = {"ids": counter_id, "date1": d1.isoformat(), "date2": d2.isoformat(),
            "dimensions": "ym:s:date", "sort": "ym:s:date", "limit": 400}
    async with httpx.AsyncClient(timeout=30, headers=_hdr(tok)) as cli:
        r = await cli.get(f"{METRIKA}/stat/v1/data", params=base | {
            "metrics": "ym:s:visits,ym:s:users,ym:s:bounceRate"})
        s = await cli.get(f"{METRIKA}/stat/v1/data", params=base | {
            "metrics": "ym:s:visits", "filters": "ym:s:lastTrafficSource=='organic'"})
    if r.status_code != 200:
        raise ValueError(f"Метрика: HTTP {r.status_code} — проверьте доступ к счётчику.")
    org = {row["dimensions"][0]["name"]: row["metrics"][0]
           for row in (s.json().get("data", []) if s.status_code == 200 else [])}
    days_out = [{"date": row["dimensions"][0]["name"], "visits": int(row["metrics"][0]),
                 "users": int(row["metrics"][1]), "bounce": round(row["metrics"][2], 1),
                 "search": int(org.get(row["dimensions"][0]["name"], 0))}
                for row in r.json().get("data", [])]
    tot = r.json().get("totals") or [0, 0, 0]
    return {"counter": counter_id, "date1": d1.isoformat(), "date2": d2.isoformat(),
            "visits": int(tot[0]), "users": int(tot[1]), "bounce": round(tot[2], 1),
            "search_visits": sum(d["search"] for d in days_out), "days": days_out}

# -*- coding: utf-8 -*-
"""
yandex_engine.py — интеграция с API Яндекс.Вебмастера v4 (этап P).

Нужен OAuth-токен с доступом «Яндекс.Вебмастер» (создаётся на
oauth.yandex.ru; приложение Яндекс.Вебмастер → право webmaster:api).
Токен хранит админ в настройках (settings в auth.db), НЕ в keys.env,
чтобы его можно было сменить без перезапуска.

Используемые методы API (официальная документация yandex.ru/dev/webmaster):
  GET  /v4/user                                     → user_id
  GET  /v4/user/{uid}/hosts                         → список сайтов
  GET  /v4/user/{uid}/hosts/{hid}/sq                → ИКС (качество сайта)
  GET  /v4/user/{uid}/hosts/{hid}/recrawl/quota     → остаток суточной квоты
  POST /v4/user/{uid}/hosts/{hid}/recrawl/queue     → {"url": …} на переобход
       202 {task_id, quota_remainder}; 409 уже в очереди; 429 квота исчерпана

Переобход массовый: Яндекс принимает по одному URL за запрос — гоняем по
списку, останавливаемся по квоте (429), 409 считаем «уже там», не ошибкой.
"""

import re
import time

import httpx

WM_API = "https://api.webmaster.yandex.net/v4"
UA = {"User-Agent": "SEO-avtopilot/1.6 (+audit bot)"}


def _token() -> str:
    import os
    import auth_engine
    import secretbox
    tok = (secretbox.open_(auth_engine.get_setting("wm_token")) or os.getenv("YK_WM_TOKEN", "")).strip()
    if not tok:
        raise ValueError("OAuth-токен Вебмастера не задан — сохраните его в карточке «Яндекс.Вебмастер».")
    return tok


def _hdr(tok: str) -> dict:
    return {"Authorization": f"OAuth {tok}", **UA}


async def verify_token(token: str) -> dict:
    """GET /v4/user → {"user_id": …}. Проверяем токен на годность."""
    async with httpx.AsyncClient(timeout=30, headers=_hdr(token)) as cli:
        r = await cli.get(f"{WM_API}/user")
    if r.status_code == 403:
        raise ValueError("Токен отклонён (403) — проверьте, что он создан с правом webmaster:api.")
    if r.status_code != 200:
        raise ValueError(f"Вебмастер недоступен: HTTP {r.status_code}")
    return r.json()


async def list_hosts(token: str) -> list:
    """Список сайтов пользователя: [{host_id, name, verified, …}]."""
    uid = (await verify_token(token))["user_id"]
    async with httpx.AsyncClient(timeout=30, headers=_hdr(token)) as cli:
        r = await cli.get(f"{WM_API}/user/{uid}/hosts")
    if r.status_code != 200:
        raise ValueError(f"Список сайтов недоступен: HTTP {r.status_code}")
    out = []
    for h in r.json().get("hosts", []):
        out.append({"host_id": h.get("host_id"), "name": h.get("name") or h.get("ascii_name"),
                    "verified": bool(h.get("verified")),
                    "iks": h.get("sq")})          # иногда ИКС приходит сразу в списке
    out.sort(key=lambda x: (not x["verified"], (x["name"] or "").lower()))
    return out


async def iks(token: str, host_id: str) -> dict:
    """ИКС сайта. Ответ {"sq": N}; если ресурс ещё не готов — 404 → ValueError."""
    uid = (await verify_token(token))["user_id"]
    async with httpx.AsyncClient(timeout=30, headers=_hdr(token)) as cli:
        r = await cli.get(f"{WM_API}/user/{uid}/hosts/{host_id}/sq")
    if r.status_code == 404:
        raise ValueError("ИКС для этого сайта пока не рассчитан Яндексом (404) — попробуйте позже.")
    if r.status_code != 200:
        raise ValueError(f"ИКС недоступен: HTTP {r.status_code}")
    d = r.json()
    return {"iks": d.get("sq", d.get("sqi")), "host_id": host_id,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}


async def recrawl_quota(token: str, host_id: str) -> dict:
    """Остаток суточной квоты переобхода."""
    uid = (await verify_token(token))["user_id"]
    async with httpx.AsyncClient(timeout=30, headers=_hdr(token)) as cli:
        r = await cli.get(f"{WM_API}/user/{uid}/hosts/{host_id}/recrawl/quota")
    if r.status_code != 200:
        raise ValueError(f"Квота недоступна: HTTP {r.status_code} (проверьте права на сайт)")
    return r.json()


async def recrawl(token: str, host_id: str, urls: list) -> dict:
    """Массовый переобход: POST по одному URL; 429 → стоп по квоте.

    Возвращает {"sent": …, "already": …, "bad": …, "quota_left": …, "log": []}.
    """
    urls = [u.strip() for u in (urls or []) if u.strip()][:50]
    if not urls:
        raise ValueError("Список ссылок пуст.")
    bad = [u for u in urls if not re.match(r"^https?://", u)]
    urls = [u for u in urls if re.match(r"^https?://", u)]
    uid = (await verify_token(token))["user_id"]
    sent, already, log, quota_left = 0, 0, [], None
    async with httpx.AsyncClient(timeout=30, headers=_hdr(token)) as cli:
        for u in urls:
            try:
                r = await cli.post(f"{WM_API}/user/{uid}/hosts/{host_id}/recrawl/queue",
                                   json={"url": u})
            except Exception as e:
                log.append({"url": u, "result": f"сеть: {type(e).__name__}"})
                continue
            if r.status_code == 202:
                sent += 1
                quota_left = r.json().get("quota_remainder", quota_left)
                log.append({"url": u, "result": "принят в очередь"})
            elif r.status_code == 409:
                already += 1
                log.append({"url": u, "result": "уже в очереди переобхода"})
            elif r.status_code == 429:
                d = r.json()
                quota_left = d.get("daily_quota", quota_left)
                log.append({"url": u, "result": "квота на сегодня исчерпана — стоп"})
                break
            elif r.status_code == 404:
                log.append({"url": u, "result": "права на сайт не подтверждены в Вебмастере (404)"})
                break
            else:
                log.append({"url": u, "result": f"HTTP {r.status_code}"})
    return {"sent": sent, "already": already, "bad": bad,
            "quota_left": quota_left, "log": log}

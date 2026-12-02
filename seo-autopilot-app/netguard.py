# -*- coding: utf-8 -*-
"""
netguard.py — защита от SSRF для всех исходящих запросов к адресам,
которые вводит пользователь (аудит, обход, индексация, семантика, SSL,
вебхуки).

Что проверяется для КАЖДОГО запроса, включая каждый шаг редиректа:
  • схема — только http/https;
  • имя хоста резолвится в DNS, и ВСЕ полученные адреса должны быть
    публичными (не loopback, не частные сети, не link-local 169.254.x.x
    с метаданными облака, не multicast/reserved, не IPv6 ULA и т. п.);
  • «голые» имена без точки (localhost, metadata, app) отклоняются.

Клиенты создаются через netguard.client(...) — это httpx.AsyncClient с
хуком на каждый запрос. Ответ ограничен по размеру (MAX_BODY), чтобы
гигантская страница не съела память сервера.

SEOAP_ALLOW_PRIVATE=1 отключает проверку адресов (только для локальной
разработки и автотестов — в продакшне не задавать).
"""

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlparse

import httpx

MAX_BODY = 8_000_000          # байт на один ответ


class Blocked(ValueError):
    """Адрес запрещён политикой (наследник ValueError → 400 в API)."""


def _allow_private() -> bool:
    return os.getenv("SEOAP_ALLOW_PRIVATE", "").strip() == "1"


def ip_is_public(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not (addr.is_multicast or addr.is_reserved
                                   or addr.is_loopback or addr.is_link_local)


def _check_host_syntax(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        raise Blocked("Пустой адрес хоста.")
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host.strip("[]")
    except ValueError:
        pass
    if "." not in host:
        raise Blocked(f"Хост «{host}» не похож на публичный домен.")
    return host


async def check_host(host: str, port: int = 443) -> list[str]:
    """Резолвит хост и возвращает адреса; Blocked, если хоть один не публичный."""
    host = _check_host_syntax(host)
    if _allow_private():
        return [host]
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise Blocked(f"Домен «{host}» не найден в DNS.")
    addrs = sorted({i[4][0] for i in infos})
    if not addrs:
        raise Blocked(f"Домен «{host}» не найден в DNS.")
    bad = [a for a in addrs if not ip_is_public(a)]
    if bad:
        raise Blocked(f"Адрес «{host}» ведёт во внутреннюю сеть — такие запросы запрещены.")
    return addrs


async def check_url(url: str) -> None:
    p = urlparse(str(url))
    if p.scheme not in ("http", "https"):
        raise Blocked("Разрешены только адреса http:// и https://.")
    if p.username or p.password:
        raise Blocked("Адреса с логином/паролем в URL не поддерживаются.")
    await check_host(p.hostname or "", p.port or (443 if p.scheme == "https" else 80))


async def _on_request(request: httpx.Request) -> None:
    await check_url(str(request.url))


async def _on_response(response: httpx.Response) -> None:
    cl = response.headers.get("content-length", "")
    if cl.isdigit() and int(cl) > MAX_BODY:
        await response.aclose()
        raise Blocked(f"Ответ больше {MAX_BODY // 1_000_000} МБ — не скачиваем.")


def client(**kw) -> httpx.AsyncClient:
    """httpx.AsyncClient с SSRF-проверкой каждого запроса (и каждого редиректа)."""
    hooks = kw.pop("event_hooks", {}) or {}
    hooks.setdefault("request", []).insert(0, _on_request)
    hooks.setdefault("response", []).insert(0, _on_response)
    kw.setdefault("timeout", 20)
    return httpx.AsyncClient(event_hooks=hooks, **kw)

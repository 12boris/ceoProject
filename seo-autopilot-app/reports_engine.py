# -*- coding: utf-8 -*-
"""
reports_engine.py — отчёты по расписанию на почту клиента.

  • еженедельный дайджест (по понедельникам): алерты недели и тренд баллов
    по сайтам кабинета — всем, у кого есть сайты под мониторингом;
  • ежемесячный white-label PDF (1-го числа): последний аудит каждого сайта
    (до 10 PDF во вложении) — платным тарифам и клиентам агентств; бренд —
    агентства (для его клиентов) или платформы.

Каждое письмо уходит один раз за период (метка в settings). Клиент
выключает рассылку галочкой в «Уведомлениях» (reports_on). Без SMTP
ничего не отправляется.
"""

import logging
from datetime import datetime, timezone

import auth_engine
import monitor_engine
import pdf_engine
import tenancy
import tg_engine

log = logging.getLogger("seoap.reports")
MAX_PDF = 10


def _brand(user: dict) -> dict:
    p = tenancy.brand_prefix(user)
    return {"name": auth_engine.get_setting(f"{p}brand_name") or "SEO-Автопилот",
            "domain": auth_engine.get_setting(f"{p}brand_domain"),
            "color": auth_engine.get_setting(f"{p}brand_color")}


def _recipients() -> list:
    out = []
    for u in auth_engine.list_users():
        if u["role"] == "admin":
            continue
        row = auth_engine.user_row(u["email"]) or {}
        if not row.get("reports_on", 1) or not row.get("verified", 1):
            continue
        out.append((u, row.get("notify_email") or u["email"]))
    return out


def weekly_digests(now: datetime | None = None) -> list:
    now = now or datetime.now(timezone.utc)
    if now.isoweekday() != 1 or not tg_engine.smtp_configured():
        return []
    week = f"{now.isocalendar()[0]}-W{now.isocalendar()[1]:02d}"
    sent = []
    for u, to in _recipients():
        key = f"digest:{u['email']}:{week}"
        if auth_engine.get_setting(key):
            continue
        d = monitor_engine.weekly_digest(u["email"])
        if not d["total_sites"]:
            continue
        auth_engine.set_setting(key, now.isoformat(timespec="seconds"))
        try:
            monitor_engine.send_email(
                to, f"SEO-дайджест недели: {d['total_alerts']} алертов по {d['total_sites']} сайтам",
                monitor_engine._digest_text(d) + "\n\nОтключить рассылку: кабинет → «Уведомления».")
            sent.append(u["email"])
        except Exception as e:
            log.warning("Дайджест %s не отправлен: %r", u["email"], e)
    return sent


def monthly_reports(now: datetime | None = None) -> list:
    now = now or datetime.now(timezone.utc)
    if now.day != 1 or not tg_engine.smtp_configured():
        return []
    month = now.strftime("%Y-%m")
    sent = []
    for u, to in _recipients():
        if u["active_tariff"] == "free":
            continue
        key = f"report:{u['email']}:{month}"
        if auth_engine.get_setting(key):
            continue
        sites = [s for s in monitor_engine._load()["sites"]
                 if s.get("owner") == u["email"] and s.get("last_report")][:MAX_PDF]
        if not sites:
            continue
        auth_engine.set_setting(key, now.isoformat(timespec="seconds"))
        brand = _brand(u)
        files = []
        for s in sites:
            try:
                host = pdf_engine.short_host(s["url"]) or "site"
                files.append((f"seo-report-{host}.pdf",
                              pdf_engine.build_pdf(s["last_report"], brand), "application/pdf"))
            except Exception as e:
                log.warning("PDF для %s не собран: %r", s["url"], e)
        if not files:
            continue
        lines = [f"• {s['url']} — балл {s.get('last_score', '—')}"
                 + (f" ({'+' if (s.get('delta') or 0) > 0 else ''}{s.get('delta')})" if s.get("delta") else "")
                 for s in sites]
        try:
            monitor_engine.send_email(
                to, f"Ежемесячный SEO-отчёт · {brand['name']} · {now:%m.%Y}",
                "Здравствуйте!\n\nВо вложении — SEO-отчёты по вашим сайтам за месяц:\n"
                + "\n".join(lines) + f"\n\nОтчёт подготовил: {brand['name']}"
                + (f" ({brand['domain']})" if brand["domain"] else "")
                + "\nОтключить рассылку: кабинет → «Уведомления».", files)
            sent.append(u["email"])
        except Exception as e:
            log.warning("Ежемесячный отчёт %s не отправлен: %r", u["email"], e)
    return sent


async def reports_loop():
    """Раз в час: в понедельник — дайджесты, 1-го числа — PDF (по одному на период)."""
    import asyncio
    while True:
        try:
            weekly_digests()
            monthly_reports()
        except Exception:
            log.exception("Рассылка отчётов упала")
        await asyncio.sleep(3600)

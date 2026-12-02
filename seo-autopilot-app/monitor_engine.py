# -*- coding: utf-8 -*-
"""
monitor_engine.py — мониторинг сайтов и еженедельные алерты (этапы C + G).

Превращает разовые аудиты в подписку: список сайтов в monitor.json, свипы по
расписанию (фоновая задача FastAPI), регрессионные алерты и еженедельный
дайджест в формате .eml (можно скачать или отправить по SMTP, если заданы
ключи SMTP_* в keys.env).

Алерты — только РЕАЛЬНЫЕ изменения между прогонами:
  score упал на 10+            → bad   «сайт стал хуже»
  title пропал / стал длиннее 65  → warn
  description пропал / вне 70–165 → warn
  битых ссылок стало больше    → bad
  HTTPS пропал                 → bad
  noindex появился             → bad   «сайт закрыт от индексации»

Еженедельный ОБХОД (этап G, crawl_engine): для сайтов с crawl_weekly раз в
7 дней идёт полный BFS-обход, и алерты — про изменения МЕЖДУ ОБХОДАМИ:
  первый обход                 → ok    «база, дальше только изменения»
  новые битые страницы         → bad   (списком)
  битые починены               → ok
  noindex-страниц стало больше → bad
  дублей title/description больше → warn

Данные: {id, url, competitors, interval_h, owner, added_at, last_run,
last_score, delta, history: [{ts, score, flags}], alerts: [{ts, level, text}],
crawl_weekly, crawl: {ts, pages, broken, noindex, dups, problems, cap,
broken_urls}} (последние 30/20). owner — email клиента-владельца (этап D) или
''. Полный отчёт обхода не хранится — только сводка; в алертах всё важное.

Проверка — тот же реальный audit_engine.audit_site(url, competitors), никаких
заглушек: мониторинг видит то же, что видит Google.
"""

import config
import asyncio
import json
import logging
import threading
import os
import re
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate
from pathlib import Path

import httpx

import audit_engine
import auth_engine
import crawl_engine
import tariffs
import tenancy
import tg_engine
import webhook_engine
import ws_engine

STORE = config.data_path("monitor.json")
MAX_HISTORY = 30
MAX_ALERTS = 20
CRAWL_EVERY_DAYS = 7        # интервал автоматического обхода
MAX_CRAWLS_PER_SWEEP = 2    # не больше двух обходов за свип — бережём хостинг и сайты

# Реестр меняется только короткими транзакциями «прочитать → изменить →
# записать» под _FILE_LOCK (threading — sync-эндпоинты FastAPI работают в пуле
# потоков). Долгие аудиты и обходы идут ВНЕ блокировки, а результат
# накладывается на свежую копию реестра — параллельные действия не теряются.
_FILE_LOCK = threading.RLock()
_BUSY: set = set()            # id сайтов, которые сейчас проверяются/обходятся
_SCHED = {"running": False, "next_sweep": None, "last_error": ""}
log = logging.getLogger("seoap.monitor")


# ══════════════════════════════════════════════════════════════════════════════
# 1. РЕЕСТР (атомарная запись, никто не читает битый файл)
# ══════════════════════════════════════════════════════════════════════════════
def _load() -> dict:
    if STORE.exists():
        try:
            # encoding обязателен: на Windows умолчание — cp1251, и тексты алертов
            # со «→»/«✓» падают с «charmap can't encode» (баг с пользовательского скрина)
            return json.loads(STORE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"sites": []}


def _save(data: dict) -> None:
    with _FILE_LOCK:
        tmp = STORE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(STORE)


def _update(fn):
    """Атомарная транзакция над реестром: fn(data) меняет dict, результат fn
    возвращается. Внутри fn нельзя await — только быстрые изменения."""
    with _FILE_LOCK:
        data = _load()
        res = fn(data)
        _save(data)
        return res


def _find(data: dict, site_id: str) -> dict | None:
    return next((s for s in data["sites"] if s["id"] == site_id), None)


def get_site(site_id: str) -> dict | None:
    return _find(_load(), site_id)


async def _notify(site_url: str, owner: str, alerts: list) -> None:
    """Лента (L) + вебхуки (M) + пуш-алерты (K). Ошибки пишутся в лог и не
    роняют проверку."""
    if not alerts:
        return
    for name, coro in (
            ("webhook", lambda: webhook_engine.dispatch(webhook_engine.alert_event(site_url, alerts),
                                                        site_agency=tenancy.agency_of(owner))),
            ("ws", lambda: ws_engine.alert_events(site_url, alerts, owner=owner)),
            ("push", lambda: tg_engine.notify_site(site_url, alerts, owner=owner))):
        try:
            await coro()
        except Exception:
            log.exception("Уведомление %s для %s не отправлено", name, site_url)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ══════════════════════════════════════════════════════════════════════════════
# 2. АЛЕРТЫ: разница между соседними прогонами → тексты по-русски
# ══════════════════════════════════════════════════════════════════════════════
def diff_alerts(prev: dict | None, cur: dict) -> list:
    """prev/cur — слепки прогонов {score, title_len, description_len, dead, https, noindex}."""
    if not prev:
        return []
    out = []
    if prev["score"] - cur["score"] >= 10:
        out.append(("bad", f"SEO-балл упал на {prev['score'] - cur['score']}: "
                           f"{prev['score']} → {cur['score']}. Смотрите план правок в отчёте."))
    if prev["title_ok"] and not cur["title_ok"]:
        out.append(("warn", f"title сломался: {cur['title_note']}"))
    if prev["desc_ok"] and not cur["desc_ok"]:
        out.append(("warn", f"meta description сломался: {cur['desc_note']}"))
    if cur["dead"] > prev["dead"]:
        out.append(("bad", f"Битых ссылок стало больше: {prev['dead']} → {cur['dead']} "
                           f"(проверяются первые 15)."))
    if prev["https"] and not cur["https"]:
        out.append(("bad", "HTTPS пропал — страница отдаётся по http://. Срочно."))
    if not prev["noindex"] and cur["noindex"]:
        out.append(("bad", "Появился noindex — сайт закрыт от поисковиков!"))
    return out


def _snapshot(report: dict) -> dict:
    op = report.get("onpage", {}) or {}
    tl, dl = op.get("title_len", 0), op.get("description_len", 0)
    title_ok = 30 <= tl <= 65
    desc_ok = 70 <= dl <= 165
    return {
        "ts": _now().isoformat(timespec="seconds"),
        "score": report.get("score", 0),
        "title_ok": title_ok,
        "title_note": f"длина {tl}" + (f" («{op.get('title', '')[:40]}…»)" if tl > 65 else " — отсутствует"),
        "desc_ok": desc_ok,
        "desc_note": f"длина {dl}" + (" — отсутствует" if dl == 0 else ""),
        "dead": len(report.get("dead_links") or []),
        "https": bool((report.get("target") or {}).get("https")),
        "noindex": "noindex" in (op.get("meta_robots") or ""),
    }


# ══════════════════════════════════════════════════════════════════════════════
# 2b. ЕЖЕНЕДЕЛЬНЫЙ ОБХОД САЙТА (этап G): краулер в подписке
# ══════════════════════════════════════════════════════════════════════════════
def crawl_due(site: dict, now: datetime | None = None) -> bool:
    """Пора ли делать очередной обход (раз в CRAWL_EVERY_DAYS, если включён)."""
    if not site.get("crawl_weekly"):
        return False
    now = now or _now()
    ts = (site.get("crawl") or {}).get("ts") or ""
    try:
        return not ts or now - datetime.fromisoformat(ts) >= timedelta(days=CRAWL_EVERY_DAYS)
    except ValueError:
        return True


def crawl_weeks(site: dict, max_weeks: int = 12) -> list:
    """История обходов по неделям ISO (этап I): последнее значение недели =
    состояние на конец недели. Для графика «битые страницы по неделям» и PDF."""
    weeks: dict = {}
    for h in site.get("crawl_history") or []:
        try:
            d = datetime.fromisoformat(h["ts"])
            key = f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}"
        except (ValueError, KeyError, TypeError):
            continue
        weeks[key] = {"week": key, "pages": h["pages"], "broken": h["broken"],
                      "noindex": h["noindex"], "problems": h["problems"], "runs":
                      weeks.get(key, {}).get("runs", 0) + 1}
    return [weeks[k] for k in sorted(weeks)][-max_weeks:]


def crawl_alerts(prev: dict | None, rep: dict) -> list:
    """Разница между обходами → алерты. Первый обход — только база (level ok)."""
    s = rep["summary"]
    broken = {p["url"]: p["status"] for p in rep["pages"] if p["status"] not in (200, None)}
    if not prev:
        return [("ok", f"Первый обход: {s['pages']} стр., битых {s['broken']}, "
                       f"noindex {s['noindex']}, проблем {s['total_issues']} — база, "
                       "дальше алерты только об изменениях.")]
    out = []
    new_broken = [u for u in broken if u not in prev.get("broken_urls", [])]
    fixed = [u for u in prev.get("broken_urls", []) if u not in broken]
    if new_broken:
        out.append(("bad", f"Обход: новые битые страницы ({len(new_broken)}): "
                           + ", ".join(new_broken[:3]) + ("…" if len(new_broken) > 3 else "")))
    if fixed and not new_broken:
        out.append(("ok", f"Обход: починены битые страницы ({len(fixed)}): "
                          + ", ".join(fixed[:3]) + ("…" if len(fixed) > 3 else "")))
    if s["noindex"] > prev.get("noindex", 0):
        out.append(("bad", f"Обход: noindex-страниц стало больше: "
                           f"{prev.get('noindex', 0)} → {s['noindex']}"))
    dups = len(rep.get("duplicates") or [])
    if dups > prev.get("dups", 0):
        out.append(("warn", f"Обход: дублей title/description стало больше: "
                            f"{prev.get('dups', 0)} → {dups}"))
    return out


def _owner_tariff(site: dict) -> str:
    """Кап обхода — по тарифу владельца; сайта без владельца — агентский (50)."""
    owner = site.get("owner") or ""
    user = next((u for u in auth_engine.list_users() if u["email"] == owner), None) \
        if owner else None
    return auth_engine.active_tariff(user) if user else "agency"


def _apply_crawl(site: dict, rep: dict, cap: int) -> list:
    """Накладывает отчёт обхода на сайт: дифф-алерты, сводка, история."""
    prev = site.get("crawl")
    ts = _now().isoformat(timespec="seconds")
    new_alerts = [{"ts": ts, "level": level, "text": text}
                  for level, text in crawl_alerts(prev, rep)]
    for a in new_alerts:
        site.setdefault("alerts", []).append(a)
    site["alerts"] = site.get("alerts", [])[-MAX_ALERTS:]
    s = rep["summary"]
    site["crawl"] = {"ts": ts, "pages": s["pages"], "broken": s["broken"],
                     "noindex": s["noindex"], "dups": len(rep.get("duplicates") or []),
                     "problems": s["total_issues"], "cap": cap,
                     "broken_urls": sorted({p["url"] for p in rep["pages"]
                                            if p["status"] not in (200, None)})[:20]}
    # история обходов (этап I): строка на каждый обход — для графика «по неделям» и PDF
    site.setdefault("crawl_history", []).append(
        {"ts": ts, "pages": s["pages"], "broken": s["broken"],
         "noindex": s["noindex"], "dups": len(rep.get("duplicates") or []),
         "problems": s["total_issues"]})
    site["crawl_history"] = site["crawl_history"][-MAX_HISTORY:]
    site["last_crawl_report"] = rep        # для white-label PDF по обходу (этап I)
    return new_alerts


async def run_crawl(site_id: str, client: httpx.AsyncClient | None = None) -> dict:
    """Обход сайта: краулер вне блокировки, результат — короткой транзакцией."""
    site = get_site(site_id)
    if not site:
        raise ValueError("Сайт не найден в мониторинге.")
    if ("crawl", site_id) in _BUSY:
        raise ValueError("Обход этого сайта уже идёт — дождитесь результата.")
    _BUSY.add(("crawl", site_id))
    try:
        cap = tariffs.crawl_pages_for(_owner_tariff(site))
        rep = await crawl_engine.crawl(site["url"], cap, client=client)

        def apply(data):
            s = _find(data, site_id)
            return (s, _apply_crawl(s, rep, cap)) if s else (None, [])
        s, new_alerts = _update(apply)
        if s is None:
            raise ValueError("Сайт удалён во время обхода.")
        await _notify(s["url"], s.get("owner", ""), new_alerts)
        return rep
    finally:
        _BUSY.discard(("crawl", site_id))


# ══════════════════════════════════════════════════════════════════════════════
# 3. ПРОГОН ОДНОГО САЙТА + API-ФУНКЦИИ
# ══════════════════════════════════════════════════════════════════════════════
def _apply_report(site: dict, report: dict) -> list:
    """Накладывает отчёт аудита на сайт → новые алерты."""
    snap = _snapshot(report)
    prev = site["history"][-1] if site.get("history") else None
    site.setdefault("history", []).append(snap)
    site["history"] = site["history"][-MAX_HISTORY:]
    new_alerts = [{"ts": snap["ts"], "level": level, "text": text}
                  for level, text in diff_alerts(prev, snap)]
    for a in new_alerts:
        site.setdefault("alerts", []).append(a)
    site["alerts"] = site.get("alerts", [])[-MAX_ALERTS:]
    site["last_run"] = snap["ts"]
    site["last_score"] = snap["score"]
    site["delta"] = (snap["score"] - prev["score"]) if prev else 0
    site["last_report"] = report          # для «открыть последний отчёт» / PDF
    audit_engine.log_entry("свайп", site["url"], snap["score"], "мониторинг")   # журнал (этап O)
    return new_alerts


async def check_site(site_id: str) -> dict:
    """Реальный аудит сайта (вне блокировки) → история и алерты (транзакцией).
    Возвращает обновлённый сайт."""
    site = get_site(site_id)
    if not site:
        raise ValueError("Сайт не найден в мониторинге.")
    if ("check", site_id) in _BUSY:
        raise ValueError("Проверка этого сайта уже идёт — дождитесь результата.")
    _BUSY.add(("check", site_id))
    try:
        report = await audit_engine.audit_site(site["url"], site.get("competitors") or [])

        def apply(data):
            s = _find(data, site_id)
            return (s, _apply_report(s, report)) if s else (None, [])
        s, new_alerts = _update(apply)
        if s is None:
            raise ValueError("Сайт удалён во время проверки.")
        await _notify(s["url"], s.get("owner", ""), new_alerts)
        return s
    finally:
        _BUSY.discard(("check", site_id))


async def add_site(url: str, interval_h: int, competitors: list, owner: str = "",
                   crawl_weekly: bool = False, max_owned: int | None = None,
                   pool: set | None = None) -> dict:
    """Добавляет сайт и СРАЗУ делает первый прогон (пользователь видит базу).
    max_owned — лимит тарифа владельца, перепроверяется в транзакции (два
    одновременных добавления не обойдут лимит)."""
    if any(s["url"] == url for s in _load()["sites"]):
        raise ValueError(f"«{url}» уже под мониторингом.")
    site = {"id": secrets.token_hex(6), "url": url,
            "competitors": competitors[:3], "interval_h": max(6, min(int(interval_h), 168)),
            "owner": owner,                      # email клиента-владельца (этап D)
            "crawl_weekly": bool(crawl_weekly),  # еженедельный полный обход (этап G)
            "added_at": _now().isoformat(timespec="seconds")}
    report = await audit_engine.audit_site(url, site["competitors"])
    _apply_report(site, report)

    def apply(data):
        if any(s["url"] == url for s in data["sites"]):
            raise ValueError(f"«{url}» уже под мониторингом.")
        if max_owned is not None and \
                sum(1 for s in data["sites"] if _match_owner(s, pool or owner)) >= max_owned:
            raise LimitError(f"Лимит тарифа: {max_owned} сайт(ов).")
        data["sites"].append(site)
    with _FILE_LOCK:                      # _update пишет файл, только если apply не упал
        data = _load()
        apply(data)
        _save(data)
    return site


class LimitError(ValueError):
    """Превышен лимит сайтов тарифа."""


def remove_site(site_id: str) -> bool:
    def apply(data):
        before = len(data["sites"])
        data["sites"] = [s for s in data["sites"] if s["id"] != site_id]
        return len(data["sites"]) < before
    return _update(apply)


def set_crawl_weekly(site_id: str, on: bool) -> bool:
    def apply(data):
        s = _find(data, site_id)
        if s:
            s["crawl_weekly"] = bool(on)
        return bool(s)
    return _update(apply)


def _add_warn(site_id: str, text: str) -> dict | None:
    warn = {"ts": _now().isoformat(timespec="seconds"), "level": "warn", "text": text}

    def apply(data):
        s = _find(data, site_id)
        if s:
            s.setdefault("alerts", []).append(warn)
            s["alerts"] = s["alerts"][-MAX_ALERTS:]
            if text.startswith("Сайт недоступен"):
                s["last_run"] = warn["ts"]          # не долбим лежащий сайт каждые 10 минут
        return s
    s = _update(apply)
    return (s, warn) if s else None


async def run_sweep() -> list:
    """Один проход: все сайты, у которых подошло время проверки или обхода.
    Каждый сайт — отдельная транзакция; реестр не блокируется на время аудита."""
    now = _now()
    checked = []
    crawled = 0
    for s in _load()["sites"]:
        last = s.get("last_run")
        try:
            due = (not last) or (now - datetime.fromisoformat(last)
                                 >= timedelta(hours=s.get("interval_h", 24)))
        except ValueError:
            due = True
        if due:
            try:
                await check_site(s["id"])
                checked.append(s["id"])
            except Exception as e:
                log.warning("Проверка %s не удалась: %r", s["url"], e)
                r = _add_warn(s["id"], f"Сайт недоступен при проверке: {type(e).__name__}")
                if r:
                    await _notify(s["url"], s.get("owner", ""), [r[1]])
        # еженедельный обход (этап G): не больше MAX_CRAWLS_PER_SWEEP за свип
        if crawled < MAX_CRAWLS_PER_SWEEP and crawl_due(s, now):
            try:
                await run_crawl(s["id"])
                crawled += 1
            except Exception as e:
                log.warning("Обход %s не удался: %r", s["url"], e)
                _add_warn(s["id"], f"Обход сайта не удался: {type(e).__name__}")
    return checked


async def scheduler_loop():
    """Фоновая задача FastAPI: свип каждые 10 минут, проверяет «пора ли»."""
    _SCHED["running"] = True
    while True:
        try:
            await run_sweep()
            _SCHED["last_error"] = ""
        except Exception as e:
            log.exception("Свип мониторинга упал")
            _SCHED["last_error"] = f"{type(e).__name__}: {e}"[:200]
        _SCHED["next_sweep"] = (_now() + timedelta(minutes=10)).isoformat(timespec="seconds")
        await asyncio.sleep(600)


def scheduler_status() -> dict:
    return {"running": _SCHED["running"], "next_sweep": _SCHED.get("next_sweep"),
            "last_error": _SCHED.get("last_error", "")}


def _match_owner(site: dict, owners) -> bool:
    """owners: None — все; str — один владелец; set — любой из набора."""
    if owners is None:
        return True
    if isinstance(owners, str):
        return site.get("owner") == owners
    return site.get("owner") in owners


def list_sites(owners=None) -> dict:
    """owners=None → все сайты (админ); email или набор email → только их сайты."""
    data = _load()
    rows = [s for s in data["sites"] if _match_owner(s, owners)]
    out = [{k: s.get(k) for k in ("id", "url", "interval_h", "last_run", "last_score",
                                  "delta", "added_at", "owner", "crawl_weekly", "crawl")}
           | {"alerts": s.get("alerts", [])[-5:],
              "history": [{"ts": h.get("ts"), "score": h.get("score")}
                          for h in (s.get("history") or [])[-90:]],   # график баллов (этап O)
              "history_len": len(s.get("history", [])),
              "crawl_history": s.get("crawl_history", [])[-12:]}   # график по неделям (этап I)
           for s in rows]
    return {"sites": out, "scheduler": scheduler_status()}


# ══════════════════════════════════════════════════════════════════════════════
# 4. ЕЖЕНЕДЕЛЬНЫЙ ДАЙДЖЕСТ: текст + .eml (+ SMTP, если задан)
# ══════════════════════════════════════════════════════════════════════════════
def weekly_digest(email=None) -> dict:
    """Сводка за последние 7 дней: алерты + тренд баллов.
    email=None → все сайты (админ); email или набор email → только их сайты."""
    data = _load()
    cutoff = _now() - timedelta(days=7)
    blocks, total_alerts, total_sites = [], 0, 0
    for s in data["sites"]:
        if not _match_owner(s, email):
            continue
        total_sites += 1
        week_alerts = [a for a in s.get("alerts", []) if a["ts"] >= cutoff.isoformat(timespec="seconds")]
        total_alerts += len(week_alerts)
        hist = s.get("history", [])
        trend = ""
        if len(hist) >= 2:
            trend = f"балл {hist[0]['score']} → {hist[-1]['score']}"
        lines = [f"• [{a['level'].upper()}] {a['ts'][11:16]} — {a['text']}" for a in week_alerts] \
            or ["• проблем на этой неделе не найдено"]
        blocks.append({"url": s["url"], "trend": trend, "alerts": week_alerts,
                       "text": "\n".join(lines)})
    return {"generated": _now().isoformat(timespec="seconds"),
            "total_sites": total_sites, "total_alerts": total_alerts,
            "blocks": blocks}


def _digest_text(d: dict) -> str:
    lines = [f"SEO-дайджест за неделю — {d['generated'][:10]}",
             f"Сайтов под мониторингом: {d['total_sites']}, новых алертов: {d['total_alerts']}", ""]
    for b in d["blocks"]:
        lines.append(f"── {b['url']}" + (f" ({b['trend']})" if b["trend"] else ""))
        lines.append(b["text"])
        lines.append("")
    return "\n".join(lines)


def digest_eml(d: dict, to: str = "") -> bytes:
    """Дайджест как готовое письмо (.eml) — открывается в Outlook/Thunderbird."""
    msg = MIMEMultipart()
    msg["Subject"] = f"SEO-дайджест: {d['total_alerts']} алертов по {d['total_sites']} сайтам"
    msg["From"] = "SEO-Автопилот <monitor@local>"
    msg["To"] = to or "client@example.com"
    msg["Date"] = formatdate(localtime=False)
    msg.attach(MIMEText(_digest_text(d), "plain", "utf-8"))
    return msg.as_bytes()


def send_email(to: str, subject: str, text: str, attachments: list | None = None) -> str:
    """Общая отправка письма через SMTP_* из keys.env (дайджест, сброс пароля).

    Без ключей — честный ValueError с подсказкой.
    """
    host = os.getenv("SMTP_HOST", "").strip()
    if not host:
        raise ValueError("SMTP не настроен: добавьте SMTP_HOST/SMTP_PORT/SMTP_USER/"
                         "SMTP_PASS в keys.env.")
    user = os.getenv("SMTP_USER", "").strip()
    msg = MIMEMultipart()
    msg["Subject"] = subject
    msg["From"] = user or "seo-autopilot@local"
    msg["To"] = to
    msg["Date"] = formatdate(localtime=False)
    msg.attach(MIMEText(text, "plain", "utf-8"))
    for name, data, mime in attachments or []:          # (имя файла, байты, тип)
        from email.mime.application import MIMEApplication
        part = MIMEApplication(data, _subtype=mime.split("/")[-1])
        part.add_header("Content-Disposition", "attachment", filename=name)
        msg.attach(part)
    port = int(os.getenv("SMTP_PORT", "587").strip() or 587)
    with smtplib.SMTP(host, port) as srv:
        srv.starttls()
        srv.login(user, os.getenv("SMTP_PASS", "").strip())
        srv.send_message(msg)
    return f"Отправлено на {to}"


def send_digest_smtp(d: dict) -> str:
    """Отправка дайджеста на SMTP_TO из keys.env."""
    to = os.getenv("SMTP_TO", "").strip()
    if not to:
        raise ValueError("SMTP не настроен: добавьте SMTP_HOST/SMTP_PORT/SMTP_USER/"
                         "SMTP_PASS/SMTP_TO в keys.env — или скачивайте дайджест .eml.")
    return send_email(to,
                      f"SEO-дайджест: {d['total_alerts']} алертов по {d['total_sites']} сайтам",
                      _digest_text(d))


def get_last_report(site_id: str) -> dict | None:
    """Последний полный отчёт сайта — для PDF и «показать последний аудит»."""
    for s in _load()["sites"]:
        if s["id"] == site_id:
            return s.get("last_report")
    return None


def is_valid_id(site_id: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{12}", site_id))


def owned_count(owners) -> int:
    """Сколько сайтов у владельца (или у набора владельцев — пул агентства)."""
    return sum(1 for s in _load()["sites"] if _match_owner(s, owners))


def assign_site(site_id: str, email: str) -> bool:
    """Назначить сайт клиенту (email='' — снять назначение)."""
    def apply(data):
        s = _find(data, site_id)
        if s:
            s["owner"] = email
        return bool(s)
    return _update(apply)


def unassign_owner(email: str) -> int:
    """Все сайты клиента → в пул «без владельца» (при удалении кабинета)."""
    def apply(data):
        n = 0
        for s in data["sites"]:
            if s.get("owner") == email:
                s["owner"] = ""
                n += 1
        return n
    return _update(apply)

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

import asyncio
import json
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
import tg_engine
import webhook_engine
import ws_engine

STORE = Path(__file__).with_name("monitor.json")
MAX_HISTORY = 30
MAX_ALERTS = 20
CRAWL_EVERY_DAYS = 7        # интервал автоматического обхода
MAX_CRAWLS_PER_SWEEP = 2    # не больше двух обходов за свип — бережём хостинг и сайты

# доступ к реестру из задачи планировщика и из ручных вызовов
_LOCK = asyncio.Lock()
_SCHED = {"running": False, "next_sweep": None}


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
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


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


async def _crawl_site(site: dict, client: httpx.AsyncClient | None = None) -> dict:
    """Обход одного сайта: кап по тарифу владельца, дифф-алерты, сводка в site.

    Без save — вызывает либо run_sweep (сохраняет сам), либо run_crawl.
    """
    cap = tariffs.crawl_pages_for(_owner_tariff(site))
    rep = await crawl_engine.crawl(site["url"], cap, client=client)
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
    # лента (L) + вебхуки (M) + пуш-алерты (K) — ошибки не роняют обход
    if new_alerts:
        try:
            await webhook_engine.dispatch(webhook_engine.alert_event(site["url"], new_alerts))
        except Exception:
            pass
        try:
            await ws_engine.alert_events(site["url"], new_alerts)
        except Exception:
            pass
        try:
            await tg_engine.notify_site(site["url"], new_alerts)
        except Exception:
            pass
    return rep


async def run_crawl(site_id: str, client: httpx.AsyncClient | None = None) -> dict:
    """Ручной обход «сейчас» (эндпоинт /api/monitor/crawl) — с блокировкой и save."""
    async with _LOCK:
        data = _load()
        site = next((s for s in data["sites"] if s["id"] == site_id), None)
        if not site:
            raise ValueError("Сайт не найден в мониторинге.")
        rep = await _crawl_site(site, client)
        _save(data)
        return rep


# ══════════════════════════════════════════════════════════════════════════════
# 3. ПРОГОН ОДНОГО САЙТА + API-ФУНКЦИИ
# ══════════════════════════════════════════════════════════════════════════════
async def check_site(site: dict) -> dict:
    """Реальный аудит сайта → обновление истории и алертов. Возвращает обновлённый сайт."""
    report = await audit_engine.audit_site(site["url"], site.get("competitors") or [])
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
    # лента (L) + вебхуки (M) + пуш-алерты (K) — ошибки не роняют проверку
    if new_alerts:
        try:
            await webhook_engine.dispatch(webhook_engine.alert_event(site["url"], new_alerts))
        except Exception:
            pass
        try:
            await ws_engine.alert_events(site["url"], new_alerts)
        except Exception:
            pass
        try:
            await tg_engine.notify_site(site["url"], new_alerts)
        except Exception:
            pass
    return site


async def add_site(url: str, interval_h: int, competitors: list, owner: str = "",
                   crawl_weekly: bool = False) -> dict:
    """Добавляет сайт и СРАЗУ делает первый прогон (пользователь видит базу)."""
    data = _load()
    if any(s["url"] == url for s in data["sites"]):
        raise ValueError(f"«{url}» уже под мониторингом.")
    site = {"id": secrets.token_hex(6), "url": url,
            "competitors": competitors[:3], "interval_h": max(6, min(int(interval_h), 168)),
            "owner": owner,                      # email клиента-владельца (этап D)
            "crawl_weekly": bool(crawl_weekly),  # еженедельный полный обход (этап G)
            "added_at": _now().isoformat(timespec="seconds")}
    await check_site(site)
    data["sites"].append(site)
    _save(data)
    return site


def remove_site(site_id: str) -> bool:
    data = _load()
    before = len(data["sites"])
    data["sites"] = [s for s in data["sites"] if s["id"] != site_id]
    if len(data["sites"]) < before:
        _save(data)
        return True
    return False


async def run_sweep() -> list:
    """Один проход: все сайты, у которых подошло время проверки или обхода."""
    async with _LOCK:
        data = _load()
        now = _now()
        checked = []
        crawled = 0
        for s in data["sites"]:
            last = s.get("last_run")
            due = (not last) or (now - datetime.fromisoformat(last)
                                 >= timedelta(hours=s.get("interval_h", 24)))
            if due:
                try:
                    await check_site(s)
                    checked.append(s["id"])
                except Exception as e:
                    warn = {"ts": now.isoformat(timespec="seconds"), "level": "warn",
                            "text": f"Сайт недоступен при проверке: {type(e).__name__}"}
                    s.setdefault("alerts", []).append(warn)
                    s["alerts"] = s["alerts"][-MAX_ALERTS:]
                    try:                     # вебхуки + лента + пуш (этапы M+L+K)
                        await webhook_engine.dispatch(webhook_engine.alert_event(s["url"], [warn]))
                    except Exception:
                        pass
                    try:
                        await ws_engine.alert_events(s["url"], [warn])
                    except Exception:
                        pass
                    try:
                        await tg_engine.notify_site(s["url"], [warn])
                    except Exception:
                        pass
            # еженедельный обход (этап G): не больше MAX_CRAWLS_PER_SWEEP за свип
            if crawled < MAX_CRAWLS_PER_SWEEP and crawl_due(s, now):
                try:
                    await _crawl_site(s)
                    crawled += 1
                except Exception as e:
                    s.setdefault("alerts", []).append(
                        {"ts": now.isoformat(timespec="seconds"), "level": "warn",
                         "text": f"Обход сайта не удался: {type(e).__name__}"})
                    s["alerts"] = s["alerts"][-MAX_ALERTS:]
            _save(data)
        return checked


async def scheduler_loop():
    """Фоновая задача FastAPI: свип каждые 10 минут, проверяет «пора ли»."""
    _SCHED["running"] = True
    while True:
        try:
            await run_sweep()
        except Exception:
            pass
        _SCHED["next_sweep"] = (_now() + timedelta(minutes=10)).isoformat(timespec="seconds")
        await asyncio.sleep(600)


def scheduler_status() -> dict:
    return {"running": _SCHED["running"], "next_sweep": _SCHED.get("next_sweep")}


def list_sites(owner_email: str | None = None) -> dict:
    """owner_email=None → все сайты (админ); email → только его сайты (клиент)."""
    data = _load()
    rows = [s for s in data["sites"] if owner_email is None or s.get("owner") == owner_email]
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
def weekly_digest(email: str | None = None) -> dict:
    """Сводка за последние 7 дней: алерты + тренд баллов.
    email=None → все сайты (админ); email → дайджест только своих сайтов."""
    data = _load()
    cutoff = _now() - timedelta(days=7)
    blocks, total_alerts, total_sites = [], 0, 0
    for s in data["sites"]:
        if email is not None and s.get("owner") != email:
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


def send_email(to: str, subject: str, text: str) -> str:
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


def owned_count(email: str) -> int:
    """Сколько сайтов у клиента — для лимита тарифа (этап D)."""
    return sum(1 for s in _load()["sites"] if s.get("owner") == email)


def assign_site(site_id: str, email: str) -> bool:
    """Назначить сайт клиенту (email='' — снять назначение)."""
    data = _load()
    for s in data["sites"]:
        if s["id"] == site_id:
            s["owner"] = email
            _save(data)
            return True
    return False

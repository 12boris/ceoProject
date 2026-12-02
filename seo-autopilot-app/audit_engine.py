# -*- coding: utf-8 -*-
"""
audit_engine.py — движок РЕАЛЬНОГО SEO-аудита (прототип MVP).

Все данные здесь настоящие: страница скачивается по HTTP, ссылки проверяются
живыми запросами, скорость берётся из реального Google PageSpeed Insights API.

Источники данных (только легальные API, ничего не изобретаем):
  1. Прямая загрузка HTML сайта            — без ключей, всегда работает.
  2. PageSpeed Insights API (Google)       — нужен БЕСПЛАТНЫЙ ключ, даёт реальные
     Core Web Vitals + Lighthouse (производительность/SEO/доступность).
     Ключ: https://developers.google.com/speed/docs/insights/v5/get-started
  3. DataForSEO (опционально)              — платный, для реального ТОПа Google
     и подбора конкурентов. Без ключа конкуренты задаются вручную в форме.

Автор: прототип для проверки гипотезы. Дальше — вынос в воркеры и БД.
"""

import asyncio
import json
import os
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

# ──────────────────────────────────────────────────────────────────────────────
# Настройки движения. Небольшие лимиты = дешёвый хостинг и никакого «соскана».
# ──────────────────────────────────────────────────────────────────────────────
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")     # обычный браузерный UA
TIMEOUT = httpx.Timeout(15.0, connect=10.0)                 # 15 c на страницу
MAX_DEADLINK_CHECK = 15                                     # сколько ссылок проверять
MAX_HTML_BYTES = 3_000_000                                  # 3 МБ — защита от гигантов
PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"

# Ключи читаем из окружения (см. keys.env.example — там же инструкция).
PSI_API_KEY = os.getenv("PSI_API_KEY", "").strip()
DFS_API_KEY = os.getenv("DFS_API_KEY", "").strip()   # пока не задействован


# ══════════════════════════════════════════════════════════════════════════════
# 1. ЗАГРУЗКА СТРАНИЦЫ
# ══════════════════════════════════════════════════════════════════════════════
async def fetch_page(client: httpx.AsyncClient, url: str) -> dict:
    """Скачивает страницу, возвращает HTML + реальные метаданные ответа."""
    started = time.perf_counter()
    r = await client.get(url, follow_redirects=True, headers={"User-Agent": UA})
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    html = r.text[:MAX_HTML_BYTES]                      # обрезаем, чтобы не упасть
    return {
        "final_url": str(r.url),                        # куда реально привёл редирект
        "status": r.status_code,
        "https": str(r.url).startswith("https://"),
        "ttfb_ms_client": elapsed_ms,                   # TTFB, замеренный нами (грубо)
        "html": html,
        "server": r.headers.get("server", ""),
        "content_type": r.headers.get("content-type", ""),
        "redirects": len(r.history),
        "compressed": bool(r.headers.get("content-encoding")),
        "size_kb": round(len(r.content) / 1024, 1),
        "last_modified": r.headers.get("last-modified", ""),
    }


# ══════════════════════════════════════════════════════════════════════════════
# 2. ПАРСИНГ ON-PAGE ФАКТОРОВ (title, description, h1, alt, canonical, schema…)
# ══════════════════════════════════════════════════════════════════════════════
def parse_onpage(url: str, res: dict) -> dict:
    """Разбирает реальный HTML и собирает все on-page факторы."""
    soup = BeautifulSoup(res["html"], "html.parser")

    title_tag = soup.find("title")
    title = (title_tag.get_text(strip=True) if title_tag else "")

    desc_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    description = (desc_tag.get("content", "").strip() if desc_tag else "")

    h1s = [h.get_text(" ", strip=True) for h in soup.find_all("h1")]
    h2_count = len(soup.find_all("h2"))

    # canonical
    canon = soup.find("link", rel=lambda v: v and "canonical" in v)
    canonical = canon.get("href", "") if canon else ""

    # meta robots (индексировать/не индексировать)
    mrobots = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    meta_robots = (mrobots.get("content", "").strip().lower() if mrobots else "")

    # viewport → мобильная готовность
    viewport = soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)})
    has_viewport = bool(viewport and viewport.get("content"))

    # lang
    lang = (soup.html.get("lang", "") if soup.html else "")

    # картинки: всего / без alt / ленивая загрузка
    imgs = soup.find_all("img")
    imgs_no_alt = [i for i in imgs if not (i.get("alt") or "").strip()]
    # src картинок без alt — для AI-генерации alt-текстов (первые 12, экономия)
    imgs_no_alt_srcs = []
    for i in imgs_no_alt[:12]:
        src = i.get("src") or i.get("data-src") or ""
        if src:
            imgs_no_alt_srcs.append(urljoin(url, src)[:120])
    first_noalt = (imgs_no_alt_srcs[0] if imgs_no_alt_srcs else "")
    imgs_lazy = len(soup.find_all("img", loading="lazy"))

    # Open Graph (соцсети / сниппеты)
    og = {m.get("property", "").lower(): (m.get("content") or "").strip()
          for m in soup.find_all("meta", property=True)}

    # Яндекс-специфика (этап P): Метрика, верификация Вебмастера, favicon
    m_metrica = re.search(r"mc\.yandex\.ru/watch/(\d+)", res["html"] or "")
    wm_verified = bool(soup.find("meta", attrs={"name": re.compile("^yandex-verification$", re.I)}))
    favicon = False
    for lk in soup.find_all("link"):
        if any("icon" in str(x).lower() for x in (lk.get("rel") or [])):
            favicon = True
            break
    # mixed content: http-ресурсы на https-странице — Яндекс может считать
    # такую страницу небезопасной, браузеры блокируют скрипты
    mixed = (re.findall(r'(?:src|href)\s*=\s*["\'](http://[^"\']+)', res["html"] or "", re.I)
             if res.get("https") else [])

    # schema.org (JSON-LD)
    schema_types = []
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "{}")
            items = data if isinstance(data, list) else [data]
            for it in items:
                t = it.get("@type", "")
                schema_types += t if isinstance(t, list) else ([t] if t else [])
        except Exception:
            schema_types.append("JSON-LD (битый JSON)")

    # текст и ссылки
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    wlist = re.findall(r"[\w\u0400-\u04FF-]{2,}", soup.get_text(" ", strip=True).lower())
    words = len(wlist)
    top_word, top_cnt = Counter(wlist).most_common(1)[0] if wlist else ("", 0)
    nausea_pct = round(100 * top_cnt / words, 1) if words else 0.0
    links = soup.find_all("a", href=True)
    base = res["final_url"]
    internal, external, to_check = [], [], []
    for a in links:
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        full = urljoin(base, href)
        if not full.startswith(("http://", "https://")):
            continue
        same_host = urlparse(full).netloc == urlparse(base).netloc
        (internal if same_host else external).append(full)
        if len(to_check) < MAX_DEADLINK_CHECK:
            # приоритет — навигация и внешние ссылки (им чаще протухают)
            to_check.append(full)

    return {
        "title": title, "title_len": len(title),
        "description": description, "description_len": len(description),
        "h1": h1s, "h1_count": len(h1s), "h2_count": h2_count,
        "canonical": canonical,
        "meta_robots": meta_robots,
        "has_viewport": has_viewport, "lang": lang,
        "img_total": len(imgs), "img_no_alt": len(imgs_no_alt),
        "img_no_alt_srcs": imgs_no_alt_srcs,
        "img_lazy": imgs_lazy, "first_noalt": first_noalt,
        "og": og, "schema_types": schema_types,
        "words": words, "nausea_pct": nausea_pct, "top_word": top_word,
        "metrica_id": m_metrica.group(1) if m_metrica else "",
        "wm_verified": wm_verified, "favicon": favicon,
        "mixed_http": len(mixed),
        "mixed_samples": [re.split(r'["\']', m)[0] for m in mixed[:3]],
        "links_internal": len(internal), "links_external": len(external),
        "links_to_check": to_check,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 3. ПРОВЕРКА ССЫЛОК НА «БОТОТУ» (реальные HEAD/GET-запросы)
# ══════════════════════════════════════════════════════════════════════════════
async def check_link(client: httpx.AsyncClient, url: str) -> dict:
    """Живой запрос к ссылке. HEAD → если сервер не умеет, добиваем GET."""
    try:
        r = await client.head(url, follow_redirects=True, headers={"User-Agent": UA})
        if r.status_code in (403, 405, 501):            # HEAD запрещён — пробуем GET
            r = await client.get(url, follow_redirects=True, headers={"User-Agent": UA})
        return {"url": url, "status": r.status_code,
                "ok": 200 <= r.status_code < 400}
    except Exception as e:
        return {"url": url, "status": 0, "ok": False, "error": type(e).__name__}


async def find_dead_links(client: httpx.AsyncClient, links: list) -> list:
    """Проверяем до N ссылок параллельно (семaphore = не DDoSаем чужой сайт)."""
    sem = asyncio.Semaphore(5)

    async def guarded(u):
        async with sem:
            return await check_link(client, u)

    results = await asyncio.gather(*(guarded(u) for u in links))
    return [r for r in results if not r["ok"]]          # оставляем только мёртвые


# ══════════════════════════════════════════════════════════════════════════════
# 4. robots.txt + sitemap.xml (реальные файлы с сервера)
# ══════════════════════════════════════════════════════════════════════════════
async def check_robots_sitemap(client: httpx.AsyncClient, base: str) -> dict:
    p = urlparse(base)
    root = f"{p.scheme}://{p.netloc}"
    out = {"robots": False, "sitemap": False, "sitemap_in_robots": False}
    try:
        r = await client.get(root + "/robots.txt", headers={"User-Agent": UA})
        if r.status_code == 200 and "sitemap" in r.text.lower():
            out["sitemap_in_robots"] = True
        out["robots"] = (r.status_code == 200 and len(r.text) > 5)
    except Exception:
        pass
    try:
        r = await client.get(root + "/sitemap.xml", headers={"User-Agent": UA})
        out["sitemap"] = (r.status_code == 200 and
                          ("<urlset" in r.text.lower() or "<sitemapindex" in r.text.lower()))
    except Exception:
        pass
    return out


# ══════════════════════════════════════════════════════════════════════════════
# 5. PageSpeed Insights — РЕАЛЬНАЯ скорость и Core Web Vitals
# ══════════════════════════════════════════════════════════════════════════════
async def run_psi(client: httpx.AsyncClient, url: str, strategy: str = "mobile") -> dict | None:
    """Google PSI. Без ключа возвращает None — UI честно попросит добавить ключ."""
    if not PSI_API_KEY:
        return None
    try:
        r = await client.get(PSI_URL, params={
            "url": url, "key": PSI_API_KEY, "strategy": strategy, "category": "performance",
        }, timeout=httpx.Timeout(90.0, connect=10.0))
        if r.status_code != 200:
            return {"error": f"PSI HTTP {r.status_code}"}
        d = r.json()
        lr = d.get("lighthouseResult", {})
        audits = lr.get("audits", {})
        cat = {c["id"]: c.get("score") for c in lr.get("categories", {}).values()}

        # CrUX = РЕАЛЬНЫЕ данные реальных посетителей Chrome (field data)
        field = (d.get("loadingExperience", {}) or {}).get("metrics", {})

        def fm(name):
            m = field.get(name)
            return {"value": m.get("percentile"), "category": m.get("category")} if m else None

        return {
            "strategy": strategy,
            "perf": cat.get("performance"), "seo": cat.get("seo"),
            "a11y": cat.get("accessibility"), "bp": cat.get("best-practices"),
            "lcp": fm("LARGEST_CONTENTFUL_PAINT_MS"),   # крупнейший элемент
            "inp": fm("INTERACTION_TO_NEXT_PAINT"),     # отклик на клик
            "cls": fm("CUMULATIVE_LAYOUT_SHIFT"),       # сдвиги макета
            "ttfb": fm("EXPERIMENTAL_TIME_TO_FIRST_BYTE"),
            "fcp_lab": audits.get("first-contentful-paint", {}).get("displayValue", ""),
            "lcp_lab": audits.get("largest-contentful-paint", {}).get("displayValue", ""),
            "tbt_lab": audits.get("total-blocking-time", {}).get("displayValue", ""),
            "weight_kb": audits.get("total-byte-weight", {}).get("displayValue", ""),
        }
    except Exception as e:
        return {"error": type(e).__name__}


# ══════════════════════════════════════════════════════════════════════════════
# 6. SCORE + ПРИОРИТИЗИРОВАННЫЙ СПИСОК ПРАВОК (генерируется из реальных фактов)
# ══════════════════════════════════════════════════════════════════════════════
def build_score_and_fixes(op: dict, net: dict, rs: dict, dead: list, psi: dict | None) -> tuple[int, list]:
    """Каждое правило = реальная находка. Возвращаем 0–100 и план работ."""
    fixes = []          # (приоритет, категория, что делать, где видно)

    def add(p, cat, what, evidence=""):
        fixes.append({"priority": p, "category": cat, "what": what, "evidence": evidence})

    # ── title / description ──
    if not op["title"]:
        add(1, "Мета", "Добавить <title> — его нет вообще", "title отсутствует")
    elif not 30 <= op["title_len"] <= 65:
        add(1, "Мета", f"Длина title {op['title_len']} симв. → привести к 30–65",
            f"«{op['title'][:60]}…»")
    if not op["description"]:
        add(1, "Мета", "Добавить meta description", "description отсутствует")
    elif not 70 <= op["description_len"] <= 165:
        add(2, "Мета", f"Длина description {op['description_len']} симв. → 70–165", "")

    # ── заголовки ──
    if op["h1_count"] == 0:
        add(1, "Структура", "Добавить H1 на странице", "H1 не найден")
    elif op["h1_count"] > 1:
        add(2, "Структура", f"Оставить один H1 (сейчас {op['h1_count']})", "")
    if op["h2_count"] == 0:
        add(3, "Структура", "Разбить текст подзаголовками H2", "H2 не найден")

    # ── индексация ──
    if "noindex" in op["meta_robots"]:
        add(1, "Индексация", "Убрать noindex из meta robots", op["meta_robots"])
    if not net["https"]:
        add(1, "Тех.", "Перевести сайт на HTTPS", "страница отдаётся по http://")
    if not op["canonical"]:
        add(2, "Индексация", "Добавить rel=canonical", "")
    if not op["has_viewport"]:
        add(1, "UX", "Добавить meta viewport — сайт не адаптирован", "")
    if not op["lang"]:
        add(3, "Тех.", "Указать lang у <html>", "")

    # ── картинки ──
    if op["img_total"] and op["img_no_alt"]:
        add(1, "Контент", f"Прописать alt у {op['img_no_alt']} из {op['img_total']} картинок",
            "первая без alt: " + (op.get("first_noalt") or ""))
    if op["img_total"] >= 5 and op["img_lazy"] == 0:
        add(3, "Скорость", "Включить loading=\"lazy\" для изображений ниже первого экрана", "")

    # ── индексация на уровне сервера ──
    if not rs["robots"]:
        add(2, "Индексация", "Создать robots.txt", "/robots.txt не найден (404)")
    if not rs["sitemap"]:
        add(2, "Индексация", "Создать sitemap.xml и указать его в robots.txt", "/sitemap.xml не найден")

    # ── мёртвые ссылки (реально проверенные) ──
    if dead:
        add(1, "Ссылки", f"Починить {len(dead)} битых ссылок (проверено {MAX_DEADLINK_CHECK})",
            "; ".join(f"{d['url']} → {d['status']}" for d in dead[:4]))

    # ── schema.org ──
    if not op["schema_types"]:
        add(2, "Расш. результаты", "Добавить schema.org (Organization/Article/Product…)", "JSON-LD не найден")

    # ── Яндекс-контур (этап P): аналитика, безопасность, скорость ответа ──
    if not op.get("metrica_id"):
        add(2, "Аналитика", "Поставьте Яндекс.Метрику — поведенческие факторы прямо влияют на ранжирование в Яндексе",
            "счётчик mc.yandex.ru не найден на странице")
    if not op.get("wm_verified"):
        add(3, "Аналитика", "Подтвердите сайт в Яндекс.Вебмастере — там ошибки индексации, ИКС и переобход страниц",
            "meta yandex-verification не найдена")
    if op.get("mixed_http"):
        add(1, "Тех.", f"Убрать mixed content: {op['mixed_http']} http-ресурсов на https-странице",
            "; ".join(op.get("mixed_samples", [])[:3]))
    if (net.get("redirects") or 0) > 2:
        add(2, "Тех.", f"Сократить цепочку редиректов: {net['redirects']} переходов до контента",
            "лишние ответы сервера; Яндекс может выбрать другое главное зеркало")
    if (net.get("ttfb_ms_client") or 0) > 800:
        add(2, "Скорость", f"Ответ сервера {net['ttfb_ms_client']} мс (> 800 мс) — включите кеш, хостинг ближе к RU",
            "медленный сайт теряет позиции: поведение посетителей учитывается Яндексом")
    if not (op.get("og") or {}).get("og:title") and not (op.get("og") or {}).get("og:image"):
        add(3, "Расш. результаты", "Добавить Open Graph — без него превью в VK и Telegram собирается наугад",
            "og:title / og:image не найдены")
    if not op.get("favicon"):
        add(3, "Тех.", "Добавить favicon — иконка в поиске и вкладках повышает узнаваемость",
            "link rel=icon не найден")
    if op.get("words", 0) and op["words"] < 150:
        add(2, "Контент", f"Мало текста: {op['words']} слов — Яндексу нужен текст, отвечающий на запрос",
            f"академическая тошнота ~{op.get('nausea_pct', 0)}%")
    elif op.get("nausea_pct", 0) > 15:
        add(3, "Контент", f"Похоже на переспам: слово «{op.get('top_word', '')}» ≈ {op['nausea_pct']}% текста",
            "академическая тошнота > 15% — разбавьте синонимами, уберите повторы")

    # ── скорость из PSI ──
    if psi and not psi.get("error"):
        perf = psi.get("perf")
        if perf is not None and perf < 0.5:
            add(1, "Скорость", f"PageSpeed mobile {int(perf*100)}/100 — оптимизировать вес и рендер",
                f"вес страницы {psi.get('weight_kb','')}, TBT {psi.get('tbt_lab','')}")
        lcp = psi.get("lcp")
        if lcp and lcp["category"] == "SLOW":
            add(1, "Скорость", f"Ускорить LCP {lcp['value']} мс (реальные посетители) → < 2500 мс", "CrUX field data")
        cls = psi.get("cls")
        if cls and cls["category"] == "POOR":
            add(2, "UX", f"Убрать сдвиги макета, CLS {cls['value']} → < 0.1", "CrUX field data")

    # ── итоговый score ──
    penalty = sum({1: 9, 2: 4, 3: 2}[f["priority"]] for f in fixes)
    score = max(5, 100 - penalty)
    fixes.sort(key=lambda f: f["priority"])         # P1 сверху — план читается по важности
    return score, fixes


# ══════════════════════════════════════════════════════════════════════════════
# 7. GAP-АНАЛИЗ КОНКУРЕНТОВ (реальные сайты, переданные пользователем/DFS)
# ══════════════════════════════════════════════════════════════════════════════
async def audit_competitors(client: httpx.AsyncClient, url: str, comps: list) -> list:
    """Полный мини-аудит каждого конкурента — те же реальные проверки."""
    rows = []
    for c in comps:
        c = c.strip()
        if not c:
            continue
        c_url = c if c.startswith("http") else "https://" + c
        try:
            res = await fetch_page(client, c_url)
            op = parse_onpage(c_url, res)
            rows.append({"url": c_url, "ok": True,
                         "title": op["title"][:70], "title_len": op["title_len"],
                         "desc_len": op["description_len"], "words": op["words"],
                         "schema": bool(op["schema_types"]),
                         "img_no_alt": op["img_no_alt"], "https": res["https"]})
        except Exception as e:
            rows.append({"url": c_url, "ok": False, "error": type(e).__name__})
    return rows


# ══════════════════════════════════════════════════════════════════════════════
# 8. ТОЧКА ВХОДА: полный аудит одного сайта
# ══════════════════════════════════════════════════════════════════════════════
async def audit_site(url: str, competitors: list[str] | None = None) -> dict:
    """Собирает весь отчёт. Всё, что тут, — реальные измерения."""
    url = (url or "").strip()
    url = url if url.startswith(("http://", "https://")) else "https://" + url  # site.ru → https://site.ru
    parsed = urlparse(url)
    if not parsed.netloc or "." not in parsed.netloc:
        raise ValueError("Некорректный URL: " + url)
    # защита от SSRF: только публичные хосты
    host = parsed.netloc.split("@")[-1].split(":")[0].lower()
    import ipaddress
    try:
        if ipaddress.ip_address(host).is_private:
            raise ValueError("Приватные адреса запрещены")
    except ValueError as e:
        if "запрещены" in str(e):
            raise
        pass  # обычный домен — ок

    limits = httpx.Limits(max_connections=10)
    async with httpx.AsyncClient(limits=limits) as client:
        res = await fetch_page(client, url)                      # 1. страница
        op = parse_onpage(url, res)                              # 2. on-page
        rs, dead, psi = {}, [], None
        comps = []
        robots_t, dead_t, psi_t, comp_t = (
            asyncio.create_task(check_robots_sitemap(client, res["final_url"])),
            asyncio.create_task(find_dead_links(client, op["links_to_check"])),
            asyncio.create_task(run_psi(client, res["final_url"], "mobile")),
            asyncio.create_task(audit_competitors(client, url, competitors or [])),
        )
        rs, dead, psi, comps = await asyncio.gather(robots_t, dead_t, psi_t, comp_t)

    score, fixes = build_score_and_fixes(op, res, rs, dead, psi)

    return {
        "meta": {
            "engine": "real-data v0.1",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "psi_key": bool(PSI_API_KEY),
        },
        "target": {
            "url": url, "final_url": res["final_url"],
            "http_status": res["status"], "https": res["https"],
            "redirects": res["redirects"], "server": res["server"],
            "compressed": res["compressed"],
            "ttfb_ms_client": res["ttfb_ms_client"],
        },
        "onpage": {k: v for k, v in op.items() if k != "links_to_check"},
        "robots_sitemap": rs,
        "dead_links": dead,
        "psi": psi,
        "score": score,
        "fixes": fixes,
        "competitors": comps,
    }


# ══════════════════════════════════════════════════════════════════════════════
# БОРТОВОЙ ЖУРНАЛ (этап O): что проверялось и когда, независимо от кабинетов.
# Один файл JSONL, максимум MAX_LOG строк — старые вытесняются.
# ══════════════════════════════════════════════════════════════════════════════
LOG_FILE = Path(__file__).with_name("audit_log.jsonl")
MAX_LOG = 500


def log_entry(kind: str, url: str, score, mode: str = "") -> None:
    """kind: «аудит» (кнопка в лендинге) или «свайп» (фоновый мониторинг)."""
    row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, "url": url,
           "score": score, "mode": mode}
    try:
        lines = LOG_FILE.read_text(encoding="utf-8").splitlines() if LOG_FILE.exists() else []
        lines.append(json.dumps(row, ensure_ascii=False))
        LOG_FILE.write_text("\n".join(lines[-MAX_LOG:]) + "\n", encoding="utf-8")
    except Exception:
        pass                          # журнал не должен ломать сам аудит


def log_read(limit: int = 100) -> list:
    """Свежие записи сверху; limit режется до 500 (это весь файл)."""
    try:
        lines = LOG_FILE.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    rows = []
    for x in reversed(lines):
        try:
            rows.append(json.loads(x))
        except Exception:
            continue
        if len(rows) >= max(1, min(int(limit or 100), MAX_LOG)):
            break
    return rows

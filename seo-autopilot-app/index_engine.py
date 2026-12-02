# -*- coding: utf-8 -*-
"""
index_engine.py — движок раздела «ИНДЕКСАЦИЯ» (V3.5).

Глубокая проверка того, как сайт отдаётся поисковым роботам. Всё на живых
данных, без API-ключей — тот же принцип, что у раздела SSL:

  1. robots.txt   — полный разбор: группы User-agent, число Disallow/Allow,
                    Crawl-delay, Host (директива Яндекса), директивы Sitemap,
                    фатальные запреты вида «Disallow: /» для «*».
  2. sitemap.xml  — адрес берём из robots.txt (иначе пробуем /sitemap.xml):
                    urlset или индекс карт, число URL, дубликаты, свежесть
                    lastmod (30/90/365 дней), http-ссылки на https-сайте,
                    чужие домены, лимит 50 000 URL на файл.
  3. Живая проба  — до 10 URL из карты сайта проверяются реальными запросами
                    (HEAD, при 405/501 → GET): отдают ли они 200 или лежат.
  4. Главная      — x-robots-tag в заголовке ответа и meta robots в HTML:
                    можно ли индексировать главную страницу.

Индекс-балл 0…100 — сумма обоснованных весов фактов, ничего не выдумывается:
если файла нет, факт честно ставит 0 по своей части и попадает в план починки.
"""

import asyncio
import random
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

import netguard

# ──────────────────────────────────────────────────────────────────────────────
# Лимиты — как в audit_engine: дешёвый хостинг, никакого «соскана».
# ──────────────────────────────────────────────────────────────────────────────
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
TIMEOUT = httpx.Timeout(12.0, connect=8.0)
MAX_SITEMAP_BYTES = 2_000_000          # 2 МБ на одну карту — защита от гигантов
MAX_URLS = 50_000                      # лимит Яндекса на одну карту — считаем до него
SAMPLE = 10                            # сколько URL из карты проверяем живьём
MAX_SUB_SITEMAPS = 3                   # сколько дочерних карт из индекса разбираем

_LOCS = re.compile(r"<loc>\s*([^<\]]+?)\s*</loc>", re.I)
_LASTMOD = re.compile(r"<lastmod>\s*([^<\]]+?)\s*</lastmod>", re.I)


def _parse_lastmod(raw: str):
    """ISO-дата из lastmod → datetime в UTC (или None, если разобрать нельзя)."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        raw2 = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw2)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        try:  # частый формат без времени: 2024-05-01
            return datetime.strptime(raw[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except Exception:
            return None


def parse_robots(text: str) -> dict:
    """Разбор robots.txt: группы, запреты, директивы Яндекса и карты сайта."""
    groups, cur = [], None
    host, sitemaps, crawl_delay = "", [], ""
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip().lower()
        val = val.strip()
        if key == "user-agent":
            if cur is None or cur["ua"] != val.lower():
                cur = {"ua": val.lower(), "disallow": [], "allow": []}
                groups.append(cur)
        elif key in ("disallow", "allow"):
            if cur is None:  # директивы до первой группы — применяем к «*»
                cur = {"ua": "*", "disallow": [], "allow": []}
                groups.append(cur)
            cur["disallow" if key == "disallow" else "allow"].append(val)
        elif key == "crawl-delay" and cur is not None:
            crawl_delay = val
        elif key == "host" and not host:            # директива Яндекса
            host = val
        elif key == "sitemap":
            if val:
                sitemaps.append(val)
    star = next((g for g in groups if g["ua"] == "*"), None)
    fatal = ""
    if star:
        for d in star["disallow"]:
            if d.strip() == "/":
                fatal = "Disallow: / — для всех роботов сайт закрыт целиком"
                break
    return {"groups": groups, "host": host, "sitemaps": sitemaps,
            "crawl_delay": crawl_delay, "fatal": fatal,
            "empty": not (text or "").strip()}


def parse_sitemap(xml: str, base_host: str) -> dict:
    """Разбор одной карты: тип, URL, lastmod, дубликаты, http-ссылки, чужие домены."""
    kind = "sitemapindex" if "<sitemapindex" in xml.lower() else \
           ("urlset" if "<urlset" in xml.lower() else "unknown")
    urls, lastmods = [], []
    for m in _LOCS.finditer(xml):
        urls.append(m.group(1).strip())
        if len(urls) >= MAX_URLS:
            break
    for m in _LASTMOD.finditer(xml):
        lastmods.append(m.group(1).strip())
        if len(lastmods) >= MAX_URLS:
            break
    seen, dup = set(), 0
    http_urls, foreign = 0, 0
    for u in urls:
        if u in seen:
            dup += 1
            continue
        seen.add(u)
        sp = urlsplit(u)
        if sp.scheme == "http":
            http_urls += 1
        if sp.netloc and sp.netloc.lower() != base_host.lower():
            foreign += 1
    return {"kind": kind, "urls": urls, "lastmods": lastmods, "count": len(urls),
            "duplicates": dup, "http_urls": http_urls, "foreign": foreign,
            "truncated": len(urls) >= MAX_URLS}


async def _fetch(client: httpx.AsyncClient, url: str):
    """GET с лимитом размера; .gz-карты распаковываются; → (status, text) или (None, причина)."""
    try:
        r = await client.get(url, headers={"User-Agent": UA}, follow_redirects=True)
        body = r.text[:MAX_SITEMAP_BYTES]
        if url.lower().endswith(".gz"):                 # sitemap.xml.gz — обычный формат
            try:
                import gzip as _gz
                body = _gz.decompress(r.content).decode("utf-8", "replace")[:MAX_SITEMAP_BYTES]
            except Exception:
                pass
        return r.status_code, body
    except Exception as e:
        return None, f"{type(e).__name__}"


async def analyze_index(host_raw: str) -> dict:
    """Главная функция раздела: robots + sitemap + проба URL + главная. Без ключей."""
    host = (host_raw or "").strip().lower().replace("https://", "").replace("http://", "")
    host = host.split("/")[0].split(":")[0].strip()
    if not host or "." not in host:
        return {"ok": False, "error": "укажите домен, например site.ru"}
    base = f"https://{host}"
    now = datetime.now(timezone.utc)
    notes = []

    async with netguard.client(timeout=TIMEOUT) as client:
        # ── 1. robots.txt ────────────────────────────────────────────────────
        robots_status, robots_text = await _fetch(client, base + "/robots.txt")
        robots_ok = robots_status == 200 and bool((robots_text or "").strip())
        rb = parse_robots(robots_text if robots_ok else "")

        # ── 2. sitemap.xml: адрес из robots.txt, иначе /sitemap.xml ─────────
        sm_status, sm_xml, sm_source = None, "", ""
        candidates = rb["sitemaps"][:3] or [base + "/sitemap.xml"]
        for sm_url in candidates:
            st, body = await _fetch(client, sm_url)
            if st == 200 and ("<urlset" in body.lower() or "<sitemapindex" in body.lower()):
                sm_status, sm_xml, sm_source = st, body, sm_url
                break
        sm = parse_sitemap(sm_xml, host)
        # валидная карта — и urlset, и индекс карт: если из индекса удалось
        # добрать URL дочерних карт, это тоже работающий sitemap
        sitemap_ok = sm_status == 200 and sm["count"] > 0

        # индекс карт: забираем до 3 дочерних карт и считаем их URL вместе
        sub_maps = []
        if sm["kind"] == "sitemapindex":
            subs = [u for u in sm["urls"] if u.lower().endswith((".xml", ".xml.gz"))][:MAX_SUB_SITEMAPS]
            for sub_url in subs:
                st, body = await _fetch(client, sub_url)
                if st == 200 and "<urlset" in body.lower():
                    sub = parse_sitemap(body, host)
                    sub_maps.append({"url": sub_url, "status": st, "count": sub["count"]})
                    sm["urls"] = sm["urls"][:0] + (sm["urls"] + sub["urls"])
                    sm["lastmods"] = sm["lastmods"] + sub["lastmods"]
                    sm["count"] = len(set(sm["urls"]))

        # ── 3. живая проба: до SAMPLE URL из карты ───────────────────────────
        uniq = list(dict.fromkeys(sm["urls"]))
        # пробуем СТРАНИЦЫ, а не сами файлы карт (sitemap*.xml в пробу не годятся)
        pages = [u for u in uniq if not u.lower().split("?")[0].endswith((".xml", ".xml.gz"))]
        pool = pages if len(pages) >= SAMPLE else uniq
        picked = pool[:SAMPLE]
        if len(pool) > SAMPLE:  # чуть случайности, чтобы проба не была всегда одной страницей
            picked = pool[:SAMPLE - 2] + random.sample(pool[SAMPLE - 2:], 2)
        sample = []
        if picked:
            async def probe(u):
                try:
                    r = await client.head(u, headers={"User-Agent": UA}, follow_redirects=True)
                    if r.status_code in (405, 501):
                        r = await client.get(u, headers={"User-Agent": UA}, follow_redirects=True)
                    return {"url": u, "status": r.status_code}
                except Exception as e:
                    return {"url": u, "status": 0, "err": type(e).__name__}
            sample = await asyncio.gather(*(probe(u) for u in picked))
        sample_ok = sum(1 for s in sample if s["status"] == 200)

        # ── 4. главная: x-robots-tag + meta robots + редирект на https ──────
        home_status, home_html, x_robots, home_url = None, "", "", ""
        try:
            r = await client.get(base + "/", headers={"User-Agent": UA}, follow_redirects=True)
            home_status = r.status_code
            home_url = str(r.url)
            x_robots = r.headers.get("x-robots-tag", "").lower()
            home_html = r.text[:MAX_SITEMAP_BYTES]
        except Exception as e:
            notes.append(f"главная не открылась: {type(e).__name__}")
        meta_robots = ""
        m = re.search(r'<meta[^>]+name=["\']robots["\'][^>]+content=["\']([^"\']+)', home_html, re.I)
        if not m:
            m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']robots["\']', home_html, re.I)
        if m:
            meta_robots = m.group(1).lower()
        home_indexable = "noindex" not in meta_robots and "noindex" not in x_robots
        https_ok = home_url.startswith("https://") if home_url else None

    # ── lastmod: свежесть ────────────────────────────────────────────────────
    lms = [_parse_lastmod(x) for x in sm.get("lastmods", [])]
    lms = [x for x in lms if x]
    with_lm = len(lms)
    fresh = {k: sum(1 for x in lms if (now - x).days <= k) for k in (30, 90, 365)}
    lm_ratio = (with_lm / sm["count"]) if sm["count"] else 0.0

    # ── индекс-балл: веса фактов, максимум 100 ───────────────────────────────
    score = 0
    score += 20 if robots_ok else 0
    score += 25 if sitemap_ok else 0
    score += 5 if (robots_ok and rb["sitemaps"]) else 0
    score += 15 if robots_ok and not rb["fatal"] else 0
    score += 15 if (home_status == 200 and home_indexable) else 0
    score += 5 if sm["count"] and lm_ratio >= 0.3 else 0
    score += 5 if fresh[365] > 0 else 0
    if sample:
        score += round(10 * sample_ok / len(sample))
    score = min(100, score)

    return {"ok": True, "host": host, "score": score, "checked_at": now.strftime("%Y-%m-%d %H:%M"),
            "robots": {"ok": robots_ok, "status": robots_status,
                       "groups": [{"ua": g["ua"], "disallow": len(g["disallow"]),
                                   "allow": len(g["allow"])} for g in rb["groups"]][:6],
                       "crawl_delay": rb["crawl_delay"], "host_dir": rb["host"],
                       "sitemaps": rb["sitemaps"][:3], "fatal": rb["fatal"]},
            "sitemap": {"ok": sitemap_ok, "status": sm_status, "kind": sm["kind"],
                        "source": sm_source, "count": sm["count"],
                        "duplicates": sm["duplicates"], "http_urls": sm["http_urls"],
                        "foreign": sm["foreign"], "truncated": sm["truncated"],
                        "sub_maps": sub_maps,
                        "lastmod": {"with": with_lm,
                                    "ratio": round(lm_ratio * 100),
                                    "fresh30": fresh[30], "fresh90": fresh[90],
                                    "fresh365": fresh[365]}},
            "home": {"status": home_status, "indexable": home_indexable,
                     "meta_robots": meta_robots, "x_robots": x_robots,
                     "final_url": home_url, "https": https_ok},
            "sample": {"checked": len(sample), "ok": sample_ok, "items": sample},
            "notes": notes}


async def collect_links(url_raw: str, limit: int = 50) -> dict:
    """V3.6 · «Переобход»: адрес сайта или подраздела → готовые ссылки списком.

    Источник — живой sitemap.xml (адрес из robots.txt, иначе /sitemap.xml; индекс
    карт разбирается по дочерним картам). Если у подраздела в карте совпадений
    нет или карты нет вовсе — резерв: ссылки <a> с самой страницы подраздела.
    Ничего не выдумывается: только URL из карты или реально найденные на странице.
    """
    limit = max(1, min(int(limit or 50), 500))
    raw = (url_raw or "").strip()
    if not raw:
        return {"ok": False, "error": "введите адрес сайта или подраздела, например orvyx.ru/blog/"}
    raw = raw if raw.startswith(("http://", "https://")) else "https://" + raw
    sp = urlsplit(raw)
    host = (sp.netloc or "").lower()
    if "." not in host:
        return {"ok": False, "error": "укажите домен, например site.ru или orvyx.ru/blog/"}
    prefix = (sp.path or "").rstrip("/")
    prefix = prefix if prefix and prefix != "/" else ""
    base = f"https://{host}"
    notes = []

    async with netguard.client(timeout=TIMEOUT) as client:
        # ── sitemap: адрес из robots.txt, иначе /sitemap.xml ─────────────────
        urls, source, sub_maps = [], "", []
        rb_status, rb_text = await _fetch(client, base + "/robots.txt")
        rb = parse_robots(rb_text if rb_status == 200 else "")
        candidates = rb["sitemaps"][:3] or [base + "/sitemap.xml"]
        for sm_url in candidates:
            st, body = await _fetch(client, sm_url)
            if st == 200 and ("<urlset" in body.lower() or "<sitemapindex" in body.lower()):
                source = sm_url
                sm = parse_sitemap(body, host)
                if sm["kind"] == "sitemapindex":
                    subs = [u for u in sm["urls"] if u.lower().endswith((".xml", ".xml.gz"))][:MAX_SUB_SITEMAPS]
                    for sub_url in subs:
                        st2, body2 = await _fetch(client, sub_url)
                        if st2 == 200 and "<urlset" in body2.lower():
                            sub = parse_sitemap(body2, host)
                            sub_maps.append({"url": sub_url, "count": sub["count"]})
                            urls.extend(sub["urls"])
                urls.extend(sm["urls"])
                break

        # ── фильтр по подразделу ─────────────────────────────────────────────
        if prefix:
            pfx = prefix.lower()
            matched = [u for u in urls
                       if u.lower().startswith(f"https://{host}{pfx}")
                       or u.lower().startswith(f"http://{host}{pfx}")]
            if not matched:
                # карта может ссылаться на www-версию или другой поддомен — по пути
                matched = [u for u in urls if pfx in urlsplit(u).path.lower()]
                if matched:
                    notes.append("в карте нет ссылок этого домена с путём — взяты совпадения по пути")
        else:
            matched = [u for u in urls if urlsplit(u).netloc.lower() == host]
        total_in_map = len(matched)

        # ── резерв: ссылки с самой страницы подраздела ───────────────────────
        src = "sitemap" if matched else ""
        if len(matched) < limit:
            page_url = base + (prefix or "/") + ("/" if prefix else "")
            try:
                r = await client.get(page_url, headers={"User-Agent": UA}, follow_redirects=True)
                if r.status_code == 200 and r.text:
                    from bs4 import BeautifulSoup
                    from urllib.parse import urljoin
                    soup = BeautifulSoup(r.text[:MAX_SITEMAP_BYTES], "html.parser")
                    seen = {u.rstrip("/") for u in matched}
                    page_links = []
                    for a in soup.find_all("a", href=True):
                        href = a["href"].strip()
                        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                            continue
                        absu = href if href.startswith("http") else urljoin(str(r.url), href)
                        usp = urlsplit(absu)
                        if usp.netloc.lower() != host:
                            continue
                        if prefix and not usp.path.lower().startswith(prefix.lower()):
                            continue
                        clean = f"{usp.scheme}://{usp.netloc}{usp.path}"
                        if usp.query:
                            clean += "?" + usp.query
                        if clean.rstrip("/") in seen:
                            continue
                        seen.add(clean.rstrip("/"))
                        page_links.append(clean)
                    if page_links:
                        matched.extend(page_links[:limit])
                        src = src or "page"
                        notes.append(f"добавлено {min(len(page_links), limit)} ссылок со страницы {page_url}")
            except Exception as e:
                if not matched:
                    return {"ok": False, "host": host,
                            "error": f"ни sitemap, ни страница не ответили ({type(e).__name__})"}

    uniq = list(dict.fromkeys(matched))
    links = uniq[:limit]
    return {"ok": True, "host": host, "prefix": prefix, "source": src or "нет",
            "sitemap_url": source, "sub_maps": sub_maps,
            "total_in_map": total_in_map, "matched": len(uniq),
            "limit": limit, "links": links, "notes": notes}

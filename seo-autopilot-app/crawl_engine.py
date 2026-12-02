# -*- coding: utf-8 -*-
"""
crawl_engine.py — полный обход сайта (этап F): BFS-краулер + сводка проблем.

Что делает:
  * обходит внутренние страницы (same-origin, глубина ≤ 3), начиная с
    главной; robots.txt уважается — Disallow группы «User-agent: *» не
    запрашиваются вовсе;
  * на каждой странице лёгкий on-page-чек: title / description / H1 /
    canonical / noindex / статус / слова — без PSI и без AI (быстро,
    ~0.3 с на страницу; PSI для 50 страниц это 25 минут и квота);
  * агрегирует то, чего не видно при аудите одной главной: битые страницы,
    noindex, отсутствующие/короткие/длинные мета, дубли title и description;
  * кап страниц по тарифу (free 5 / pro 15 / agency 50): краулер не
    «сосканит» чужой сайт целиком, а «огрызок» честно виден в отчёте
    (limits.truncated + сколько страниц открыто было).

Честные рамки: только same-origin (внешние ссылки не идут), только HTML
(бинарные расширения отсекаются до запроса), общий бюджет 180 секунд,
не больше 4 параллельных запросов к одному сайту. Приватные адреса
запрещены так же, как в audit_engine (одна и та же защита от SSRF).

Краулер свой лёгкий парсер держит отдельно от audit_engine.parse_onpage:
полный разбор (alt/OG/schema/язык) на каждой из 50 страниц избыточен, а
заодно не рискует существующим поведением аудита и его тестами.
"""

import asyncio
import ipaddress
import re
import time
from collections import Counter, deque
from datetime import datetime, timezone
from urllib.parse import urljoin, urldefrag, urlparse

import httpx
from bs4 import BeautifulSoup

import audit_engine
import tariffs

PAGE_TIMEOUT = httpx.Timeout(15.0, connect=10.0)
CRAWL_BUDGET_S = 180          # общий бюджет обхода (защита хостинга)
MAX_DEPTH = 3                 # от стартовой страницы
SEM_SIZE = 4                  # параллельных запроса к одному сайту

# бинарники и служебные файлы не запрашиваем вовсе
_ASSETS = re.compile(
    r"\.(jpe?g|png|gif|svg|ico|css|js|mjs|pdf|zip|rar|gz|tgz|mp[34]|webm|avi|"
    r"woff2?|ttf|eot|docx?|xlsx?|pptx?|epub|dmg|exe|apk)$", re.I)


def cap_for(tariff: str) -> int:
    """Сколько страниц за один обход разрешено тарифом."""
    return tariffs.crawl_pages_for(tariff)


# ══════════════════════════════════════════════════════════════════════════════
# 1. robots.txt (Disallow группы *) и нормализация ссылок
# ══════════════════════════════════════════════════════════════════════════════
def parse_robots(text: str) -> list[str]:
    """Disallow-правила группы «User-agent: *» (грубый, но честный парсер).

    Правила других ботов (Googlebot и т.п.) не применяем — мы идём как
    обычный агент и уважаем общую группу.
    """
    rules, star = [], False
    for raw in text.splitlines():
        line = raw.split("#")[0].strip()
        if not line or ":" not in line:
            continue
        key, _, val = line.partition(":")
        key, val = key.strip().lower(), val.strip()
        if key == "user-agent":
            star = (val == "*")
        elif key == "disallow" and star and val:
            rules.append(val)
    return rules


def robots_ok(url: str, rules: list[str]) -> bool:
    path = urlparse(url).path or "/"
    return not any(path.startswith(rule) for rule in rules)


def _normalize_link(base: str, href: str, netloc: str) -> str | None:
    """Ссылка → same-origin http(s) URL без #fragment; иначе None."""
    if not href or href.startswith(("mailto:", "tel:", "javascript:", "#")):
        return None
    full = urldefrag(urljoin(base, href.strip()))[0]
    if not full.startswith(("http://", "https://")):
        return None
    p = urlparse(full)
    if p.netloc.lower() != netloc or _ASSETS.search(p.path):
        return None
    return full


# ══════════════════════════════════════════════════════════════════════════════
# 2. ЛЁГКИЙ РАЗБОР СТРАНИЦЫ (только то, что нужно сводке)
# ══════════════════════════════════════════════════════════════════════════════
def parse_light(url: str, html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    t = soup.find("title")
    title = t.get_text(strip=True) if t else ""
    d = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    description = (d.get("content") or "").strip() if d else ""
    m = soup.find("meta", attrs={"name": re.compile("^robots$", re.I)})
    noindex = "noindex" in ((m.get("content") or "").lower() if m else "")
    c = soup.find("link", rel=lambda v: v and "canonical" in v)
    canonical = (c.get("href") or "").strip() if c else ""
    h1_count = len(soup.find_all("h1"))
    words = len(re.findall(r"[\w\u0400-\u04FF-]{2,}", soup.get_text(" ", strip=True)))
    netloc = urlparse(url).netloc.lower()
    links = []
    for a in soup.find_all("a", href=True):
        link = _normalize_link(url, a["href"], netloc)
        if link:
            links.append(link)
    return {"title": title, "title_len": len(title),
            "description": description, "description_len": len(description),
            "h1_count": h1_count, "canonical": canonical, "noindex": noindex,
            "words": words, "links": links}


def page_issues(status: int, op: dict | None) -> list[str]:
    """Проблемы одной страницы — короткие человекочитаемые ярлыки."""
    if status == 0:
        return ["недоступен (сеть/таймаут)"]
    if status != 200:
        return [f"HTTP {status}"]
    if op is None:
        return []                      # не-HTML страница — фиксируем без претензий
    out = []
    if not op["title"]:
        out.append("нет title")
    elif op["title_len"] > 65:
        out.append(f"title {op['title_len']} симв. (>65)")
    elif op["title_len"] < 30:
        out.append(f"title {op['title_len']} симв. (<30)")
    if not op["description"]:
        out.append("нет description")
    elif not 70 <= op["description_len"] <= 165:
        out.append(f"description {op['description_len']} симв. (70–165)")
    if op["h1_count"] == 0:
        out.append("нет H1")
    if op["noindex"]:
        out.append("noindex")
    if not op["canonical"]:
        out.append("нет canonical")
    return out


def find_duplicates(pages: list) -> list:
    """Дубли title/description — классическая находка краулера."""
    out = []
    for key, what in (("title", "дубли title"), ("description", "дубли description")):
        buckets: dict[str, list] = {}
        for p in pages:
            v = (p.get(key) or "").strip().lower()
            if v:
                buckets.setdefault(v, []).append(p["url"])
        out += [{"what": what, "urls": urls} for urls in buckets.values() if len(urls) > 1]
    return out


def summarize(pages: list) -> dict:
    clean = sum(1 for p in pages if p["status"] == 200 and not p.get("issues"))
    broken = sum(1 for p in pages if p["status"] is not None and p["status"] != 200)
    skipped = sum(1 for p in pages if p["status"] is None)
    noindex = sum(1 for p in pages if p.get("noindex"))
    cnt = Counter(i for p in pages for i in p.get("issues", []))
    return {"pages": len(pages), "clean": clean, "broken": broken, "skipped": skipped,
            "noindex": noindex, "issue_types": dict(cnt.most_common()),
            "total_issues": sum(cnt.values())}


# ══════════════════════════════════════════════════════════════════════════════
# 3. ОБХОД (BFS) + ТОЧКА ВХОДА
# ══════════════════════════════════════════════════════════════════════════════
async def _get(client: httpx.AsyncClient, sem: asyncio.Semaphore, url: str) -> dict:
    async with sem:
        try:
            r = await client.get(url, follow_redirects=True,
                                 headers={"User-Agent": audit_engine.UA},
                                 timeout=PAGE_TIMEOUT)
            return {"status": r.status_code, "final_url": str(r.url),
                    "ct": r.headers.get("content-type", ""),
                    "html": r.text[:audit_engine.MAX_HTML_BYTES]}
        except Exception as e:
            return {"status": 0, "final_url": url, "ct": "", "html": "",
                    "error": type(e).__name__}


async def _crawl(client: httpx.AsyncClient, url: str, cap: int, started: float) -> dict:
    parsed = urlparse(url)
    netloc = parsed.netloc.lower()
    root = f"{parsed.scheme}://{netloc}"

    # robots.txt + sitemap (sitemap ищем и в robots, и в корне — как в аудите)
    robots_text, sitemap_url = "", ""
    try:
        r = await client.get(root + "/robots.txt", headers={"User-Agent": audit_engine.UA},
                             timeout=PAGE_TIMEOUT)
        robots_text = r.text[:20000] if r.status_code == 200 else ""
    except Exception:
        pass
    m = re.search(r"sitemap:\s*(\S+)", robots_text, re.I)
    if m:
        sitemap_url = m.group(1)
    if not sitemap_url:
        try:
            r = await client.get(root + "/sitemap.xml", headers={"User-Agent": audit_engine.UA},
                                 timeout=PAGE_TIMEOUT)
            if r.status_code == 200 and "<urlset" in r.text.lower():
                sitemap_url = root + "/sitemap.xml"
        except Exception:
            pass
    rules = parse_robots(robots_text)

    sem = asyncio.Semaphore(SEM_SIZE)
    queue: deque = deque([(url, 0)])
    seen = {url}
    pages: list[dict] = []

    while queue:
        if len(pages) >= cap or time.perf_counter() - started > CRAWL_BUDGET_S:
            break
        url0, depth = queue.popleft()
        row = {"url": url0, "depth": depth, "final_url": url0, "status": None}
        if not robots_ok(url0, rules):
            row["issues"] = ["закрыт в robots.txt"]
            pages.append(row)
            continue
        res = await _get(client, sem, url0)
        row["status"] = res["status"]
        row["final_url"] = res["final_url"]
        op = None
        if res["status"] == 200 and "html" in res["ct"] and res["html"]:
            op = parse_light(res["final_url"], html=res["html"])
            row.update({k: op[k] for k in ("title", "title_len", "description",
                                           "description_len", "h1_count", "canonical",
                                           "noindex", "words")})
            if depth + 1 <= MAX_DEPTH:                      # дети: до MAX_DEPTH включительно
                for link in op["links"]:
                    if link not in seen:
                        seen.add(link)
                        queue.append((link, depth + 1))
        row["issues"] = page_issues(res["status"], op)
        pages.append(row)

    return {
        "target": {"url": url, "pages_cap": cap},
        "pages": pages,
        "summary": summarize(pages),
        "duplicates": find_duplicates(pages),
        "robots": {"rules": len(rules), "disallow": rules[:10], "sitemap": sitemap_url},
        "limits": {"cap": cap, "discovered": len(seen), "truncated": len(seen) > len(pages),
                   "max_depth": MAX_DEPTH, "budget_s": CRAWL_BUDGET_S},
    }


async def crawl(url: str, cap: int, client: httpx.AsyncClient | None = None) -> dict:
    """Полный обход. client — для тестов (httpx.MockTransport); в проде — None."""
    url = (url or "").strip()
    url = url if url.startswith(("http://", "https://")) else "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc or "." not in parsed.netloc:
        raise ValueError("Некорректный URL: " + url)
    if parsed.path in ("", "/"):                     # главная — в канонической форме со «/»
        url = f"{parsed.scheme}://{parsed.netloc}/"
    host = parsed.netloc.split("@")[-1].split(":")[0].lower()
    try:
        if ipaddress.ip_address(host).is_private:
            raise ValueError("Приватные адреса запрещены")   # та же защита, что в аудите
    except ValueError as e:
        if "запрещены" in str(e):
            raise
        pass  # обычный домен — ок
    cap = max(1, min(int(cap), tariffs.TARIFFS["agency"]["crawl_pages"]))
    started = time.perf_counter()
    if client is None:
        async with httpx.AsyncClient(limits=httpx.Limits(max_connections=10)) as own:
            data = await _crawl(own, url, cap, started)
    else:
        data = await _crawl(client, url, cap, started)
    data["meta"] = {"engine": "crawl v0.1",
                    "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "duration_s": round(time.perf_counter() - started, 1)}
    return data

# -*- coding: utf-8 -*-
"""
zip_engine.py — ZIP-режим «SEO-Автопилота» (этап B).

Вход  — ZIP со статическим сайтом (.html/.htm + css/js/картинки/шрифты), ≤ 25 МБ.
Делает: безопасная распаковка → аудит каждого HTML тем же движком фактов, что и
URL-режим (audit_engine.parse_onpage) → AI-варианты (этап A) → инъекция правок
в файлы → пересборка архива + changelog по каждому файлу.

Чинит механически (детерминированно, без LLM):
  title отсутствует/длиннее 65   → вариант из AI-блока
  meta description нет/вне 70–165→ вариант из AI-блока
  viewport отсутствует           → стандартный mobile-viewport
  lang отсутствует               → ru
  img без alt                    → из AI-списка по имени файла, иначе из имени
  og:title / og:description нет  → из новых title/description
  schema.org нет                 → готовый JSON-LD (только если указан домен!)

Безопасность (всё проверяется ДО распаковки, файлы не исполняются):
  zip-slip (../, абсолютные пути, диски)  → отказ целиком
  ZIP-бомба (сжатие > 300×, > 200 МБ, > 3000 файлов) → отказ
  .php/.asp/.jsp/... в архиве            → честный отказ: CMS не поддерживаем

LLM-лимит: не больше MAX_LLM_HTML страниц идут через Groq/OpenAI (экономия
квоты), остальные — локальный генератор. Кодировка файла сохраняется
(utf-8 / cp1251 по объявленному charset).
"""

import io
import re
import zipfile
from pathlib import PurePosixPath

from bs4 import BeautifulSoup

import audit_engine
import ai_engine

# ── лимиты безопасности ───────────────────────────────────────────────────────
MAX_ZIP_BYTES = 25 * 1024 * 1024        # входной архив ≤ 25 МБ
MAX_FILES = 3000                        # членов архива
MAX_RATIO = 300                         # суммарный коэффициент сжатия (бомбы)
MAX_TOTAL_UNCOMPRESSED = 200 * 1024 * 1024
MAX_MEMBER_UNCOMPRESSED = 50 * 1024 * 1024
MAX_HTML = 20                           # обрабатываем страниц
MAX_LLM_HTML = 3                        # из них через LLM (остальные — local)
MAX_HTML_MEMBER_BYTES = 2 * 1024 * 1024

CMS_EXT = {".php", ".asp", ".aspx", ".jsp", ".cgi", ".pl"}   # движки — отказ

VIEWPORT_STD = "width=device-width, initial-scale=1"


# ══════════════════════════════════════════════════════════════════════════════
# 1. БЕЗОПАСНОСТЬ АРХИВА
# ══════════════════════════════════════════════════════════════════════════════
def _safe_name(name: str) -> str | None:
    """Имя члена архива → безопасный относительный путь, либо None (zip-slip)."""
    n = name.replace("\\", "/").lstrip("/")
    if re.match(r"^[A-Za-z]:", n):                       # C:\... → нет
        return None
    p = PurePosixPath(n)
    if any(part in ("..", "") for part in p.parts) or p.is_absolute():
        return None
    return str(p)


def validate_archive(zf: zipfile.ZipFile) -> list:
    """Проверяет архив ДО распаковки. Возвращает безопасный список членов.

    Бросает ValueError с человеческим объяснением: zip-slip, ZIP-бомба,
    CMS/PHP, превышение лимитов.
    """
    infos = zf.infolist()
    if not infos:
        raise ValueError("Архив пустой — внутри нет ни одного файла.")
    if len(infos) > MAX_FILES:
        raise ValueError(f"В архиве {len(infos)} файлов — лимит {MAX_FILES}. "
                         f"Слишком большой проект для прототипа.")

    total_unc = 0
    members = []
    for zi in infos:
        if zi.is_dir():
            continue
        safe = _safe_name(zi.filename)
        if safe is None:
            raise ValueError(f"Небезопасный путь в архиве: «{zi.filename}». "
                             f"Такое похожe на zip-slip атаку — архив отклонён целиком.")
        total_unc += zi.file_size
        if zi.file_size > MAX_MEMBER_UNCOMPRESSED:
            raise ValueError(f"Файл «{safe}» распаковывается в >50 МБ — лимит превышен.")
        members.append((zi, safe))

    if total_unc > MAX_TOTAL_UNCOMPRESSED:
        raise ValueError(f"Суммарный размер распаковки {total_unc // 1024 // 1024} МБ — "
                         f"лимит {MAX_TOTAL_UNCOMPRESSED // 1024 // 1024} МБ (защита от ZIP-бомб).")
    if total_unc > 0 and zf.fp.seekable():
        packed = sum(zi.compress_size for zi, _ in members)
        if packed > 0 and total_unc // max(packed, 1) > MAX_RATIO:
            raise ValueError(f"Сжатие {total_unc // max(packed, 1)}× — похоже на ZIP-бомбу "
                             f"(лимит {MAX_RATIO}×). Архив отклонён.")

    # движки/CMS — честный отказ, как и договаривались
    for _, safe in members:
        ext = PurePosixPath(safe).suffix.lower()
        if ext in CMS_EXT:
            raise ValueError(f"В архиве найден «{safe}» — это сайт на CMS/PHP. "
                             f"ZIP-режим работает только со статикой (.html/.htm). "
                             f"Для WordPress используйте URL-аудит + чек-лист правок.")
    return members


# ══════════════════════════════════════════════════════════════════════════════
# 2. КОДИРОВКИ: utf-8 → объявленный charset → cp1251 (рунет-легаси)
# ══════════════════════════════════════════════════════════════════════════════
def decode_html(b: bytes) -> tuple[str, str]:
    """Байты → (текст, кодек для записи). Ничего не молча не теряем."""
    try:
        return b.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    m = re.search(rb'charset=["\']?([A-Za-z0-9_-]+)', b[:2048], re.I)
    if m:
        enc = m.group(1).decode("ascii", "ignore")
        try:
            return b.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            pass
    try:
        s = b.decode("cp1251")
        if re.search(r"[а-яёА-ЯЁ]{3,}", s):              # действительно русский текст
            return s, "cp1251"
    except UnicodeDecodeError:
        pass
    return b.decode("utf-8", errors="replace"), "utf-8"  # последняя надежда


# ══════════════════════════════════════════════════════════════════════════════
# 3. ИНЪЕКЦИИ В HTML (детерминированные, каждое изменение попадает в changelog)
# ══════════════════════════════════════════════════════════════════════════════
def _alt_from_filename(src: str) -> str:
    """img/products/catalog-1.jpg → «Catalog 1» (тот же алгоритм, что в ai_engine)."""
    base = re.split(r"[?#]", (src or "").split("/")[-1] or "")[0]
    base = re.sub(r"\.\w{2,5}$", "", base)
    words = [w for w in re.split(r"[-_.\s]+", base) if w and not w.isdigit()]
    return ai_engine._clean(" ".join(w.capitalize() for w in words[:6]), 60)


def _ensure_head(soup) -> "BeautifulSoup.Tag":
    """Гарантирует <head> — куда вставлять мета-теги и schema.org."""
    if soup.head:
        return soup.head
    head = soup.new_tag("head")
    if soup.html:
        soup.html.insert(0, head)
    else:
        soup.insert(0, head)
    return head


def inject_fixes(soup, ai: dict, domain: str) -> list:
    """Применяет правки к разобранному soup. Возвращает changelog:
    [{what, before, after}] — каждое изменение логируется с «до/после»."""
    changes = []

    def log(what, before, after):
        changes.append({"what": what, "before": (before or "")[:160], "after": (after or "")[:160]})

    head = _ensure_head(soup)

    # ── title ────────────────────────────────────────────────────────────────
    title_tag = soup.find("title")
    v1 = ai["variants"][0] if ai.get("variants") else None
    old_title = title_tag.get_text(strip=True) if title_tag else ""
    need_title = (not old_title) or len(old_title) > 65
    if v1 and need_title:
        if title_tag is None:
            title_tag = soup.new_tag("title")
            head.insert(0, title_tag)
        title_tag.string = v1["title"]
        log("title установлен" if not old_title else "title заменён (был длиннее 65)",
            old_title, v1["title"])
        old_title = v1["title"]

    # ── meta description ─────────────────────────────────────────────────────
    desc_tag = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    old_desc = (desc_tag.get("content", "") if desc_tag else "")
    need_desc = (not old_desc) or not (70 <= len(old_desc) <= 165)
    if v1 and need_desc:
        if desc_tag is None:
            desc_tag = soup.new_tag("meta")
            desc_tag.attrs["name"] = "description"
            head.append(desc_tag)
        desc_tag.attrs["content"] = v1["description"]
        log("meta description установлен" if not old_desc
            else "meta description заменён (вне диапазона 70–165)", old_desc, v1["description"])
        old_desc = v1["description"]     # симметрично title: og ниже берёт новое значение

    # ── viewport ─────────────────────────────────────────────────────────────
    if not soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)}):
        m = soup.new_tag("meta")
        m.attrs["name"] = "viewport"
        m.attrs["content"] = VIEWPORT_STD
        head.append(m)
        log("viewport добавлен (мобильная версия)", "", VIEWPORT_STD)

    # ── lang ─────────────────────────────────────────────────────────────────
    html_tag = soup.find("html")
    if html_tag is not None and not (html_tag.get("lang") or "").strip():
        html_tag.attrs["lang"] = "ru"
        log("lang=ru добавлен", "", "ru")

    # ── alt у картинок ───────────────────────────────────────────────────────
    ai_alts = {PurePosixPath(a["src"].split("?")[0]).name.lower(): a["alt"]
               for a in (ai.get("alts") or [])}
    filled = 0
    for img in soup.find_all("img"):
        if (img.get("alt") or "").strip():
            continue
        src = img.get("src") or img.get("data-src") or ""
        alt = ai_alts.get(PurePosixPath(src.split("?")[0]).name.lower()) \
            or _alt_from_filename(src)
        if alt:
            img.attrs["alt"] = alt
            filled += 1
    if filled:
        log(f"alt-тексты проставлены ({filled} шт.)", "", f"{filled} картинок")

    # ── Open Graph (только если нет вообще) ──────────────────────────────────
    og_title = soup.find("meta", attrs={"property": "og:title"})
    og_desc = soup.find("meta", attrs={"property": "og:description"})
    if old_title and not og_title:
        m = soup.new_tag("meta")
        m.attrs["property"] = "og:title"
        m.attrs["content"] = old_title[:95]
        head.append(m)
        log("og:title добавлен", "", old_title[:95])
    if old_desc and not og_desc:
        m = soup.new_tag("meta")
        m.attrs["property"] = "og:description"
        m.attrs["content"] = old_desc[:200]
        head.append(m)
        log("og:description добавлен", "", old_desc[:200])

    # ── schema.org JSON-LD: только если известен домен и разметки не было ────
    if domain and ai.get("jsonld") and not soup.find_all("script", type="application/ld+json"):
        s = soup.new_tag("script")
        s.attrs["type"] = "application/ld+json"
        s.string = ai["jsonld"]
        head.append(s)
        log("schema.org JSON-LD вставлен", "", "Organization + WebSite")

    return changes


def _facts_report(html: str, member_path: str, domain: str) -> dict:
    """HTML из архива → отчёт-словарь совместимый с ai_engine.improve()."""
    base = f"https://{domain or 'zip.local'}/{member_path}"
    op = audit_engine.parse_onpage(base, {"html": html, "final_url": base})
    return {"target": {"final_url": base}, "onpage": op}


# ══════════════════════════════════════════════════════════════════════════════
# 4. ТОЧКА ВХОДА: bytes архива → (отчёт, bytes нового архива)
# ══════════════════════════════════════════════════════════════════════════════
async def optimize(raw: bytes, domain: str = "") -> tuple[dict, bytes]:
    """Главный вызов ZIP-режима. Бросает ValueError с объяснением при отказе."""
    if len(raw) > MAX_ZIP_BYTES:
        raise ValueError(f"Архив {len(raw) // 1024 // 1024} МБ — лимит "
                         f"{MAX_ZIP_BYTES // 1024 // 1024} МБ.")
    try:
        zin = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ValueError("Это не ZIP-архив (или файл повреждён).")

    members = validate_archive(zin)

    # HTML-кандидаты: index-файлы первыми (меньше глубина), дальше по убыванию размера
    html_infos = [(zi, safe) for zi, safe in members
                  if PurePosixPath(safe).suffix.lower() in (".html", ".htm")
                  and zi.file_size <= MAX_HTML_MEMBER_BYTES]
    html_infos.sort(key=lambda t: (t[1].count("/"), -t[0].file_size, t[1]))
    selected = html_infos[:MAX_HTML]
    skipped_limit = len(html_infos) - len(selected)

    changelog, warnings = [], []
    llm_left = MAX_LLM_HTML
    modified = {}                                          # safe → bytes
    stats_changes = {"title": 0, "description": 0, "viewport": 0, "lang": 0,
                     "alt": 0, "og": 0, "jsonld": 0}

    for zi, safe in selected:
        data = zin.read(zi)
        text, enc = decode_html(data)
        soup = BeautifulSoup(text, "html.parser")
        report = _facts_report(text, safe, domain)
        op = report["onpage"]

        # AI-варианты: первые MAX_LLM_HTML страниц — через LLM, остальные local
        if llm_left > 0:
            try:
                ai = await ai_engine.improve(report)
                llm_left -= 1
            except Exception:
                ai = ai_engine.build_local(report)
        else:
            ai = ai_engine.build_local(report)
        ai["before"] = {"title": op.get("title", ""), "description": op.get("description", ""),
                        "h1": op.get("h1", [])[:1]}

        changes = inject_fixes(soup, ai, domain)
        if not changes:
            continue                                       # чинить нечего — не трогаем файл

        out_text = str(soup)
        try:
            modified[safe] = out_text.encode(enc)
        except (UnicodeEncodeError, LookupError):
            modified[safe] = out_text.encode("utf-8")
            warnings.append(f"{safe}: кодировка {enc} не подошла, файл записан в utf-8")
        changelog.append({"file": safe, "changes": changes})
        for c in changes:
            w = c["what"]
            key = ("alt" if w.startswith("alt") else "og" if w.startswith("og:")
                   else "jsonld" if w.startswith("schema") else "title" if "title" in w
                   else "description" if "description" in w else "viewport" if "viewport" in w
                   else "lang")
            stats_changes[key] = stats_changes.get(key, 0) + 1

    # пересборка архива: изменённые файлы + все остальные без изменений
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for zi, safe in members:
            zout.writestr(safe, modified.get(safe, zin.read(zi)))
    out_bytes = buf.getvalue()

    report = {
        "ok": True,
        "stats": {
            "files_total": len(members),
            "html_found": len(html_infos),
            "html_processed": len(changelog),
            "html_skipped": skipped_limit,
            "html_unchanged": len(selected) - len(changelog),
            "size_in_mb": round(len(raw) / 1024 / 1024, 2),
            "size_out_mb": round(len(out_bytes) / 1024 / 1024, 2),
            "llm_pages": MAX_LLM_HTML - llm_left,
        },
        "fixes": stats_changes,
        "changelog": changelog,
        "warnings": warnings,
        "domain_used": bool(domain),
    }
    if not changelog:
        warnings.append("Правок не потребовалось: все HTML уже содержат корректные мета-теги.")
    if not domain:
        warnings.append("Домен не указан — schema.org не вставлялся (без реального домена "
                        "разметка была бы бесполезной). Укажите домен в поле формы.")
    return report, out_bytes


async def analyze(raw: bytes, domain: str = "") -> dict:
    """V3.3 · диагностика архива БЕЗ правок: состояние каждого HTML до инъекции.

    Быстро (без LLM) и безопасно (файлы не переписываются). Тот же validate_archive:
    zip-slip, ZIP-бомбы и CMS/PHP отклоняются. Возвращает построчные факты и итоги.
    """
    if len(raw) > MAX_ZIP_BYTES:
        raise ValueError(f"Архив {len(raw) // 1024 // 1024} МБ — лимит "
                         f"{MAX_ZIP_BYTES // 1024 // 1024} МБ.")
    try:
        zin = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ValueError("Это не ZIP-архив (или файл повреждён).")
    members = validate_archive(zin)
    html_infos = [(zi, safe) for zi, safe in members
                  if PurePosixPath(safe).suffix.lower() in (".html", ".htm")
                  and zi.file_size <= MAX_HTML_MEMBER_BYTES]
    html_infos.sort(key=lambda t: (t[1].count("/"), -t[0].file_size, t[1]))
    shown = html_infos[:MAX_HTML]
    t = {"no_title": 0, "short_title": 0, "no_desc": 0, "short_desc": 0,
         "no_h1": 0, "no_viewport": 0, "no_lang": 0, "no_alt": 0,
         "no_og": 0, "no_schema": 0, "mixed_http": 0}
    files, clean = [], 0
    for zi, safe in shown:
        text, _enc = decode_html(zin.read(zi))
        op = _facts_report(text, safe, domain)["onpage"]
        issues = []
        if op["title_len"] == 0:
            issues.append("нет title"); t["no_title"] += 1
        elif op["title_len"] < 40:
            issues.append(f"title короткий · {op['title_len']} симв"); t["short_title"] += 1
        if op["description_len"] == 0:
            issues.append("нет description"); t["no_desc"] += 1
        elif op["description_len"] < 80:
            issues.append(f"description короткий · {op['description_len']} симв"); t["short_desc"] += 1
        if not op["h1_count"]:
            issues.append("нет H1"); t["no_h1"] += 1
        if not op["has_viewport"]:
            issues.append("нет viewport"); t["no_viewport"] += 1
        if not op["lang"]:
            issues.append("нет lang"); t["no_lang"] += 1
        if op["img_no_alt"]:
            issues.append(f"картинок без alt · {op['img_no_alt']}"); t["no_alt"] += op["img_no_alt"]
        if not op["og"].get("og:title"):
            issues.append("нет og"); t["no_og"] += 1
        if not op["schema_types"]:
            issues.append("нет schema.org"); t["no_schema"] += 1
        if op["mixed_http"]:
            issues.append(f"http-ссылок на https-странице · {op['mixed_http']}"); t["mixed_http"] += op["mixed_http"]
        if not issues:
            clean += 1
        files.append({"file": safe, "issues": issues, "title_len": op["title_len"],
                      "desc_len": op["description_len"], "h1": op["h1_count"],
                      "words": op["words"], "imgs": op["img_total"]})
    return {"html_total": len(html_infos), "shown": len(shown),
            "skipped": len(html_infos) - len(shown), "clean": clean,
            "totals": t, "files": files,
            "stamp": __import__("time").strftime("%Y-%m-%d %H:%M")}

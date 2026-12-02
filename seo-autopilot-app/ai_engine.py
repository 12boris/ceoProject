# -*- coding: utf-8 -*-
"""
ai_engine.py — LLM-контур «SEO-Автопилота» (этап A).

Вход  — факты реального аудита (словарь из audit_engine.audit_site, фильтруется
        до компактного набора: экономим токены и не отправляем лишнее).
Выход — блок "ai" для отчёта:
        before     : текущие title/description (для экрана «до → после»)
        variants   : 3 варианта пары title + description
        alts       : alt-тексты для картинок без alt (≤ 10)
        jsonld     : готовая микроразметка schema.org (строка JSON)
        clusters   : 5 кластеров ключевых слов × интент
        source     : groq | openai | local  (local = правило-генератор без ключей)

Цепочка провайдеров: Groq (бесплатный tier) → OpenAI GPT-4o-mini → local.
Локальный режим честно помечается: это заготовки-шаблоны, а не LLM.

Тон текста — по brand-dna: прямое обращение, конкретика, запрет клише
(«инновационный», «гарантированный результат», КАПС, восклицания).

Ключи читаются из окружения: GROQ_API_KEY, OPENAI_API_KEY (см. keys.env.example).
httpx импортируется лениво — модуль работает даже там, где нет httpx.
"""

import json
import re
from urllib.parse import urlparse

# ──────────────────────────────────────────────────────────────────────────────
# Провайдеры. Оба — OpenAI-совместимые chat/completions, отличается база и модель.
# ──────────────────────────────────────────────────────────────────────────────
GROQ_API_KEY = ""      # прокидывается из main.py (keys.env → окружение)
OPENAI_API_KEY = ""

PROVIDERS = (
    # (имя, база URL, модель, ключ)
    ("groq",   "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile", GROQ_API_KEY),
    ("openai", "https://api.openai.com/v1",      "gpt-4o-mini",             OPENAI_API_KEY),
)

LLM_TIMEOUT = 45.0        # сек на один запрос к LLM
MAX_ALTS = 10             # сколько alt-текстов просим
TITLE_RANGE = (30, 65)    # допустимая длина title, симв.
DESC_RANGE = (70, 165)    # допустимая длина description, симв.
INTENTS = ("информационный", "коммерческий", "транзакционный", "навигационный", "локальный")


# ══════════════════════════════════════════════════════════════════════════════
# 1. ФАКТЫ → КОМПАКТНЫЙ НАБОР ДЛЯ ПРОМПТА
# ══════════════════════════════════════════════════════════════════════════════
def build_facts(report: dict) -> dict:
    """Отчёт аудита → маленький словарь фактов. Только то, что нужно LLM."""
    op = report.get("onpage", {})
    og = op.get("og", {}) or {}
    keep_og = {k: v[:120] for k, v in og.items()
               if k in ("og:title", "og:site_name", "og:description", "og:locale") and v}
    return {
        "final_url": report.get("target", {}).get("final_url", ""),
        "current_title": (op.get("title") or "")[:150],
        "current_description": (op.get("description") or "")[:220],
        "h1": [h[:120] for h in (op.get("h1") or [])[:2]],
        "og": keep_og,
        "schema_types": (op.get("schema_types") or [])[:6],
        "words_on_page": op.get("words", 0),
        "images_without_alt": (op.get("img_no_alt_srcs") or [])[:MAX_ALTS],
        "lang": op.get("lang", ""),
    }


# ══════════════════════════════════════════════════════════════════════════════
# 2. ПРОМПТ (правила тона — по brand-dna: без клише, конкретно, по-человечески)
# ══════════════════════════════════════════════════════════════════════════════
SYSTEM = (
    "Ты — SEO-редактор с 10-летним стажем. Пишешь по-русски для реального бизнеса. "
    "Правила: конкретика вместо оценок; запрещены клише («инновационный», «уникальный», "
    "«качественный», «надёжный», «лидер рынка», «гарантированный результат»), КАПС и "
    "восклицательные знаки; фразы — разной длины; пиши так, как человек сказал бы вслух. "
    "Ничего не выдумывай: используй только факты, которые даны. "
    "В ответе — СТРОГО один JSON-объект без markdown-обёртки, по схеме:\n"
    '{"variants":[{"title":"...","description":"..."}, ... ровно 3],'
    '"alts":[{"src":"...","alt":"..."}, ... до ' + str(MAX_ALTS) + '],'
    '"jsonld":"<одна строка с валидным JSON микроразметки>",'
    '"clusters":[{"name":"...","intent":"...","queries":["...", ... ровно 5]}, ... ровно 5],'
    '"rationale":"1-2 предложения: почему такие формулировки"}\n'
    "Требования:\n"
    "- title 40–60 символов с пробелами: суть страницы + конкретный факт или выгода.\n"
    "- description 90–160 символов: что человек найдёт на странице и следующий шаг.\n"
    "- alt 3–8 слов, описывает, что реально на картинке (по имени файла); без слов "
    "«фото», «изображение», «картинка» и без перечисления ключевых слов.\n"
    "- jsonld — Organization + WebSite (или LocalBusiness, если в фактах есть город/адрес); "
    "данные только из фактов (домен, og); НЕ выдумывай телефоны и адреса.\n"
    "- clusters — реальные поисковые формулировки вокруг тематики страницы; intent — "
    "одно из: " + ", ".join(INTENTS) + ".\n"
    "Если данных мало — честно опирайся на то, что есть."
)


def build_user_prompt(facts: dict) -> str:
    return "ФАКТЫ (результат реального аудита страницы):\n" + json.dumps(
        facts, ensure_ascii=False, indent=1)


# ══════════════════════════════════════════════════════════════════════════════
# 3. ВЫЗОВ LLM: Groq → OpenAI. Оба endpoint'а совместимы с OpenAI Chat API.
# ══════════════════════════════════════════════════════════════════════════════
async def _chat(base: str, key: str, model: str, user: str) -> str:
    import httpx  # лениво: остальной модуль живёт и без httpx
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as c:
        r = await c.post(base + "/chat/completions",
                         headers={"Authorization": "Bearer " + key},
                         json={
                             "model": model,
                             "temperature": 0.7,
                             "response_format": {"type": "json_object"},
                             "messages": [
                                 {"role": "system", "content": SYSTEM},
                                 {"role": "user", "content": user},
                             ],
                         })
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


def extract_json(text: str) -> dict:
    """Достаёт JSON-объект из ответа модели: терпит ```-обёртки и лишний текст."""
    if not text:
        raise ValueError("пустой ответ LLM")
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)          # срезаем code-fence
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    start = t.find("{")
    end = t.rfind("}")
    if start >= 0 and end > start:                          # JSON в середине текста
        return json.loads(t[start:end + 1])
    raise ValueError("LLM вернул не-JSON ответ")


# ══════════════════════════════════════════════════════════════════════════════
# 4. ВАЛИДАЦИЯ И НОРМАЛИЗАЦИЯ ОТВЕТА (модели иногда нарушают лимиты — чиним)
# ══════════════════════════════════════════════════════════════════════════════
def _clean(s, limit=200) -> str:
    """Строка → чистая однострочная строка разумной длины."""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s[:limit]


def _clamp(s: str, hi: int) -> str:
    """Обрезает по верхней границе на границе слова (не рвём слова пополам)."""
    s = _clean(s)
    if len(s) <= hi:
        return s
    cut = s[:hi]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > hi * 0.5 else cut).rstrip(" ,;:-–—")


def _valid_jsonld(raw) -> str | None:
    """jsonld из ответа модели считаем годным, если это парсящийся JSON с @context."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(data, dict) and "@context" in data:
            return json.dumps(data, ensure_ascii=False, indent=1)
    except Exception:
        pass
    return None


def _validate(ai: dict, facts: dict) -> dict:
    out = {"variants": [], "alts": [], "jsonld": "", "clusters": [], "rationale": ""}

    # варианты: докладываем до 3-х, чистим и ограничиваем длины
    for v in (ai.get("variants") or [])[:3]:
        if not isinstance(v, dict):
            continue
        title, desc = _clean(v.get("title")), _clean(v.get("description"))
        if title and desc:
            out["variants"].append({"title": _clamp(title, TITLE_RANGE[1]),
                                    "description": _clamp(desc, DESC_RANGE[1])})

    # alt-тексты: не больше MAX_ALTS, без пустых
    seen_src = set()
    for a in (ai.get("alts") or [])[:MAX_ALTS]:
        if not isinstance(a, dict):
            continue
        src, alt = _clean(a.get("src"), 160), _clean(a.get("alt"), 90)
        if src and alt and src not in seen_src:
            seen_src.add(src)
            out["alts"].append({"src": src, "alt": alt})

    # микроразметка: битую заменяем на локальную
    out["jsonld"] = _valid_jsonld(ai.get("jsonld")) or local_jsonld(facts)

    # кластеры: до 5, интент нормализуем к белому списку
    for c in (ai.get("clusters") or [])[:5]:
        if not isinstance(c, dict):
            continue
        name = _clean(c.get("name"), 80)
        queries = [_clean(q, 80) for q in (c.get("queries") or [])[:5] if _clean(q, 80)]
        intent = str(c.get("intent") or "").strip().lower()
        if intent not in INTENTS:
            intent = "коммерческий"
        if name and queries:
            out["clusters"].append({"name": name, "intent": intent, "queries": queries})

    out["rationale"] = _clean(ai.get("rationale"), 300)
    return out


# ══════════════════════════════════════════════════════════════════════════════
# 5. ЛОКАЛЬНЫЙ ГЕНЕРАТОР (fallback): работает без ключей, честно помечен.
#    Шаблоны из фактов страницы — заготовка для ручной доработки, не LLM-текст.
# ══════════════════════════════════════════════════════════════════════════════
STOPWORDS = set("и в на с по для из у о не что как это все мы вы ваш наша сайт сайты"
                " официальный главная страница home www com ru net org".split())


def _keywords(facts: dict, limit=5) -> list:
    """Топ-слова из title/h1/description/og — база для локальных шаблонов и кластеров."""
    og = facts.get("og", {})
    text = " ".join([facts.get("current_title", ""), " ".join(facts.get("h1", [])),
                     facts.get("current_description", ""),
                     og.get("og:description", ""), og.get("og:title", "")]).lower()
    words = re.findall(r"[а-яёa-z][а-яёa-z-]{3,}", text)
    seen, out = set(), []
    for w in words:
        if w not in STOPWORDS and w not in out:
            out.append(w)
        if len(out) >= limit:
            break
    return out


def _brand(facts: dict, domain: str) -> str:
    og = facts.get("og", {})
    for k in ("og:site_name", "og:title"):
        v = _clean(og.get(k, ""), 60)
        if v:
            return v
    return domain


def _city(facts: dict) -> str:
    """Город находим только в явном виде («в Москве», «город N») — не выдумываем."""
    blob = " ".join([facts.get("current_title", ""), facts.get("current_description", ""),
                     " ".join(facts.get("h1", [])), str(facts.get("og", {}).get("og:title", ""))])
    m = re.search(r"[вг]ороде?\s+([А-ЯЁ][а-яё-]{2,})", blob)
    return m.group(1) if m else ""


def local_jsonld(facts: dict) -> str:
    """Минимальная честная разметка Organization + WebSite из домена и og-данных."""
    domain = urlparse(facts.get("final_url") or "").netloc or facts.get("final_url", "")
    name = _brand(facts, domain.replace("www.", ""))
    graph = [
        {"@type": "Organization", "name": name, "url": facts.get("final_url") or "https://" + domain},
        {"@type": "WebSite", "name": name, "url": facts.get("final_url") or "https://" + domain},
    ]
    city = _city(facts)
    if city:
        graph[0]["address"] = {"@type": "PostalAddress", "addressLocality": city}
    data = {"@context": "https://schema.org", "@graph": graph}
    return json.dumps(data, ensure_ascii=False, indent=1)


def build_local(report: dict) -> dict:
    """Правило-генерация без LLM: помечена source=local, это заготовки."""
    facts = build_facts(report)
    op = report.get("onpage", {})
    domain = urlparse(facts["final_url"]).netloc.replace("www.", "")
    brand = _brand(facts, domain)
    theme = _clean(facts["h1"][0] if facts["h1"] else facts["current_title"], 50) or domain
    city = _city(facts)
    where = " в " + city if city else ""
    kw = _keywords(facts)

    variants = [
        {"title": _clamp(f"{theme}{where} — {brand}", TITLE_RANGE[1]),
         "description": _clamp(f"{theme}{where}: подробная информация, условия и контакты на {domain}. "
                               f"Смотрите детали и выбирайте.", DESC_RANGE[1])},
        {"title": _clamp(f"{brand}{where} — {theme}", TITLE_RANGE[1]),
         "description": _clamp(f"Что вы найдёте на {domain}: {theme.lower()}. "
                               f"Актуальные данные и следующий шаг для задачи.", DESC_RANGE[1])},
        {"title": _clamp(f"{theme}: {brand}{where}", TITLE_RANGE[1]),
         "description": _clamp(f"{theme}{where} — вся информация на одной странице {domain}. "
                               f"Проверьте условия и действуйте.", DESC_RANGE[1])},
    ]

    # alt из имён файлов: img/products/catalog-1.jpg → «Catalog 1»
    alts = []
    for src in facts["images_without_alt"]:
        base = re.split(r"[?#]", src.split("/")[-1] or "")[0]
        base = re.sub(r"\.\w{2,5}$", "", base)
        words = [w for w in re.split(r"[-_.\s]+", base) if w and not w.isdigit()]
        alt = _clean(" ".join(w.capitalize() for w in words[:6]), 60) or theme
        alts.append({"src": src, "alt": alt})

    clusters = []
    intents_cycle = ["коммерческий", "информационный", "транзакционный",
                     "коммерческий", "информационный"]
    modifiers = ["", " купить", " цена", " что это", " отзывы"]
    for i, w in enumerate(kw[:5]):
        clusters.append({
            "name": f"Запросы вокруг «{w}»",
            "intent": intents_cycle[i],
            "queries": [f"{w}{modifiers[j % len(modifiers)]}".strip() for j in range(5)],
        })

    # тонкая страница (мало слов в фактах): добираем кластеры интент-шаблонами
    # вокруг темы и бренда — это заготовки, помечены source=local
    def _pad(name, intent, qs):
        return {"name": name, "intent": intent, "queries": [_clean(q, 80) for q in qs]}
    pad = [
        _pad(f"Транзакционные вокруг «{theme}»", "транзакционный",
             [f"{theme} купить", f"{theme} цена", f"{theme} заказать",
              f"{theme} стоимость", f"{theme} доставка"]),
        _pad(f"Информационные вокруг «{theme}»", "информационный",
             [f"что такое {theme}", f"как выбрать {theme}", f"{theme} отзывы",
              f"{theme} сравнение", f"{theme} инструкция"]),
        _pad(f"Брендовые запросы «{brand}»", "навигационный",
             [brand, f"{brand} сайт", f"{brand} отзывы",
              f"{brand} контакты", f"{brand} каталог"]),
        _pad("Локальные запросы", "локальный",
             [f"{theme} {city}".strip() if city else f"{theme} рядом с домом",
              f"{brand} {city}".strip() if city else f"{brand} адрес",
              f"{theme} адрес" + (f" {city}" if city else ""),
              f"{theme} режим работы",
              f"{brand} на карте"]),
    ]
    clusters += pad
    clusters = clusters[:5]

    return {
        "before": {"title": _clean(op.get("title"), 200),
                   "description": _clean(op.get("description"), 300),
                   "h1": facts["h1"][:1]},
        "variants": variants, "alts": alts,
        "jsonld": local_jsonld(facts), "clusters": clusters,
        "rationale": "Локальный генератор без LLM-ключа: шаблоны из фактов страницы — "
                     "база для ручной доработки. Добавьте GROQ_API_KEY, чтобы получить "
                     "сформулированные редактором варианты.",
        "source": "local", "model": "rule-based",
    }


# ══════════════════════════════════════════════════════════════════════════════
# 6. ТОЧКА ВХОДА: report аудита → блок "ai" для отчёта и UI
# ══════════════════════════════════════════════════════════════════════════════
async def improve(report: dict) -> dict:
    """Пробуем LLM (Groq → OpenAI), при любой неудаче — локальный генератор."""
    facts = build_facts(report)
    for name, base, model, key in PROVIDERS:
        if not key:
            continue
        try:
            raw = await _chat(base, key, model, build_user_prompt(facts))
            data = extract_json(raw)
            validated = _validate(data, facts)
            if len(validated["variants"]) < 1:          # модель отдала мусор
                raise ValueError("нет валидных вариантов в ответе")
            validated["before"] = build_local(report)["before"]
            validated["source"], validated["model"] = name, model
            return validated
        except Exception:
            continue                                     # к следующему провайдеру
    return build_local(report)


def provider_name() -> str:
    """Имя активного провайдера для /api/health (без сетевых вызовов)."""
    for name, _b, _m, key in PROVIDERS:
        if key:
            return name
    return "local"

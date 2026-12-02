# -*- coding: utf-8 -*-
"""
semantic_engine.py — живая семантика: поисковые подсказки Яндекса (этап Q).

Источник — публичный сервис подсказок Яндекса, тот же, что отвечает в
поисковой строке yandex.ru:
  GET https://yandex.ru/suggest/suggest-ya.cgi?part=<запрос>&v=4[&lr=<регион>]
Ответ: ["запрос", ["подсказка", …], {"r":…, "continue":…}].
Ключей не требует; параметр lr — числовой id региона Яндекса
(213 — Москва, 2 — Санкт-Петербург, 54 — Екатеринбург, 66 — Новосибирск).

Сбор двухуровневый: подсказки по seed → по каждой подсказке ещё раз.
Дальше — оффлайн-разбор: дедупликация, интент по маркерным словам
(коммерческий / информационный / сравнение / локальный / общий) и жадная
группировка по общим значимым токенам (до 5 кластеров + «разное»).

Wordstat API (частотности) требует регистрации приложения и OAuth —
здесь не используется: подсказки Яндекса сами по себе живые данные,
отсортированные Яндексом по популярности.
"""

import asyncio
import re
from collections import Counter

import httpx

SUGGEST_API = "https://yandex.ru/suggest/suggest-ya.cgi"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

MAX_SEED = 80          # длина seed-запроса
MAX_DEPTH2 = 25        # сколько подсказок первого уровня раскрываем дальше
MAX_HINTS = 100        # общий лимит собранного (лимит тарифа — в main.py)
CONCURRENCY = 5        # одновременных запросов к подсказкам

INTENT_MARKERS = [
    ("коммерческий", ("купить", "цена", "цены", "заказать", "стоимость", "прайс",
                      "недорого", "дешево", "дешёв", "с доставкой", "магазин",
                      "каталог", "продажа", "аренда", "услуг")),
    ("сравнение/выбор", ("лучший", "лучшие", "лучше", "рейтинг", "топ", "обзор",
                         "сравнение", "сравнить", "выбрать", "какой ", "или ")),
    ("локальный", ("москва", "москве", "спб", "питер", "санкт", "екатеринбург",
                   "новосибирск", "казань", "рядом", "на карте", "адрес")),
    ("информационный", ("как", "что ", "почему", "зачем", "сколько", "инструкция",
                        "отзывы", "своими руками", "урок", "пример", "видео",
                        "фото", "схема", "расчет", "расчёт")),
]


def intent_of(query: str) -> str:
    """Интент подсказки по маркерным словам — первый совпавший."""
    q = query.lower()
    for intent, markers in INTENT_MARKERS:
        if any(m in q for m in markers):
            return intent
    return "общий"


def _tokens(q: str) -> set:
    return set(re.findall(r"[а-яёa-z]{3,}", q.lower()))


def cluster(hints: list[str], seed: str = "", limit: int = 5) -> list:
    """Группировка по отличительным токенам (слова seed не считаются — иначе
    всё свалится в одну группу вокруг него). Максимум `limit` самых крупных
    групп + «разное». Название группы — её общий значимый токен."""
    seed_t = _tokens(seed)
    stop = {"для", "как", "что", "или", "и", "на", "с", "по", "от", "в", "под",
            "своими", "руками", "все", "обо", "чем", "у", "до", "это"}
    buckets: dict[str, list] = {}
    misc: list[str] = []
    for h in sorted((x for x in hints if x.strip()), key=len):
        t = {w for w in _tokens(h) - seed_t if w not in stop}
        if not t:
            misc.append(h)
            continue
        key = next((k for k in buckets if k in t), None)
        if key:
            buckets[key].append(h)
        else:
            buckets[sorted(t)[0]] = [h]          # детерминированный выбор группы
    groups = sorted(buckets.items(), key=lambda kv: -len(kv[1]))
    out = []
    for tok, items in groups[:limit]:
        intents = Counter(intent_of(x) for x in items)
        out.append({"name": tok,
                    "intent": intents.most_common(1)[0][0],
                    "queries": sorted(set(items), key=len)})
    rest = [h for _, v in groups[limit:] for h in v] + misc
    if rest:
        intents = Counter(intent_of(x) for x in rest)
        out.append({"name": "разное", "intent": intents.most_common(1)[0][0],
                    "queries": sorted(set(rest), key=len)})
    return out


async def _suggest(cli: httpx.AsyncClient, query: str, lr: int | None) -> list:
    """Один запрос к подсказкам Яндекса; ошибка сети → пусто, не исключение."""
    params = {"part": query, "v": "4"}
    if lr:
        params["lr"] = str(int(lr))
    try:
        r = await cli.get(SUGGEST_API, params=params,
                          headers={"User-Agent": UA}, timeout=15)
        if r.status_code != 200:
            return []
        d = r.json()
    except Exception:
        return []
    if not isinstance(d, list) or len(d) < 2 or not isinstance(d[1], list):
        return []
    return [h.strip() for h in d[1] if isinstance(h, str) and h.strip()]


async def collect(seed: str, lr: int | None = None) -> dict:
    """Собрать подсказки по seed (2 уровня) → кластеры. Всё живое, от Яндекса."""
    seed = (seed or "").strip().lower()
    if len(seed) < 2 or len(seed) > MAX_SEED:
        raise ValueError(f"Seed-запрос должен быть от 2 до {MAX_SEED} символов.")
    async with httpx.AsyncClient(follow_redirects=True) as cli:
        first = await _suggest(cli, seed, lr)
        if not first:
            raise ValueError("Яндекс не вернул подсказки — проверьте запрос или попробуйте позже.")
        sem = asyncio.Semaphore(CONCURRENCY)
        seen = {seed}
        all_hints: list[str] = []

        async def expand(q: str):
            async with sem:
                return await _suggest(cli, q, lr)

        second = await asyncio.gather(*(expand(q) for q in first[:MAX_DEPTH2]))
        for level in (first, *second):
            for h in level:
                if h.lower() not in seen:
                    seen.add(h.lower())
                    all_hints.append(h)
                if len(all_hints) >= MAX_HINTS:
                    break
            if len(all_hints) >= MAX_HINTS:
                break
    return {"seed": seed, "lr": lr or 0, "total": len(all_hints),
            "first_level": len(first), "clusters": cluster(all_hints, seed),
            "all": all_hints[:MAX_HINTS]}

# -*- coding: utf-8 -*-
"""
tariffs.py — единый источник тарифов «SEO-Автопилот» (этапы D–F).

Импортируется и auth_engine (лимиты), и billing_engine (цены) — поэтому живёт
отдельным файлом, чтобы не было кольцевого импорта.

Оплата: разовый платёж за 30 дней тарифа (checkout-сессия); с этапа E Stripe
умеет и рекуррент — если в keys.env заданы STRIPE_PRICE_* (Price с recurring-
интервалом), списание ежемесячное. По истечении срока пользователь честно
возвращается на лимиты Free.

limit — сайты под мониторингом; crawl_pages — страницы за один полный обход
(этап F): краулер не «сосканит» чужой сайт целиком, лимит виден в отчёте.
"""

TARIFFS = {
    "free":   {"limit": 1,  "crawl_pages": 5,  "rub": 0,     "usd": 0,
               "name": "Free — 1 сайт, обход 5 страниц"},
    "pro":    {"limit": 5,  "crawl_pages": 15, "rub": 4900,  "usd": 49,
               "name": "Pro — 5 сайтов, обход 15 страниц"},
    "agency": {"limit": 20, "crawl_pages": 50, "rub": 14900, "usd": 149,
               "name": "Agency — 20 сайтов, обход 50 страниц"},
}
PERIOD_DAYS = 30          # срок оплаченного тарифа

def limit_for(tariff: str) -> int:
    return TARIFFS.get(tariff, TARIFFS["free"])["limit"]

def crawl_pages_for(tariff: str) -> int:
    return TARIFFS.get(tariff, TARIFFS["free"])["crawl_pages"]

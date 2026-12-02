# -*- coding: utf-8 -*-
"""
tariffs.py — единый источник тарифов «SEO-Автопилот».

Импортируется и auth_engine (лимиты), и billing_engine (цены) — поэтому живёт
отдельным файлом, чтобы не было кольцевого импорта.

limit — сайты под мониторингом; crawl_pages — страницы за один полный обход;
positions — запросов в ежедневном съёме позиций; rub/usd — цена за 30 дней.

Периоды оплаты: 1, 3, 6 или 12 месяцев со скидкой за длинный период
(PERIOD_DISCOUNTS, % от суммы). 12 месяцев = 365 дней.
"""

TARIFFS = {
    "free":   {"limit": 1,  "crawl_pages": 5,  "positions": 10,  "rub": 0,     "usd": 0,
               "name": "Free — 1 сайт, обход 5 страниц"},
    "pro":    {"limit": 5,  "crawl_pages": 15, "positions": 100, "rub": 4900,  "usd": 49,
               "name": "Pro — 5 сайтов, обход 15 страниц"},
    "agency": {"limit": 20, "crawl_pages": 50, "positions": 500, "rub": 14900, "usd": 149,
               "name": "Agency — 20 сайтов, обход 50 страниц"},
}
PERIOD_DAYS = 30          # срок оплаченного месяца
PERIOD_DISCOUNTS = {1: 0, 3: 5, 6: 10, 12: 20}     # месяцев → скидка, %


def limit_for(tariff: str) -> int:
    return TARIFFS.get(tariff, TARIFFS["free"])["limit"]


def crawl_pages_for(tariff: str) -> int:
    return TARIFFS.get(tariff, TARIFFS["free"])["crawl_pages"]


def positions_for(tariff: str) -> int:
    return TARIFFS.get(tariff, TARIFFS["free"])["positions"]


def check_months(months: int) -> int:
    if months not in PERIOD_DISCOUNTS:
        raise ValueError("Период оплаты — 1, 3, 6 или 12 месяцев.")
    return months


def price_rub(tariff: str, months: int = 1) -> int:
    """Цена за период со скидкой, целые рубли."""
    t = TARIFFS.get(tariff)
    if not t or tariff == "free":
        raise ValueError(f"Тариф «{tariff}» не продаётся.")
    months = check_months(months)
    return round(t["rub"] * months * (100 - PERIOD_DISCOUNTS[months]) / 100)


def days_for(months: int) -> int:
    return 365 if months == 12 else PERIOD_DAYS * check_months(months)


def public_prices() -> dict:
    """Для витрины и кабинета: цены всех платных тарифов по периодам."""
    return {tid: {"name": t["name"], "limit": t["limit"], "crawl_pages": t["crawl_pages"],
                  "positions": t["positions"],
                  "periods": {m: {"rub": price_rub(tid, m), "discount": d, "days": days_for(m)}
                              for m, d in PERIOD_DISCOUNTS.items()}}
            for tid, t in TARIFFS.items() if tid != "free"}

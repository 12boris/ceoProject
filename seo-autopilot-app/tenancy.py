# -*- coding: utf-8 -*-
"""
tenancy.py — кто какие данные видит (мультиарендность агентств).

Роли:
  • admin (admin@local) — владелец платформы: видит всё;
  • агентство — клиент на тарифе Agency без «своего агентства»: заводит
    кабинеты своих клиентов (managed), видит их сайты, ставит свой бренд,
    вебхуки и т. д.; лимит сайтов — общий на агентство и его клиентов;
  • клиент агентства (managed, users.agency = email агентства) — видит
    только свои сайты, тариф и бренд — агентства, не платит сам;
  • самостоятельный клиент — видит только своё и платит сам.

Сайты мониторинга хранят owner = email владельца ('' — сайт платформы,
виден только админу).
"""

import auth_engine
import tariffs

MAX_CLIENTS_PER_AGENCY = 50


def is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


def can_manage_clients(user: dict) -> bool:
    """Заводить кабинеты клиентов: админ или агентство на активном тарифе Agency."""
    return is_admin(user) or bool(user.get("is_agency"))


def clients_of(agency_email: str) -> list:
    con = auth_engine._conn()
    rows = con.execute("SELECT email FROM users WHERE agency=?",
                       (auth_engine._norm(agency_email),)).fetchall()
    con.close()
    return [r["email"] for r in rows]


def owners_for(user: dict) -> set | None:
    """Чьи сайты видит пользователь: None — все (админ), иначе набор email."""
    if is_admin(user):
        return None
    me = user["email"]
    if user.get("agency"):
        return {me}
    return {me, *clients_of(me)}


def pool_for(user: dict) -> tuple[set, int]:
    """Общий пул лимита: агентство + все его клиенты → (email-ы, лимит сайтов)."""
    head = user.get("agency") or user["email"]
    pool = {head, *clients_of(head)}
    return pool, tariffs.limit_for(auth_engine.active_tariff(user))


def may_see_owner(user: dict, owner: str) -> bool:
    owners = owners_for(user)
    return owners is None or (bool(owner) and owner in owners)


def manages(user: dict, client_email: str) -> bool:
    """Может ли пользователь управлять кабинетом client_email."""
    if is_admin(user):
        return True
    row = auth_engine.user_row(client_email)
    return bool(row and row.get("agency") == user["email"])


def brand_prefix(user: dict) -> str:
    """Ключи бренда в settings: '' — бренд платформы, иначе бренд агентства."""
    if is_admin(user):
        return ""
    if user.get("agency"):
        return f"brand:{user['agency']}:"
    if user.get("is_agency"):
        return f"brand:{user['email']}:"
    return ""


def agency_of(owner_email: str) -> str:
    """Email агентства, которому принадлежит сайт владельца ('' — нет)."""
    if not owner_email:
        return ""
    row = auth_engine.user_row(owner_email)
    if not row:
        return ""
    return row.get("agency") or owner_email

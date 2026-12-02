# -*- coding: utf-8 -*-
"""Этап 2: деньги и закон."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import auth_engine
import billing_engine
import invoice_engine
import tariffs
from conftest import make_client_user

SELLER = {"SELLER_NAME": "ИП Иванов Иван Иванович", "SELLER_INN": "500100732259",
          "SELLER_ADDRESS": "г. Москва, ул. Примерная, д. 1", "SELLER_BANK": "АО «Банк»",
          "SELLER_BIK": "044525000", "SELLER_ACCOUNT": "40802810000000000001",
          "SELLER_CORR": "30101810000000000000", "SELLER_EMAIL": "pay@example.com"}


@pytest.fixture
def seller(monkeypatch):
    for k, v in SELLER.items():
        monkeypatch.setenv(k, v)


@pytest.fixture
def yk(monkeypatch):
    """ЮKassa с поддельным API: запоминаем запросы, отвечаем как настоящий сервис."""
    monkeypatch.setenv("YOOKASSA_SHOP_ID", "shop")
    monkeypatch.setenv("YOOKASSA_SECRET_KEY", "secret")
    state = {"requests": [], "status": "succeeded", "saved": True}
    real = httpx.AsyncClient

    def handler(req: httpx.Request):
        import json
        body = json.loads(req.content or b"{}") if req.method == "POST" else {}
        state["requests"].append((req.method, str(req.url), body))
        pm = {"id": "pm-1", "type": "bank_card", "saved": state["saved"], "title": "Bank card *4444"}
        if req.method == "POST":
            pid = f"yk-{len(state['requests'])}"
            st = state["status"] if "payment_method_id" in body else "pending"
            return httpx.Response(200, json={"id": pid, "status": st, "payment_method": pm,
                                             "confirmation": {"confirmation_url": "https://yoomoney.ru/pay"}})
        return httpx.Response(200, json={"id": str(req.url).rsplit("/", 1)[1],
                                         "status": state["status"], "payment_method": pm})

    def mk(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)
    monkeypatch.setattr(billing_engine.httpx, "AsyncClient", mk)
    return state


# ── цены и периоды ───────────────────────────────────────────────────────────
def test_prices_with_discounts():
    assert tariffs.price_rub("pro", 1) == 4900
    assert tariffs.price_rub("pro", 12) == round(4900 * 12 * 0.8)
    assert tariffs.days_for(12) == 365 and tariffs.days_for(3) == 90
    with pytest.raises(ValueError):
        tariffs.price_rub("pro", 2)


# ── ЮKassa: чек, возврат в кабинет, период ──────────────────────────────────
def test_yookassa_checkout_has_receipt_and_dashboard_return(app, yk):
    c = make_client_user(app, "buyer@example.com", "password-b1")
    r = c.post("/api/billing/checkout", json={"tariff": "pro", "months": 3})
    assert r.status_code == 200, r.text
    _, url, body = yk["requests"][0]
    assert body["amount"]["value"] == f"{tariffs.price_rub('pro', 3)}.00"
    assert body["receipt"]["customer"]["email"] == "buyer@example.com"
    item = body["receipt"]["items"][0]
    assert item["vat_code"] == 1 and item["payment_subject"] == "service"
    assert "/dashboard?paid=1" in body["confirmation"]["return_url"]
    assert "save_payment_method" not in body            # автоплатёж выключен по умолчанию
    ref = r.json()["ref"]
    d = c.get("/api/billing/confirm", params={"ref": ref}).json()
    assert d["ok"] and d["tariff"] == "pro"
    me = c.get("/api/auth/me").json()
    left = datetime.fromisoformat(me["paid_until"]).replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
    assert 88 <= left.days <= 90


def test_receipt_can_be_disabled(app, yk, monkeypatch):
    monkeypatch.setenv("YOOKASSA_RECEIPT", "0")
    c = make_client_user(app)
    c.post("/api/billing/checkout", json={"tariff": "pro"})
    assert "receipt" not in yk["requests"][0][2]


# ── автоплатежи ──────────────────────────────────────────────────────────────
def test_autopay_full_cycle(app, yk, monkeypatch):
    monkeypatch.setenv("YOOKASSA_AUTOPAY", "1")
    c = make_client_user(app, "auto@example.com", "password-a1")
    r = c.post("/api/billing/checkout", json={"tariff": "pro", "autopay": True})
    assert yk["requests"][0][2]["save_payment_method"] is True
    c.get("/api/billing/confirm", params={"ref": r.json()["ref"]})
    st = c.get("/api/billing/status").json()["autopay"]
    assert st["on"] and "4444" in st["method"]

    # не пора — ничего не списываем
    assert asyncio.run(billing_engine.autopay_sweep()) == []
    # до конца срока меньше суток — списываем один раз
    soon = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat(timespec="seconds")
    auth_engine.update_user("auto@example.com", paid_until=soon)
    res = asyncio.run(billing_engine.autopay_sweep())
    assert res and res[0]["paid"] is True
    charge = yk["requests"][-1][2]
    assert charge["payment_method_id"] == "pm-1" and "receipt" in charge
    me = c.get("/api/auth/me").json()
    assert me["paid_until"] > soon
    # повторный свип в тот же день — без повторного списания
    n = len(yk["requests"])
    assert asyncio.run(billing_engine.autopay_sweep()) == []
    assert len(yk["requests"]) == n

    # клиент отключает автопродление
    assert c.post("/api/billing/autopay", json={"on": False}).status_code == 200
    assert not c.get("/api/billing/status").json()["autopay"]["on"]


def test_autopay_disabled_after_three_failures(app, yk, monkeypatch):
    monkeypatch.setenv("YOOKASSA_AUTOPAY", "1")
    make_client_user(app, "fail@example.com", "password-f1", "pro")
    auth_engine.update_user("fail@example.com", autopay_method="pm-x", autopay_title="карта")
    yk["status"] = "canceled"
    for day in range(3):
        soon = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat(timespec="seconds")
        auth_engine.update_user("fail@example.com", paid_until=soon, autopay_last="")
        asyncio.run(billing_engine.autopay_sweep())
    assert not billing_engine.autopay_state("fail@example.com")["on"]


# ── счета юрлицам ────────────────────────────────────────────────────────────
def test_invoice_disabled_without_requisites(app):
    c = make_client_user(app)
    r = c.post("/api/billing/invoice", json={"tariff": "pro", "company": "ООО Ромашка",
                                             "inn": "7707083893"})
    assert r.status_code == 400 and "реквизиты" in r.json()["detail"]


def test_invoice_flow(app, admin, seller):
    c = make_client_user(app, "corp@example.com", "password-c1")
    bad = c.post("/api/billing/invoice", json={"tariff": "pro", "company": "ООО Ромашка",
                                               "inn": "7707083894"})
    assert bad.status_code == 400 and "ИНН" in bad.json()["detail"]
    r = c.post("/api/billing/invoice", json={"tariff": "agency", "months": 12,
                                             "company": "ООО «Ромашка»", "inn": "7707083893",
                                             "kpp": "770701001"})
    assert r.status_code == 200, r.text
    inv = r.json()["invoice"]
    assert inv["number"].endswith("-0001") and inv["amount"] == tariffs.price_rub("agency", 12)
    pdf = c.get(f"/api/billing/invoice/{inv['id']}.pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert c.get(f"/api/billing/invoice/{inv['id']}/act.pdf").status_code == 400   # до оплаты
    # чужой клиент счёт не видит
    other = make_client_user(app, "x@example.com", "password-x1")
    assert other.get(f"/api/billing/invoice/{inv['id']}.pdf").status_code == 404
    # клиент сам себя оплатить не может
    assert c.post("/api/billing/invoice/mark_paid", json={"id": inv["id"]}).status_code == 403
    assert admin.post("/api/billing/invoice/mark_paid", json={"id": inv["id"]}).status_code == 200
    assert admin.post("/api/billing/invoice/mark_paid", json={"id": inv["id"]}).status_code == 400
    me = c.get("/api/auth/me").json()
    assert me["active_tariff"] == "agency"
    assert c.get(f"/api/billing/invoice/{inv['id']}/act.pdf").content[:4] == b"%PDF"
    hist = c.get("/api/billing/history").json()
    assert hist["invoices"][0]["status"] == "paid"


def test_rubles_in_words():
    assert invoice_engine.rubles_in_words(14900) == "Четырнадцать тысяч девятьсот рублей 00 копеек"
    assert invoice_engine.rubles_in_words(141120).startswith("Сто сорок одна тысяча")


# ── юридические страницы и данные пользователя ───────────────────────────────
def test_legal_pages(client, seller):
    for doc in ("offer", "privacy", "cookies", "requisites"):
        r = client.get(f"/legal/{doc}")
        assert r.status_code == 200 and "<h1>" in r.text, doc
    assert "500100732259" in client.get("/legal/requisites").text
    offer = client.get("/legal/offer").text
    assert "{{" not in offer and "4 900" in offer
    assert client.get("/legal/nope").status_code == 404
    assert client.get("/static/site.js").status_code == 200


def test_account_export_and_delete(app, site):
    c = make_client_user(app, "gone@example.com", "password-g1")
    c.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24})
    data = c.get("/api/account/export").json()
    assert data["account"]["email"] == "gone@example.com"
    assert "pw" not in data["account"] and len(data["monitor_sites"]) == 1
    assert c.post("/api/account/delete", json={"password": "wrong-pass"}).status_code == 401
    assert c.post("/api/account/delete", json={"password": "password-g1"}).status_code == 200
    assert c.get("/api/auth/me").status_code == 401
    assert not auth_engine.user_exists("gone@example.com")
    import monitor_engine
    assert monitor_engine.owned_count("gone@example.com") == 0

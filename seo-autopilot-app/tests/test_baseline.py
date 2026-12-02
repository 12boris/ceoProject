# -*- coding: utf-8 -*-
"""Страховочные тесты: текущее поведение, которое правки не должны сломать."""
import auth_engine
from conftest import ADMIN, login, make_client_user


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_login_ok_and_me(client):
    login(client, *ADMIN)
    me = client.get("/api/auth/me").json()
    assert me["email"] == "admin@local" and me["role"] == "admin"


def test_login_wrong_password(client):
    r = client.post("/api/auth/login", json={"email": "admin@local", "password": "nope-nope"})
    assert r.status_code == 401


def test_protected_requires_login(client):
    assert client.get("/api/monitor").status_code == 401
    assert client.get("/api/users").status_code == 401


def test_client_cannot_use_admin_endpoints(app):
    c = make_client_user(app)
    assert c.get("/api/users").status_code == 403
    assert c.get("/api/webhooks").status_code == 403


def test_2fa_flow(client):
    login(client, *ADMIN)
    setup = client.get("/api/auth/2fa/setup").json()
    code = auth_engine.totp_code(setup["secret"])
    r = client.post("/api/auth/2fa/enable", json={"code": code})
    assert r.status_code == 200 and len(r.json()["recovery"]) == 8
    client.post("/api/auth/logout")
    r = client.post("/api/auth/login", json={"email": ADMIN[0], "password": ADMIN[1]})
    assert r.json().get("need_2fa")
    tmp = r.json()["tmp"]
    assert client.post("/api/auth/login/2fa", json={"tmp": tmp, "code": "000000"}).status_code == 401
    r = client.post("/api/auth/login/2fa",
                    json={"tmp": tmp, "code": auth_engine.totp_code(setup["secret"])})
    assert r.status_code == 200


def test_password_change(client):
    login(client, *ADMIN)
    r = client.post("/api/auth/password", json={"old": ADMIN[1], "new": "new-admin-pass"})
    assert r.status_code == 200
    client.post("/api/auth/logout")
    login(client, "admin@local", "new-admin-pass")


def test_audit_local_site(admin, site):
    r = admin.get("/api/audit", params={"url": site + "/"})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert 0 <= rep["score"] <= 100
    assert rep["onpage"]["title"].startswith("Тестовый магазин")
    assert any("/missing" in d.get("url", "") for d in rep["dead_links"])


def test_monitor_add_and_tariff_limit(app, site):
    c = make_client_user(app)
    r = c.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24})
    assert r.status_code == 200, r.text
    assert len(r.json()["sites"]) == 1
    r = c.post("/api/monitor/add", json={"url": site + "/about", "interval_h": 24})
    assert r.status_code == 402                       # Free = 1 сайт


def test_client_sees_only_own_sites(app, site, admin):
    a = make_client_user(app, "a@example.com", "password-a1", "pro")
    b = make_client_user(app, "b@example.com", "password-b1", "pro")
    sid = a.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24}).json()["added"]
    assert b.get("/api/monitor").json()["sites"] == []
    assert b.post("/api/monitor/check", json={"id": sid}).status_code == 403
    assert b.post("/api/monitor/remove", json={"id": sid}).status_code == 403
    assert len(admin.get("/api/monitor").json()["sites"]) == 1


def test_crawl_local_site(admin, site):
    r = admin.get("/api/crawl", params={"url": site + "/", "pages": 5})
    assert r.status_code == 200, r.text
    assert r.json()["summary"]["pages"] >= 2


def test_pdf_from_report(admin, site):
    rep = admin.get("/api/audit", params={"url": site + "/"}).json()
    r = admin.post("/api/pdf", json={"report": rep, "brand": {"name": "Агентство"}})
    assert r.status_code == 200 and r.content[:4] == b"%PDF"


def test_billing_without_keys_is_honest(app):
    c = make_client_user(app)
    r = c.post("/api/billing/checkout", json={"tariff": "pro"})
    assert r.status_code == 400

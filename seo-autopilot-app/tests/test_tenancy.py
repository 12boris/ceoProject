# -*- coding: utf-8 -*-
"""Этап 4: мультиарендность агентств."""
import asyncio

import auth_engine
import monitor_engine
import webhook_engine
from conftest import make_client_user


def _agency(app, email="ag@example.com"):
    return make_client_user(app, email, "agency-pass-1", "agency")


def test_agency_creates_managed_clients(app, admin):
    ag = _agency(app)
    me = ag.get("/api/auth/me").json()
    assert me["is_agency"] and not me["managed"]
    r = ag.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1", "tariff": "agency"})
    assert r.status_code == 200, r.text
    row = auth_engine.user_row("c1@example.com")
    assert row["agency"] == "ag@example.com" and row["tariff"] == "free"   # тариф агентство не раздаёт
    users = ag.get("/api/users").json()["users"]
    assert [u["email"] for u in users] == ["c1@example.com"]                  # только свои клиенты
    assert len(admin.get("/api/users").json()["users"]) >= 3


def test_pro_client_cannot_manage(app):
    pro = make_client_user(app, "pro@example.com", "pro-pass-1", "pro")
    assert pro.post("/api/users", json={"email": "x@example.com", "password": "x-pass-123"}).status_code == 403
    assert pro.get("/api/webhooks").status_code == 403


def test_managed_client_lives_on_agency_tariff(app, site):
    ag = _agency(app)
    ag.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1"})
    from fastapi.testclient import TestClient
    from conftest import login
    c1 = TestClient(app)
    login(c1, "c1@example.com", "client-pass-1")
    me = c1.get("/api/auth/me").json()
    assert me["managed"] and me["active_tariff"] == "agency" and me["limit"] == 20
    assert c1.post("/api/billing/checkout", json={"tariff": "pro"}).status_code == 400
    sid = c1.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24}).json()["added"]
    # агентство видит сайт клиента, клиент — только свой
    assert [s["id"] for s in ag.get("/api/monitor").json()["sites"]] == [sid]
    assert ag.post("/api/monitor/check", json={"id": sid}).status_code == 200


def test_agency_isolation(app, site):
    a1, a2 = _agency(app, "a1@example.com"), _agency(app, "a2@example.com")
    a1.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1"})
    sid = a1.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24}).json()["added"]
    assert a2.get("/api/monitor").json()["sites"] == []
    assert a2.post("/api/monitor/check", json={"id": sid}).status_code == 403
    assert a2.get("/api/users").json()["users"] == []
    assert a2.post("/api/users/setpw", json={"email": "c1@example.com", "password": "hacked-pass"}).status_code == 404
    assert a2.post("/api/users/remove", json={"email": "c1@example.com"}).status_code == 404
    assert a2.post("/api/users/assign", json={"email": "", "site_id": sid}).status_code == 403


def test_agency_pool_limit(app, site, monkeypatch):
    import tariffs
    monkeypatch.setitem(tariffs.TARIFFS["agency"], "limit", 2)
    ag = _agency(app)
    ag.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1"})
    from fastapi.testclient import TestClient
    from conftest import login
    c1 = TestClient(app)
    login(c1, "c1@example.com", "client-pass-1")
    assert ag.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24}).status_code == 200
    assert c1.post("/api/monitor/add", json={"url": site + "/about", "interval_h": 24}).status_code == 200
    r = ag.post("/api/monitor/add", json={"url": site + "/x", "interval_h": 24})
    assert r.status_code == 402                                   # общий лимит 2 исчерпан


def test_assign_and_remove_client_returns_sites(app, site):
    ag = _agency(app)
    ag.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1"})
    sid = ag.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24}).json()["added"]
    assert ag.post("/api/users/assign", json={"email": "c1@example.com", "site_id": sid}).status_code == 200
    assert monitor_engine.get_site(sid)["owner"] == "c1@example.com"
    assert ag.post("/api/users/remove", json={"email": "c1@example.com"}).status_code == 200
    assert monitor_engine.get_site(sid)["owner"] == "ag@example.com"   # сайт вернулся агентству


def test_brand_per_agency(app, admin):
    admin.post("/api/brand", json={"name": "Платформа", "domain": "", "color": ""})
    ag = _agency(app)
    assert ag.post("/api/brand", json={"name": "Студия Альфа", "domain": "alfa.ru",
                                       "color": "#112233"}).status_code == 200
    ag.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1"})
    from fastapi.testclient import TestClient
    from conftest import login
    c1 = TestClient(app)
    login(c1, "c1@example.com", "client-pass-1")
    assert c1.get("/api/brand").json()["name"] == "Студия Альфа"
    assert admin.get("/api/brand").json()["name"] == "Платформа"
    solo = make_client_user(app, "solo@example.com", "solo-pass-1")
    assert solo.get("/api/brand").json()["name"] == "Платформа"
    assert solo.post("/api/brand", json={"name": "x"}).status_code == 403
    assert ag.post("/api/brand", json={"name": "x", "color": "red"}).status_code == 400


def test_webhooks_per_agency(app, admin, monkeypatch):
    ag = _agency(app)
    monkeypatch.setattr("netguard.check_url", lambda u: asyncio.sleep(0))
    assert ag.post("/api/webhooks/add", json={"url": "https://hooks.agency.example/x"}).status_code == 200
    assert admin.post("/api/webhooks/add", json={"url": "https://hooks.platform.example/x"}).status_code == 200
    assert [h["url"] for h in ag.get("/api/webhooks").json()["hooks"]] == ["https://hooks.agency.example/x"]
    hid = admin.get("/api/webhooks").json()["hooks"][0]["id"]
    assert ag.post("/api/webhooks/delete", json={"id": hid}).status_code == 404
    sent = []

    class FakeResp:
        status_code = 200

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, **k):
            sent.append(url)
            return FakeResp()
    monkeypatch.setattr(webhook_engine.netguard, "client", FakeClient)
    make_client_user(app, "solo@example.com", "solo-pass-1")
    asyncio.run(webhook_engine.dispatch({"kind": "alert"}, site_agency="solo@example.com"))
    assert sent == ["https://hooks.platform.example/x"]           # чужой сайт агентству не уходит
    sent.clear()
    asyncio.run(webhook_engine.dispatch({"kind": "alert"}, site_agency="ag@example.com"))
    assert sorted(sent) == ["https://hooks.agency.example/x", "https://hooks.platform.example/x"]


def test_ws_agency_sees_clients_events(app):
    import ws_engine
    _agency(app)
    auth_engine.create_user("c1@example.com", "client-pass-1")
    auth_engine.update_user("c1@example.com", agency="ag@example.com")
    got = []

    class Fake:
        async def send_json(self, ev):
            got.append(ev)
    ws_engine._clients.clear()
    ws_engine._clients[Fake()] = {"email": "ag@example.com", "role": "client", "is_agency": True}
    asyncio.run(ws_engine.alert_events("https://c1.ru/", [{"level": "bad", "text": "x"}], owner="c1@example.com"))
    asyncio.run(ws_engine.alert_events("https://other.ru/", [{"level": "bad", "text": "x"}], owner="z@example.com"))
    ws_engine._clients.clear()
    assert len(got) == 1 and got[0]["url"] == "https://c1.ru/"


def test_status_page_for_agency(app, site):
    ag = _agency(app)
    ag.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1"})
    ag.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24})
    url = ag.post("/api/status/toggle", json={"on": True}).json()["url"]
    from fastapi.testclient import TestClient
    page = TestClient(app).get(url)
    assert page.status_code == 200 and site in page.text

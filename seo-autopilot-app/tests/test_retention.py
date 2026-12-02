# -*- coding: utf-8 -*-
"""Этап 4: API-ключи, позиции по списку, отчёты по расписанию, Яндекс OAuth, шифрование."""
import asyncio
import json
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

import auth_engine
import monitor_engine
import pos_engine
import reports_engine
import secretbox
import yandex_oauth
from conftest import make_client_user


# ── API-ключи ────────────────────────────────────────────────────────────────
def test_api_key_lifecycle(app, site):
    ag = make_client_user(app, "ag@example.com", "agency-pass-1", "agency")
    k = ag.post("/api/keys", json={"name": "CRM"}).json()
    assert k["key"].startswith("seoap_")
    api = TestClient(app)                                   # без cookie
    h = {"Authorization": f"Bearer {k['key']}"}
    assert api.get("/api/auth/me", headers=h).json()["email"] == "ag@example.com"
    assert api.get("/api/monitor", headers={"X-API-Key": k["key"]}).status_code == 200
    r = api.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24}, headers=h)
    assert r.status_code == 200
    # чувствительное — только из кабинета
    assert api.post("/api/auth/password", json={"old": "agency-pass-1", "new": "x" * 10}, headers=h).status_code == 403
    assert api.post("/api/keys", json={"name": "x"}, headers=h).status_code == 403
    assert api.post("/api/account/delete", json={"password": "agency-pass-1"}, headers=h).status_code == 403
    listed = ag.get("/api/keys").json()["keys"]
    assert listed[0]["last_used"] and "key" not in listed[0]
    assert ag.post("/api/keys/delete", json={"id": k["id"]}).status_code == 200
    assert api.get("/api/auth/me", headers=h).status_code == 401
    assert api.get("/api/auth/me", headers={"Authorization": "Bearer seoap_wrong"}).status_code == 401


def test_api_keys_only_for_agency(app):
    c = make_client_user(app, "pro@example.com", "pro-pass-11", "pro")
    assert c.post("/api/keys", json={}).status_code == 403


def test_api_key_rate_limit(app, monkeypatch):
    import main
    monkeypatch.setattr(main, "API_RATE_PER_HOUR", 3)
    ag = make_client_user(app, "ag@example.com", "agency-pass-1", "agency")
    key = ag.post("/api/keys", json={}).json()["key"]
    api = TestClient(app)
    codes = [api.get("/api/auth/me", headers={"X-API-Key": key}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


# ── позиции по списку запросов ───────────────────────────────────────────────
@pytest.fixture
def search_api(monkeypatch):
    """Поддельный Search API: домен на позиции 3 по любому запросу."""
    real = httpx.AsyncClient
    calls = []

    def handler(req):
        calls.append(req.url.params.get("query"))
        urls = "".join(f"<doc><url>https://r{i}.ru/</url></doc>" for i in range(1, 3))
        urls += "<doc><url>https://www.mysite.ru/page</url></doc>"
        return httpx.Response(200, text=f"<yandexsearch><response><found>1000</found>"
                                        f"<results>{urls}</results></response></yandexsearch>")
    monkeypatch.setattr(pos_engine.httpx, "AsyncClient",
                        lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)}))
    return calls


def test_tracked_positions(app, search_api):
    c = make_client_user(app, "seo@example.com", "seo-pass-11", "free")
    c.post("/api/pos/key", json={"key": "AQVN-secret-key-123"})
    raw = pos_engine.load()["users"]["seo@example.com"]["apikey"]
    assert raw.startswith("enc:") and "secret" not in raw              # ключ зашифрован на диске
    r = c.post("/api/pos/tracked", json={"host": "mysite.ru", "queries": ["купить велосипед", "  Купить велосипед ", "ремонт"]})
    assert r.json()["added"] == 2
    too_many = c.post("/api/pos/tracked", json={"host": "mysite.ru", "queries": [f"q{i}" for i in range(9)]})
    assert too_many.status_code == 400                                    # Free — 10 запросов
    res = asyncio.run(pos_engine.track_sweep())
    assert res[0]["checked"] == 2 and sorted(search_api) == ["купить велосипед", "ремонт"]
    assert asyncio.run(pos_engine.track_sweep())[0]["checked"] == 0       # сегодня уже проверено
    items = c.get("/api/pos/tracked").json()["items"]
    assert {i["rank"] for i in items} == {3}
    csv = c.get("/api/pos/tracked.csv").text
    assert "купить велосипед" in csv
    assert c.post("/api/pos/tracked/delete", json={"id": items[0]["id"]}).status_code == 200
    assert len(c.get("/api/pos/tracked").json()["items"]) == 1


# ── отчёты по расписанию ─────────────────────────────────────────────────────
def test_scheduled_reports(app, site, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    sent = []
    monkeypatch.setattr(monitor_engine, "send_email",
                        lambda to, subj, text, att=None: sent.append((to, subj, att)) or "ok")
    ag = make_client_user(app, "ag@example.com", "agency-pass-1", "agency")
    ag.post("/api/brand", json={"name": "Студия Альфа", "domain": "alfa.ru", "color": "#112233"})
    ag.post("/api/users", json={"email": "c1@example.com", "password": "client-pass-1"})
    c1 = TestClient(app)
    c1.post("/api/auth/login", json={"email": "c1@example.com", "password": "client-pass-1"})
    c1.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24})
    free = make_client_user(app, "free@example.com", "free-pass-11")
    free.post("/api/monitor/add", json={"url": site + "/about", "interval_h": 24})

    monday = datetime(2026, 12, 7, 9, tzinfo=timezone.utc)
    assert sorted(reports_engine.weekly_digests(monday)) == ["c1@example.com", "free@example.com"]
    assert reports_engine.weekly_digests(monday) == []                     # раз в неделю
    first = datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
    assert reports_engine.monthly_reports(first) == ["c1@example.com"]     # Free без PDF
    to, subj, att = sent[-1]
    assert "Студия Альфа" in subj and att[0][1][:4] == b"%PDF"
    # клиент отключил рассылку
    c1.post("/api/notify/settings", json={"email": "", "email_on": True, "telegram_on": True, "reports_on": False})
    assert reports_engine.monthly_reports(datetime(2027, 2, 1, 9, tzinfo=timezone.utc)) == []


# ── Яндекс OAuth ─────────────────────────────────────────────────────────────
def test_yandex_oauth_flow(app, monkeypatch):
    monkeypatch.setenv("YANDEX_CLIENT_ID", "cid")
    monkeypatch.setenv("YANDEX_CLIENT_SECRET", "csecret")
    real = httpx.AsyncClient
    seen = []

    def handler(req):
        seen.append(req.url.path)
        if req.url.path == "/token":
            body = parse_qs(req.content.decode())
            assert body["client_secret"] == ["csecret"]
            return httpx.Response(200, json={"access_token": "AT-1", "refresh_token": "RT-1", "expires_in": 3600})
        if req.url.path.endswith("/counters"):
            assert req.headers["authorization"] == "OAuth AT-1"
            return httpx.Response(200, json={"counters": [{"id": 42, "name": "Мой сайт", "site": "my.ru"}]})
        if req.url.path == "/stat/v1/data":
            organic = "filters" in req.url.params
            rows = [{"dimensions": [{"name": "2026-12-01"}], "metrics": [5] if organic else [10, 8, 20.0]}]
            return httpx.Response(200, json={"data": rows, "totals": [5] if organic else [10, 8, 20.0]})
        if req.url.path == "/v4/user":
            return httpx.Response(200, json={"user_id": 7})
        if req.url.path == "/v4/user/7/hosts":
            return httpx.Response(200, json={"hosts": [{"host_id": "https:my.ru:443", "name": "my.ru", "verified": True}]})
        return httpx.Response(404)
    mk = lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)})   # noqa: E731
    monkeypatch.setattr(yandex_oauth.httpx, "AsyncClient", mk)
    import yandex_engine
    monkeypatch.setattr(yandex_engine.httpx, "AsyncClient", mk)

    c = make_client_user(app, "ya@example.com", "ya-pass-111")
    url = c.get("/api/yandex/oauth/start").json()["url"]
    q = parse_qs(urlparse(url).query)
    assert q["client_id"] == ["cid"] and q["redirect_uri"][0].endswith("/api/yandex/oauth/callback")
    bad = c.get("/api/yandex/oauth/callback", params={"code": "x", "state": "forged"}, follow_redirects=False)
    assert bad.headers["location"] == "/dashboard?yandex=error"
    ok = c.get("/api/yandex/oauth/callback", params={"code": "C", "state": q["state"][0]}, follow_redirects=False)
    assert ok.headers["location"] == "/dashboard?yandex=ok"
    con = auth_engine._conn()
    stored = con.execute("SELECT access FROM yandex_tokens").fetchone()["access"]
    con.close()
    assert stored.startswith("enc:") and "AT-1" not in stored              # токен зашифрован
    st = c.get("/api/yandex/status").json()
    assert st["connected"] and st["counters"][0]["id"] == 42 and st["hosts"][0]["name"] == "my.ru"
    m = c.get("/api/yandex/metrika", params={"counter": 42}).json()
    assert m["visits"] == 10 and m["search_visits"] == 5
    assert c.post("/api/yandex/disconnect").status_code == 200
    assert c.get("/api/yandex/status").json()["connected"] is False


def test_secretbox_roundtrip_and_legacy():
    v = secretbox.seal("token-123")
    assert v.startswith("enc:") and secretbox.open_(v) == "token-123"
    assert secretbox.open_("legacy-plain") == "legacy-plain"
    assert secretbox.open_("enc:broken") == ""

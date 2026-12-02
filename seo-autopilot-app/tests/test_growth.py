# -*- coding: utf-8 -*-
"""Этап 3: регистрация, пробный период, экспресс-аудит, уведомления, страницы."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import auth_engine
import billing_engine
import tg_engine
from conftest import login


def _reg(client, email="new@example.com", pw="new-password-1", consent=True):
    return client.post("/api/auth/register", json={"email": email, "password": pw, "consent": consent})


def test_register_requires_consent(client):
    r = _reg(client, consent=False)
    assert r.status_code == 400 and "согласие" in r.json()["detail"]


def test_register_gives_trial_and_session(client):
    r = _reg(client)
    assert r.status_code == 200, r.text
    assert r.json()["trial_days"] == 14
    me = client.get("/api/auth/me").json()
    assert me["active_tariff"] == "pro" and me["trial"] is True
    row = auth_engine.user_row("new@example.com")
    assert row["consent_at"] and row["consent_ip"]
    assert _reg(client).status_code == 400          # повторно — нельзя


def test_register_trial_configurable(client, monkeypatch):
    monkeypatch.setenv("TRIAL_DAYS", "0")
    _reg(client)
    assert client.get("/api/auth/me").json()["active_tariff"] == "free"


def test_registration_can_be_closed(client, monkeypatch):
    monkeypatch.setenv("REGISTRATION_OPEN", "0")
    assert _reg(client).status_code == 403
    assert client.get("/api/auth/register").json()["open"] is False


def test_register_rate_limited(client):
    for i in range(5):
        assert _reg(client, f"u{i}@example.com").status_code == 200
    assert _reg(client, "u9@example.com").status_code == 429


def test_email_verification(client, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    sent = []
    import monitor_engine
    monkeypatch.setattr(monitor_engine, "send_email", lambda to, subj, text: sent.append(text) or "ok")
    r = _reg(client)
    assert r.json()["need_verify"] is True
    assert client.get("/api/auth/me").status_code == 401
    r = client.post("/api/auth/login", json={"email": "new@example.com", "password": "new-password-1"})
    assert r.status_code == 403
    token = sent[0].split("verify=")[1].split()[0]
    assert client.post("/api/auth/verify", json={"token": token}).status_code == 200
    assert client.get("/api/auth/me").json()["email"] == "new@example.com"
    assert client.post("/api/auth/verify", json={"token": token}).status_code == 400   # одноразовая
    client.post("/api/auth/logout")
    login(client, "new@example.com", "new-password-1")


def test_public_audit_limits_and_cache(client, site):
    r = client.get("/api/public/audit", params={"url": site + "/"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert 0 <= d["score"] <= 100 and len(d["top"]) <= 5
    assert "fixes" not in d and "ai" not in d                 # полный отчёт — после регистрации
    assert client.get("/api/public/audit", params={"url": site + "/"}).json().get("cached")
    import main
    main._PUBLIC_CACHE.clear()
    for _ in range(2):
        assert client.get("/api/public/audit", params={"url": site + "/"}).status_code == 200
        main._PUBLIC_CACHE.clear()
    assert client.get("/api/public/audit", params={"url": site + "/"}).status_code == 429


def test_public_pages(client):
    for p in ("/check", "/pricing", "/api/public/prices"):
        assert client.get(p).status_code == 200, p
    assert client.get("/api/public/prices").json()["prices"]["pro"]["periods"]["12"]["discount"] == 20


def test_static_is_cached_and_gzipped(client):
    import re
    html = client.get("/").text
    js = re.search(r'/static/vendor/[^"]+\.js', html).group(0)
    r = client.get(js, headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert "immutable" in r.headers["cache-control"]
    assert r.headers.get("content-encoding") == "gzip"
    assert len(html.encode()) < 400_000                        # было 2 МБ


def test_client_notifications_own_channels(app, monkeypatch, client):
    _reg(client, "own@example.com", "own-password-1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "agency")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    mails, tgs = [], []
    import monitor_engine
    monkeypatch.setattr(monitor_engine, "send_email", lambda to, s, t: mails.append(to) or "ok")

    async def fake_tg(text, chat=None):
        tgs.append(chat or "agency")
        return "ok"
    monkeypatch.setattr(tg_engine, "send_telegram", fake_tg)
    r = client.post("/api/notify/settings", json={"email": "alerts@own.ru", "email_on": True,
                                                  "telegram_on": True})
    assert r.json()["email"] == "alerts@own.ru"
    auth_engine.update_user("own@example.com", tg_chat="555")
    asyncio.run(tg_engine.notify_site("https://own.ru/", [{"level": "bad", "text": "упал"}],
                                      owner="own@example.com"))
    assert sorted(tgs) == ["555", "agency"] and mails == ["alerts@own.ru"]
    # клиент выключил каналы — получает только агентство
    tgs.clear(); mails.clear()
    client.post("/api/notify/settings", json={"email": "", "email_on": False, "telegram_on": False})
    asyncio.run(tg_engine.notify_site("https://own.ru/", [{"level": "bad", "text": "упал"}],
                                      owner="own@example.com"))
    assert tgs == ["agency"] and mails == []


def test_telegram_link_via_bot(app, client, monkeypatch):
    _reg(client, "tg@example.com", "tg-password-1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bot")
    tg_engine._BOT.update(username="", offset=0)
    state = {"code": None}
    real = httpx.AsyncClient

    def handler(req):
        if req.url.path.endswith("/getMe"):
            return httpx.Response(200, json={"result": {"username": "seo_bot"}})
        if req.url.path.endswith("/getUpdates"):
            return httpx.Response(200, json={"result": [{"update_id": 7, "message": {
                "text": f"/start {state['code']}", "chat": {"id": 4242}}}]})
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(tg_engine.httpx, "AsyncClient",
                        lambda *a, **kw: real(*a, **{**kw, "transport": httpx.MockTransport(handler)}))
    d = client.post("/api/notify/telegram/link").json()
    assert d["url"].startswith("https://t.me/seo_bot?start=")
    state["code"] = d["code"]
    assert asyncio.run(tg_engine.link_poll()) == 1
    assert client.get("/api/notify/settings").json()["telegram_linked"] is True
    assert auth_engine.user_row("tg@example.com")["tg_chat"] == "4242"


def test_expiry_reminder_once(app, client, monkeypatch):
    _reg(client, "rem@example.com", "rem-password-1")
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(timespec="seconds")
    auth_engine.update_user("rem@example.com", paid_until=soon, trial_until=soon)
    sent = []
    monkeypatch.setattr(billing_engine, "_mail", lambda to, s, t: sent.append((to, s)))
    assert billing_engine.reminder_sweep() == ["rem@example.com"]
    assert "Пробный период" in sent[0][1]
    assert billing_engine.reminder_sweep() == []                # второй раз не шлём

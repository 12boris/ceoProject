# -*- coding: utf-8 -*-
"""Этап 1: безопасность."""
import asyncio
import hashlib
import hmac
import json
import time

import pytest

import auth_engine
import billing_engine
import monitor_engine
import netguard
from conftest import ADMIN, login, make_client_user


# ── пароль админа ────────────────────────────────────────────────────────────
def test_no_default_admin_password(client):
    r = client.post("/api/auth/login", json={"email": "admin@local", "password": "admin12345"})
    assert r.status_code == 401


def test_legacy_default_password_is_rotated(app, monkeypatch, tmp_path):
    con = auth_engine._conn()
    con.execute("UPDATE users SET pw=? WHERE email='admin@local'",
                (auth_engine.hash_password("admin12345"),))
    con.commit()
    con.close()
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    monkeypatch.setattr(auth_engine.config, "DATA_DIR", tmp_path)
    auth_engine.bootstrap_admin()
    assert not auth_engine.check_credentials("admin@local", "admin12345")
    pw = (tmp_path / "admin_password.txt").read_text().split()[1]
    assert auth_engine.check_credentials("admin@local", pw)


# ── перебор пароля ───────────────────────────────────────────────────────────
def test_login_bruteforce_is_limited(client):
    for _ in range(5):
        r = client.post("/api/auth/login", json={"email": "admin@local", "password": "wrong-pass"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"email": "admin@local", "password": "wrong-pass"})
    assert r.status_code == 429
    # даже правильный пароль ждёт окончания окна
    r = client.post("/api/auth/login", json={"email": ADMIN[0], "password": ADMIN[1]})
    assert r.status_code == 429


def test_success_resets_fail_counter(client):
    for _ in range(4):
        client.post("/api/auth/login", json={"email": "admin@local", "password": "wrong-pass"})
    login(client, *ADMIN)
    for _ in range(4):
        assert client.post("/api/auth/login",
                           json={"email": "admin@local", "password": "wrong-pass"}).status_code == 401


def test_password_change_logs_out_other_devices(app, client):
    login(client, *ADMIN)
    from fastapi.testclient import TestClient
    other = TestClient(app)
    login(other, *ADMIN)
    assert client.post("/api/auth/password",
                       json={"old": ADMIN[1], "new": "brand-new-pass"}).status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    assert other.get("/api/auth/me").status_code == 401


# ── SSRF ─────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("ip,public", [
    ("127.0.0.1", False), ("10.1.2.3", False), ("192.168.0.1", False),
    ("169.254.169.254", False), ("::1", False), ("fd00::1", False),
    ("::ffff:127.0.0.1", False), ("0.0.0.0", False), ("100.64.0.1", False),
    ("8.8.8.8", True), ("2a00:1450:4010:c0e::64", True)])
def test_ip_classification(ip, public):
    assert netguard.ip_is_public(ip) is public


def test_ssrf_blocked_when_guard_on(admin, monkeypatch, site):
    monkeypatch.setenv("SEOAP_ALLOW_PRIVATE", "0")
    for url in (site + "/", "http://localhost/", "http://169.254.169.254/latest/meta-data/"):
        r = admin.get("/api/audit", params={"url": url})
        assert r.status_code == 400, (url, r.text)
    r = admin.get("/api/crawl", params={"url": site + "/"})
    assert r.status_code == 400
    r = admin.get("/api/ssl", params={"host": "127.0.0.1"})
    assert r.status_code == 400
    r = admin.post("/api/webhooks/add", json={"url": "http://127.0.0.1:9/hook"})
    assert r.status_code == 400


def test_ssrf_dns_name_pointing_inside(monkeypatch):
    monkeypatch.setenv("SEOAP_ALLOW_PRIVATE", "0")

    async def fake_getaddrinfo(host, port, **kw):
        return [(2, 1, 6, "", ("127.0.0.1", port))]

    async def run():
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
        with pytest.raises(netguard.Blocked):
            await netguard.check_url("https://evil-rebind.example.com/")
    asyncio.run(run())


def test_ssrf_redirect_to_internal_is_blocked(monkeypatch):
    """Публичный сайт редиректит на внутренний адрес — второй запрос не уходит."""
    monkeypatch.setenv("SEOAP_ALLOW_PRIVATE", "0")
    seen = []

    async def fake_getaddrinfo(host, port, **kw):
        return [(2, 1, 6, "", ("93.184.216.34" if host == "public.example.com"
                                else "10.0.0.5", port))]

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "public.example.com":
            return __import__("httpx").Response(302, headers={"Location": "http://internal.example.com/"})
        return __import__("httpx").Response(200, text="secret")

    async def run():
        import httpx
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
        async with netguard.client(transport=httpx.MockTransport(handler)) as cli:
            with pytest.raises(netguard.Blocked):
                await cli.get("http://public.example.com/", follow_redirects=True)
    asyncio.run(run())
    assert seen == ["http://public.example.com/"]


# ── CORS и заголовки ─────────────────────────────────────────────────────────
def test_cors_closed_by_default(client):
    r = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in {k.lower() for k in r.headers}
    assert r.headers.get("x-content-type-options") == "nosniff"


# ── мониторинг: нет потерянных записей ──────────────────────────────────────
def test_concurrent_check_and_remove_do_not_resurrect(app, site, admin):
    sid = admin.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24}).json()["added"]
    sid2 = admin.post("/api/monitor/add", json={"url": site + "/about", "interval_h": 24}).json()["added"]

    async def run():
        real = monitor_engine.audit_engine.audit_site

        async def slow_audit(url, comps):
            rep = await real(url, comps)
            monitor_engine.remove_site(sid2)        # параллельное действие во время аудита
            return rep
        monitor_engine.audit_engine.audit_site = slow_audit
        try:
            await monitor_engine.check_site(sid)
        finally:
            monitor_engine.audit_engine.audit_site = real
    asyncio.run(run())
    ids = [s["id"] for s in monitor_engine._load()["sites"]]
    assert ids == [sid]                            # удалённый не воскрес
    assert len(monitor_engine.get_site(sid)["history"]) == 2


def test_tariff_limit_rechecked_in_transaction(app, site):
    make_client_user(app, "lim@example.com", "password-l1")

    async def run():
        return await asyncio.gather(
            monitor_engine.add_site(site + "/", 24, [], "lim@example.com", max_owned=1),
            monitor_engine.add_site(site + "/about", 24, [], "lim@example.com", max_owned=1),
            return_exceptions=True)
    res = asyncio.run(run())
    assert sum(isinstance(r, monitor_engine.LimitError) for r in res) == 1
    assert monitor_engine.owned_count("lim@example.com") == 1


# ── живая лента: клиент не видит чужие алерты ───────────────────────────────
def test_ws_feed_scoped_to_owner():
    import ws_engine
    got = {"a": [], "b": [], "adm": []}

    class Fake:
        def __init__(self, k):
            self.k = k

        async def send_json(self, ev):
            got[self.k].append(ev)
    ws_engine._clients.clear()
    ws_engine._clients[Fake("a")] = {"email": "a@x.ru", "role": "client"}
    ws_engine._clients[Fake("b")] = {"email": "b@x.ru", "role": "client"}
    ws_engine._clients[Fake("adm")] = {"email": "admin@local", "role": "admin"}
    asyncio.run(ws_engine.alert_events("https://a.ru/", [{"level": "bad", "text": "x"}], owner="a@x.ru"))
    ws_engine._clients.clear()
    assert len(got["a"]) == 1 and len(got["adm"]) == 1 and got["b"] == []


def test_client_notify_test_uses_only_own_channels(app, monkeypatch):
    """Клиентский тест не трогает канал агентства (TELEGRAM_CHAT_ID/SMTP_TO)."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "agency-chat")
    import tg_engine
    sent = []

    async def fake_send(text, chat=None):
        sent.append(chat)
        return "ok"
    monkeypatch.setattr(tg_engine, "send_telegram", fake_send)
    c = make_client_user(app)
    r = c.post("/api/notify/test")
    assert r.status_code == 200 and sent == []
    auth_engine.update_user("client@example.com", tg_chat="client-chat")
    c.post("/api/notify/test")
    assert sent == ["client-chat"]


# ── оплата: одна активация на платёж, чужие платежи не видны ────────────────
def test_payment_activated_once(app, monkeypatch):
    make_client_user(app, "pay@example.com", "password-p1")
    auth_engine.payment_new("ref1", "yookassa", "yk-1", "pay@example.com", "pro")
    monkeypatch.setenv("YOOKASSA_SHOP_ID", "shop")
    monkeypatch.setenv("YOOKASSA_SECRET_KEY", "secret")
    import httpx
    real_client = httpx.AsyncClient

    def mk(*a, **kw):
        kw["transport"] = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"id": "yk-1", "status": "succeeded"}))
        return real_client(*a, **kw)
    monkeypatch.setattr(billing_engine.httpx, "AsyncClient", mk)

    async def run():
        return await asyncio.gather(billing_engine.confirm("ref1"),
                                    billing_engine.yookassa_webhook({"object": {"id": "yk-1"}}))
    asyncio.run(run())
    u = next(u for u in auth_engine.list_users() if u["email"] == "pay@example.com")
    from datetime import datetime, timezone
    days = (datetime.fromisoformat(u["paid_until"]).replace(tzinfo=timezone.utc)
            - datetime.now(timezone.utc)).days
    assert 28 <= days <= 30                         # 30 дней, а не 60


def test_confirm_foreign_payment_hidden(app):
    make_client_user(app, "own@example.com", "password-o1")
    other = make_client_user(app, "other@example.com", "password-o2")
    auth_engine.payment_new("ref-own", "yookassa", "yk-2", "own@example.com", "pro")
    r = other.get("/api/billing/confirm", params={"ref": "ref-own"})
    assert r.status_code == 400


def _stripe_sig(payload: bytes, secret: str, ts: int) -> str:
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def test_stripe_webhook_rejects_replay(client, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test")
    payload = json.dumps({"type": "ping"}).encode()
    old = _stripe_sig(payload, "whsec_test", int(time.time()) - 3600)
    r = client.post("/api/billing/webhook/stripe", content=payload, headers={"stripe-signature": old})
    assert r.status_code == 400
    fresh = _stripe_sig(payload, "whsec_test", int(time.time()))
    r = client.post("/api/billing/webhook/stripe", content=payload, headers={"stripe-signature": fresh})
    assert r.status_code == 200


# ── реестр не затирается при повреждении файла ─────────────────────────────
def test_corrupt_monitor_json_is_not_wiped(app, site, admin):
    import jsonstore
    admin.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24})
    admin.post("/api/monitor/add", json={"url": site + "/about", "interval_h": 24})
    good = monitor_engine.STORE.read_text(encoding="utf-8")
    monitor_engine.STORE.write_text(good[:len(good) // 2], encoding="utf-8")   # обрыв записи
    sites = monitor_engine._load()["sites"]
    assert len(sites) >= 1                              # восстановлено из .bak, не пусто
    assert list(monitor_engine.STORE.parent.glob("monitor.json.corrupt-*"))
    # нет ни файла, ни бэкапа в читаемом виде — ошибка вместо пустого реестра
    monitor_engine.STORE.write_text("{broken", encoding="utf-8")
    monitor_engine.STORE.with_suffix(".json.bak").write_text("{broken", encoding="utf-8")
    with pytest.raises(jsonstore.StoreError):
        monitor_engine._load()


def test_backup_archive(app, admin, site):
    import tarfile
    import backup
    admin.post("/api/monitor/add", json={"url": site + "/", "interval_h": 24})
    p = backup.make_backup(keep=2)
    names = tarfile.open(p).getnames()
    assert "auth.db" in names and "monitor.json" in names
    for _ in range(3):
        backup.make_backup(keep=2)
    assert len(list(backup.backup_dir().glob("seoap-*.tar.gz"))) == 2


def test_unhandled_error_is_generic_500(app, monkeypatch):
    from fastapi.testclient import TestClient
    import main
    monkeypatch.setattr(main.monitor_engine, "list_sites", lambda *a: 1 / 0)
    c = TestClient(app, raise_server_exceptions=False)
    from conftest import login, ADMIN
    login(c, *ADMIN)
    r = c.get("/api/monitor")
    assert r.status_code == 500 and "ZeroDivision" not in r.text

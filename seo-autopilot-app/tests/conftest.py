# -*- coding: utf-8 -*-
"""Общие фикстуры: изолированные данные во временной папке, клиент API,
локальный «сайт» для аудита (без выхода в интернет)."""
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# данные тестов — во временной папке, ключи keys.env не подхватываются
_TMP = tempfile.mkdtemp(prefix="seoap-tests-")
os.environ["SEOAP_DATA_DIR"] = _TMP
os.environ["SEOAP_TESTING"] = "1"
for k in ("PSI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "SMTP_HOST", "SMTP_TO",
          "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "STRIPE_SECRET_KEY",
          "YOOKASSA_SHOP_ID", "YOOKASSA_SECRET_KEY", "CORS_ORIGINS"):
    os.environ[k] = ""
os.environ["ADMIN_PASSWORD"] = "admin-test-pass"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ADMIN = ("admin@local", "admin-test-pass")


def _reset_data(tmp: Path):
    import auth_engine, monitor_engine, pos_engine, webhook_engine, audit_engine, main
    auth_engine.DB = tmp / "auth.db"
    monitor_engine.STORE = tmp / "monitor.json"
    pos_engine.STORE = tmp / "positions.json"
    webhook_engine.STORE = tmp / "webhooks.db"
    audit_engine.LOG_FILE = tmp / "audit_log.jsonl"
    main._OUT = tmp / "_out"
    import config, secretbox
    config.DATA_DIR = tmp
    secretbox.reset_cache()
    main._OUT.mkdir(exist_ok=True)
    main._2FA_TRIES.clear()
    main._STATUS_HITS.clear()
    import ratelimit
    ratelimit.reset()
    auth_engine.bootstrap_admin()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("SEOAP_ALLOW_PRIVATE", "1")   # локальный тестовый сайт
    _reset_data(tmp_path)
    import main
    return main.app


@pytest.fixture
def client(app):
    return TestClient(app)


def login(client, email, password):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r


@pytest.fixture
def admin(client):
    login(client, *ADMIN)
    return client


def make_client_user(app, email="client@example.com", password="client-pass-1", tariff="free"):
    import auth_engine
    auth_engine.create_user(email, password, "client", tariff)
    if tariff != "free":
        auth_engine.mark_paid(email, tariff)
    c = TestClient(app)
    login(c, email, password)
    return c


# ── локальный тестовый сайт ──────────────────────────────────────────────────
PAGES = {
    "/": ("<html lang='ru'><head><title>Тестовый магазин велосипедов в Москве</title>"
          "<meta name='description' content='Продаём городские и горные велосипеды с доставкой "
          "по Москве, гарантия и сервис в собственной мастерской.'>"
          "<meta name='viewport' content='width=device-width'></head><body>"
          "<h1>Велосипеды</h1><a href='/about'>О нас</a><a href='/missing'>Битая</a>"
          "</body></html>"),
    "/about": "<html><head><title>О нас</title></head><body><h1>О нас</h1></body></html>",
    "/robots.txt": "User-agent: *\nAllow: /\nSitemap: /sitemap.xml\n",
    "/sitemap.xml": ("<?xml version='1.0'?><urlset xmlns='http://www.sitemaps.org/schemas/"
                     "sitemap/0.9'><url><loc>http://127.0.0.1/</loc></url></urlset>"),
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body: bool):
        page = PAGES.get(self.path.split("?")[0])
        if page is None:
            self.send_response(404)
            self.end_headers()
            return
        data = page.encode()
        self.send_response(200)
        ctype = "text/plain" if self.path.endswith(".txt") else \
            "application/xml" if self.path.endswith(".xml") else "text/html; charset=utf-8"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            self.wfile.write(data)

    def do_GET(self):
        self._send(True)

    def do_HEAD(self):
        self._send(False)


@pytest.fixture(scope="session")
def site():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()

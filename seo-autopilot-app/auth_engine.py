# -*- coding: utf-8 -*-
"""
auth_engine.py — кабинеты пользователей (этапы D+E+H): SQLite + pbkdf2 + сессии + 2FA.

Хранение: auth.db рядом с приложением (stdlib sqlite3, никаких новых зависимостей):
  users         — email, хэш пароля, роль (admin/client), тариф, paid_until
  sessions      — токен сессии (cookie sid), живёт 7 дней
  payments      — история платежей (пишет billing_engine; kind: one_time/subscription)
  tokens        — одноразовые ссылки сброса пароля (этап E, TTL 60 минут) и
                  tmp-токены второго шага входа 2FA (этап H, kind="2fa", TTL 5 минут)
  subscriptions — маппинг Stripe-подписки → клиент (этап E)
  recovery      — одноразовые коды восстановления 2FA (этап H; только sha256-хэши)

Пароли: pbkdf2_hmac SHA-256, 200 000 итераций, соль на пользователя,
сравнение через hmac.compare_digest. Хэши и токены не логируются и не
возвращаются наружу — из users наружу уходит только user_info.

Первый запуск: создаётся админ admin@local с паролем ADMIN_PASSWORD из
keys.env (по умолчанию admin12345 — сменить кнопкой «сменить пароль»).

Двухфакторная защита (этап H): TOTP по RFC 6238 (SHA-1, 6 цифр, шаг 30 с) —
hmac + base64 из stdlib. Вход с включённой 2FA: пароль → tmp-токен на 5 минут
→ код из приложения-аутентификатора (или одноразовый код восстановления).
Потеряли телефон — 8 recovery-кодов, показываются один раз при включении;
аварийный выключатель — ключ DISABLE_2FA_ON_BOOT=1 в keys.env (при старте
снимает 2FA с admin@local).

Активный тариф: если paid_until в будущем — лимиты тарифа; истёк —
автоматически считаем Free (честно и без сюрпризов). Админ — без лимитов.
База старой версии мигрирует автоматически (добавление таблиц и колонок).
"""

import config
import base64
import logging
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import tariffs

DB = config.data_path("auth.db")
log = logging.getLogger("seoap.auth")
SESSION_DAYS = 7
MIN_PW = 8
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
TOTP_STEP = 30          # RFC 6238: шаг по времени, секунд
TOTP_DIGITS = 6         # длина кода в приложении-аутентификаторе
RECOVERY_N = 8          # одноразовых кодов восстановления на включение


# ══════════════════════════════════════════════════════════════════════════════
# 1. БАЗА
# ══════════════════════════════════════════════════════════════════════════════
_WAL_DONE: set = set()


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    if str(DB) not in _WAL_DONE:            # WAL: чтения не ждут записей (несколько воркеров)
        try:
            con.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        _WAL_DONE.add(str(DB))
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        email TEXT PRIMARY KEY, pw TEXT NOT NULL, role TEXT NOT NULL,
        tariff TEXT NOT NULL DEFAULT 'free', paid_until TEXT NOT NULL DEFAULT '',
        created TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS sessions(
        token TEXT PRIMARY KEY, email TEXT NOT NULL, expires REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS payments(
        ref TEXT PRIMARY KEY, provider_ref TEXT, provider TEXT NOT NULL,
        email TEXT NOT NULL, tariff TEXT NOT NULL, status TEXT NOT NULL,
        created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS tokens(
        token TEXT PRIMARY KEY, kind TEXT NOT NULL, email TEXT NOT NULL,
        expires REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS subscriptions(
        sub TEXT PRIMARY KEY, email TEXT NOT NULL, tariff TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active');
    CREATE TABLE IF NOT EXISTS recovery(
        email TEXT NOT NULL, code_hash TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
    """)
    # миграция баз версии до этапа E: колонка kind в payments
    try:
        con.execute("ALTER TABLE payments ADD COLUMN kind TEXT NOT NULL DEFAULT 'one_time'")
    except sqlite3.OperationalError:
        pass  # колонка уже есть
    # миграции: недостающие колонки добавляются при первом открытии базы
    for ddl in _MIGRATIONS:
        try:
            con.execute(ddl)
        except sqlite3.OperationalError:
            pass  # колонка уже есть
    return con


_MIGRATIONS = (
    # этап H: 2FA
    "ALTER TABLE users ADD COLUMN twofa_secret TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN twofa_enabled INTEGER NOT NULL DEFAULT 0",
    # 4.0: автоплатежи ЮKassa (id сохранённого способа оплаты, без данных карты)
    "ALTER TABLE users ADD COLUMN autopay_method TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN autopay_title TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN autopay_months INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE users ADD COLUMN autopay_fails INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE users ADD COLUMN autopay_last TEXT NOT NULL DEFAULT ''",
    # 4.0: согласие на обработку ПДн (152-ФЗ), подтверждение email, пробный период
    "ALTER TABLE users ADD COLUMN consent_at TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN consent_ip TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN verified INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE users ADD COLUMN trial_until TEXT NOT NULL DEFAULT ''",
    # 4.0: платежи — период и сумма
    # 4.0: каналы уведомлений клиента (email и Telegram)
    "ALTER TABLE users ADD COLUMN notify_email TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN notify_email_on INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE users ADD COLUMN tg_chat TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN notify_tg_on INTEGER NOT NULL DEFAULT 1",
    # 4.0: мультиарендность — клиент, которого ведёт агентство (email агентства)
    "ALTER TABLE users ADD COLUMN agency TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE users ADD COLUMN reports_on INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE payments ADD COLUMN months INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE payments ADD COLUMN amount INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE payments ADD COLUMN paid_at TEXT NOT NULL DEFAULT ''",
    """CREATE TABLE IF NOT EXISTS api_keys(
        id TEXT PRIMARY KEY, email TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
        key_hash TEXT UNIQUE NOT NULL, prefix TEXT NOT NULL, created TEXT NOT NULL,
        last_used TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS invoices(
        id INTEGER PRIMARY KEY AUTOINCREMENT, number TEXT UNIQUE NOT NULL,
        email TEXT NOT NULL, tariff TEXT NOT NULL, months INTEGER NOT NULL,
        amount INTEGER NOT NULL, company TEXT NOT NULL, inn TEXT NOT NULL,
        kpp TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'issued', created TEXT NOT NULL,
        paid_at TEXT NOT NULL DEFAULT '')""",
)


LEGACY_DEFAULT_PW = "admin12345"      # пароль старых версий — больше не допускается
ADMIN_PW_FILE = "admin_password.txt"   # сюда пишется сгенерированный пароль админа


def _admin_initial_password() -> tuple[str, bool]:
    """Пароль админа: ADMIN_PASSWORD из keys.env или случайный (generated=True).

    Случайный пароль записывается в файл admin_password.txt в папке данных
    (права 600) и печатается в лог один раз — его нужно сменить после входа.
    """
    pw = os.getenv("ADMIN_PASSWORD", "").strip()
    if pw and pw != LEGACY_DEFAULT_PW and len(pw) >= MIN_PW:
        return pw, False
    pw = secrets.token_urlsafe(12)
    f = config.data_path(ADMIN_PW_FILE)
    f.write_text(f"admin@local\n{pw}\n", encoding="utf-8")
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass
    log.warning("ADMIN_PASSWORD не задан (или слишком простой) — сгенерирован пароль "
                "админа, он записан в %s. Войдите и смените его.", f)
    return pw, True


def bootstrap_admin() -> None:
    """Создаёт админа при первом запуске. Существующий пароль не трогает —
    кроме заводского admin12345 старых версий: он заменяется (ADMIN_PASSWORD
    или случайный пароль в admin_password.txt), иначе в систему зайдёт любой."""
    con = _conn()
    row = con.execute("SELECT pw FROM users WHERE email='admin@local'").fetchone()
    if not row:
        pw, _ = _admin_initial_password()
        con.execute("INSERT INTO users(email, pw, role, tariff, created) VALUES(?,?,?,?,?)",
                    ("admin@local", hash_password(pw), "admin", "agency",
                     datetime.now(timezone.utc).isoformat(timespec="seconds")))
        con.commit()
    elif verify_password(LEGACY_DEFAULT_PW, row["pw"]):
        pw, _ = _admin_initial_password()
        con.execute("UPDATE users SET pw=? WHERE email='admin@local'", (hash_password(pw),))
        con.execute("DELETE FROM sessions WHERE email='admin@local'")
        con.commit()
        log.warning("Заводской пароль admin12345 заменён (см. ADMIN_PASSWORD / %s).",
                    ADMIN_PW_FILE)
    con.close()
    # аварийный выключатель (этап H/J): потеряны и телефон, и коды восстановления —
    # снимаем и 2FA, и принудительный режим, иначе админ зациклится на подключении
    if os.getenv("DISABLE_2FA_ON_BOOT", "").strip() == "1":
        set_2fa("admin@local", "", False)
        set_setting("2fa_enforce", "0")


# ══════════════════════════════════════════════════════════════════════════════
# 2. ПАРОЛИ
# ══════════════════════════════════════════════════════════════════════════════
def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000)
    return f"{salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200_000)
    return hmac.compare_digest(dk.hex(), digest)


# ══════════════════════════════════════════════════════════════════════════════
# 3. ПОЛЬЗОВАТЕЛИ
# ══════════════════════════════════════════════════════════════════════════════
def _norm(email: str) -> str:
    return (email or "").strip().lower()


def create_user(email: str, pw: str, role: str = "client", tariff: str = "free") -> None:
    email = _norm(email)
    if not EMAIL_RE.match(email):
        raise ValueError("Некорректный email.")
    if len(pw) < MIN_PW:
        raise ValueError(f"Пароль от {MIN_PW} символов.")
    if role not in ("admin", "client"):
        raise ValueError("Роль — admin или client.")
    if tariff not in tariffs.TARIFFS:
        raise ValueError("Неизвестный тариф.")
    con = _conn()
    if con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        con.close()
        raise ValueError(f"«{email}» уже зарегистрирован.")
    con.execute("INSERT INTO users(email, pw, role, tariff, created) VALUES(?,?,?,?,?)",
                (email, hash_password(pw), role, tariff,
                 datetime.now(timezone.utc).isoformat(timespec="seconds")))
    con.commit()
    con.close()


def register(email: str, pw: str, consent_ip: str = "", verified: bool = True,
             trial_tariff: str = "", trial_days: int = 0) -> dict:
    """Самостоятельная регистрация клиента: согласие на обработку ПДн
    фиксируется (время + IP), опционально — пробный период платного тарифа."""
    create_user(email, pw, "client", "free")
    email = _norm(email)
    now = datetime.now(timezone.utc)
    fields = {"consent_at": now.isoformat(timespec="seconds"), "consent_ip": consent_ip[:64],
              "verified": 1 if verified else 0}
    if trial_tariff and trial_days > 0 and trial_tariff in tariffs.TARIFFS:
        until = (now + timedelta(days=trial_days)).isoformat(timespec="seconds")
        fields.update(tariff=trial_tariff, paid_until=until, trial_until=until)
    update_user(email, **fields)
    return user_row(email)


def is_verified(email: str) -> bool:
    u = user_row(email)
    return bool(u and u.get("verified", 1))


def remove_user(email: str) -> bool:
    email = _norm(email)
    if email == "admin@local":
        raise ValueError("Нельзя удалить встроенного администратора.")
    con = _conn()
    cur = con.execute("DELETE FROM users WHERE email=?", (email,))
    for table in ("sessions", "tokens", "recovery", "api_keys"):
        con.execute(f"DELETE FROM {table} WHERE email=?", (email,))
    con.commit()
    con.close()
    return cur.rowcount > 0


def login(email: str, pw: str) -> str | None:
    """Успех — токен сессии (кладётся в cookie), неудача — None."""
    con = _conn()
    row = con.execute("SELECT pw FROM users WHERE email=?", (_norm(email),)).fetchone()
    if not row or not verify_password(pw, row["pw"]):
        con.close()
        return None
    token = secrets.token_urlsafe(32)
    exp = time.time() + SESSION_DAYS * 86400
    con.execute("INSERT INTO sessions(token, email, expires) VALUES(?,?,?)", (token, _norm(email), exp))
    con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))  # гигиена
    con.commit()
    con.close()
    return token


def validate_session(token: str) -> dict | None:
    """Токен → данные пользователя (без хэша) или None."""
    if not token:
        return None
    con = _conn()
    row = con.execute("SELECT email, expires FROM sessions WHERE token=?", (token,)).fetchone()
    if not row or row["expires"] < time.time():
        con.close()
        return None
    user = con.execute("SELECT email, role, tariff, paid_until, created, trial_until, agency "
                       "FROM users WHERE email=?", (row["email"],)).fetchone()
    con.close()
    return user_info(dict(user)) if user else None


def logout(token: str) -> None:
    con = _conn()
    con.execute("DELETE FROM sessions WHERE token=?", (token,))
    con.commit()
    con.close()


def set_password(email: str, old: str, new: str) -> None:
    email = _norm(email)
    if len(new) < MIN_PW:
        raise ValueError(f"Новый пароль от {MIN_PW} символов.")
    con = _conn()
    row = con.execute("SELECT pw FROM users WHERE email=?", (email,)).fetchone()
    if not row or not verify_password(old, row["pw"]):
        con.close()
        raise ValueError("Старый пароль не подходит.")
    con.execute("UPDATE users SET pw=? WHERE email=?", (hash_password(new), email))
    con.commit()
    con.close()


def drop_sessions(email: str, keep: str = "") -> None:
    """Завершить все сессии пользователя (кроме keep) — после смены пароля."""
    con = _conn()
    con.execute("DELETE FROM sessions WHERE email=? AND token<>?", (_norm(email), keep))
    con.commit()
    con.close()


def active_tariff(user: dict) -> str:
    """Оплаченный тариф или Free, если срок вышел (админ — без ограничений).
    Клиент агентства живёт на тарифе своего агентства."""
    if user.get("role") == "admin":
        return "agency"
    if user.get("agency"):
        con = _conn()
        ag = con.execute("SELECT email, role, tariff, paid_until FROM users WHERE email=?",
                         (user["agency"],)).fetchone()
        con.close()
        return active_tariff(dict(ag)) if ag else "free"
    pu = (user.get("paid_until") or "")[:19]
    if pu:
        try:
            if datetime.fromisoformat(pu).replace(tzinfo=timezone.utc) >= datetime.now(timezone.utc):
                return user["tariff"]
        except ValueError:
            pass
    return "free"


def user_info(u: dict) -> dict:
    """Наружу: без хэша. Лимиты — по активному тарифу (сайты + страницы обхода)."""
    t = active_tariff(u)
    agency = u.get("agency") or ""
    return {"email": u["email"], "role": u["role"], "tariff": u["tariff"],
            "agency": agency, "managed": bool(agency),
            "is_agency": u["role"] == "client" and not agency and t == "agency",
            "active_tariff": t, "limit": tariffs.limit_for(t),
            "crawl_pages": tariffs.crawl_pages_for(t),
            "paid_until": u.get("paid_until", ""), "created": u.get("created", ""),
            "trial": bool(u.get("trial_until")) and u.get("trial_until") == u.get("paid_until")
            and t != "free"}


def list_users() -> list:
    con = _conn()
    rows = con.execute("SELECT email, role, tariff, paid_until, created, trial_until, agency "
                       "FROM users ORDER BY created DESC").fetchall()
    con.close()
    return [user_info(dict(r)) for r in rows]


def mark_paid(email: str, tariff: str, days: int = tariffs.PERIOD_DAYS) -> str:
    """Платёж подтверждён → тариф активен на N дней от max(сейчас, paid_until)."""
    con = _conn()
    row = con.execute("SELECT paid_until FROM users WHERE email=?", (_norm(email),)).fetchone()
    base = datetime.now(timezone.utc)
    if row and row["paid_until"][:19]:
        try:
            old = datetime.fromisoformat(row["paid_until"][:19]).replace(tzinfo=timezone.utc)
            if old > base:
                base = old          # продление суммируется, а не затирается
        except ValueError:
            pass
    until = (base + timedelta(days=days)).isoformat(timespec="seconds")
    con.execute("UPDATE users SET tariff=?, paid_until=? WHERE email=?",
                (tariff, until, _norm(email)))
    con.commit()
    con.close()
    return until


# ══════════════════════════════════════════════════════════════════════════════
# 4. ПЛАТЕЖИ (таблица общая с billing_engine)
# ══════════════════════════════════════════════════════════════════════════════
def payment_new(ref: str, provider: str, provider_ref: str, email: str, tariff: str,
                kind: str = "one_time", months: int = 1, amount: int = 0) -> None:
    con = _conn()
    con.execute("INSERT INTO payments(ref, provider_ref, provider, email, tariff, kind, status, "
                "created, months, amount) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (ref, provider_ref, provider, _norm(email), tariff, kind, "pending", time.time(),
                 months, amount))
    con.commit()
    con.close()


def payment_get(ref: str) -> dict | None:
    con = _conn()
    row = con.execute("SELECT * FROM payments WHERE ref=?", (ref,)).fetchone()
    con.close()
    return dict(row) if row else None


def payment_by_provider_ref(provider_ref: str, provider: str = "yookassa") -> dict | None:
    """Платёж по id от провайдера — для webhook'ов (этап P)."""
    con = _conn()
    row = con.execute("SELECT * FROM payments WHERE provider_ref=? AND provider=?",
                      (provider_ref, provider)).fetchone()
    con.close()
    return dict(row) if row else None


def payment_claim(ref: str) -> bool:
    """Атомарно переводит платёж в paid. True — только у ОДНОГО вызывающего:
    confirm и webhook, пришедшие одновременно, не активируют тариф дважды."""
    con = _conn()
    cur = con.execute("UPDATE payments SET status='paid', paid_at=? WHERE ref=? AND status<>'paid'",
                      (datetime.now(timezone.utc).isoformat(timespec="seconds"), ref))
    con.commit()
    con.close()
    return cur.rowcount == 1


def payments_list(email: str | None = None, limit: int = 200) -> list:
    """История платежей: email=None — все (админ)."""
    con = _conn()
    if email is None:
        rows = con.execute("SELECT * FROM payments ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
    else:
        rows = con.execute("SELECT * FROM payments WHERE email=? ORDER BY created DESC LIMIT ?",
                           (_norm(email), limit)).fetchall()
    con.close()
    return [dict(r) for r in rows]


def user_row(email: str) -> dict | None:
    """Полная строка пользователя БЕЗ хэша пароля и секрета 2FA (для служебных нужд)."""
    con = _conn()
    row = con.execute("SELECT * FROM users WHERE email=?", (_norm(email),)).fetchone()
    con.close()
    if not row:
        return None
    d = dict(row)
    d.pop("pw", None)
    d.pop("twofa_secret", None)
    return d


def update_user(email: str, **fields) -> None:
    """Обновить служебные поля пользователя (белый список колонок)."""
    allowed = {"autopay_method", "autopay_title", "autopay_months", "autopay_fails",
               "autopay_last", "consent_at", "consent_ip", "verified", "trial_until",
               "tariff", "paid_until", "notify_email", "notify_email_on", "tg_chat",
               "notify_tg_on", "agency", "reports_on"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"Нельзя менять поля: {', '.join(sorted(bad))}")
    if not fields:
        return
    con = _conn()
    con.execute("UPDATE users SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE email=?",
                (*fields.values(), _norm(email)))
    con.commit()
    con.close()


def payment_mark(ref: str, status: str) -> None:
    con = _conn()
    con.execute("UPDATE payments SET status=? WHERE ref=?", (status, ref))
    con.commit()
    con.close()


# ══════════════════════════════════════════════════════════════════════════════
# 5. СБРОС ПАРОЛЯ (этап E): одноразовые токены + прямая смена
# ══════════════════════════════════════════════════════════════════════════════
def user_exists(email: str) -> bool:
    con = _conn()
    ok = con.execute("SELECT 1 FROM users WHERE email=?", (_norm(email),)).fetchone() is not None
    con.close()
    return ok


def token_new(kind: str, email: str, ttl_min: int = 60) -> str:
    """Одноразовый токен (сброс пароля). Предыдущий того же типа заменяется."""
    token = secrets.token_urlsafe(24)
    con = _conn()
    con.execute("DELETE FROM tokens WHERE kind=? AND email=?", (kind, _norm(email)))
    con.execute("INSERT INTO tokens(token, kind, email, expires) VALUES(?,?,?,?)",
                (token, kind, _norm(email), time.time() + ttl_min * 60))
    con.commit()
    con.close()
    return token


def token_take(kind: str, token: str) -> str | None:
    """Валидный токен → email (и сразу сжигается); просроченный/чужой → None."""
    if not token:
        return None
    con = _conn()
    row = con.execute("SELECT email, expires FROM tokens WHERE token=? AND kind=?",
                      (token, kind)).fetchone()
    if not row or row["expires"] < time.time():
        con.close()
        return None
    con.execute("DELETE FROM tokens WHERE token=?", (token,))
    con.commit()
    con.close()
    return row["email"]


def set_password_direct(email: str, new: str) -> None:
    """Смена пароля без старого — только для сброса по токену и админской установки."""
    if len(new) < MIN_PW:
        raise ValueError(f"Пароль от {MIN_PW} символов.")
    con = _conn()
    cur = con.execute("UPDATE users SET pw=? WHERE email=?", (hash_password(new), _norm(email)))
    con.execute("DELETE FROM sessions WHERE email=?", (_norm(email),))   # старые сессии — вон
    con.commit()
    con.close()
    if cur.rowcount == 0:
        raise ValueError("Такого пользователя нет.")


def set_tariff(email: str, tariff: str, paid_until: str = "") -> None:
    """Назначить тариф напрямую (админ, downgrade клиента на Free — этап K)."""
    con = _conn()
    cur = con.execute("UPDATE users SET tariff=?, paid_until=? WHERE email=?",
                      (tariff, paid_until, _norm(email)))
    con.commit()
    con.close()
    if cur.rowcount == 0:
        raise ValueError("Такого пользователя нет.")


def expire_now(email: str) -> None:
    """Принудительное окончание платного тарифа (webhook об отмене подписки)."""
    con = _conn()
    con.execute("UPDATE users SET paid_until=? WHERE email=?",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"), _norm(email)))
    con.commit()
    con.close()


# ══════════════════════════════════════════════════════════════════════════════
# 6. ДВУХФАКТОРНАЯ ЗАЩИТА (этап H): TOTP (RFC 6238) + коды восстановления
# ══════════════════════════════════════════════════════════════════════════════
def totp_secret_new() -> str:
    """Новый ключ в base32 (RFC 4648, без паддинга) — для ручного ввода в приложение."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_code(secret: str, t: float | None = None, digits: int = TOTP_DIGITS) -> str:
    """TOTP-код момента t (RFC 6238: SHA-1, шаг 30 с, HMAC-подпись счётчика)."""
    if t is None:
        t = time.time()
    key = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8))
    mac = hmac.new(key, struct.pack(">Q", int(t // TOTP_STEP)), hashlib.sha1).digest()
    off = mac[-1] & 0x0F                                   # динамическое смещение
    val = ((mac[off] & 0x7F) << 24) | (mac[off + 1] << 16) | (mac[off + 2] << 8) | mac[off + 3]
    return str(val % 10 ** digits).zfill(digits)


def totp_verify(secret: str, code: str, window: int = 1) -> bool:
    """Проверка кода с допуском ±window шагов (расхождение часов устройства)."""
    code = (code or "").strip()
    if not secret or not re.fullmatch(r"\d{6}", code):
        return False
    now = time.time()
    return any(hmac.compare_digest(totp_code(secret, now + i * TOTP_STEP), code)
               for i in range(-window, window + 1))


def otpauth_uri(email: str, secret: str) -> str:
    """Ссылка для приложения-аутентификатора (ручной ввод или сканирование)."""
    return (f"otpauth://totp/SEO-Autopilot:{email}"
            f"?secret={secret}&issuer=SEO-Autopilot&algorithm=SHA1&digits=6&period=30")


def recovery_generate(email: str) -> list:
    """8 новых одноразовых кодов (видны один раз); старые заменяются."""
    email = _norm(email)
    codes = ["-".join(secrets.token_hex(2) for _ in range(2)) for _ in range(RECOVERY_N)]
    con = _conn()
    con.execute("DELETE FROM recovery WHERE email=?", (email,))
    for c in codes:
        con.execute("INSERT INTO recovery(email, code_hash, used) VALUES(?,?,0)",
                    (email, hashlib.sha256(c.upper().encode()).hexdigest()))  # канон: верхний регистр
    con.commit()
    con.close()
    return codes


def recovery_take(email: str, code: str) -> bool:
    """Код восстановления: верный и неиспользованный → помечается used (одноразово)."""
    code = (code or "").strip().upper()
    if not re.fullmatch(r"[0-9A-F]{4}-[0-9A-F]{4}", code):
        return False
    h = hashlib.sha256(code.encode()).hexdigest()
    con = _conn()
    row = con.execute("SELECT rowid FROM recovery WHERE email=? AND code_hash=? AND used=0",
                      (_norm(email), h)).fetchone()
    if not row:
        con.close()
        return False
    con.execute("UPDATE recovery SET used=1 WHERE rowid=?", (row["rowid"],))
    con.commit()
    con.close()
    return True


def recovery_left(email: str) -> int:
    con = _conn()
    n = con.execute("SELECT COUNT(*) AS n FROM recovery WHERE email=? AND used=0",
                    (_norm(email),)).fetchone()["n"]
    con.close()
    return n


def set_2fa(email: str, secret: str, enabled: bool) -> None:
    """Записать ключ и флаг 2FA (enabled=False при незавершённом подключении)."""
    con = _conn()
    con.execute("UPDATE users SET twofa_secret=?, twofa_enabled=? WHERE email=?",
                (secret, int(bool(enabled)), _norm(email)))
    con.commit()
    con.close()


def twofa_state(email: str) -> dict:
    con = _conn()
    row = con.execute("SELECT twofa_secret, twofa_enabled FROM users WHERE email=?",
                      (_norm(email),)).fetchone()
    con.close()
    if not row:
        return {"secret": "", "enabled": False}
    return {"secret": row["twofa_secret"] or "", "enabled": bool(row["twofa_enabled"])}


def twofa_enabled(email: str) -> bool:
    return twofa_state(_norm(email))["enabled"]


def check_credentials(email: str, pw: str) -> bool:
    """Только проверка пароля, без создания сессии (первый шаг входа с 2FA)."""
    con = _conn()
    row = con.execute("SELECT pw FROM users WHERE email=?", (_norm(email),)).fetchone()
    con.close()
    return bool(row and verify_password(pw, row["pw"]))


def session_new(email: str) -> str:
    """Создать сессию — после проверки пароля И второго фактора."""
    token = secrets.token_urlsafe(32)
    con = _conn()
    con.execute("INSERT INTO sessions(token, email, expires) VALUES(?,?,?)",
                (token, _norm(email), time.time() + SESSION_DAYS * 86400))
    con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
    con.commit()
    con.close()
    return token


def token_peek(kind: str, token: str) -> str | None:
    """Как token_take, но НЕ сжигает токен (нужен для повторных попыток кода)."""
    if not token:
        return None
    con = _conn()
    row = con.execute("SELECT email, expires FROM tokens WHERE token=? AND kind=?",
                      (token, kind)).fetchone()
    con.close()
    if not row or row["expires"] < time.time():
        return None
    return row["email"]


# ── принудительный режим (этап J): 2FA обязательна для всех кабинетов ────────
def get_setting(key: str, default: str = "") -> str:
    con = _conn()
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    con.close()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    con = _conn()
    con.execute("INSERT INTO settings(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    con.commit()
    con.close()


def find_setting_by_value(value: str, prefix: str = "status:") -> str:
    """Обратный поиск: значение → ключ (этап N: токен публичного статуса →
    email владельца). Пустая строка — не найдено."""
    con = _conn()
    row = con.execute(
        "SELECT key FROM settings WHERE key LIKE ? AND value=? LIMIT 1",
        (prefix + "%", value)).fetchone()
    con.close()
    return row["key"][len(prefix):] if row else ""


def delete_setting(key: str) -> None:
    con = _conn()
    con.execute("DELETE FROM settings WHERE key=?", (key,))
    con.commit()
    con.close()


def twofa_enforced() -> bool:
    """«Требовать 2FA для всех кабинетов» — флаг, который задаёт админ (этап J)."""
    return get_setting("2fa_enforce") == "1"


# ══════════════════════════════════════════════════════════════════════════════
# 7. API-КЛЮЧИ (4.0): доступ к API без браузера — заголовок
#    Authorization: Bearer seoap_…  (или X-API-Key). Храним только sha256.
# ══════════════════════════════════════════════════════════════════════════════
API_KEY_PREFIX = "seoap_"
MAX_API_KEYS = 5


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def api_key_new(email: str, name: str = "") -> dict:
    email = _norm(email)
    con = _conn()
    n = con.execute("SELECT COUNT(*) AS n FROM api_keys WHERE email=?", (email,)).fetchone()["n"]
    if n >= MAX_API_KEYS:
        con.close()
        raise ValueError(f"Не больше {MAX_API_KEYS} ключей — удалите ненужный.")
    key = API_KEY_PREFIX + secrets.token_urlsafe(30)
    row = {"id": secrets.token_hex(6), "name": (name or "").strip()[:60], "prefix": key[:12],
           "created": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    con.execute("INSERT INTO api_keys(id, email, name, key_hash, prefix, created) VALUES(?,?,?,?,?,?)",
                (row["id"], email, row["name"], _key_hash(key), row["prefix"], row["created"]))
    con.commit()
    con.close()
    return row | {"key": key}                   # сам ключ — только здесь, один раз


def api_keys_list(email: str) -> list:
    con = _conn()
    rows = con.execute("SELECT id, name, prefix, created, last_used FROM api_keys WHERE email=? "
                       "ORDER BY created", (_norm(email),)).fetchall()
    con.close()
    return [dict(r) for r in rows]


def api_key_delete(email: str, kid: str) -> bool:
    con = _conn()
    cur = con.execute("DELETE FROM api_keys WHERE id=? AND email=?", (kid, _norm(email)))
    con.commit()
    con.close()
    return cur.rowcount > 0


def api_key_user(key: str) -> dict | None:
    """Ключ → пользователь (как validate_session) или None."""
    if not key or not key.startswith(API_KEY_PREFIX) or len(key) > 100:
        return None
    con = _conn()
    row = con.execute("SELECT id, email, last_used FROM api_keys WHERE key_hash=?",
                      (_key_hash(key),)).fetchone()
    if not row:
        con.close()
        return None
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if row["last_used"][:16] != now[:16]:          # не пишем в базу на каждый запрос
        con.execute("UPDATE api_keys SET last_used=? WHERE id=?", (now, row["id"]))
        con.commit()
    user = con.execute("SELECT email, role, tariff, paid_until, created, trial_until, agency "
                       "FROM users WHERE email=?", (row["email"],)).fetchone()
    con.close()
    return user_info(dict(user)) if user else None

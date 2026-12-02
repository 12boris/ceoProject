# -*- coding: utf-8 -*-
"""
ratelimit.py — ограничение частоты (скользящее окно) для входа, регистрации,
бесплатного аудита и других публичных точек.

Счётчики хранятся в auth.db (таблица ratelimit), поэтому переживают
перезапуск и общие для нескольких воркеров uvicorn.
"""

import time

import auth_engine


def _conn():
    con = auth_engine._conn()
    con.execute("CREATE TABLE IF NOT EXISTS ratelimit("
                "bucket TEXT NOT NULL, ts REAL NOT NULL)")
    con.execute("CREATE INDEX IF NOT EXISTS ratelimit_b ON ratelimit(bucket, ts)")
    return con


def hits(bucket: str, window_s: int) -> int:
    con = _conn()
    n = con.execute("SELECT COUNT(*) AS n FROM ratelimit WHERE bucket=? AND ts>?",
                    (bucket, time.time() - window_s)).fetchone()["n"]
    con.close()
    return n


def add(bucket: str) -> None:
    con = _conn()
    con.execute("INSERT INTO ratelimit(bucket, ts) VALUES(?,?)", (bucket, time.time()))
    # гигиена: записи старше суток не нужны ни одному лимиту
    con.execute("DELETE FROM ratelimit WHERE ts < ?", (time.time() - 86400 * 2,))
    con.commit()
    con.close()


def allow(bucket: str, limit: int, window_s: int) -> bool:
    """True и учёт попытки, если лимит не исчерпан; иначе False (без учёта)."""
    if hits(bucket, window_s) >= limit:
        return False
    add(bucket)
    return True


def clear(bucket: str) -> None:
    con = _conn()
    con.execute("DELETE FROM ratelimit WHERE bucket=?", (bucket,))
    con.commit()
    con.close()


def reset() -> None:
    """Для тестов: очистить все счётчики."""
    con = _conn()
    con.execute("DELETE FROM ratelimit")
    con.commit()
    con.close()

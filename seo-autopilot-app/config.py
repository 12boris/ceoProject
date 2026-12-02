# -*- coding: utf-8 -*-
"""
config.py — общие пути и настройки окружения.

SEOAP_DATA_DIR — папка с данными (auth.db, monitor.json, positions.json,
webhooks.db, audit_log.jsonl, _out/). По умолчанию — папка приложения
(совместимо со старыми установками). В Docker задаётся /app/data и
монтируется томом, чтобы ни один файл данных не терялся при пересборке.
"""

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent


def _load_keys_env() -> None:
    """keys.env рядом с приложением → os.environ (не перезаписывает заданное)."""
    kfile = APP_DIR / "keys.env"
    if not kfile.exists():
        return
    for line in kfile.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_keys_env()

DATA_DIR = Path(os.getenv("SEOAP_DATA_DIR", "").strip() or APP_DIR).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)


def data_path(name: str) -> Path:
    return DATA_DIR / name


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name, "").strip().lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on", "да")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default

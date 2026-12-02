# -*- coding: utf-8 -*-
"""
backup.py — резервная копия всех данных в один архив.

  python backup.py             — сделать бэкап сейчас (data/backups/…tar.gz)
  python backup.py --list      — список бэкапов

Что попадает: auth.db и webhooks.db (онлайн-копия через sqlite backup API —
безопасно на работающем сервере), monitor.json, positions.json,
audit_log.jsonl, secret.key (без него зашифрованные токены не прочитать —
храните архивы так же бережно, как keys.env). Сервер делает бэкап сам раз
в сутки (BACKUP_DAILY=1, по умолчанию) и хранит последние BACKUP_KEEP (14).

Восстановление: остановить сервер, распаковать архив в папку данных,
запустить сервер.
"""

import io
import sqlite3
import sys
import tarfile
import time
from pathlib import Path

import config

FILES = ("monitor.json", "positions.json", "audit_log.jsonl", "secret.key")
DBS = ("auth.db", "webhooks.db")


def backup_dir() -> Path:
    d = config.data_path("backups")
    d.mkdir(exist_ok=True)
    return d


def make_backup(keep: int | None = None) -> Path:
    keep = keep if keep is not None else config.env_int("BACKUP_KEEP", 14)
    ms = int(time.time() * 1000) % 1000
    out = backup_dir() / f"seoap-{time.strftime('%Y%m%d-%H%M%S')}-{ms:03d}.tar.gz"
    tmp = out.with_suffix(".tmp")
    with tarfile.open(tmp, "w:gz") as tar:
        for name in DBS:
            src = config.data_path(name)
            if not src.exists():
                continue
            snap = config.data_path(f".{name}.snapshot")
            with sqlite3.connect(src) as s, sqlite3.connect(snap) as d:
                s.backup(d)                      # консистентная копия без остановки сервера
            tar.add(snap, arcname=name)
            snap.unlink()
        for name in FILES:
            p = config.data_path(name)
            if p.exists():
                tar.add(p, arcname=name)
        info = tarfile.TarInfo("BACKUP_INFO.txt")
        txt = f"SEO-Автопилот backup {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode()
        info.size = len(txt)
        tar.addfile(info, io.BytesIO(txt))
    tmp.replace(out)
    for old in sorted(backup_dir().glob("seoap-*.tar.gz"))[:-keep or None]:
        old.unlink()
    return out


async def backup_loop():
    """Раз в сутки — бэкап (если BACKUP_DAILY не выключен)."""
    import asyncio
    import logging
    log = logging.getLogger("seoap.backup")
    while True:
        if config.env_bool("BACKUP_DAILY", True):
            try:
                p = make_backup()
                log.info("Бэкап готов: %s", p.name)
            except Exception:
                log.exception("Бэкап не удался")
        await asyncio.sleep(86400)


if __name__ == "__main__":
    if "--list" in sys.argv:
        for p in sorted(backup_dir().glob("seoap-*.tar.gz")):
            print(p.name, f"{p.stat().st_size // 1024} КБ")
    else:
        print(make_backup())

# -*- coding: utf-8 -*-
"""
jsonstore.py — надёжное чтение/запись JSON-реестров (monitor.json, positions.json).

  • запись атомарная: tmp-файл → fsync → rename; перед заменой текущая
    версия копируется в .bak (последняя заведомо читаемая);
  • чтение: файла нет — пустой реестр (первый запуск); файл битый —
    пробуем .bak, а битый откладываем в .corrupt-<время> для разбора;
    если не читается и .bak — StoreError, и НИЧЕГО не перезаписывается
    (раньше битый файл молча превращался в пустой и затирал все сайты).
"""

import json
import logging
import os
import shutil
import time
from pathlib import Path

log = logging.getLogger("seoap.store")


class StoreError(RuntimeError):
    """Реестр не читается — запись запрещена, чтобы не потерять данные."""


def load(path: Path, empty: dict) -> dict:
    if not path.exists():
        bak = path.with_suffix(path.suffix + ".bak")
        if bak.exists():
            log.warning("%s пропал — восстановлено из %s", path.name, bak.name)
            return json.loads(bak.read_text(encoding="utf-8"))
        return json.loads(json.dumps(empty))
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        corrupt = path.with_suffix(path.suffix + f".corrupt-{stamp}")
        shutil.copy2(path, corrupt)
        bak = path.with_suffix(path.suffix + ".bak")
        log.error("%s повреждён (%s), копия: %s", path.name, e, corrupt.name)
        try:
            data = json.loads(bak.read_text(encoding="utf-8"))
        except Exception:
            raise StoreError(f"{path.name} повреждён, резервной копии нет — восстановите из бэкапа "
                             f"(повреждённый файл сохранён как {corrupt.name}).")
        log.warning("%s восстановлен из %s", path.name, bak.name)
        return data


def save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=1)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    if path.exists():
        try:
            json.loads(path.read_text(encoding="utf-8"))       # в .bak — только читаемое
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        except (ValueError, UnicodeDecodeError):
            pass
    tmp.replace(path)

# -*- coding: utf-8 -*-
"""
secretbox.py — шифрование секретов в базе (токены Яндекса, ключи Search API
клиентов, OAuth-токен Вебмастера): Fernet (AES-128-CBC + HMAC-SHA256).

Ключ: SEOAP_SECRET_KEY из keys.env (urlsafe-base64, 32 байта — сгенерируйте
`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
или — если не задан — файл secret.key в папке данных (создаётся сам, права
600). Бэкап базы без ключа бесполезен для злоумышленника; потеряете ключ —
клиентам придётся заново ввести ключи и подключить Яндекс.

Совместимость: значения без префикса «enc:» считаются старыми открытыми
и читаются как есть (миграция — при следующей записи).
"""

import os

from cryptography.fernet import Fernet, InvalidToken

import config

PREFIX = "enc:"
_F: dict = {}


def _fernet() -> Fernet:
    if "f" in _F:
        return _F["f"]
    key = config.env("SEOAP_SECRET_KEY")
    if not key:
        f = config.data_path("secret.key")
        if f.exists():
            key = f.read_text().strip()
        else:
            key = Fernet.generate_key().decode()
            f.write_text(key)
            try:
                os.chmod(f, 0o600)
            except OSError:
                pass
    _F["f"] = Fernet(key.encode())
    return _F["f"]


def seal(value: str) -> str:
    if not value:
        return ""
    return PREFIX + _fernet().encrypt(value.encode()).decode()


def open_(value: str) -> str:
    if not value:
        return ""
    if not value.startswith(PREFIX):
        return value                                # старое открытое значение
    try:
        return _fernet().decrypt(value[len(PREFIX):].encode()).decode()
    except InvalidToken:
        return ""                                   # ключ сменили — секрет нужно ввести заново


def reset_cache() -> None:
    _F.clear()

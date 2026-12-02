# -*- coding: utf-8 -*-
"""
manage.py — служебные команды на сервере.

  python manage.py set-password admin@local      — новый пароль (спросит дважды)
  python manage.py disable-2fa admin@local        — снять 2FA (потерян телефон и коды)
  python manage.py backup                         — бэкап данных сейчас
  python manage.py users                          — список кабинетов

В Docker:  docker compose exec app python manage.py set-password admin@local
"""

import getpass
import sys

import auth_engine
import backup


def main(argv: list) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "set-password" and len(argv) == 3:
        pw = getpass.getpass("Новый пароль (от 8 символов): ")
        if pw != getpass.getpass("Ещё раз: "):
            print("Пароли не совпали.")
            return 1
        auth_engine.set_password_direct(argv[2], pw)     # заодно завершает все сессии
        print(f"Пароль для {argv[2]} изменён.")
    elif cmd == "disable-2fa" and len(argv) == 3:
        auth_engine.set_2fa(argv[2], "", False)
        print(f"2FA для {argv[2]} выключена.")
    elif cmd == "backup":
        print(backup.make_backup())
    elif cmd == "users":
        for u in auth_engine.list_users():
            print(f"{u['email']:40} {u['role']:7} {u['active_tariff']:7} {u.get('agency') or ''}")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

#!/usr/bin/env bash
# run.sh — запуск «SEO-Автопилот» с РЕАЛЬНЫМИ данными одной командой.
# Использование:  ./run.sh   →   открой http://127.0.0.1:8000
set -e
cd "$(dirname "$0")"

# 1. Python
PY=python3
command -v $PY >/dev/null || { echo "Нужен Python 3.10+: https://python.org"; exit 1; }

# 2. Изолированное окружение (один раз, повторные запуски — мгновенные)
if [ ! -x .venv/bin/python ]; then
  echo "→ Создаём окружение и ставим зависимости (один раз)…"
  $PY -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
fi

# 3. Ключи (необязательно, см. keys.env.example)
[ -f keys.env ] && echo "→ Ключи подхвачены из keys.env"

echo ""
echo "══════════════════════════════════════════════════════"
echo "  SEO-Автопилот · режим реальных данных"
echo "  Открой в браузере:  http://127.0.0.1:8000"
echo "  Остановить: Ctrl+C"
echo "══════════════════════════════════════════════════════"
echo ""
exec .venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000

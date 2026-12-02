#!/usr/bin/env bash
# Браузерные тесты (Playwright + Chromium): страницы без ошибок JS и путь
# клиента «бесплатная проверка → регистрация → кабинет».
# Запуск из папки приложения:  bash tests/e2e/run.sh
# Нужны: node + пакет playwright (npm i playwright && npx playwright install chromium).
set -euo pipefail
cd "$(dirname "$0")/../.."
APP_PORT=${APP_PORT:-8899}; SITE_PORT=${SITE_PORT:-8898}
DATA=$(mktemp -d); SHOTS=${SHOTS:-$DATA/shots}; mkdir -p "$SHOTS"
python3 -m http.server "$SITE_PORT" --bind 127.0.0.1 --directory tests/e2e/site >/dev/null 2>&1 & SITE_PID=$!
SEOAP_DATA_DIR=$DATA SEOAP_ALLOW_PRIVATE=1 ADMIN_PASSWORD=e2e-admin-pass \
  python3 -m uvicorn main:app --host 127.0.0.1 --port "$APP_PORT" >"$DATA/app.log" 2>&1 & APP_PID=$!
trap 'kill $SITE_PID $APP_PID 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do curl -sf "http://127.0.0.1:$APP_PORT/api/health" >/dev/null && break; sleep 0.5; done
node tests/e2e/pages.js "http://127.0.0.1:$APP_PORT" / /dashboard /mascot /demo /check /pricing /legal/offer \
  | tee "$DATA/pages.log"
if grep -q '"errs":\["pageerror' "$DATA/pages.log"; then echo "FAIL: ошибки JS на страницах"; exit 1; fi
node tests/e2e/flow.js "http://127.0.0.1:$APP_PORT" "http://127.0.0.1:$SITE_PORT/" "$SHOTS" | tee "$DATA/flow.log"
if grep -q '^FAIL' "$DATA/flow.log"; then exit 1; fi
echo "Скриншоты: $SHOTS"

# Развёртывание на VPS (этап E) — 15 минут

## Что понадобится

- VPS с Ubuntu 22+ (1 vCPU / 1 ГБ хватит для старта), Docker + compose plugin:
  `curl -fsSL https://get.docker.com | sh`
- Домен (например `seo.example.ru`), A-запись на IP сервера.
- Папка приложения на сервере (scp/rsync весь `seo-autopilot-app/`).

## Запуск

```bash
cd seo-autopilot-app
cp keys.env.example keys.env && nano keys.env     # ключи PSI/LLM/SMTP/STRIPE_*, ADMIN_PASSWORD
mkdir -p data                                      # все данные приложения (том)
cd deploy
DOMAIN=seo.example.ru docker compose up -d --build
```

Открой `https://seo.example.ru` — сертификат Let's Encrypt выпустится
автоматически (первые ~30 секунд может отдавать ошибку TLS — это нормально).
Войди `admin@local` (пароль из `ADMIN_PASSWORD`; если не задан — смотри
`data/admin_password.txt`) и сразу смени пароль.

## Обновление версии

```bash
# заменить файлы приложения (scp/rsync), затем из deploy/:
docker compose up -d --build      # данные в ../data сохраняются
```

## Бэкап

```bash
# сервер сам делает бэкап раз в сутки в data/backups (последние 14 архивов);
# вручную:
docker compose exec app python manage.py backup
# забирайте архивы с сервера (rsync/scp) вместе с keys.env — без ключа
# шифрования (SEOAP_SECRET_KEY или data/secret.key) токены клиентов не прочитать
```

## Продакшн-настройки в keys.env

| Ключ | Зачем |
|---|---|
| `ADMIN_PASSWORD` | пароль админа при первом старте (потом сменить в UI) |
| `CORS_ORIGINS` | нужен, только если интерфейс на другом домене (по умолчанию CORS закрыт) |
| `STRIPE_SECRET_KEY` + `STRIPE_PRICE_PRO` + `STRIPE_PRICE_AGENCY` | рекуррентные подписки (ежемесячное списание) |
| `STRIPE_WEBHOOK_SECRET` | webhook-эндпоинт: в Stripe Dashboard → Developers → Webhooks → `https://seo.example.ru/api/billing/webhook/stripe`, события: `checkout.session.completed`, `invoice.paid`, `customer.subscription.deleted` |
| `SMTP_*` | восстановление пароля по email + авто-дайджест |

## Честные ограничения этого деплоя

- Docker в песочнице, где собирался прототип, недоступен — Dockerfile/compose/
  Caddyfile написаны по стандартам и проверены синтаксически (YAML-парсер,
  ревизия путей), но `docker compose up` здесь не выполнялся. На VPS при
  первом запуске возможны мелочи (права на файлы, версия Caddy) — это
  нормальный первый деплой.
- Один контейнер приложения = один процесс uvicorn (фоновые задачи —
  мониторинг, автоплатежи, рассылки — живут в нём же). SQLite в режиме WAL
  спокойно держит сотни кабинетов; при росте до тысяч активных клиентов —
  переход на PostgreSQL и отдельный воркер очереди (см. ../UPGRADE.md).
- Сертификаты Caddy хранятся в volume `caddy_data` — не удаляйте его без нужды,
  иначе Let's Encrypt может временно ограничить перевыпуск.

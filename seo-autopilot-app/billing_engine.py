# -*- coding: utf-8 -*-
"""
billing_engine.py — оплата тарифов (этапы D+E): Stripe Checkout и ЮKassa.

Как это работает (честно о прототипе):
  * провайдер выбирается автоматически: STRIPE_SECRET_KEY → Stripe,
    иначе YOOKASSA_SHOP_ID + YOOKASSA_SECRET_KEY → ЮKassa;
  * по умолчанию — разовый платёж за 30 дней тарифа (работает локально,
    подтверждение polling'ом: пользователь возвращается на ?paid=1&ref=…,
    сервер спрашивает у API реальный статус платежа; webhook'и на localhost
    физически не долетают);
  * ЭТАП E, рекуррент: если для Stripe заданы STRIPE_PRICE_PRO /
    STRIPE_PRICE_AGENCY (id Price с интервалом recurring из Stripe Dashboard),
    checkout уходит в mode=subscription — списание ежемесячное. Продление и
    отмена приходят webhook'ами (invoice.paid / customer.subscription.deleted),
    поэтому рекуррент требует продакшн-сервера с HTTPS. ЮKassa-рекуррент
    честно не делался: он требует отдельного договора с ЮKassa — там
    продление = повторный разовый платёж;
  * webhook активирует тариф СРАЗУ из события (без походов в API) — это же
    позволяет покрывать его юнит-тестами с синтетическими событиями;
  * без ключей — честный отказ «оплата не настроена», тарифы Free работают.

Stripe API: REST v1 (form-encoded, Bearer-ключ). ЮKassa: REST v3
(basic auth shopId:secret, заголовок Idempotence-Key). Обе — через httpx,
без SDK.
"""

import hashlib
import hmac
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx

import auth_engine
import config
import tariffs

log = logging.getLogger("seoap.billing")

STRIPE_API = "https://api.stripe.com/v1"
YOOKASSA_API = "https://api.yookassa.ru/v3"


def _keys() -> dict:
    import os
    return {
        "stripe": os.getenv("STRIPE_SECRET_KEY", "").strip(),
        "stripe_whsec": os.getenv("STRIPE_WEBHOOK_SECRET", "").strip(),
        "yookassa_shop": os.getenv("YOOKASSA_SHOP_ID", "").strip(),
        "yookassa_secret": os.getenv("YOOKASSA_SECRET_KEY", "").strip(),
    }


def configured() -> dict:
    k = _keys()
    return {"stripe": bool(k["stripe"]),
            "yookassa": bool(k["yookassa_shop"] and k["yookassa_secret"])}


def provider_available() -> str | None:
    """Рынок РФ (этап P): ЮKassa — приоритетный провайдер (карты РФ, СБП, Mir);
    Stripe подключается, только если ЮKassa не настроена."""
    c = configured()
    return "yookassa" if c["yookassa"] else ("stripe" if c["stripe"] else None)


async def yookassa_webhook(event: dict) -> dict:
    """Уведомление ЮKassa (payment.succeeded / payment.canceled), этап P.

    Тело уведомления НЕ считаем истиной: по id платежа спрашиваем статус у
    API ЮKassa — как в confirm(). Так webhook нельзя подделать без shop-ключа.
    Эндпоинт без авторизации (ЮKassa не знает про наши сессии) — но незаданные
    ключи просто отключают webhook.
    """
    obj = event.get("object") or {}
    pid = (obj.get("id") or "").strip()
    if not pid:
        return {"ok": False, "message": "нет id платежа"}
    k = _keys()
    if not (k["yookassa_shop"] and k["yookassa_secret"]):
        return {"ok": False, "message": "ЮKassa не настроена — webhook отключён"}
    p = auth_engine.payment_by_provider_ref(pid, "yookassa")
    if not p:
        return {"ok": False, "message": f"платёж {pid[:12]}… не найден у нас"}
    if p["status"] == "paid":
        return {"ok": True, "already": True}
    async with httpx.AsyncClient(timeout=30, auth=(k["yookassa_shop"], k["yookassa_secret"])) as cli:
        r = await cli.get(f"{YOOKASSA_API}/payments/{pid}")
    if r.status_code != 200:
        return {"ok": False, "message": f"ЮKassa недоступна: HTTP {r.status_code}"}
    st = r.json().get("status")
    if st == "canceled" and p["status"] == "pending":
        auth_engine.payment_mark(p["ref"], "canceled")
        if p.get("kind") == "autopay":
            _autopay_fail(p["email"], "canceled")
        return {"ok": True, "paid": False, "canceled": True}
    if st != "succeeded":
        return {"ok": True, "paid": False, "message": "статус у ЮKassa ещё не succeeded"}
    if not auth_engine.payment_claim(p["ref"]):          # confirm успел раньше
        return {"ok": True, "already": True}
    until = auth_engine.mark_paid(p["email"], p["tariff"], tariffs.days_for(int(p.get("months") or 1)))
    on_paid(p, r.json())
    return {"ok": True, "paid": True, "tariff": p["tariff"], "email": p["email"], "until": until}


def on_paid(payment: dict, provider_obj: dict) -> None:
    """После успешной активации: если ЮKassa сохранила способ оплаты
    (автоплатежи), запоминаем его id — данные карты у нас не хранятся."""
    if payment.get("provider") != "yookassa":
        return
    pm = (provider_obj or {}).get("payment_method") or {}
    if pm.get("saved") and pm.get("id"):
        title = pm.get("title") or {"bank_card": "банковская карта", "sbp": "СБП",
                                    "yoo_money": "ЮMoney"}.get(pm.get("type", ""), "способ оплаты")
        auth_engine.update_user(payment["email"], autopay_method=pm["id"], autopay_title=title,
                                autopay_months=int(payment.get("months") or 1), autopay_fails=0)


# ── 54-ФЗ: чек в каждом платеже ЮKassa ──────────────────────────────────────
def receipts_on() -> bool:
    """Чеки включены по умолчанию (продажа физлицам без чека — нарушение 54-ФЗ).
    YOOKASSA_RECEIPT=0 — только если чеки пробиваются другим способом."""
    return config.env_bool("YOOKASSA_RECEIPT", True)


def yookassa_receipt(email: str, description: str, amount_rub: int) -> dict:
    """Чек для ЮKassa: услуга, полный расчёт. vat_code: 1 — без НДС (УСН/НПД),
    4 — НДС 20%, 11/12 — НДС 5%/7% (УСН с НДС с 2025). tax_system_code — если
    у магазина несколько систем налогообложения."""
    item = {"description": description[:128], "quantity": "1.00",
            "amount": {"value": f"{amount_rub:.2f}", "currency": "RUB"},
            "vat_code": config.env_int("YOOKASSA_VAT_CODE", 1),
            "payment_mode": "full_payment", "payment_subject": "service"}
    r = {"customer": {"email": email}, "items": [item]}
    tsc = config.env("YOOKASSA_TAX_SYSTEM")
    if tsc.isdigit():
        r["tax_system_code"] = int(tsc)
    return r


def autopay_enabled() -> bool:
    """Автоплатежи ЮKassa: включаются в ЮKassa по заявке магазина, у нас — ключом
    YOOKASSA_AUTOPAY=1. Без него — разовые платежи, как раньше."""
    return config.env_bool("YOOKASSA_AUTOPAY", False) and configured()["yookassa"]


def _stripe_price_id(tariff: str) -> str:
    """id Price с recurring-интервалом (price_…) — если задан, платим подпиской."""
    import os
    return os.getenv(f"STRIPE_PRICE_{tariff.upper()}", "").strip()


def subscription_mode() -> bool:
    """Рекуррент включён, если заданы price-ключи хотя бы для одного тарифа."""
    return any(_stripe_price_id(t) for t in ("pro", "agency"))


# ══════════════════════════════════════════════════════════════════════════════
# 1. СОЗДАНИЕ ПЛАТЁЖА
# ══════════════════════════════════════════════════════════════════════════════
RETURN_PATH = "/dashboard"      # здесь живёт логика подтверждения оплаты


def _describe(tariff: str, months: int) -> str:
    t = tariffs.TARIFFS[tariff]
    period = "12 месяцев" if months == 12 else f"{tariffs.days_for(months)} дней"
    return f"SEO-Автопилот {t['name'].split(' — ')[0]}: доступ к сервису на {period}"


async def checkout(tariff: str, email: str, base_url: str, months: int = 1,
                   autopay: bool = False) -> dict:
    """Создаёт платёж → {"provider", "url", "ref", "kind"}. Без ключей — ValueError.
    autopay=True (только ЮKassa с YOOKASSA_AUTOPAY=1) — сохранить способ оплаты
    для автоматического продления."""
    t = tariffs.TARIFFS.get(tariff)
    if not t or tariff == "free":
        raise ValueError(f"Тариф «{tariff}» не продаётся.")
    months = tariffs.check_months(months)
    amount = tariffs.price_rub(tariff, months)
    prov = provider_available()
    kind = "subscription" if (prov == "stripe" and _stripe_price_id(tariff) and months == 1) \
        else "one_time"
    if prov == "stripe":
        url, ref, provider_ref = await _stripe_checkout(tariff, t, email, base_url, kind,
                                                        months, amount)
    elif prov == "yookassa":
        save = bool(autopay and autopay_enabled())
        url, ref, provider_ref = await _yookassa_checkout(tariff, t, email, base_url,
                                                          months, amount, save)
        kind = "autopay_first" if save else "one_time"
    else:
        raise ValueError("Оплата не настроена: добавьте YOOKASSA_SHOP_ID + YOOKASSA_SECRET_KEY "
                         "(или STRIPE_SECRET_KEY) в keys.env. Юрлица могут оплатить по счёту.")
    auth_engine.payment_new(ref, prov, provider_ref, email, tariff, kind, months, amount)
    return {"provider": prov, "url": url, "ref": ref, "tariff": tariff, "kind": kind,
            "months": months, "amount": amount}


async def _stripe_checkout(tariff: str, t: dict, email: str, base_url: str,
                           kind: str, months: int = 1, amount: int = 0) -> tuple[str, str, str]:
    key = _keys()["stripe"]
    common = {
        "success_url": f"{base_url}{RETURN_PATH}?paid=1&provider=stripe&ref={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base_url}{RETURN_PATH}?cancelled=1",
        "customer_email": email,
        "client_reference_id": email,
        "metadata[tariff]": tariff,
        "subscription_data[metadata][email]": email,
        "subscription_data[metadata][tariff]": tariff,
    }
    if kind == "subscription":
        # рекуррент: Price с recurring-интервалом создаётся в Stripe Dashboard
        data = common | {"mode": "subscription",
                         "line_items[0][price]": _stripe_price_id(tariff),
                         "line_items[0][quantity]": "1"}
    else:
        data = common | {
            "mode": "payment",
            "line_items[0][quantity]": "1",
            "line_items[0][price_data][currency]": "rub",
            # RUB в Stripe — zero-decimal: сумма в рублях, не в копейках
            "line_items[0][price_data][unit_amount]": str(amount or t["rub"]),
            "line_items[0][price_data][product_data][name]": _describe(tariff, months),
        }
    async with httpx.AsyncClient(timeout=30) as cli:
        r = await cli.post(f"{STRIPE_API}/checkout/sessions", data=data,
                           headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200:
        raise ValueError(f"Stripe отклонил платёж: HTTP {r.status_code}")
    d = r.json()
    return d["url"], d["id"], d["id"]


async def _yookassa_checkout(tariff: str, t: dict, email: str, base_url: str,
                             months: int = 1, amount: int = 0,
                             save_method: bool = False) -> tuple[str, str, str]:
    k = _keys()
    ref = str(uuid.uuid4())                      # наш id → он же в return_url
    amount = amount or t["rub"]
    desc = _describe(tariff, months)
    body = {
        "amount": {"value": f"{amount:.2f}", "currency": "RUB"},
        "capture": True,
        "confirmation": {"type": "redirect",
                         "return_url": f"{base_url}{RETURN_PATH}?paid=1&provider=yookassa&ref={ref}"},
        "description": f"{desc} ({email})"[:128],
        "metadata": {"email": email, "tariff": tariff, "ref": ref, "months": str(months)},
    }
    if receipts_on():
        body["receipt"] = yookassa_receipt(email, desc, amount)
    if save_method:
        body["save_payment_method"] = True
    async with httpx.AsyncClient(timeout=30, auth=(k["yookassa_shop"], k["yookassa_secret"])) as cli:
        r = await cli.post(f"{YOOKASSA_API}/payments", json=body,
                           headers={"Idempotence-Key": str(uuid.uuid4())})
    if r.status_code not in (200, 201):
        raise ValueError(f"ЮKassa отклонила платёж: HTTP {r.status_code}")
    d = r.json()
    url = (d.get("confirmation") or {}).get("confirmation_url")
    if not url:
        raise ValueError("ЮKassa не вернула ссылку на оплату.")
    # ref — наш uuid (он в return_url), provider_ref — их id платежа для confirm
    return url, ref, d["id"]


# ══════════════════════════════════════════════════════════════════════════════
# 2. ПОДТВЕРЖДЕНИЕ (polling реального статуса у провайдера)
# ══════════════════════════════════════════════════════════════════════════════
async def confirm(ref: str, user: dict | None = None) -> dict:
    """Спрашивает у API провайдера статус платежа; оплачен → активация тарифа.
    user — кто спрашивает: чужие платежи (кроме админа) не показываем."""
    p = auth_engine.payment_get(ref)
    if p and user and user.get("role") != "admin" and p["email"] != user.get("email"):
        p = None
    if not p:
        raise ValueError("Такой платёж не найден — вернитесь в кабинет и начните оплату заново.")
    if p["status"] == "paid":
        return {"ok": True, "tariff": p["tariff"], "email": p["email"], "already": True}

    k = _keys()
    if p["provider"] == "stripe":
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.get(f"{STRIPE_API}/checkout/sessions/{p['provider_ref']}",
                              headers={"Authorization": f"Bearer {k['stripe']}"})
        if r.status_code != 200:
            raise ValueError(f"Stripe недоступен: HTTP {r.status_code}")
        body = r.json()
        paid = body.get("payment_status") == "paid"
    elif p["provider"] == "yookassa":
        async with httpx.AsyncClient(timeout=30, auth=(k["yookassa_shop"], k["yookassa_secret"])) as cli:
            r = await cli.get(f"{YOOKASSA_API}/payments/{p['provider_ref']}")
        if r.status_code != 200:
            raise ValueError(f"ЮKassa недоступна: HTTP {r.status_code}")
        body = r.json()
        paid = body.get("status") == "succeeded"
    else:
        raise ValueError("Неизвестный провайдер платежа.")

    if not paid:
        return {"ok": False, "message": "Платёж ещё не прошёл — попробуйте через минуту."}
    if not auth_engine.payment_claim(ref):                # webhook успел раньше
        return {"ok": True, "tariff": p["tariff"], "email": p["email"], "already": True}
    until = auth_engine.mark_paid(p["email"], p["tariff"], tariffs.days_for(int(p.get("months") or 1)))
    on_paid(p, body)
    return {"ok": True, "tariff": p["tariff"], "email": p["email"], "until": until}


# ══════════════════════════════════════════════════════════════════════════════
# 3. ПОДПИСКИ (таблица subscriptions в auth.db; маппинг Stripe sub_… → клиент)
# ══════════════════════════════════════════════════════════════════════════════
def subscription_upsert(sub_id: str, email: str, tariff: str, status: str = "active") -> None:
    con = auth_engine._conn()
    con.execute("INSERT INTO subscriptions(sub, email, tariff, status) VALUES(?,?,?,?) "
                "ON CONFLICT(sub) DO UPDATE SET status=excluded.status",
                (sub_id, email, tariff, status))
    con.commit()
    con.close()


def subscription_get(sub_id: str) -> dict | None:
    con = auth_engine._conn()
    row = con.execute("SELECT * FROM subscriptions WHERE sub=?", (sub_id,)).fetchone()
    con.close()
    return dict(row) if row else None


def subscription_set_status(sub_id: str, status: str) -> None:
    con = auth_engine._conn()
    con.execute("UPDATE subscriptions SET status=? WHERE sub=?", (status, sub_id))
    con.commit()
    con.close()


# ══════════════════════════════════════════════════════════════════════════════
# 4. WEBHOOK STRIPE (для продакшн-сервера; на localhost не долетает)
# ══════════════════════════════════════════════════════════════════════════════
STRIPE_TOLERANCE_S = 300      # как в официальных SDK: старше 5 минут — повтор (replay)


def stripe_verify_signature(payload: bytes, header: str, secret: str,
                            tolerance: int = STRIPE_TOLERANCE_S) -> bool:
    """Проверка заголовка Stripe-Signature: v1 = HMAC-SHA256("{t}.{payload}"),
    плюс свежесть метки времени t (защита от повторной отправки события)."""
    import time
    try:
        items = [p.split("=", 1) for p in header.split(",")]
        ts = next(v.strip() for k, v in items if k.strip() == "t")
        sigs = [v.strip() for k, v in items if k.strip() == "v1"]
        if not sigs or abs(time.time() - int(ts)) > tolerance:
            return False
    except (StopIteration, ValueError, AttributeError):
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in sigs)


async def handle_stripe_webhook(payload: bytes, signature: str) -> dict:
    """Активация/продление/отмена — прямо из события, без походов в API Stripe."""
    k = _keys()
    if not k["stripe_whsec"]:
        raise ValueError("STRIPE_WEBHOOK_SECRET не задан — webhook отключён.")
    if not stripe_verify_signature(payload, signature, k["stripe_whsec"]):
        raise ValueError("Подпись webhook неверна.")
    import json
    event = json.loads(payload)
    t = event.get("type", "")
    obj = (event.get("data") or {}).get("object", {})

    if t == "checkout.session.completed":
        # первая оплата (и разовая, и первая инвойс подписки)
        p = auth_engine.payment_get(obj.get("id", ""))
        if not p:
            return {"ok": True, "ignored": "нет нашего платежа под эту сессию"}
        sub_id = obj.get("subscription")
        if sub_id:
            subscription_upsert(sub_id, p["email"], p["tariff"], "active")
        if not auth_engine.payment_claim(p["ref"]):      # confirm успел раньше
            return {"ok": True, "already": True}
        until = auth_engine.mark_paid(p["email"], p["tariff"],
                                      tariffs.days_for(int(p.get("months") or 1)))
        return {"ok": True, "activated": p["tariff"], "email": p["email"], "until": until[:10]}

    if t == "invoice.paid":
        # ежемесячное продление подписки
        s = subscription_get(obj.get("subscription", ""))
        if not s or s["status"] != "active":
            return {"ok": True, "ignored": "нет активной подписки под этот invoice"}
        until = auth_engine.mark_paid(s["email"], s["tariff"])
        return {"ok": True, "renewed": s["tariff"], "email": s["email"], "until": until[:10]}

    if t == "customer.subscription.deleted":
        # отмена/неоплатa подписки → платный тариф закрывается честно и сразу
        s = subscription_get(obj.get("id", ""))
        if not s:
            return {"ok": True, "ignored": "нет такой подписки"}
        auth_engine.expire_now(s["email"])
        subscription_set_status(s["sub"], "canceled")
        return {"ok": True, "canceled": s["email"]}

    return {"ok": True, "ignored": t}


# ══════════════════════════════════════════════════════════════════════════════
# 5. АВТОПЛАТЕЖИ ЮKassa: продление за сутки до окончания тарифа
# ══════════════════════════════════════════════════════════════════════════════
AUTOPAY_BEFORE_H = 24       # за сколько часов до конца срока пробуем списать
AUTOPAY_MAX_FAILS = 3       # после трёх неудач подряд автоплатёж отключается


def autopay_state(email: str) -> dict:
    u = auth_engine.user_row(email) or {}
    return {"available": autopay_enabled(), "on": bool(u.get("autopay_method")),
            "method": u.get("autopay_title", ""), "months": u.get("autopay_months", 1),
            "fails": u.get("autopay_fails", 0)}


def autopay_disable(email: str) -> None:
    """Отвязать способ оплаты: id забываем, дальше — только ручная оплата."""
    auth_engine.update_user(email, autopay_method="", autopay_title="", autopay_fails=0)


def _autopay_due(u: dict, now: datetime) -> bool:
    if not u.get("autopay_method") or u.get("role") == "admin" or u.get("tariff") == "free":
        return False
    pu = (u.get("paid_until") or "")[:19]
    if not pu:
        return False
    try:
        until = datetime.fromisoformat(pu).replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    if until - now > timedelta(hours=AUTOPAY_BEFORE_H):
        return False
    if until < now - timedelta(days=3):          # давно истёк — не списываем без спроса
        return False
    return (u.get("autopay_last") or "")[:10] != now.date().isoformat()   # раз в сутки


async def autopay_charge(email: str) -> dict:
    """Списание по сохранённому способу оплаты (без участия клиента)."""
    u = auth_engine.user_row(email)
    if not u or not u.get("autopay_method"):
        raise ValueError("Автоплатёж не подключён.")
    k = _keys()
    months = int(u.get("autopay_months") or 1)
    tariff = u["tariff"]
    amount = tariffs.price_rub(tariff, months)
    ref = str(uuid.uuid4())
    desc = _describe(tariff, months) + " (автопродление)"
    body = {"amount": {"value": f"{amount:.2f}", "currency": "RUB"}, "capture": True,
            "payment_method_id": u["autopay_method"], "description": f"{desc} ({email})"[:128],
            "metadata": {"email": email, "tariff": tariff, "ref": ref, "months": str(months)}}
    if receipts_on():
        body["receipt"] = yookassa_receipt(email, desc, amount)
    auth_engine.update_user(email, autopay_last=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    async with httpx.AsyncClient(timeout=30, auth=(k["yookassa_shop"], k["yookassa_secret"])) as cli:
        r = await cli.post(f"{YOOKASSA_API}/payments", json=body,
                           headers={"Idempotence-Key": ref})
    if r.status_code not in (200, 201):
        _autopay_fail(email, f"HTTP {r.status_code}")
        return {"ok": False, "error": f"ЮKassa отклонила автоплатёж: HTTP {r.status_code}"}
    d = r.json()
    auth_engine.payment_new(ref, "yookassa", d.get("id", ""), email, tariff, "autopay", months, amount)
    if d.get("status") == "succeeded":
        if auth_engine.payment_claim(ref):
            until = auth_engine.mark_paid(email, tariff, tariffs.days_for(months))
            auth_engine.update_user(email, autopay_fails=0)
            return {"ok": True, "paid": True, "until": until}
    if d.get("status") == "canceled":
        auth_engine.payment_mark(ref, "canceled")
        reason = (d.get("cancellation_details") or {}).get("reason", "")
        _autopay_fail(email, reason or "canceled")
        return {"ok": False, "error": f"Автоплатёж отклонён: {reason or 'отмена'}"}
    return {"ok": True, "paid": False, "pending": True}    # дойдёт webhook'ом


def _autopay_fail(email: str, reason: str) -> None:
    u = auth_engine.user_row(email) or {}
    fails = int(u.get("autopay_fails") or 0) + 1
    log.warning("Автоплатёж %s не прошёл (%s), попытка %s", email, reason, fails)
    if fails >= AUTOPAY_MAX_FAILS:
        autopay_disable(email)
        _mail(email, "Автопродление SEO-Автопилота отключено",
              "Мы трижды не смогли списать оплату за тариф по сохранённому способу оплаты, "
              "поэтому автопродление отключено. Продлить тариф можно вручную в кабинете "
              "(«Тариф и оплата»). Данные ваших сайтов сохранены.")
    else:
        auth_engine.update_user(email, autopay_fails=fails)


def _mail(email: str, subject: str, text: str) -> None:
    try:
        import monitor_engine
        monitor_engine.send_email(email, subject, text)
    except Exception as e:                       # без SMTP письмо просто не уходит
        log.info("Письмо %s не отправлено: %s", email, e)


async def autopay_sweep(now: datetime | None = None) -> list:
    if not autopay_enabled():
        return []
    now = now or datetime.now(timezone.utc)
    out = []
    con = auth_engine._conn()
    rows = [dict(r) for r in con.execute(
        "SELECT email, role, tariff, paid_until, autopay_method, autopay_last FROM users "
        "WHERE autopay_method<>''").fetchall()]
    con.close()
    for u in rows:
        if _autopay_due(u, now):
            try:
                out.append({"email": u["email"], **await autopay_charge(u["email"])})
            except Exception as e:
                log.exception("Автоплатёж %s упал", u["email"])
                out.append({"email": u["email"], "ok": False, "error": type(e).__name__})
    return out


REMIND_DAYS = 3            # за сколько дней напоминать об окончании тарифа


def reminder_sweep(now: datetime | None = None) -> list:
    """Письмо за 3 дня до конца пробного/оплаченного периода (если нет
    автопродления) — один раз на каждый срок. Без SMTP молча пропускается."""
    now = now or datetime.now(timezone.utc)
    sent = []
    for u in auth_engine.list_users():
        if u["role"] == "admin" or u["active_tariff"] == "free" or not u.get("paid_until"):
            continue
        try:
            until = datetime.fromisoformat(u["paid_until"][:19]).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        left = until - now
        if not timedelta(0) < left <= timedelta(days=REMIND_DAYS):
            continue
        row = auth_engine.user_row(u["email"]) or {}
        if row.get("autopay_method"):
            continue
        key = f"remind:{u['email']}:{u['paid_until'][:10]}"
        if auth_engine.get_setting(key):
            continue
        auth_engine.set_setting(key, now.isoformat(timespec="seconds"))
        what = "Пробный период" if u.get("trial") else f"Тариф {u['active_tariff'].upper()}"
        site = config.env("SITE_URL")
        _mail(u["email"], f"{what} заканчивается {until:%d.%m}",
              f"{what} в SEO-Автопилоте действует до {until:%d.%m.%Y}. После этого кабинет "
              "перейдёт на бесплатный тариф: мониторинг останется только для одного сайта, "
              "данные остальных сохранятся.\n\nПродлить можно в кабинете → «Тариф и оплата»"
              + (f": {site}/dashboard" if site else "") + ".")
        sent.append(u["email"])
    return sent


async def autopay_loop():
    """Фоновая задача: раз в час — автопродления и напоминания об окончании."""
    import asyncio
    while True:
        try:
            await autopay_sweep()
        except Exception:
            log.exception("Свип автоплатежей упал")
        try:
            reminder_sweep()
        except Exception:
            log.exception("Напоминания об окончании тарифа упали")
        await asyncio.sleep(3600)

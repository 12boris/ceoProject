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
import uuid

import httpx

import auth_engine
import tariffs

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
    if r.json().get("status") != "succeeded":
        return {"ok": True, "paid": False, "message": "статус у ЮKassa ещё не succeeded"}
    if not auth_engine.payment_claim(p["ref"]):          # confirm успел раньше
        return {"ok": True, "already": True}
    until = auth_engine.mark_paid(p["email"], p["tariff"])
    on_paid(p, r.json())
    return {"ok": True, "paid": True, "tariff": p["tariff"], "email": p["email"], "until": until}


def on_paid(payment: dict, provider_obj: dict) -> None:
    """Хук после успешной активации платежа (автоплатёж, уведомления)."""
    return None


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
async def checkout(tariff: str, email: str, base_url: str) -> dict:
    """Создаёт платёж → {"provider", "url", "ref", "kind"}. Без ключей — ValueError."""
    t = tariffs.TARIFFS.get(tariff)
    if not t or tariff == "free":
        raise ValueError(f"Тариф «{tariff}» не продаётся.")
    prov = provider_available()
    kind = "subscription" if (prov == "stripe" and _stripe_price_id(tariff)) else "one_time"
    if prov == "stripe":
        url, ref, provider_ref = await _stripe_checkout(tariff, t, email, base_url, kind)
    elif prov == "yookassa":
        url, ref, provider_ref = await _yookassa_checkout(tariff, t, email, base_url)
        kind = "one_time"          # рекуррент ЮKassa требует отдельного договора
    else:
        raise ValueError("Оплата не настроена: добавьте STRIPE_SECRET_KEY или "
                         "YOOKASSA_SHOP_ID + YOOKASSA_SECRET_KEY в keys.env.")
    auth_engine.payment_new(ref, prov, provider_ref, email, tariff, kind)
    return {"provider": prov, "url": url, "ref": ref, "tariff": tariff, "kind": kind}


async def _stripe_checkout(tariff: str, t: dict, email: str, base_url: str,
                           kind: str) -> tuple[str, str, str]:
    key = _keys()["stripe"]
    common = {
        "success_url": f"{base_url}/?paid=1&provider=stripe&ref={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base_url}/?cancelled=1",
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
            "line_items[0][price_data][unit_amount]": str(t["rub"]),
            "line_items[0][price_data][product_data][name]":
                f"SEO-Автопилот {t['name']} — {tariffs.PERIOD_DAYS} дней",
        }
    async with httpx.AsyncClient(timeout=30) as cli:
        r = await cli.post(f"{STRIPE_API}/checkout/sessions", data=data,
                           headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200:
        raise ValueError(f"Stripe отклонил платёж: HTTP {r.status_code}")
    d = r.json()
    return d["url"], d["id"], d["id"]


async def _yookassa_checkout(tariff: str, t: dict, email: str, base_url: str) -> tuple[str, str, str]:
    k = _keys()
    ref = str(uuid.uuid4())                      # наш id → он же в return_url
    body = {
        "amount": {"value": f"{t['rub']:.2f}", "currency": "RUB"},
        "capture": True,
        "confirmation": {"type": "redirect",
                         "return_url": f"{base_url}/?paid=1&provider=yookassa&ref={ref}"},
        "description": f"SEO-Автопилот {t['name']} — {tariffs.PERIOD_DAYS} дней ({email})",
        "metadata": {"email": email, "tariff": tariff, "ref": ref},
    }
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
    until = auth_engine.mark_paid(p["email"], p["tariff"])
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
        until = auth_engine.mark_paid(p["email"], p["tariff"])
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

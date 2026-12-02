# -*- coding: utf-8 -*-
"""
invoice_engine.py — оплата по счёту для юрлиц и ИП (безнал).

Как это работает:
  1. Клиент в кабинете указывает тариф, период (1/3/6/12 мес.), название
     организации и ИНН (КПП и адрес — по желанию) → получает счёт в PDF.
  2. Деньги приходят на расчётный счёт; администратор нажимает «оплачен» —
     тариф активируется на оплаченный период, становится доступен акт в PDF.

Реквизиты продавца задаются в keys.env (SELLER_*). Без них счета честно
отключены. НДС: SELLER_VAT=none (без НДС, УСН/НПД) или ставка в процентах
(5, 7, 20) — сумма НДС выделяется «в том числе».

Номер счёта — «ГГГГ-NNNN», сквозной в пределах года.
"""

import io
import re
from datetime import datetime, timezone

import auth_engine
import config
import pdf_engine
import tariffs

SELLER_FIELDS = {
    "SELLER_NAME": "Наименование продавца",
    "SELLER_INN": "ИНН продавца",
    "SELLER_ADDRESS": "Адрес продавца",
    "SELLER_BANK": "Банк",
    "SELLER_BIK": "БИК",
    "SELLER_ACCOUNT": "Расчётный счёт",
    "SELLER_CORR": "Корреспондентский счёт",
}
OPTIONAL_FIELDS = ("SELLER_KPP", "SELLER_OGRN", "SELLER_SIGNER", "SELLER_EMAIL", "SELLER_PHONE")


# ══════════════════════════════════════════════════════════════════════════════
# 1. РЕКВИЗИТЫ И ПРОВЕРКИ
# ══════════════════════════════════════════════════════════════════════════════
def seller() -> dict:
    d = {k: config.env(k) for k in list(SELLER_FIELDS) + list(OPTIONAL_FIELDS)}
    d["SELLER_VAT"] = config.env("SELLER_VAT", "none").lower()
    return d


def seller_missing() -> list:
    s = seller()
    return [title for k, title in SELLER_FIELDS.items() if not s[k]]


def configured() -> bool:
    return not seller_missing()


def vat_rate() -> int:
    """0 — без НДС, иначе ставка в процентах."""
    v = seller()["SELLER_VAT"].replace("%", "").strip()
    return int(v) if v.isdigit() else 0


def inn_valid(inn: str) -> bool:
    """Контрольные цифры ИНН (10 — юрлицо, 12 — ИП/физлицо)."""
    if not re.fullmatch(r"\d{10}|\d{12}", inn or ""):
        return False
    d = [int(c) for c in inn]

    def chk(coefs):
        return sum(c * x for c, x in zip(coefs, d)) % 11 % 10
    if len(d) == 10:
        return chk([2, 4, 10, 3, 5, 9, 4, 6, 8]) == d[9]
    return (chk([7, 2, 4, 10, 3, 5, 9, 4, 6, 8]) == d[10]
            and chk([3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]) == d[11])


# ══════════════════════════════════════════════════════════════════════════════
# 2. СУММА ПРОПИСЬЮ (рубли, целые)
# ══════════════════════════════════════════════════════════════════════════════
_UNITS = [["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"],
          ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]]
_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
          "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят",
         "восемьдесят", "девяносто"]
_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот",
             "восемьсот", "девятьсот"]
_ORDERS = [(("рубль", "рубля", "рублей"), 0), (("тысяча", "тысячи", "тысяч"), 1),
           (("миллион", "миллиона", "миллионов"), 0)]


def _plural(n: int, forms: tuple) -> str:
    n = abs(n) % 100
    if 11 <= n <= 19:
        return forms[2]
    n %= 10
    return forms[0] if n == 1 else forms[1] if 2 <= n <= 4 else forms[2]


def _triad(n: int, fem: int) -> list:
    out = [_HUNDREDS[n // 100]]
    t = n % 100
    if 10 <= t <= 19:
        out.append(_TEENS[t - 10])
    else:
        out += [_TENS[t // 10], _UNITS[fem][t % 10]]
    return [w for w in out if w]


def rubles_in_words(amount: int) -> str:
    amount = int(amount)
    if amount == 0:
        return "Ноль рублей 00 копеек"
    words = []
    n = amount
    parts = []
    for forms, fem in _ORDERS:
        parts.append((n % 1000, forms, fem))
        n //= 1000
    for i, (tri, forms, fem) in enumerate(reversed(parts)):
        is_rub = i == len(parts) - 1
        if tri == 0 and not is_rub:
            continue
        words += _triad(tri, fem)
        words.append(_plural(tri, forms))
    text = " ".join(words).strip()
    return text[0].upper() + text[1:] + " 00 копеек"


# ══════════════════════════════════════════════════════════════════════════════
# 3. СЧЕТА
# ══════════════════════════════════════════════════════════════════════════════
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create(email: str, tariff: str, months: int, company: str, inn: str,
           kpp: str = "", address: str = "") -> dict:
    if not configured():
        raise ValueError("Оплата по счёту не настроена: администратор не заполнил реквизиты "
                         "(SELLER_* в keys.env): " + ", ".join(seller_missing()) + ".")
    company = (company or "").strip()
    inn = re.sub(r"\D", "", inn or "")
    kpp = re.sub(r"\D", "", kpp or "")
    if len(company) < 3:
        raise ValueError("Укажите название организации или ИП.")
    if not inn_valid(inn):
        raise ValueError("ИНН не прошёл проверку контрольной суммы — проверьте цифры.")
    if kpp and not re.fullmatch(r"\d{9}", kpp):
        raise ValueError("КПП — 9 цифр (у ИП КПП нет — оставьте поле пустым).")
    amount = tariffs.price_rub(tariff, months)
    year = datetime.now(timezone.utc).year
    con = auth_engine._conn()
    try:
        con.execute("BEGIN IMMEDIATE")            # сквозная нумерация без дублей
        n = con.execute("SELECT COUNT(*) AS n FROM invoices WHERE number LIKE ?",
                        (f"{year}-%",)).fetchone()["n"] + 1
        number = f"{year}-{n:04d}"
        cur = con.execute(
            "INSERT INTO invoices(number, email, tariff, months, amount, company, inn, kpp, "
            "address, status, created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (number, auth_engine._norm(email), tariff, months, amount, company[:200], inn, kpp,
             (address or "").strip()[:300], "issued", _now()))
        con.commit()
        iid = cur.lastrowid
    finally:
        con.close()
    return get(iid)


def get(iid: int) -> dict | None:
    con = auth_engine._conn()
    row = con.execute("SELECT * FROM invoices WHERE id=?", (iid,)).fetchone()
    con.close()
    return dict(row) if row else None


def list_for(email: str | None = None) -> list:
    con = auth_engine._conn()
    if email is None:
        rows = con.execute("SELECT * FROM invoices ORDER BY id DESC LIMIT 500").fetchall()
    else:
        rows = con.execute("SELECT * FROM invoices WHERE email=? ORDER BY id DESC",
                           (auth_engine._norm(email),)).fetchall()
    con.close()
    return [dict(r) for r in rows]


def mark_paid(iid: int) -> dict:
    """Админ подтверждает поступление денег → тариф на оплаченный период.
    Повторное нажатие ничего не продлевает (атомарный переход статуса)."""
    con = auth_engine._conn()
    cur = con.execute("UPDATE invoices SET status='paid', paid_at=? WHERE id=? AND status='issued'",
                      (_now(), iid))
    con.commit()
    con.close()
    inv = get(iid)
    if not inv:
        raise ValueError("Такого счёта нет.")
    if cur.rowcount != 1:
        raise ValueError(f"Счёт уже в статусе «{inv['status']}».")
    inv["until"] = auth_engine.mark_paid(inv["email"], inv["tariff"],
                                         tariffs.days_for(inv["months"]))
    return inv


def cancel(iid: int) -> dict:
    con = auth_engine._conn()
    cur = con.execute("UPDATE invoices SET status='canceled' WHERE id=? AND status='issued'", (iid,))
    con.commit()
    con.close()
    inv = get(iid)
    if not inv:
        raise ValueError("Такого счёта нет.")
    if cur.rowcount != 1:
        raise ValueError(f"Счёт уже в статусе «{inv['status']}».")
    return inv


# ══════════════════════════════════════════════════════════════════════════════
# 4. PDF: СЧЁТ НА ОПЛАТУ И АКТ
# ══════════════════════════════════════════════════════════════════════════════
def _service_name(inv: dict) -> str:
    t = tariffs.TARIFFS[inv["tariff"]]["name"].split(" — ")[0]
    period = "12 месяцев" if inv["months"] == 12 else f"{tariffs.days_for(inv['months'])} дней"
    return f"Предоставление доступа к онлайн-сервису «SEO-Автопилот», тариф {t}, на {period}"


def _ru_date(iso: str) -> str:
    months = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
              "сентября", "октября", "ноября", "декабря"]
    d = datetime.fromisoformat(iso[:19])
    return f"{d.day} {months[d.month - 1]} {d.year} г."


def _money(n: int) -> str:
    return f"{n:,}".replace(",", " ") + ",00"


def build_pdf(inv: dict, kind: str = "invoice") -> bytes:
    """kind: invoice — счёт на оплату, act — акт оказанных услуг."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    if kind == "act" and inv["status"] != "paid":
        raise ValueError("Акт формируется после оплаты счёта.")
    reg, bold, _ = pdf_engine._register_fonts()
    S = seller()
    st = {
        "h": ParagraphStyle("h", fontName=bold, fontSize=13, leading=16, spaceAfter=4),
        "b": ParagraphStyle("b", fontName=reg, fontSize=9, leading=12),
        "bb": ParagraphStyle("bb", fontName=bold, fontSize=9, leading=12),
        "s": ParagraphStyle("s", fontName=reg, fontSize=7.5, leading=10,
                            textColor=colors.HexColor("#555555")),
    }
    e = pdf_engine.esc
    P = lambda t, s="b": Paragraph(t, st[s])        # noqa: E731
    grid = TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                       ("VALIGN", (0, 0), (-1, -1), "TOP"),
                       ("FONTNAME", (0, 0), (-1, -1), reg), ("FONTSIZE", (0, 0), (-1, -1), 9)])
    story = []
    date = _ru_date(inv["paid_at"] if kind == "act" else inv["created"])
    seller_line = (f"{e(S['SELLER_NAME'])}, ИНН {e(S['SELLER_INN'])}"
                   + (f", КПП {e(S['SELLER_KPP'])}" if S["SELLER_KPP"] else "")
                   + f", {e(S['SELLER_ADDRESS'])}")
    buyer_line = (f"{e(inv['company'])}, ИНН {e(inv['inn'])}"
                  + (f", КПП {e(inv['kpp'])}" if inv["kpp"] else "")
                  + (f", {e(inv['address'])}" if inv["address"] else ""))
    if kind == "invoice":
        bank = Table([
            [P(e(S["SELLER_BANK"])), P("БИК"), P(e(S["SELLER_BIK"]))],
            [P("Банк получателя", "s"), P("Сч. №"), P(e(S["SELLER_CORR"]))],
            [P(f"ИНН {e(S['SELLER_INN'])}" + (f" КПП {e(S['SELLER_KPP'])}" if S["SELLER_KPP"] else "")),
             P("Сч. №"), P(e(S["SELLER_ACCOUNT"]))],
            [P(e(S["SELLER_NAME"])), "", ""],
            [P("Получатель", "s"), "", ""],
        ], colWidths=[105 * mm, 18 * mm, 57 * mm])
        bank.setStyle(grid)
        story += [bank, Spacer(1, 6 * mm),
                  P(f"Счёт на оплату № {e(inv['number'])} от {date}", "h")]
    else:
        story += [P(f"Акт № {e(inv['number'])} от {date}", "h"),
                  P(f"по счёту № {e(inv['number'])} от {_ru_date(inv['created'])}", "s")]
    story += [Spacer(1, 3 * mm),
              P(f"<b>{'Поставщик' if kind == 'invoice' else 'Исполнитель'}:</b> {seller_line}"),
              Spacer(1, 1.5 * mm),
              P(f"<b>{'Покупатель' if kind == 'invoice' else 'Заказчик'}:</b> {buyer_line}"),
              Spacer(1, 5 * mm)]
    amount = inv["amount"]
    rows = Table([[P("№", "bb"), P("Наименование услуги", "bb"), P("Кол-во", "bb"),
                   P("Ед.", "bb"), P("Цена, ₽", "bb"), P("Сумма, ₽", "bb")],
                  [P("1"), P(e(_service_name(inv))), P("1"), P("усл."),
                   P(_money(amount)), P(_money(amount))]],
                 colWidths=[8 * mm, 92 * mm, 14 * mm, 12 * mm, 27 * mm, 27 * mm])
    rows.setStyle(grid)
    rate = vat_rate()
    vat_line = (f"В том числе НДС {rate}%: {_money(round(amount * rate / (100 + rate)))}"
                if rate else "Без НДС")
    story += [rows, Spacer(1, 3 * mm),
              P(f"<b>Итого: {_money(amount)} ₽</b>"), P(vat_line),
              P(f"Всего наименований 1, на сумму {_money(amount)} руб."),
              P(f"<b>{rubles_in_words(amount)}</b>"), Spacer(1, 6 * mm)]
    if kind == "invoice":
        story += [P("Оплата этого счёта означает согласие с условиями публичной оферты "
                    "(раздел «Документы» на сайте сервиса). Доступ к тарифу открывается "
                    "после поступления денег на расчётный счёт. В назначении платежа "
                    f"укажите: «Оплата по счёту № {e(inv['number'])}».", "s")]
    else:
        story += [P("Услуги оказаны полностью и в срок. Заказчик претензий по объёму, "
                    "качеству и срокам оказания услуг не имеет.", "s")]
    signer = S["SELLER_SIGNER"] or "_______________"
    story += [Spacer(1, 12 * mm),
              P(f"{'Руководитель' if kind == 'invoice' else 'Исполнитель'} ____________ {e(signer)}")]
    if kind == "act":
        story += [Spacer(1, 8 * mm), P("Заказчик ____________ /______________/")]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                      topMargin=15 * mm, bottomMargin=15 * mm,
                      title=f"{'Счёт' if kind == 'invoice' else 'Акт'} {inv['number']}").build(story)
    return buf.getvalue()

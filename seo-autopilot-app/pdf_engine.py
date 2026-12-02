# -*- coding: utf-8 -*-
"""
pdf_engine.py — white-label PDF-отчёт «SEO-Автопилот» (этап C).

Вход — уже собранный отчёт аудита (тот же JSON, что показывает UI) + бренд
агентства {name, domain, color}. Никаких повторных запросов: PDF всегда
совпадает с тем, что клиент видит в интерфейсе.

Кириллица: регистрируем TTF со списком кандидатов (папка fonts/ рядом с
приложением → Windows Arial → macOS → DejaVu → Liberation). Если ни одного
нет — честный ValueError с подсказкой, а не кракозябры.

Секции: шапка бренда → сводка и score → скорость (PSI, если был) → план правок
(P1 сверху) → AI-улучшения (с честной пометкой источника) → мёртвые ссылки →
конкуренты. Колонтитул с брендом и номером страницы на каждой странице.
"""

import html
import io
import os
import re
import textwrap
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (HRFlowable, Paragraph, Preformatted,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

APP_DIR = Path(__file__).with_name("fonts")

# цепочка TTF-кандидатов: сначала то, что пользователь мог положить сам
REG_CANDIDATES = [
    str(APP_DIR / "regular.ttf"),
    r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
]
BOLD_CANDIDATES = [
    str(APP_DIR / "bold.ttf"),
    r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
]
# моноширинный с кириллицей — для код-блоков (встроенный Courier глифов не имеет)
MONO_CANDIDATES = [
    str(APP_DIR / "mono.ttf"),
    r"C:\Windows\Fonts\consola.ttf", r"C:\Windows\Fonts\lucon.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeMono.ttf",
]

DEFAULT_COLOR = "#0F766E"


def esc(s) -> str:
    """ReportLab-Paragraph понимает HTML-подобные теги → экранируем всё подряд."""
    return html.escape(str(s if s is not None else ""), quote=False)


def _register_fonts() -> tuple[str, str, str]:
    for reg, bold in zip(REG_CANDIDATES, BOLD_CANDIDATES):
        if os.path.exists(reg):
            pdfmetrics.registerFont(TTFont("AppReg", reg))
            pdfmetrics.registerFont(TTFont("AppBold", bold if os.path.exists(bold) else reg))
            mono = "Courier"
            for m in MONO_CANDIDATES:
                if os.path.exists(m):
                    pdfmetrics.registerFont(TTFont("AppMono", m))
                    mono = "AppMono"
                    break
            return "AppReg", "AppBold", mono
    raise ValueError(
        "Не найден TTF-шрифт с кириллицей. Положите regular.ttf и bold.ttf в папку "
        "fonts/ рядом с приложением (или установите Arial / DejaVu Sans).")


def _brand_color(color: str) -> colors.Color:
    c = (color or "").strip()
    return colors.HexColor(c) if re.fullmatch(r"#[0-9a-fA-F]{6}", c) else colors.HexColor(DEFAULT_COLOR)


# ══════════════════════════════════════════════════════════════════════════════
# СБОРКА PDF
# ══════════════════════════════════════════════════════════════════════════════
def build_pdf(report: dict, brand: dict | None = None) -> bytes:
    """Отчёт аудита + бренд → bytes PDF. Бросает ValueError при проблемах со шрифтом."""
    brand = brand or {}
    bname = (brand.get("name") or "SEO-Автопилот").strip()[:60]
    bdomain = (brand.get("domain") or "").strip()[:80]
    bcolor = _brand_color(brand.get("color"))
    reg, bold, mono = _register_fonts()

    S = {
        "brand":  ParagraphStyle("brand", fontName=bold, fontSize=15, leading=19, textColor=colors.white),
        "bdomain": ParagraphStyle("bdomain", fontName=reg, fontSize=8.5, leading=11, textColor=colors.white),
        "h1":     ParagraphStyle("h1", fontName=bold, fontSize=14.5, leading=18, textColor=colors.HexColor("#111111")),
        "h2":     ParagraphStyle("h2", fontName=bold, fontSize=11, leading=14, textColor=bcolor, spaceBefore=10, spaceAfter=4),
        "body":   ParagraphStyle("body", fontName=reg, fontSize=9.2, leading=13, textColor=colors.HexColor("#222222")),
        "muted":  ParagraphStyle("muted", fontName=reg, fontSize=8, leading=11, textColor=colors.HexColor("#777777")),
        "mono":   ParagraphStyle("mono", fontName=mono, fontSize=7.6, leading=10.5,
                                 textColor=colors.HexColor("#333333"), backColor=colors.HexColor("#F5F5F4"),
                                 borderPadding=5, wordWrap="CJK"),
        "score":  ParagraphStyle("score", fontName=bold, fontSize=40, leading=44, textColor=bcolor),
    }

    story = []
    op = report.get("onpage", {}) or {}
    tgt = report.get("target", {}) or {}
    url = tgt.get("final_url") or tgt.get("url") or ""
    score = report.get("score", 0)

    # ── шапка бренда + заголовок ─────────────────────────────────────────────
    head = Table(
        [[Paragraph(esc(bname), S["brand"]), Paragraph(esc(bdomain), S["bdomain"])]],
        colWidths=[120 * mm, 55 * mm])
    head.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bcolor),
        ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
    ]))
    story += [head, Spacer(1, 7 * mm),
              Paragraph(f"SEO-отчёт · {esc(url)}", S["h1"]),
              Paragraph(f"Сформирован: {esc((report.get('meta') or {}).get('generated_at', '')[:19].replace('T', ' '))} UTC · "
                        f"движок: реальные проверки (HTTP + PageSpeed)", S["muted"]),
              Spacer(1, 4 * mm)]

    # ── score + сводка фактов ────────────────────────────────────────────────
    verdict = ("отличная база — поддерживать уровень" if score >= 80 else
               "средний уровень — есть системные проблемы" if score >= 55 else
               "критично: начинать с правок P1")
    score_row = Table([[Paragraph(str(score), S["score"]),
                        Paragraph(f"<b>{verdict}</b><br/>Балл 0–100: чем выше, тем меньше "
                                  f"найденных проблем. Каждая правка ниже — с доказательством "
                                  f"(фактом), а не общим советом.", S["body"])]],
                      colWidths=[30 * mm, 145 * mm])
    score_row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story += [score_row, Spacer(1, 3 * mm)]

    dead = report.get("dead_links") or []
    rs = report.get("robots_sitemap") or {}
    facts = [
        ("HTTPS", "да" if tgt.get("https") else "НЕТ"),
        ("title", f"{op.get('title_len', 0)} симв." + ("" if 30 <= op.get("title_len", 0) <= 65 else " — вне 30–65")),
        ("description", f"{op.get('description_len', 0)} симв." + ("" if 70 <= op.get("description_len", 0) <= 165 else " — вне 70–165")),
        ("H1 / H2", f"{op.get('h1_count', 0)} / {op.get('h2_count', 0)}"),
        ("viewport / lang", f"{'есть' if op.get('has_viewport') else 'НЕТ'} / {op.get('lang') or '—'}"),
        ("schema.org", ", ".join(op.get("schema_types", [])) or "не найден"),
        ("robots.txt / sitemap", f"{'да' if rs.get('robots') else 'НЕТ'} / {'да' if rs.get('sitemap') else 'НЕТ'}"),
        ("картинки без alt", f"{op.get('img_no_alt', 0)} из {op.get('img_total', 0)}"),
        ("Яндекс.Метрика", f"счётчик №{op.get('metrica_id')}" if op.get("metrica_id")
         else "не найден — поведенческие факторы Яндекса не измеряются"),
        ("Вебмастер", "подтверждён" if op.get("wm_verified")
         else "meta yandex-verification нет"),
        ("Open Graph", "есть" if (op.get("og") or {}).get("og:title")
         else "нет — превью в VK/Telegram собирается наугад"),
        ("mixed content", f"{op.get('mixed_http', 0)} http-ресурсов на https-странице"
         if op.get("mixed_http") else "нет"),
        ("ответ сервера", f"{tgt.get('ttfb_ms_client', '—')} мс · {tgt.get('redirects', 0)} редиректов"),
        ("вес / текст", f"{tgt.get('size_kb', '—')} КБ · {op.get('words', 0)} слов · "
                        f"тошнота ~{op.get('nausea_pct', 0)}%"),
        ("Last-Modified", tgt.get("last_modified") or "не передаётся"),
        ("битые ссылки", f"{len(dead)} из 15 проверенных" if dead else "0"),
    ]
    frow = Table([[_cell(k, S, bold), _cell(v, S, reg)] for k, v in facts],
                 colWidths=[45 * mm, 130 * mm])
    frow.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#E5E5E5")),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
    ]))
    story += [Paragraph("Сводка", S["h2"]), frow]

    # ── скорость (PSI, если был) ─────────────────────────────────────────────
    psi = report.get("psi")
    if psi and not psi.get("error"):
        story.append(Paragraph("Скорость (Google PageSpeed, mobile)", S["h2"]))
        lh = [("Performance", psi.get("perf")), ("SEO", psi.get("seo")),
              ("Accessibility", psi.get("a11y")), ("Best Practices", psi.get("bp"))]
        lh_txt = " · ".join(f"{n}: {int(v * 100) if v is not None else '—'}" for n, v in lh)
        story.append(Paragraph(f"Lighthouse: <b>{esc(lh_txt)}</b>", S["body"]))
        crux = []
        for name, key in (("LCP", "lcp"), ("INP", "inp"), ("CLS", "cls"), ("TTFB", "ttfb")):
            m = psi.get(key)
            if m:
                crux.append(f"{name} {m.get('value')} ({m.get('category', '')})")
        if crux:
            story.append(Paragraph("Реальные посетители (CrUX): " + esc("; ".join(crux)), S["body"]))
        if psi.get("weight_kb"):
            story.append(Paragraph(f"Вес страницы: {esc(psi['weight_kb'])} · TBT {esc(psi.get('tbt_lab', '—'))}", S["muted"]))
    elif report.get("meta", {}).get("psi_key") is False:
        story += [Paragraph("Скорость (Google PageSpeed, mobile)", S["h2"]),
                  Paragraph("Блок недоступен: не задан PSI_API_KEY (бесплатный ключ Google). "
                            "Остальные секции отчёта полные.", S["muted"])]

    # ── план правок ──────────────────────────────────────────────────────────
    fixes = report.get("fixes") or []
    if fixes:
        story.append(Paragraph(f"План правок — приоритет 1 делать сегодня ({len(fixes)} шт.)", S["h2"]))
        for i, f in enumerate(fixes, 1):
            story.append(Paragraph(
                f"<b>{i}. P{f.get('priority')} · {esc(f.get('category'))}</b> — {esc(f.get('what'))}",
                S["body"]))
            if f.get("evidence"):
                story.append(Paragraph("факт: " + esc(f["evidence"]), S["muted"]))

    # ── AI-улучшения ─────────────────────────────────────────────────────────
    ai = report.get("ai") or {}
    if ai.get("variants"):
        src_names = {"groq": "LLM Groq (llama-3.3-70b)", "openai": "LLM OpenAI (gpt-4o-mini)",
                     "local": "локальный генератор-шаблон (нужен ключ Groq/OpenAI для LLM-текстов)"}
        story.append(Paragraph("AI-улучшения (готовые к вставке)", S["h2"]))
        story.append(Paragraph("Источник текстов: " + esc(src_names.get(ai.get("source"), ai.get("source"))), S["muted"]))
        v1 = ai["variants"][0]
        before = (ai.get("before") or {})
        story.append(Paragraph(f"<b>title, было:</b> {esc(before.get('title') or '—')}", S["body"]))
        story.append(Paragraph(f"<b>title, стало:</b> {esc(v1.get('title'))}", S["body"]))
        story.append(Paragraph(f"<b>description, было:</b> {esc(before.get('description') or '—')}", S["body"]))
        story.append(Paragraph(f"<b>description, стало:</b> {esc(v1.get('description'))}", S["body"]))
        alts = [a for a in (ai.get("alts") or []) if a.get("alt")]
        if alts:
            story.append(Spacer(1, 2 * mm))
            arow = Table([[_cell("img", S, bold), _cell("alt-текст", S, bold)]] +
                         [[_cell(Path_name(a["src"]), S, reg), _cell(a["alt"], S, reg)] for a in alts[:8]],
                         colWidths=[55 * mm, 120 * mm], repeatRows=1)
            arow.setStyle(TableStyle([
                ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#E5E5E5")),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F0FDF9")),
            ]))
            story.append(arow)
        if ai.get("jsonld"):
            # V3.6.1: код показываем через Preformatted (текст как есть, переносы
            # по 92 символа) — paraparser не участвует вовсе, «наползание»
            # заголовка на код-блок исключено в принципе (история: этап O).
            code = "\n".join(textwrap.wrap(str(ai["jsonld"])[:900], 92))
            story += [Spacer(1, 2 * mm),
                      Paragraph("schema.org JSON-LD (вставить в &lt;head&gt;):", S["body"]),
                      Preformatted(code, S["mono"])]
        for c in (ai.get("clusters") or [])[:5]:
            story.append(Paragraph(f"<b>{esc(c.get('intent'))}:</b> " + esc("; ".join(c.get("queries", []))), S["body"]))
        story.append(Paragraph("HTML-теги целиком (title + meta + JSON-LD) копируются кнопками в интерфейсе.", S["muted"]))

    # ── мёртвые ссылки ───────────────────────────────────────────────────────
    if dead:
        story.append(Paragraph(f"Мёртвые ссылки ({len(dead)} — живые HTTP-проверки)", S["h2"]))
        drow = Table([[_cell("ссылка", S, bold), _cell("статус", S, bold)]] +
                     [[_cell(d["url"], S, reg), _cell(d.get("status") or d.get("error", ""), S, reg)]
                      for d in dead[:15]], colWidths=[145 * mm, 30 * mm], repeatRows=1)
        drow.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#E5E5E5")),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#FEF2F2")),
        ]))
        story.append(drow)

    # ── конкуренты ───────────────────────────────────────────────────────────
    comps = [c for c in (report.get("competitors") or []) if c.get("ok")]
    if comps:
        story.append(Paragraph("Конкуренты (те же реальные проверки)", S["h2"]))
        crow = Table([[_cell("сайт", S, bold), _cell("title", S, bold), _cell("описание", S, bold),
                       _cell("слова", S, bold), _cell("schema", S, bold), _cell("alt", S, bold)]] +
                     [[_cell(short_host(c["url"]), S, reg), _cell(f"{c.get('title_len')} симв.", S, reg),
                       _cell(f"{c.get('desc_len')} симв.", S, reg), _cell(c.get("words"), S, reg),
                       _cell("да" if c.get("schema") else "нет", S, reg),
                       _cell(c.get("img_no_alt"), S, reg)] for c in comps],
                     colWidths=[42 * mm, 28 * mm, 30 * mm, 24 * mm, 25 * mm, 26 * mm], repeatRows=1)
        crow.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#E5E5E5")),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F0FDF9")),
        ]))
        story.append(crow)

    # ── сборка ───────────────────────────────────────────────────────────────
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=17 * mm, rightMargin=17 * mm,
                            topMargin=15 * mm, bottomMargin=16 * mm,
                            title=f"SEO-отчёт {url}", author=bname)

    def footer(canv, doc_):
        canv.saveState()
        canv.setFont(reg, 7.5)
        canv.setFillColor(colors.HexColor("#888888"))
        canv.drawString(17 * mm, 9 * mm, f"{bname}" + (f" · {bdomain}" if bdomain else "") +
                        " · отчёт подготовлен SEO-Автопилот (white-label)")
        canv.drawRightString(193 * mm, 9 * mm, f"стр. {canv.getPageNumber()}")
        canv.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════════════════
# ОТЧЁТ ПО ОБХОДУ (этап I): сводка + график недель + проблемные страницы + алерты
# ══════════════════════════════════════════════════════════════════════════════
def _weeks_bar_chart(weeks: list, bcolor, reg: str, bold: str) -> "Drawing":
    """Бар-чарт «битые страницы по неделям»: состояния на конец недели."""
    from reportlab.graphics.shapes import Drawing, Rect, String

    W, H, pad_b, pad_t = 496, 150, 26, 16
    dr = Drawing(W, H)
    n = len(weeks)
    bw = min(34.0, (W - 12) / n * 0.62)
    step = (W - 12) / n
    mx = max(1, max(w["broken"] for w in weeks), max(w["noindex"] for w in weeks))
    scale = (H - pad_b - pad_t) / mx
    # сетка: 4 горизонтальные линии
    for i in range(1, 5):
        y = pad_t + (H - pad_b - pad_t) * i / 4
        dr.add(Rect(30, y, W - 34, 0.5, fillColor=colors.HexColor("#E5E5E5"), strokeColor=None))
        dr.add(String(2, y - 3, str(round(mx * (4 - i) / 4)), fontName=reg,
                      fontSize=6.5, fillColor=colors.HexColor("#888888")))
    for i, w in enumerate(weeks):
        x = 32 + i * step
        hb = w["broken"] * scale
        hn = w["noindex"] * scale
        dr.add(Rect(x, pad_b, bw * 0.55, hb, fillColor=colors.HexColor("#D64545"), strokeColor=None))
        dr.add(Rect(x + bw * 0.6, pad_b, bw * 0.4, hn,
                    fillColor=colors.HexColor("#D99A2B"), strokeColor=None))
        if w["broken"]:
            dr.add(String(x, pad_b + hb + 2, str(w["broken"]), fontName=bold,
                          fontSize=7, fillColor=colors.HexColor("#D64545")))
        lbl = (w["week"].split("-W") + [""])[1] or w["week"]
        dr.add(String(x - 2, pad_b - 12, lbl, fontName=reg, fontSize=6.5,
                      fillColor=colors.HexColor("#666666")))
    return dr


def build_crawl_pdf(rep: dict, brand: dict | None = None, alerts: list | None = None,
                    weeks: list | None = None) -> bytes:
    """White-label PDF по обходу (этап I): сводка, график «битые по неделям»,
    проблемные страницы, дубли меты, алерты. Бренд — как в аудите."""
    brand = brand or {}
    bname = (brand.get("name") or "SEO-Автопилот").strip()[:60]
    bdomain = (brand.get("domain") or "").strip()[:80]
    bcolor = _brand_color(brand.get("color"))
    reg, bold, mono = _register_fonts()
    alerts = alerts or []
    weeks = weeks or []

    S = {
        "brand":  ParagraphStyle("brand", fontName=bold, fontSize=15, leading=19, textColor=colors.white),
        "bdomain": ParagraphStyle("bdomain", fontName=reg, fontSize=8.5, leading=11, textColor=colors.white),
        "h1":     ParagraphStyle("h1", fontName=bold, fontSize=14.5, leading=18, textColor=colors.HexColor("#111111")),
        "h2":     ParagraphStyle("h2", fontName=bold, fontSize=11, leading=14, textColor=bcolor, spaceBefore=10, spaceAfter=4),
        "body":   ParagraphStyle("body", fontName=reg, fontSize=9.2, leading=13, textColor=colors.HexColor("#222222")),
        "muted":  ParagraphStyle("muted", fontName=reg, fontSize=8, leading=11, textColor=colors.HexColor("#777777")),
        "ok":     ParagraphStyle("ok", fontName=bold, fontSize=9.2, leading=13, textColor=colors.HexColor("#219653")),
        "bad":    ParagraphStyle("bad", fontName=bold, fontSize=9.2, leading=13, textColor=colors.HexColor("#D64545")),
        "warn":   ParagraphStyle("warn", fontName=bold, fontSize=9.2, leading=13, textColor=colors.HexColor("#D99A2B")),
    }

    story: list = []
    s = rep.get("summary", {}) or {}
    tgt = rep.get("target", {}) or {}
    url = tgt.get("url") or ""
    meta = rep.get("meta", {}) or {}
    lim = rep.get("limits", {}) or {}
    ts = (meta.get("generated_at") or "")[:19].replace("T", " ")

    head = Table([[Paragraph(esc(bname), S["brand"]), Paragraph(esc(bdomain), S["bdomain"])]],
                 colWidths=[120 * mm, 55 * mm])
    head.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bcolor),
        ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
    ]))
    story += [head, Spacer(1, 7 * mm),
              Paragraph(f"Отчёт по обходу сайта · {esc(url)}", S["h1"]),
              Paragraph(f"Обход завершён: {esc(ts)} UTC · "
                        f"движок: same-origin BFS, лёгкий чек каждой страницы", S["muted"]),
              Spacer(1, 4 * mm)]

    verdict = ("чисто: проблем не найдено" if not s.get("total_issues") else
               "есть точечные проблемы" if s.get("total_issues", 0) <= 8 else
               "системные проблемы: чистить каталог/мету")
    story.append(Paragraph(f"<b>{verdict}</b> — страницы: {s.get('pages', 0)}, чистых: "
                           f"{s.get('clean', 0)}, битых: {s.get('broken', 0)}, noindex: "
                           f"{s.get('noindex', 0)}, пропущено robots: {s.get('skipped', 0)}, "
                           f"дублей меты: {len(rep.get('duplicates') or [])}, "
                           f"всего проблем: {s.get('total_issues', 0)}.", S["body"]))
    story.append(Paragraph(f"Длительность: {meta.get('duration_s', '—')} с · "
                           f"кап страниц: {lim.get('cap', '—')} (по тарифу)"
                           + (f", обнаружено ≥ {lim.get('discovered')}, отчёт обрезан" if lim.get("truncated") else "")
                           + f" · robots.txt: {'да' if (rep.get('robots') or {}).get('rules') is not None else 'не найден'}"
                           f" · sitemap: {'да' if (rep.get('robots') or {}).get('sitemap') else 'нет'}", S["muted"]))

    # ── график «битые страницы по неделям» ───────────────────────────────────
    story.append(Paragraph("Битые страницы по неделям", S["h2"]))
    if len(weeks) >= 2:
        story.append(_weeks_bar_chart(weeks, bcolor, reg, bold))
        story.append(Paragraph("красный — битые страницы, жёлтый — noindex; "
                               "значение недели — состояние на конец недели (последний обход).", S["muted"]))
    else:
        story.append(Paragraph("График появится, когда будет минимум 2 обхода в разные недели — "
                               "включите «еженедельный обход» в мониторинге или нажмите «обойти» позже.", S["muted"]))

    # ── проблемные страницы ──────────────────────────────────────────────────
    bad_pages = [p for p in (rep.get("pages") or []) if p.get("status") not in (200, None)
                 or (p.get("issues") or [])]
    if bad_pages:
        story.append(Paragraph(f"Проблемные страницы ({len(bad_pages)} из {s.get('pages', 0)})", S["h2"]))
        prow = Table([[_cell("страница", S, bold), _cell("статус", S, bold), _cell("проблемы", S, bold)]] +
                     [[_cell(p["url"], S, reg), _cell(p.get("status") or "robots", S, reg),
                       _cell("; ".join(p.get("issues") or []) or "статус не 200", S, reg)]
                      for p in bad_pages[:25]],
                     colWidths=[74 * mm, 30 * mm, 71 * mm], repeatRows=1)
        prow.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#E5E5E5")),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#FEF2F2")),
        ]))
        story.append(prow)
        if len(bad_pages) > 25:
            story.append(Paragraph(f"…и ещё {len(bad_pages) - 25} — полная таблица в интерфейсе и CSV.", S["muted"]))
    else:
        story += [Paragraph("Проблемные страницы", S["h2"]),
                  Paragraph("Не найдено: все обходы отдали 200 без замечаний (title, description, H1, canonical).", S["ok"])]

    # ── дубли меты ───────────────────────────────────────────────────────────
    dups = rep.get("duplicates") or []
    if dups:
        story.append(Paragraph("Дубли title/description", S["h2"]))
        for x in dups:
            story.append(Paragraph(f"<b>{esc(x.get('what'))}</b> — {len(x.get('urls', []))} шт.:", S["body"]))
            for u in x.get("urls", [])[:6]:
                story.append(Paragraph(esc(u), S["muted"]))

    # ── алерты ───────────────────────────────────────────────────────────────
    if alerts:
        story.append(Paragraph(f"Алерты по сайту (последние {min(len(alerts), 15)})", S["h2"]))
        stl = {"bad": S["bad"], "warn": S["warn"], "ok": S["ok"]}
        for a in alerts[-15:][::-1]:
            story.append(Paragraph(f"[{esc((a.get('ts') or '')[5:16])}] "
                                   f"{esc(a.get('text'))}", stl.get(a.get("level"), S["body"])))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=17 * mm, rightMargin=17 * mm,
                            topMargin=15 * mm, bottomMargin=16 * mm,
                            title=f"Отчёт по обходу {url}", author=bname)

    def footer(canv, doc_):
        canv.saveState()
        canv.setFont(reg, 7.5)
        canv.setFillColor(colors.HexColor("#888888"))
        canv.drawString(17 * mm, 9 * mm, f"{bname}" + (f" · {bdomain}" if bdomain else "") +
                        " · отчёт подготовлен SEO-Автопилот (white-label)")
        canv.drawRightString(193 * mm, 9 * mm, f"стр. {canv.getPageNumber()}")
        canv.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════════════════
# ХЕЛПЕРЫ ВЁРСТКИ
# ══════════════════════════════════════════════════════════════════════════════
def _cell(text, S, font) -> Paragraph:
    style = S["body"] if font == "AppReg" else ParagraphStyle(
        "cellb", fontName="AppBold", fontSize=9.2, leading=13, textColor=colors.HexColor("#333333"))
    return Paragraph(esc(text), style)


def Path_name(src: str) -> str:
    """URL картинки → короткое имя файла для таблицы alt."""
    return re.split(r"[?#]", (src or "").split("/")[-1] or "")[0][:40]


def short_host(url: str) -> str:
    m = re.match(r"https?://([^/]+)", url or "")
    return m.group(1) if m else (url or "")[:30]

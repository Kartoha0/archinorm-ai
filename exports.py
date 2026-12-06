"""Portable, Cyrillic PDF and spreadsheet-safe CSV exports of a checked project."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from html import escape
from io import BytesIO, StringIO
from pathlib import Path
import re
from urllib.parse import urlparse

FONT_DIR = Path(__file__).resolve().parent / "assets" / "fonts"


def _text(value: object) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value if value is not None else "Не определено"))


def _source_title(source: dict) -> str:
    title = source.get("title", "")
    clause = str(source.get("clause", ""))
    prefix = "п. " if re.match(r"\d", clause) else ""
    return f"{title}; {prefix}{clause}" if clause else title


def report_csv(report: dict) -> bytes:
    """UTF-8 BOM, semicolon delimiter. Prefix spreadsheet formula-like text."""
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")

    def safe(value: object) -> object:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        value = _text(value)
        if value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
            return "'" + value
        return value

    def row(*cells: object) -> None:
        writer.writerow([safe(value) for value in cells])

    row("ArchiNorm AI", "Отчёт проверки", "2.0")
    row("Проект", report.get("project", {}).get("name", ""))
    row("Отпечаток параметров", report.get("input_fingerprint", ""))
    row("Область проверки", report.get("scope", ""))
    row()
    row("Параметр", "Запроектировано", "Критерий", "Отклонение", "Статус", "Основание", "Источник")
    sources = {s.get("id"): s for s in report.get("sources", [])}
    for item in report.get("checks", []):
        source = sources.get(item.get("source_id"), {})
        row(item.get("parameter"), item.get("actual"), item.get("target"), item.get("deviation"), item.get("status"), item.get("note"), _source_title(source) if source else "Цель задания / уточнение")
    row()
    row("ТЭП", "Значение")
    tep = report.get("tep", {})
    for key, label in (("green_percent", "Озеленение, %"), ("green_required", "Озеленение по цели, м²"), ("green_deviation", "Отклонение озеленения, м²"), ("parking_required", "Парковки по коэффициенту, мест"), ("parking_deviation", "Отклонение парковок, мест"), ("coverage_percent", "Застройка участка, %"), ("floor_area_ratio", "Отношение площадей"), ("unallocated_area", "Остальная площадь участка, м²")):
        row(label, tep.get(key))
    row("Основание расчёта ТЭП", tep.get("basis", "Цели пользователя"))
    row()
    row("Приоритет", "Задача", "Действие")
    for step in report.get("checklist", []):
        row(step.get("priority"), step.get("title"), step.get("action"))
    return stream.getvalue().encode("utf-8-sig")


def report_pdf(report: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    for family, filename in (("ArchiSans", "DejaVuSans.ttf"), ("ArchiSansBold", "DejaVuSans-Bold.ttf")):
        if family not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(family, str(FONT_DIR / filename)))
    pdfmetrics.registerFontFamily("ArchiSans", normal="ArchiSans", bold="ArchiSansBold", italic="ArchiSans", boldItalic="ArchiSansBold")
    ink, muted, accent = colors.HexColor("#172C3C"), colors.HexColor("#526773"), colors.HexColor("#137B73")
    pale, line = colors.HexColor("#F0F6F7"), colors.HexColor("#D9E4E8")
    styles = getSampleStyleSheet()
    body = ParagraphStyle("ArchiBody", fontName="ArchiSans", fontSize=9.2, leading=14, textColor=ink, spaceAfter=5, wordWrap="CJK")
    small = ParagraphStyle("ArchiSmall", parent=body, fontSize=8, leading=11.5, textColor=muted)
    title = ParagraphStyle("ArchiTitle", parent=body, fontName="ArchiSansBold", fontSize=25, leading=30, spaceAfter=10)
    heading = ParagraphStyle("ArchiHeading", parent=body, fontName="ArchiSansBold", fontSize=14, leading=20, textColor=accent, spaceBefore=14, spaceAfter=8, keepWithNext=True)
    sub = ParagraphStyle("ArchiSub", parent=body, fontName="ArchiSansBold", fontSize=10.4, leading=15, spaceAfter=6, keepWithNext=True)
    label = ParagraphStyle("ArchiLabel", parent=small, fontName="ArchiSansBold", textColor=accent)

    def p(value: object, style=body) -> Paragraph:
        return Paragraph(escape(_text(value)).replace("\n", "<br/>"), style)

    def hyperlink(source: dict) -> Paragraph | None:
        url = source.get("url", "")
        if isinstance(url, str) and isinstance(source.get("pdf_page"), int):
            url = url.split("#", 1)[0] + f"#page={source['pdf_page']}"
        if isinstance(url, str) and urlparse(url).scheme in ("https", "http"):
            return Paragraph(f'<link href="{escape(url, quote=True)}" color="#137B73">Открыть официальный источник</link>', small)
        return None

    output = BytesIO()
    margin = 18 * mm
    available = A4[0] - 2 * margin
    doc = SimpleDocTemplate(output, pagesize=A4, rightMargin=margin, leftMargin=margin, topMargin=22 * mm, bottomMargin=20 * mm,
                            title="ArchiNorm AI — отчёт проверки", author="ArchiMind", pageCompression=1)
    story = [p("ARCHIMIND / ARCHINORM AI 2.0", label), Spacer(1, 4 * mm), p("Отчёт проверки", title)]
    project = report.get("project", {})
    story += [p(project.get("name", "Архитектурный проект"), sub), p(report.get("scope", "Предварительная проверка отдельных параметров; не экспертиза проекта.")), Spacer(1, 4 * mm)]
    timestamp = report.get("created_at") or report.get("generated_at") or datetime.now(timezone.utc).isoformat(timespec="minutes")
    details = [[p("Город", small), p(project.get("city", "—")), p("Дата формирования (UTC)", small), p(timestamp, small)],
               [p("Площадь участка", small), p(f"{project.get('site_area', '—')} м²"), p("Версия исходных данных", small), p(report.get("input_fingerprint", "—"), small)]]
    table = Table(details, colWidths=[available * .19, available * .25, available * .28, available * .28])
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), pale), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9), ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story += [table]
    checks = report.get("checks", [])
    counts = {k: sum(c.get("level") == k for c in checks) for k in ("pass", "fail", "review")}
    story += [p("Результат", heading), p(f"Проверено критериев: {len(checks)}. Без отклонения: {counts['pass']}. Отклонений: {counts['fail']}. Требуют уточнения: {counts['review']}.")]
    story += [p("Нормативные правила и цели задания имеют разные основания. Отсутствие отклонения в этой таблице не означает соответствие всего проекта.", small)]
    sources = {s.get("id"): s for s in report.get("sources", [])}
    story += [p("Архитектурные параметры", heading)]
    for index, item in enumerate(checks, 1):
        status_color = {"pass": "#16796D", "fail": "#B9413F", "review": "#93661C"}.get(item.get("level"), "#526773")
        block = [p(f"{index}. {item.get('parameter', '')}", sub), Paragraph(f'<font color="{status_color}">{escape(_text(item.get("status", "")))}</font>', body)]
        metric = Table([[p("Запроектировано", small), p("Критерий", small), p("Отклонение", small)], [p(item.get("actual")), p(item.get("target")), p(item.get("deviation"))]], colWidths=[available / 3] * 3)
        metric.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), pale), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        block += [metric, Spacer(1, 2 * mm), p(item.get("note", ""), small)]
        source = sources.get(item.get("source_id"))
        block += [p("Основание: " + (_source_title(source) if source else "цель задания / требуется уточнение"), small), Spacer(1, 3 * mm)]
        story.append(KeepTogether(block))
    t = report.get("tep", {})
    tep_intro = [p("Технико-экономические показатели", heading), p(t.get("basis", "Сравнение с целями пользователя, а не универсальными нормативными требованиями."), small)]
    rows = [[p("Показатель", sub), p("Запроектировано", small), p("Цель / расчёт", small), p("Отклонение", small)],
            [p("Озеленение"), p(f"{project.get('green_area', '—')} м² ({t.get('green_percent', '—')}%)"), p(f"{t.get('green_required', '—')} м² / {project.get('green_target', '—')}%"), p(f"{t.get('green_deviation', '—')} м²")],
            [p("Парковочные места"), p(project.get("parking_spaces", "—")), p(t.get("parking_required")), p(t.get("parking_deviation"))],
            [p("Доля застройки"), p(f"{t.get('coverage_percent', '—')}%"), p("Справочный показатель"), p("—")],
            [p("Отношение площадей"), p(t.get("floor_area_ratio", "—")), p("Общая площадь / участок"), p("—")],
            [p("Остальная территория"), p(f"{t.get('unallocated_area', '—')} м²"), p("После вычета застройки и озеленения"), p("—")]]
    table = Table(rows, colWidths=[available * .29, available * .24, available * .29, available * .18], repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), pale), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), .6, line), ("LINEBELOW", (0, 1), (-1, -1), .3, line), ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    story.append(KeepTogether([*tep_intro, table]))
    story += [p("План действий", heading)]
    for index, step in enumerate(report.get("checklist", []), 1):
        story.append(KeepTogether([p(f"{index}. {step.get('title', '')}", sub), p(step.get("priority", ""), small), p(step.get("action", "")), Spacer(1, 2 * mm)]))
    ai = report.get("ai", {})
    story += [p("Пояснение помощника", heading)]
    mode = "Gemini: ответ модели" if ai.get("mode") == "gemini" else "Встроенные правила; ответ модели не использован"
    story += [p(mode, sub)]
    if ai.get("model"):
        story.append(p(f"Модель: {ai['model']}", small))
    if ai.get("diagnostic_code"):
        story.append(p(f"Диагностика: {ai['diagnostic_code']}", small))
    if ai.get("facts"):
        story.append(p(ai.get("summary", "")))
        for action in ai.get("actions", []):
            story.append(p("• " + action))
        story.append(p("Расчёт программы", sub))
        for fact in ai["facts"]:
            story.append(p(fact))
    else:
        story.append(p(ai.get("text", ai.get("summary", "ИИ не вызывался."))))
    story += [p("Источники и область применения", heading)]
    source_ids = {c.get("source_id") for c in checks if c.get("source_id")} | set(ai.get("source_ids", []))
    cited = [source for sid, source in sources.items() if sid in source_ids]
    if not cited:
        story.append(p("В этом отчёте нет ссылок на подтверждённые нормативные карточки.", small))
    for index, source in enumerate(cited, 1):
        block = [p(f"{index}. {source.get('title', '')}", sub)]
        for field, label_text in (("clause", "Пункт"), ("edition", "Редакция"), ("page", "Страница"), ("scope", "Применимость")):
            if source.get(field):
                block.append(p(f"{label_text}: {source[field]}", small))
        link_paragraph = hyperlink(source)
        if link_paragraph:
            block.append(link_paragraph)
        block.append(Spacer(1, 2 * mm))
        story.append(KeepTogether(block))
    story += [Spacer(1, 3 * mm), p("Сохраните JSON проекта вместе с отчётом, чтобы воспроизвести расчёт. Загруженный чертёж не проверяется геометрически: анализ текста PDF не заменяет проверку планов и профильных расчётов.", small)]

    def footer(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(line)
        canvas.line(margin, 15 * mm, A4[0] - margin, 15 * mm)
        canvas.setFont("ArchiSans", 7.5)
        canvas.setFillColor(muted)
        canvas.drawString(margin, 10 * mm, "ArchiNorm AI 2.0 / ArchiMind")
        canvas.drawRightString(A4[0] - margin, 10 * mm, f"Страница {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()

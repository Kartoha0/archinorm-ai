"""ArchiNorm AI — an educational architecture workspace, release 2.0."""
from __future__ import annotations
from dataclasses import replace
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import json
import re
from hashlib import sha256
import time
import pandas as pd
import streamlit as st
from ai_client import SYSTEM_PROMPT, answer, read_configuration, probe_connection
from engine import Project, architecture_checks, build_report, checklist, fingerprint, load_knowledge, report_text, tep, validate
from project_io import dump_project, load_project
from exports import report_pdf, report_csv
from documents import extract_text

ROOT = Path(__file__).resolve().parent
VERSION = "2.0"
NAV = ["Обзор", "Параметры проекта", "Проверка норм", "ТЭП участка", "План исправлений", "ИИ-помощник", "База норм", "Документы"]
CITIES = ["Алматы", "Астана", "Шымкент", "Караганда", "Тараз", "Другое"]
CITY_HELP = "Город не определяет сейсмичность автоматически. Значение принимают по материалам для конкретной площадки."
st.set_page_config(page_title="ArchiNorm AI — рабочее пространство", page_icon="🏛", layout="wide", initial_sidebar_state="expanded")
st.markdown(f"<style>{(ROOT / 'assets/style.css').read_text(encoding='utf8')}</style>", unsafe_allow_html=True)


def demo_project(corrected=False):
    changes = dict(floors=5, evacuation_height=2.0, tutorial_criteria=False)
    if corrected:
        changes.update(name="Жилой дом в Алматы — после исправлений", green_area=720.0,
                       parking_spaces=40, exits=2, corridor_width=1.4, stair_width=1.2,
                       evacuation_height=2.2, through_passage_width=3.5, through_passage_height=4.25)
    return replace(Project(), **changes)


if "workspace_version" not in st.session_state:
    st.session_state.update(workspace_version=VERSION, project=demo_project(), page="Обзор", revision=0,
                            history=[], messages=[], completed=[], ai_calls=0, last_ai_call=0.0)
if "pending_page" in st.session_state:
    st.session_state.page = st.session_state.pop("pending_page")
key, configured_model = read_configuration(lambda name: st.secrets[name])
configuration_marker = sha256((configured_model + "\0" + key).encode()).hexdigest()
if st.session_state.get("configuration_marker") != configuration_marker:
    st.session_state.configuration_marker = configuration_marker
    for cache_key in ("active_model", "model_notice", "last_diagnostics"):
        st.session_state.pop(cache_key, None)
model = st.session_state.get("active_model", configured_model)
cards = load_knowledge()
p: Project = st.session_state.project
signature = fingerprint(p)


def go(page):
    st.session_state.page = page


def set_project(project, completed=None):
    st.session_state.project = project
    st.session_state.revision += 1
    st.session_state.completed = completed or []
    st.session_state.messages = []
    for name in ("result", "pdf_bytes", "pdf_signature", "latest_ai", "last_diagnostics", "report_generated", "document"):
        st.session_state.pop(name, None)


def load_demo(corrected=False):
    set_project(demo_project(corrected))
    st.session_state.page = "Параметры проекта"


def evaluate():
    current = st.session_state.project
    checks = architecture_checks(current, cards)
    numbers = tep(current)
    tasks = checklist(current, checks, numbers)
    report = build_report(current, checks, numbers, tasks)
    report.update(app_version=VERSION, generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    result = {"signature": fingerprint(current), "checks": checks, "tep": numbers,
              "tasks": tasks, "report": report}
    st.session_state.result = result
    if not st.session_state.history or st.session_state.history[-1]["input_fingerprint"] != report["input_fingerprint"]:
        st.session_state.history = (st.session_state.history + [report])[-12:]
    return result


def require_result():
    result = st.session_state.get("result")
    return result if result and result["signature"] == fingerprint(st.session_state.project) else evaluate()


def counts(result):
    return {status: sum(c.level == status for c in result["checks"]) for status in ("fail", "pass", "review")}


def display_model(value):
    return value if re.fullmatch(r"(?:models/)?gemini-[a-zA-Z0-9._-]{1,80}", value or "") else "Неверно указано название модели"


def remember_model(result):
    if result.get("ok") or result.get("mode") == "gemini" or result.get("provider_responded") is True:
        if result.get("model"):
            st.session_state.active_model = result["model"]
    if result.get("migration_notice"):
        st.session_state.model_notice = result["migration_notice"]


def source(source_id):
    return next((c for c in cards if c["id"] == source_id), None)


def show_source(source_id):
    card = source(source_id)
    if card:
        if card.get("url"):
            st.markdown(f"[{card['title']} — {card.get('clause', '')}]({card['url']}" + (f"#page={card['pdf_page']}" if card.get('pdf_page') else '') + ')')
        else:
            st.caption(card["title"])
        st.caption(" · ".join(str(card.get(k, "")) for k in ("page", "edition") if card.get(k)))


def page_title(title, description):
    st.markdown('<div class="eyebrow">Рабочее пространство архитектора</div>', unsafe_allow_html=True)
    st.title(title)
    st.markdown(f'<div class="subtitle">{escape(description)}</div>', unsafe_allow_html=True)


def ui_button(label, destination, **kwargs):
    st.button(label, on_click=go, args=(destination,), width="stretch", **kwargs)


def number_input(container, label, *, min_value, max_value, value, **kwargs):
    # Imported valid projects can exceed the usual convenient input range.
    return container.number_input(label, min_value=min(min_value, value),
                                  max_value=max(max_value, value), value=value, **kwargs)


def format_number(value, decimals=0):
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",")


def show_check(check):
    card = source(check.source_id)
    provenance = "Критерий проекта" if check.educational else ("Пункт СП РК" if check.source_id and card and card.get("kind") == "rule" else "Нужна дополнительная проверка")
    labels = {"fail": "Есть отклонение", "pass": "Критерий выполнен", "review": "Требует уточнения"}
    linked = ""
    if card:
        linked = escape(card["title"] + " — " + str(card.get("clause", "")))
        if card.get("url", "").startswith("https://"):
            linked = f'<a href="{escape(card["url"] + (f"#page={card['pdf_page']}" if card.get("pdf_page") else ""), quote=True)}" target="_blank" rel="noopener noreferrer">{linked}</a>'
    st.markdown(f'''<div class="check-card {escape(check.level)}"><div class="check-top"><h3>{escape(check.parameter)}</h3><span class="check-status">{labels.get(check.level, 'Требует уточнения')}</span></div><div class="check-values"><span>В проекте<b>{escape(check.actual)}</b></span><span>Критерий<b>{escape(check.target)}</b></span><span>Отклонение<b>{escape(check.deviation)}</b></span></div><div class="check-note">{escape(check.note)}</div><div class="check-source">{provenance}{' · '+linked if linked else ''}</div></div>''', unsafe_allow_html=True)


def send_question(question, document_text=""):
    result = require_result()
    now = time.monotonic()
    limit = st.session_state.ai_calls >= 30 or now - st.session_state.last_ai_call < 3
    actual_key = "" if limit else key
    with st.spinner("Сверяем вопрос с базой и результатами проекта…"):
        response = answer(question, p, result["checks"], result["tep"], cards, actual_key, model,
                          document_text=document_text)
    if actual_key:
        st.session_state.ai_calls += 1
        st.session_state.last_ai_call = time.monotonic()
    if limit and key:
        response.update(reason="Лимит запросов текущего сеанса", diagnostic_code="SESSION_LIMIT",
                        hint="Подождите несколько секунд. Если израсходованы все запросы сеанса, продолжите с расчётами и базой норм.")
    st.session_state.messages = (st.session_state.messages + [{"question": question, "answer": response, "signature": signature}])[-12:]
    st.session_state.latest_ai = response
    remember_model(response)
    st.session_state.last_diagnostics = {"ok": response["mode"] == "gemini", "diagnostic_code": response.get("diagnostic_code", ""),
                                         "message": response.get("reason", ""), "hint": response.get("hint", ""), "model": response.get("model") or display_model(model),
                                         "request_id": response.get("request_id", ""), "validation_detail": response.get("validation_detail", "")}
    st.session_state.pop("pdf_bytes", None)
    return response


def show_answer(response):
    if response.get("mode") == "gemini":
        st.caption(f"Ответ Gemini · {response.get('model', model)}")
    else:
        st.info(f"Справка по встроенной базе. {response.get('reason', 'Модель не вызывалась')}.")
    st.write(response.get("summary", ""))
    if response.get("facts"):
        st.markdown("**Расчёт программы**")
        for fact in response["facts"]:
            st.write(fact)
    for action in response.get("actions", []):
        st.markdown(f"- {action}")
    if response.get("source_ids"):
        with st.expander("Источники ответа"):
            for sid in response["source_ids"]:
                show_source(sid)
    for warning in response.get("warnings", []):
        if warning != st.session_state.get("model_notice"):
            st.caption(warning)
    if response.get("hint") and response.get("mode") != "gemini":
        st.caption(response["hint"])


with st.sidebar:
    st.markdown('<div class="brand"><div class="brand-mark">A</div><div><div class="brand-name">ArchiNorm AI</div><div class="brand-sub">ARCHIMIND WORKSPACE</div></div></div><div class="nav-section">ПРОЕКТИРОВАНИЕ</div>', unsafe_allow_html=True)
    st.radio("Раздел приложения", NAV, key="page", label_visibility="collapsed")
    st.markdown(f'<div class="side-project"><b>{escape(p.name)}</b><small>{escape(p.city)} · {format_number(p.site_area)} м² участка</small></div>', unsafe_allow_html=True)
    st.download_button("Сохранить проект", data=dump_project(p, st.session_state.completed), file_name="archinorm_project.json", mime="application/json", width="stretch", icon=":material/save:")
    with st.expander("Открыть другой проект"):
        uploaded_project = st.file_uploader("Файл ArchiNorm AI", type=["json"], key="project_upload")
        if uploaded_project is not None and st.button("Загрузить параметры", key="import_project", width="stretch"):
            try:
                imported, completed = load_project(uploaded_project.getvalue())
                set_project(imported, completed)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
        st.button("Учебный пример", on_click=load_demo, width="stretch")
        st.button("Пример с исправлениями", on_click=load_demo, args=(True,), width="stretch")
    st.caption("Версия 2.0 · Учебный проект КазГАСА")

page = st.session_state.page
probe = st.session_state.get("last_diagnostics")
if probe and probe.get("ok"):
    mode_label, mode_class = "ИИ подключён", ""
elif probe and key:
    mode_label, mode_class = "ИИ требует внимания", "warn"
else:
    mode_label, mode_class = ("ИИ: подключение не проверено", "neutral") if key else ("Встроенные расчёты", "neutral")
st.markdown(f'<div class="topline"><span class="version">ArchiMind / ArchiNorm AI 2.0</span><span class="pill {mode_class}">{mode_label}</span></div>', unsafe_allow_html=True)

if page == "Обзор":
    page_title("От параметров — к решениям", "Проверьте проект, найдите нужный пункт нормы и соберите понятный план доработок.")
    st.markdown('''<div class="hero"><div class="eyebrow">Архитектура с проверяемыми основаниями</div><h2>Меньше поиска.<br>Больше ясности в проекте.</h2><p>Параметры здания, баланс участка и нормы РК — в одном рабочем пространстве. Начните с учебного примера или введите свои данные.</p><svg class="blueprint" viewBox="0 0 300 250" aria-hidden="true"><g fill="none" stroke="#9de6de" stroke-width="1.7"><path d="M40 30H245V220H40Z M40 110H245 M140 30V220 M40 160H140 M190 110V220 M70 30V110 M140 70H245 M190 70V110"/><path d="M30 20H255V230H30Z M15 20V230 M10 20H20 M10 230H20 M30 242H255 M30 237V247 M255 237V247"/><path d="M140 110q30 0 30 30 M140 110v30 M190 160q-30 0 -30 30 M190 160v30"/><rect x="58" y="178" width="63" height="24"/><rect x="158" y="43" width="64" height="16"/><path d="M78 50h40v35H78Z M205 132h24v62h-24Z"/></g></svg></div>''', unsafe_allow_html=True)
    a, b, c = st.columns(3)
    with a: ui_button("Открыть параметры проекта", "Параметры проекта", type="primary", icon=":material/tune:")
    with b: ui_button("Проверить текущий проект", "Проверка норм", icon=":material/fact_check:")
    with c: ui_button("Найти пункт в базе норм", "База норм", icon=":material/menu_book:")
    st.markdown('<div class="section-row"><h2>Ваш проект</h2></div>', unsafe_allow_html=True)
    result = st.session_state.get("result")
    cols = st.columns(4)
    cols[0].metric("Площадь участка", f"{format_number(p.site_area)} м²")
    cols[1].metric("Озеленение", f"{100*p.green_area/p.site_area:.0f}%", f"цель {p.green_target:g}%", delta_color="off")
    cols[2].metric("Машино-места", p.parking_spaces)
    cols[3].metric("Проверки с отклонением", counts(result)["fail"] if result else "—", "после запуска проверки", delta_color="off")
    st.markdown('<div class="section-row"><h2>Сценарий работы</h2></div>', unsafe_allow_html=True)
    for column, tag, title, text in zip(st.columns(3), ["ПРОЕКТ", "ПРОВЕРКА", "РЕЗУЛЬТАТ"], ["Задайте исходные данные", "Разберите отклонения", "Сохраните план действий"], ["Название, площади, этажи и параметры путей эвакуации.", "Сравните параметры с проверенными пунктами и своими целями.", "Получите задачи, пояснение помощника и отчёт в PDF."]):
        with column:
            st.markdown(f'<div class="step-card"><div class="tag">{tag}</div><h3>{title}</h3><p>{text}</p></div>', unsafe_allow_html=True)
    st.markdown('<br><div class="callout"><b>Область работы:</b> отдельные параметры обычных многоквартирных жилых домов до 75 м. У каждого вывода есть основание и условия применения. Проверка не охватывает весь проект.</div>', unsafe_allow_html=True)

elif page == "Параметры проекта":
    page_title("Параметры проекта", "Сохраните исходные данные один раз. Расчёты, чек-лист и помощник используют одну версию проекта.")
    st.caption("Проверка предназначена для объектов в области пп. 1.1–1.2 СП РК 3.02-101-2012*. Социальное государственное жильё и иные исключения требуют отдельного набора правил.")
    rev = st.session_state.revision
    with st.form(f"project_form_{rev}", border=True):
        st.subheader("Основное")
        name = st.text_input("Название проекта", value=p.name, max_chars=160)
        a, b, c = st.columns(3)
        city_choices = CITIES if p.city in CITIES else [p.city] + CITIES
        city = a.selectbox("Город", city_choices, index=city_choices.index(p.city))
        seismicity = b.selectbox("Сейсмичность площадки, баллы", [0, 6, 7, 8, 9, 10], index=[0, 6, 7, 8, 9, 10].index(p.seismicity), format_func=lambda x: "Не определена" if x == 0 else str(x), help=CITY_HELP)
        corridor_type = c.selectbox("Тип жилого дома", ["Секционный", "Коридорный"], index=["Секционный", "Коридорный"].index(p.corridor_type))
        a, b, c = st.columns(3)
        floors = number_input(a, "Надземных этажей (0 — не задано)", min_value=0, max_value=120, value=p.floors or 0, step=1)
        building_height = number_input(b, "Высота здания, м", min_value=0.1, max_value=500.0, value=float(p.building_height), step=0.5)
        apartments = number_input(c, "Количество квартир", min_value=1, max_value=100000, value=p.apartments)
        st.subheader("Участок и технико-экономические показатели")
        a, b, c = st.columns(3)
        site_area = number_input(a, "Площадь участка, м²", min_value=1.0, max_value=1e8, value=float(p.site_area), step=100.0)
        footprint = number_input(b, "Пятно застройки, м²", min_value=0.0, max_value=1e8, value=float(p.footprint), step=10.0)
        floor_area = number_input(c, "Общая надземная площадь, м²", min_value=0.0, max_value=1e9, value=float(p.floor_area), step=100.0)
        a, b, c = st.columns(3)
        green_area = number_input(a, "Площадь озеленения, м²", min_value=0.0, max_value=1e8, value=float(p.green_area), step=10.0)
        parking_spaces = number_input(b, "Машино-мест в проекте", min_value=0, max_value=100000, value=p.parking_spaces)
        green_target = number_input(c, "Цель озеленения, %", min_value=0.0, max_value=100.0, value=float(p.green_target), step=1.0, help="Критерий вашего задания. Значения 25–30% не считаются универсальной нормой для отдельного участка.")
        a, b = st.columns(2)
        coefficient_known = a.checkbox("Коэффициент парковок задан в проекте", value=p.parking_coefficient is not None)
        parking_coefficient = number_input(b, "Машино-мест на квартиру", min_value=0.1, max_value=10.0, value=float(p.parking_coefficient or 1.0), step=0.1, help="Применимость коэффициента подтверждает задание или нормативный источник.")
        st.subheader("Пути эвакуации")
        a, b, c = st.columns(3)
        floor_apartments_area = number_input(a, "Площадь квартир этажа / секции, м²", min_value=0.0, max_value=1e7, value=float(p.floor_apartments_area), step=10.0)
        exits = number_input(b, "Эвакуационных выходов с этажа", min_value=1, max_value=100, value=p.exits)
        corridor_length = number_input(c, "Длина общего коридора, м", min_value=0.0, max_value=2000.0, value=float(p.corridor_length), step=1.0)
        a, b, c = st.columns(3)
        corridor_width = number_input(a, "Ширина общего коридора в свету, м", min_value=0.1, max_value=30.0, value=float(p.corridor_width), step=0.05)
        stair_width = number_input(b, "Марш к жилым этажам (между ограждениями), м", min_value=0.1, max_value=30.0, value=float(p.stair_width), step=0.05)
        evacuation_height = number_input(c, "Высота пути эвакуации, м (0 — не задано)", min_value=0.0, max_value=30.0, value=float(p.evacuation_height or 0), step=0.05)
        accessible_apartments = st.checkbox("Есть квартиры для семей с лицами с инвалидностью", value=p.accessible_apartments)
        with st.expander("Сквозной проезд в здании и дополнительные сведения"):
            st.caption("Эти размеры относятся к сквозному проезду внутри здания, если он предусмотрен. Наружный пожарный проезд — другой параметр.")
            a, b = st.columns(2)
            through_passage_width = number_input(a, "Ширина сквозного проезда, м (0 — нет данных)", min_value=0.0, max_value=30.0, value=float(p.through_passage_width or 0), step=0.1)
            through_passage_height = number_input(b, "Высота сквозного проезда, м (0 — нет данных)", min_value=0.0, max_value=30.0, value=float(p.through_passage_height or 0), step=0.05)
            a, b, c = st.columns(3)
            clear_height = number_input(a, "Высота помещения в чистоте, м", min_value=0.1, max_value=50.0, value=float(p.clear_height), step=0.1)
            floor_height = number_input(b, "Высота этажа, м", min_value=0.1, max_value=50.0, value=float(p.floor_height), step=0.1)
            insolation_hours = number_input(c, "Инсоляция по расчёту, ч", min_value=0.0, max_value=24.0, value=float(p.insolation_hours), step=0.1)
            a, b, c = st.columns(3)
            dead_end = number_input(a, "Длина тупикового коридора, м", min_value=0.0, max_value=2000.0, value=float(p.dead_end), step=1.0)
            fire_drive = number_input(b, "Наружный пожарный проезд, м", min_value=0.1, max_value=100.0, value=float(p.fire_drive), step=0.1)
            section_length = number_input(c, "Длина здания / отсека, м", min_value=0.1, max_value=3000.0, value=float(p.section_length), step=1.0)
            complex_plan = st.checkbox("Сложная форма здания в плане", value=p.complex_plan)
            tutorial_criteria = st.checkbox("Дополнительно сравнить с учебными ориентирами КТ 3", value=p.tutorial_criteria, help="Учебные пороги не подменяют подтверждённые нормативные правила.")
        submitted = st.form_submit_button("Сохранить и проверить", type="primary", width="stretch")
    if submitted:
        form_values = locals().copy()
        changes = {name: form_values[name] for name in ["name", "city", "seismicity", "building_height", "apartments", "site_area", "footprint", "floor_area", "green_area", "parking_spaces", "green_target", "floor_apartments_area", "exits", "corridor_type", "corridor_length", "corridor_width", "stair_width", "accessible_apartments", "clear_height", "floor_height", "insolation_hours", "dead_end", "fire_drive", "section_length", "complex_plan", "tutorial_criteria"]}
        changes.update(floors=int(floors) or None, evacuation_height=evacuation_height or None,
                       through_passage_width=through_passage_width or None, through_passage_height=through_passage_height or None,
                       parking_coefficient=parking_coefficient if coefficient_known else None)
        candidate = replace(p, **changes)
        errors = validate(candidate)
        if errors:
            for error in errors: st.error(error)
        else:
            set_project(candidate)
            evaluate()
            st.session_state.pending_page = "Проверка норм"
            st.rerun()

elif page == "Проверка норм":
    page_title("Проверка норм", "Результаты отдельных проверок с исходными значениями, условиями применения и источниками.")
    result = require_result()
    stat = counts(result)
    cols = st.columns(3)
    cols[0].metric("Отклонения", stat["fail"])
    cols[1].metric("Критерий выполнен", stat["pass"])
    cols[2].metric("Нужно уточнить", stat["review"])
    st.caption("Зелёный статус относится только к указанному параметру. Он не подтверждает соответствие всего здания.")
    status_filter = st.radio("Показать", ["Все", "Отклонения", "Нужно уточнить", "Выполнены"], horizontal=True)
    mapping = {"Отклонения": "fail", "Нужно уточнить": "review", "Выполнены": "pass"}
    visible = [c for c in result["checks"] if status_filter not in mapping or c.level == mapping[status_filter]]
    for check in sorted(visible, key=lambda c: {"fail": 0, "review": 1, "pass": 2}[c.level]): show_check(check)
    if not visible: st.success("Проверок с таким статусом нет.")
    a, b = st.columns(2)
    with a: ui_button("Открыть план исправлений", "План исправлений", type="primary")
    with b: ui_button("Рассчитать ТЭП участка", "ТЭП участка")

elif page == "ТЭП участка":
    page_title("ТЭП участка", "Технико-экономические показатели: площади, доли озеленения и застройки, количество парковочных мест.")
    result = require_result()
    numbers = result["tep"]
    a, b, c = st.columns(3)
    a.metric("Озеленение", f"{numbers['green_percent']:g}%", f"{numbers['green_deviation']:+g} м² к цели", delta_color="normal")
    b.metric("Плотность застройки", f"{numbers['coverage_percent']:g}%", f"{p.footprint:g} м² пятно", delta_color="off")
    c.metric("Машино-места", p.parking_spaces, "коэффициент не задан" if numbers["parking_required"] is None else f"{numbers['parking_deviation']:+g} к цели")
    tab_summary, tab_scenario = st.tabs(["Расчёт и баланс", "Сценарий улучшений"])
    with tab_summary:
        st.subheader("Запроектировано и требуется по заданию")
        rows = [
            {"Показатель": "Озеленение, м²", "Запроектировано": f"{p.green_area:g}", "Критерий задания": f"{numbers['green_required']:g} ({p.green_target:g}%)", "Отклонение": f"{numbers['green_deviation']:+g}", "Основание": "Цель проекта"},
            {"Показатель": "Машино-места, шт.", "Запроектировано": str(p.parking_spaces), "Критерий задания": "Не определён" if numbers["parking_required"] is None else str(numbers["parking_required"]), "Отклонение": "—" if numbers["parking_deviation"] is None else f"{numbers['parking_deviation']:+g}", "Основание": "Коэффициент пользователя"},
            {"Показатель": "Пятно застройки, м²", "Запроектировано": f"{p.footprint:g}", "Критерий задания": "Не задан", "Отклонение": "—", "Основание": f"{numbers['coverage_percent']:g}% участка"},
            {"Показатель": "Площадь этажей / участок", "Запроектировано": f"{numbers['floor_area_ratio']:g}", "Критерий задания": "Не задан", "Отклонение": "—", "Основание": "Расчётный коэффициент"},
        ]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption("Цель озеленения и парковочный коэффициент задаются для проекта. Применимость нормативных требований к вашему участку нужно подтвердить отдельно.")
        st.subheader("Баланс территории")
        green = numbers["green_percent"]
        coverage = numbers["coverage_percent"]
        rest = max(0, 100 - green - coverage)
        st.markdown(f'<div class="balance" role="img" aria-label="Озеленение {green:g} процентов; застройка {coverage:g}; остальные площади {rest:g}"><span style="width:{green}%;background:#198a76"></span><span style="width:{coverage}%;background:#2e5879"></span><span style="width:{rest}%;background:#b6c9d8"></span></div><div class="balance-legend"><span><i style="background:#198a76"></i>Озеленение {p.green_area:g} м²</span><span><i style="background:#2e5879"></i>Застройка {p.footprint:g} м²</span><span><i style="background:#b6c9d8"></i>Остаток {numbers["unallocated_area"]:g} м²</span></div>', unsafe_allow_html=True)
        st.caption("Остаток включает проезды, парковки, площадки и прочие территории, которые здесь не детализированы.")
        with st.expander("Как считаются показатели"):
            st.markdown("**Озеленение:** площадь зелёных территорий ÷ площадь участка × 100%.\n\n**Застройка:** пятно здания ÷ площадь участка × 100%.\n\n**Парковки:** число квартир × выбранный коэффициент, с округлением вверх.\n\n**Площадь этажей / участок:** общая надземная площадь ÷ площадь участка.")
            st.dataframe(pd.DataFrame(numbers["green_scenarios"]).rename(columns={"target_percent": "Цель, %", "required_area": "Нужно, м²", "deviation_area": "Отклонение, м²"}), hide_index=True, width="stretch")
    with tab_scenario:
        st.write("Посмотрите, как изменится баланс, прежде чем сохранять новые параметры.")
        available_green = float(p.site_area-p.footprint)
        if available_green > 0:
            scenario_green = st.slider("Новая площадь озеленения, м²", 0.0, available_green, float(p.green_area), step=min(1.0, available_green/100))
        else:
            st.info("Участок полностью занят пятном застройки. Сначала скорректируйте параметры участка.")
            scenario_green = 0.0
        scenario_parking = number_input(st, "Машино-мест в новом варианте", min_value=0, max_value=100000, value=p.parking_spaces, key=f"scenario_parking_{st.session_state.revision}")
        scenario = replace(p, green_area=scenario_green, parking_spaces=scenario_parking)
        comparison = tep(scenario)
        a, b = st.columns(2)
        a.metric("Озеленение в варианте", f"{comparison['green_percent']:g}%", f"{scenario_green-p.green_area:+g} м² к текущему")
        b.metric("Парковки в варианте", scenario_parking, f"{scenario_parking-p.parking_spaces:+g} к текущему")
        st.caption("Увеличение зелёных территорий уменьшает оставшуюся площадь. Геометрия парковок и проездов проверяется на генплане отдельно.")
        if st.button("Применить вариант к проекту", type="primary"):
            set_project(scenario)
            evaluate()
            st.rerun()

elif page == "План исправлений":
    page_title("План исправлений", "Задачи связаны с текущими результатами. Отметка «проверено» не меняет параметры или нормативный статус.")
    result = require_result()
    tasks = result["tasks"]
    done = set(st.session_state.completed)
    st.progress(min(len([t for t in tasks if t['title'] in done])/max(len(tasks), 1), 1.0), text=f"Проверено задач: {len([t for t in tasks if t['title'] in done])} из {len(tasks)}")
    for i, task in enumerate(tasks):
        with st.container(border=True):
            a, b = st.columns([.75, .25])
            a.subheader(task["title"])
            checked = b.checkbox("Проверено", value=task["title"] in done, key=f"task_{st.session_state.revision}_{signature}_{i}")
            if checked: done.add(task["title"])
            else: done.discard(task["title"])
            st.write(task["action"])
            if task.get("source_id"): show_source(task["source_id"])
    if st.session_state.completed != sorted(done):
        st.session_state.pop("pdf_bytes", None)
    st.session_state.completed = sorted(done)
    a, b = st.columns(2)
    with a: ui_button("Обсудить с помощником", "ИИ-помощник", type="primary")
    with b: ui_button("Подготовить отчёт", "Документы")

elif page == "ИИ-помощник":
    page_title("ИИ-помощник", "Задайте вопрос по текущему проекту. Помощник получает расчёты и подходящие карточки из базы норм.")
    result = require_result()
    with st.expander("Подключение ИИ и диагностика", expanded=bool(probe and not probe.get("ok"))):
        a, b = st.columns([.7, .3])
        a.write(f"**Модель:** {display_model(model)}")
        a.caption("Ключ берётся из настроек владельца сайта. Посетителю вводить его не нужно.")
        if b.button("Проверить подключение", width="stretch"):
            if key and (st.session_state.ai_calls >= 30 or time.monotonic()-st.session_state.last_ai_call < 3):
                st.warning("Подождите несколько секунд между запросами. Максимум — 30 запросов за сеанс.")
            else:
                with st.spinner("Проверяем доступность модели…"):
                    st.session_state.last_diagnostics = probe_connection(key, model)
                    remember_model(st.session_state.last_diagnostics)
                if key:
                    st.session_state.ai_calls += 1
                    st.session_state.last_ai_call = time.monotonic()
                st.rerun()
        diagnostics = st.session_state.get("last_diagnostics")
        if diagnostics:
            (st.success if diagnostics.get("ok") else st.warning)(diagnostics.get("message", diagnostics.get("diagnostic_code", "")))
            if diagnostics.get("hint"): st.write(diagnostics["hint"])
            st.caption(f"Код: {diagnostics.get('diagnostic_code', '—')} · Запрос: {diagnostics.get('request_id', '—')}")
            if diagnostics.get("validation_detail"):
                st.caption(f"Проверка ответа: {diagnostics['validation_detail']}")
        elif not key:
            st.info("В этой установке API-ключ пока не настроен. Расчёты и справка по базе доступны.")
        st.caption("Для владельца сайта: Streamlit Cloud → Manage app → Settings → Secrets. Задайте GEMINI_API_KEY и GEMINI_MODEL, сохраните и повторите проверку.")
        st.caption("Ключ хранится только в Secrets. Не публикуйте его в репозитории и не включайте в скриншоты.")
        if st.session_state.get("model_notice"):
            st.info(st.session_state.model_notice)
    st.caption("При запросе к Gemini параметры проекта и вопрос передаются Google. Условия обработки зависят от тарифа API. Загруженный документ передаётся только после отдельного выбора ниже.")
    quick = st.selectbox("Начать с вопроса", ["Что исправить в проекте в первую очередь?", "Что означает ТЭП и как считать озеленение?", "Почему требуется уточнить сейсмичность?", "Какая ширина коридора нужна в моём проекте?", "Как рассчитывается число машино-мест?"])
    if st.button("Разобрать выбранный вопрос", type="primary"):
        send_question(quick)
        st.rerun()
    st.divider()
    for message in st.session_state.messages:
        with st.chat_message("user"): st.write(message["question"])
        with st.chat_message("assistant"): show_answer(message["answer"])
    include_document = False
    uploaded_doc = st.session_state.get("document")
    if uploaded_doc and uploaded_doc.get("ok"):
        include_document = st.checkbox("Приложить извлечённый текст документа к следующему вопросу", help="Текст будет отправлен Google при нажатии кнопки отправки. Не прикладывайте личные или закрытые данные.")
        st.caption("Прочитан текст документа; геометрия чертежа и изображения не анализируются.")
    question = st.chat_input("Например: что нужно исправить на генплане?", max_chars=1500)
    if question:
        send_question(question, uploaded_doc["text"] if include_document else "")
        st.rerun()

elif page == "База норм":
    from knowledge import knowledge_stats, search_knowledge
    page_title("База норм РК", "Ищите по теме, проверяйте область применения и открывайте первоисточник перед проектным решением.")
    stats = knowledge_stats()
    a, b, c, d = st.columns(4)
    a.metric("Карточек", stats["total_cards"])
    b.metric("Документов", stats["documents"])
    c.metric("Карточек правил", stats["rule_cards"])
    d.metric("Проверка источников", str(stats["checked_on"])[5:])
    a, b = st.columns([.7, .3])
    query = a.text_input("Найти норму или тему", placeholder="Например: коридор, лестница, озеленение")
    kind_label = b.selectbox("Тип материала", ["Все материалы", "Численные правила", "Справочные материалы", "Критерии задания"])
    kinds = {"Все материалы": None, "Численные правила": "rule", "Справочные материалы": "metadata", "Критерии задания": "educational"}
    verified_only = st.checkbox("Только карточки, сверенные с источником", value=False)
    found = search_knowledge(query, kind=kinds[kind_label], verified_only=verified_only, limit=50)
    st.caption(f"Найдено: {len(found)}. База содержит выбранные выдержки и пояснения, а не полный корпус строительных норм.")
    if not found:
        st.info("По этому запросу карточек нет. Попробуйте более короткое слово или уберите фильтр.")
    for card in found:
        with st.expander(card["title"], expanded=bool(query) and len(found) <= 4):
            st.write(card["text"])
            st.caption("Область применения: " + card.get("scope", "Сверьте по документу"))
            st.markdown(f'<span class="source-chip">{escape(card.get("clause", "Критерий задания"))}</span><span class="source-chip">{"Сверено с источником" if card.get("verified") else "Нормативный статус не подтверждён"}</span>', unsafe_allow_html=True)
            if card.get("url"):
                url = card["url"] + (f"#page={card['pdf_page']}" if card.get("pdf_page") else "")
                st.link_button("Открыть первоисточник", url, icon=":material/open_in_new:")
            st.caption(" · ".join(str(card.get(k, "")) for k in ("edition", "verified_on") if card.get(k)))
    with st.expander("Как устроена база"):
        st.write("Документы и карточки хранятся в SQLite. Поиск выбирает релевантные карточки для вопроса; помощник получает их вместе с рассчитанными значениями. Численные проверки выполняет Python.")
        st.caption(f"Версия: {stats['version']}. Поиск: {stats['search_mode']}. Индекс восстанавливается из версионируемого файла базы.")
        st.download_button("Скачать реестр источников", json.dumps({"version": stats["version"], "cards": cards}, ensure_ascii=False, indent=2).encode("utf8"), file_name="archinorm_sources.json", mime="application/json")

elif page == "Документы":
    page_title("Документы проекта", "Скачайте результаты проверки, откройте текст PDF и сравните версии текущего сеанса.")
    result = require_result()
    tab_export, tab_upload, tab_history = st.tabs(["Отчёт проверки", "PDF и текст", "История расчётов"])
    with tab_export:
        report = dict(result["report"])
        report["ai"] = st.session_state.get("latest_ai", report["ai"])
        report["completed_tasks"] = st.session_state.completed
        st.subheader(p.name)
        st.write("Отчёт включает исходные параметры, результаты проверок, ТЭП, задачи и источники. Если помощник отвечал, в документе указан режим его ответа.")
        a, b, c = st.columns(3)
        a.metric("Проверок", len(result["checks"]))
        b.metric("Задач", len(result["tasks"]))
        c.metric("Версия данных", signature[:6])
        if st.button("Подготовить PDF-отчёт", type="primary", icon=":material/picture_as_pdf:"):
            try:
                st.session_state.pdf_bytes = report_pdf(report)
                st.session_state.pdf_signature = signature
            except Exception:
                st.error("Не удалось подготовить PDF. Скачайте текстовый отчёт и повторите попытку. Владелец может проверить установку reportlab и наличие шрифтов assets/fonts.")
        if st.session_state.get("pdf_bytes") and st.session_state.get("pdf_signature") == signature:
            st.download_button("Скачать PDF", st.session_state.pdf_bytes, file_name="ArchiNorm_Report.pdf", mime="application/pdf", type="primary", icon=":material/download:")
        a, b, c = st.columns(3)
        a.download_button("Текстовый отчёт", report_text(report).encode("utf8"), file_name="ArchiNorm_Report.txt", mime="text/plain", width="stretch")
        b.download_button("Таблица проверок CSV", report_csv(report), file_name="ArchiNorm_Checks.csv", mime="text/csv", width="stretch")
        c.download_button("Данные отчёта JSON", json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8"), file_name="ArchiNorm_Report.json", mime="application/json", width="stretch")
        st.caption("Для продолжения работы используйте «Сохранить проект» в боковом меню. Файл отчёта JSON также можно импортировать; параметры будут проверены заново.")
    with tab_upload:
        st.subheader("Прочитать пояснительную записку")
        st.write("Загрузите PDF с текстовым слоем или TXT. Приложение покажет извлечённый текст; его можно приложить к вопросу помощнику.")
        st.caption("До 10 МБ; PDF — первые 40 страниц. Сканированные изображения, DWG и геометрия планов здесь не распознаются.")
        uploaded = st.file_uploader("Документ проекта", type=["pdf", "txt"], key=f"document_upload_{st.session_state.revision}")
        if uploaded is not None and st.button("Извлечь текст", type="primary"):
            st.session_state.document = extract_text(uploaded.getvalue(), uploaded.name)
        document = st.session_state.get("document")
        if document:
            if document.get("ok"):
                st.success(f"Текст прочитан. Страниц обработано: {document.get('processed_pages', document['pages'])}; символов: {len(document['text'])}.")
                for warning in document.get("warnings", []): st.warning(warning)
                st.text_area("Фрагмент извлечённого текста", document.get("preview", document["text"][:6000]), height=280)
                ui_button("Задать вопрос по документу", "ИИ-помощник")
                if st.button("Убрать извлечённый документ"):
                    st.session_state.pop("document", None)
                    st.rerun()
            else:
                st.warning(document.get("error", "В этом файле нет доступного текста."))
        st.caption("Загруженный файл не записывается в общую базу. Извлечённый текст хранится в вашем текущем сеансе.")
    with tab_history:
        history = st.session_state.history
        st.caption("Последние 12 рассчитанных версий в текущем сеансе. Перед закрытием вкладки сохраните проект в файл.")
        if history:
            frame = [{"Проект": r["project"]["name"], "Версия": r["input_fingerprint"], "Озеленение, %": r["tep"]["green_percent"], "Парковки": r["project"]["parking_spaces"], "Отклонений": sum(c["level"] == "fail" for c in r["checks"])} for r in history]
            st.dataframe(pd.DataFrame(frame), hide_index=True, width="stretch")
            if len(history) >= 2:
                older, newer = history[-2:]
                changed = [{"Параметр": k, "Предыдущее значение": str(older["project"].get(k, "—")), "Текущее значение": str(v)} for k, v in newer["project"].items() if older["project"].get(k) != v]
                with st.expander("Изменения между двумя последними расчётами", expanded=True):
                    st.dataframe(pd.DataFrame(changed), hide_index=True, width="stretch")
        else:
            st.info("История появится после первой проверки.")

st.markdown('<div class="footer">ArchiNorm AI 2.0 · ArchiMind · КазГАСА<br>Предварительная учебная проверка отдельных параметров. Решения по конкретному объекту требуют проверки применимых норм и проектной документации.</div>', unsafe_allow_html=True)

"""ArchiNorm AI: small, auditable educational architecture assistant."""
from __future__ import annotations

from dataclasses import replace
from html import escape
import json
import time

import pandas as pd
import streamlit as st

from ai_client import answer, read_configuration, SYSTEM_PROMPT
from engine import (Project, architecture_checks, build_report, checklist,
                    fingerprint, load_knowledge, report_text, tep, validate)

st.set_page_config(page_title="ArchiNorm AI • ArchiMind", page_icon="🏛️", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""<style>
.block-container{max-width:1220px;padding-top:2.5rem;padding-bottom:3rem}
h1,h2,h3{letter-spacing:-.025em;color:#14283e} h1{font-size:2.5rem!important}
[data-testid="stMetric"]{background:#fff;border:1px solid #e0e7ee;border-radius:14px;padding:16px 20px}
[data-testid="stMetricValue"]{font-size:1.8rem}
.an-eyebrow{font-size:.77rem;letter-spacing:.16em;font-weight:750;color:#0e867b;margin-bottom:.3rem}
.an-subtitle{font-size:1.05rem;color:#5a6b7d;max-width:920px;margin:0 0 18px}
.an-meta{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0 22px}
.an-chip{font-size:.78rem;border:1px solid #d7e5e7;border-radius:20px;padding:5px 12px;background:#eef7f5;color:#195a53}
.an-note{color:#5f7083;font-size:.87rem;line-height:1.5}
div[data-testid="stRadio"]>div[role="radiogroup"]{gap:1rem;background:white;padding:12px 18px;border-radius:14px;border:1px solid #e0e7ee}
div[data-testid="stButton"]>button{border-radius:9px;font-weight:600}
div[data-testid="stExpander"]{background:#fff;border-radius:12px}
.an-footer{color:#728191;font-size:.76rem;border-top:1px solid #dde5ed;padding-top:18px;margin-top:30px}
@media(max-width:700px){.block-container{padding-top:1.4rem} h1{font-size:2rem!important}}
</style>""", unsafe_allow_html=True)

if "project" not in st.session_state:
    st.session_state.project = Project()
    st.session_state.signature = fingerprint(st.session_state.project)
    st.session_state.ai_calls = 0

key, model = read_configuration(lambda name: st.secrets[name])
cards = load_knowledge()
p: Project = st.session_state.project


def source_label(source_id: str | None) -> str:
    card = next((c for c in cards if c["id"] == source_id), None)
    return card["title"] if card else "Учебный критерий / требуется источник"


def show_source(source_id: str):
    card = next((c for c in cards if c["id"] == source_id), None)
    if card:
        title = escape(card["title"])
        if card.get("url"):
            st.markdown(f"[{title}]({card['url']})")
            if card.get("edition"):
                st.caption(card["edition"])
        else:
            st.caption(card["title"])


def show_answer(result: dict):
    if result["mode"] == "gemini":
        st.success(f"Ответ ИИ • {result['model']}")
        st.caption("Предварительное качественное пояснение. Числа и статусы берутся из расчётного модуля; ссылки проверяются по реестру, смысл рекомендаций требует сверки.")
    else:
        st.info(f"По правилам • без ИИ. {result['reason']}.")
    st.write(result["summary"])
    for action in result["actions"]:
        st.markdown(f"- {action}")
    if result["source_ids"]:
        st.caption("Источники и учебные допущения, использованные в ответе")
        for source_id in result["source_ids"]:
            show_source(source_id)


def generate_answer(question: str) -> dict:
    # Per-session guard; the hosting owner should also set provider quotas.
    calls = st.session_state.get("ai_calls", 0)
    last = st.session_state.get("last_ai_call", 0)
    allowed_key = key if calls < 20 and time.monotonic()-last >= 3 else ""
    result = answer(question, p, st.session_state.checks, st.session_state.tep, cards, allowed_key, model)
    if allowed_key:
        st.session_state.ai_calls = calls + 1
        st.session_state.last_ai_call = time.monotonic()
    if key and not allowed_key:
        result["reason"] = "Достигнут лимит запросов сеанса или запросы отправляются слишком часто"
    return result


st.markdown('<div class="an-eyebrow">ARCHIMIND / КОНТРОЛЬНАЯ ТОЧКА 3</div>', unsafe_allow_html=True)
st.title("ArchiNorm AI")
st.markdown('<p class="an-subtitle">Параметры здания → расчёт ТЭП → понятный план исправлений. Учебный ассистент для архитектурного проекта.</p>', unsafe_allow_html=True)
mode_label = "Gemini настроен • доступность проверится при запросе" if key else "По правилам • без ИИ"
st.markdown(f'<div class="an-meta"><span class="an-chip">{escape(mode_label)}</span><span class="an-chip">МКД до 75 м</span><span class="an-chip">2 подтверждённых правила + учебные цели</span></div>', unsafe_allow_html=True)

with st.sidebar:
    st.markdown("### О прототипе")
    st.write("ArchiMind • КТ 3")
    st.caption("Модель в настройках владельца")
    st.code(model, language=None)
    st.caption("Посетителю не нужен API-ключ. При недоступности модели работает встроенный расчёт.")
    if st.button("Загрузить учебный пример", width="stretch"):
        st.session_state.clear()
        st.rerun()
    with st.expander("Системный промпт"):
        st.text(SYSTEM_PROMPT)
    with st.expander("База знаний"):
        for card in cards:
            st.markdown(f"**{card['title']}**")
            st.caption(f"{card['kind']} • {'проверено' if card['verified'] else 'не нормативный вывод'}")
            st.write(card["text"])
            if card.get("url"):
                st.markdown(f"[Открыть источник]({card['url']})")

page = st.radio("Этап проверки", ["1  Параметры", "2  ТЭП участка", "3  Чек-лист и чат", "4  Экспорт"], horizontal=True, label_visibility="collapsed")

if page == "1  Параметры":
    st.subheader("01  Исходные данные здания")
    st.caption("Область проверки: обычный многоквартирный жилой дом. Не применяется к социальному государственному жилью и другим исключениям п. 1.2 СП РК 3.02-101-2012*. Изменение любого поля сбрасывает предыдущие результаты.")
    name = st.text_input("Название проекта", value=p.name, max_chars=160)
    a, b, c = st.columns(3)
    with a:
        city = st.selectbox("Город", ["Алматы", "Астана", "Шымкент", "Другой город"], index=["Алматы", "Астана", "Шымкент", "Другой город"].index(p.city))
        site_area = st.number_input("Площадь участка, м²", 1.0, 10000000.0, p.site_area, 100.0)
        footprint = st.number_input("Пятно застройки, м²", 0.0, 10000000.0, p.footprint, 10.0)
        floor_area = st.number_input("Общая надземная площадь, м²", 1.0, 100000000.0, p.floor_area, 100.0)
    with b:
        seismicity = st.selectbox("Сейсмичность площадки — по исходным данным", [0, 6, 7, 8, 9, 10], index=[0, 6, 7, 8, 9, 10].index(p.seismicity), format_func=lambda n: "Не определена" if n == 0 else f"{n} баллов")
        apartments = st.number_input("Количество квартир", 1, 100000, p.apartments, 1)
        green_area = st.number_input("Площадь озеленения, м²", 0.0, 10000000.0, p.green_area, 10.0)
        parking_spaces = st.number_input("Запроектировано машино-мест", 0, 1000000, p.parking_spaces, 1)
    with c:
        building_height = st.number_input("Высота здания, м", 1.0, 300.0, p.building_height, 0.5)
        floor_apartments_area = st.number_input("Площадь квартир на этаже / этаже секции, м²", 1.0, 100000.0, p.floor_apartments_area, 10.0, help="Сумма площадей квартир проверяемого этажа. Не общая площадь этажа с коридорами.")
        exits = st.number_input("Эвакуационных выходов с этого этажа", 1, 20, p.exits, 1)
        corridor_width = st.number_input("Ширина общего коридора в свету, м", 0.1, 20.0, p.corridor_width, 0.1, format="%.2f")
    with st.expander("Планировка, высоты и учебные критерии", expanded=False):
        a, b, c = st.columns(3)
        with a:
            corridor_type = st.selectbox("Тип жилого здания", ["Секционный", "Коридорный"], index=["Секционный", "Коридорный"].index(p.corridor_type))
            corridor_length = st.number_input("Длина общего коридора, м", 0.0, 1000.0, p.corridor_length, 1.0)
            accessible = st.checkbox("Есть квартиры для семей с лицами с инвалидностью", value=p.accessible_apartments)
        with b:
            floor_height = st.number_input("Высота этажа, м", 1.0, 10.0, p.floor_height, 0.1)
            clear_height = st.number_input("Высота помещения в чистоте, м", 1.0, 10.0, p.clear_height, 0.1)
            stair_width = st.number_input("Ширина лестничного марша, м", 0.1, 10.0, p.stair_width, 0.1)
        with c:
            dead_end = st.number_input("Длина тупикового коридора, м", 0.0, 1000.0, p.dead_end, 1.0)
            fire_drive = st.number_input("Ширина пожарного проезда, м", 0.1, 30.0, p.fire_drive, 0.1)
            insolation = st.number_input("Введённая продолжительность инсоляции, ч", 0.0, 24.0, p.insolation_hours, 0.1)
        a, b = st.columns(2)
        with a:
            complex_plan = st.checkbox("Сложная форма здания в плане", value=p.complex_plan)
            section_length = st.number_input("Длина отсека, м", 1.0, 1000.0, p.section_length, 1.0)
        with b:
            tutorial = st.checkbox("Сравнивать также с учебными ориентирами задания", value=p.tutorial_criteria)
            st.caption("Чистая высота ≥2,7 м; марш ≥1,2 м; тупик ≤25 м; проезд ≥3,5 м. Это учебные ориентиры, не подтверждённые универсальные нормы РК.")
    new_project = replace(p, name=name, city=city, seismicity=seismicity, site_area=site_area,
                          footprint=footprint, floor_area=floor_area, apartments=apartments,
                          green_area=green_area, parking_spaces=parking_spaces, building_height=building_height,
                          floor_apartments_area=floor_apartments_area, exits=exits, corridor_width=corridor_width,
                          corridor_type=corridor_type, corridor_length=corridor_length,
                          accessible_apartments=accessible, floor_height=floor_height, clear_height=clear_height,
                          stair_width=stair_width, dead_end=dead_end, fire_drive=fire_drive,
                          insolation_hours=insolation, complex_plan=complex_plan, section_length=section_length,
                          tutorial_criteria=tutorial)
    if new_project != p:
        for k in ("checks", "tep", "steps", "explanation", "chat", "checked_signature"):
            st.session_state.pop(k, None)
        st.session_state.project = p = new_project
        st.session_state.signature = fingerprint(p)
    errors = validate(p)
    if errors:
        for error in errors:
            st.error(error)
    if st.button("Проверить архитектурные параметры", type="primary", disabled=bool(errors)):
        st.session_state.checks = architecture_checks(p, cards)
        st.session_state.checked_signature = fingerprint(p)
    if "checks" in st.session_state:
        checks = st.session_state.checks
        st.subheader("Результат предварительной проверки")
        a, b, c = st.columns(3)
        a.metric("Отклонений", sum(x.level == "fail" for x in checks))
        b.metric("Проверено без отклонений", sum(x.level == "pass" for x in checks))
        c.metric("Требует уточнения", sum(x.level == "review" for x in checks))
        rows = [{"Параметр": x.parameter, "Проект": x.actual, "Критерий": x.target,
                 "Статус": ("✅ " if x.level == "pass" else "❌ " if x.level == "fail" else "⚠️ ") + x.status,
                 "Основание": source_label(x.source_id) if x.source_id else "Учебный ориентир" if x.educational else "Нужны данные"} for x in checks]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=320)
        st.caption("Статусы относятся только к отдельному указанному критерию. Они не подтверждают соответствие здания в целом.")
        with st.expander("Пояснения и точные источники"):
            for x in checks:
                st.markdown(f"**{x.parameter}** — {x.note}")
                if x.source_id:
                    show_source(x.source_id)

elif page == "2  ТЭП участка":
    st.subheader("02  Баланс территории и парковки")
    st.caption(f"{p.name} • участок {p.site_area:g} м² • {p.apartments} квартир. Площади меняются на первом этапе.")
    st.info("25% и 30% — учебные цели задания. Нормативный процент и парковочный коэффициент для конкретного объекта требуют отдельного подтверждения.")
    a, b, c = st.columns([1, 1, 1.2])
    with a:
        target = st.number_input("Выбранная цель озеленения, %", 0.0, 100.0, p.green_target, 1.0)
    with b:
        coefficient_known = st.checkbox("Парковочный коэффициент задан", value=p.parking_coefficient is not None)
        coefficient = st.number_input("Машино-мест на квартиру", 0.01, 10.0, p.parking_coefficient or 1.0, 0.1, disabled=not coefficient_known)
    with c:
        st.caption("Коэффициент вводится для учебного сравнения. При его отсутствии приложение покажет «Требует уточнения».")
    updated = replace(p, green_target=target, parking_coefficient=coefficient if coefficient_known else None)
    if updated != p:
        st.session_state.project = p = updated
        st.session_state.signature = fingerprint(p)
        # Architectural inputs are unchanged; refresh their fingerprint while invalidating dependent outputs.
        for k in ("tep", "steps", "explanation", "chat"):
            st.session_state.pop(k, None)
        if "checks" in st.session_state:
            st.session_state.checked_signature = fingerprint(p)
    errors = validate(p)
    if errors:
        for error in errors:
            st.error(error)
    if st.button("Рассчитать и сравнить ТЭП", type="primary", disabled=bool(errors)):
        st.session_state.tep = tep(p)
    if "tep" in st.session_state:
        t = st.session_state.tep
        a, b, c, d = st.columns(4)
        a.metric("Озеленение", f"{t['green_percent']:g}%", f"{t['green_deviation']:+g} м² к цели", delta_color="normal")
        b.metric("Парковки", f"{p.parking_spaces} / {t['parking_required'] if t['parking_required'] is not None else '?'}", "мест по выбранной модели", delta_color="off")
        c.metric("Застройка участка", f"{t['coverage_percent']:g}%")
        d.metric("Отношение площадей", f"{t['floor_area_ratio']:g}", "общая / участок", delta_color="off")
        rows = []
        for scenario in t["green_scenarios"]:
            rows.append({"Показатель": f"Озеленение • цель {scenario['target_percent']:g}%", "Запроектировано": f"{p.green_area:g} м²", "Цель пользователя": f"{scenario['required_area']:g} м²", "Отклонение": f"{scenario['deviation_area']:+g} м²", "Норма РК": "Применимость не подтверждена"})
        rows.append({"Показатель": "Машино-места", "Запроектировано": str(p.parking_spaces), "Цель пользователя": str(t["parking_required"]) if t["parking_required"] is not None else "Не определена", "Отклонение": f"{t['parking_deviation']:+d}" if t["parking_deviation"] is not None else "Требует уточнения", "Норма РК": "Коэффициент требует проверки"})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=155)
        st.caption("Отклонение = запроектировано − целевое значение. Минус означает дефицит. Парковки округляются вверх.")
        with st.expander("Формулы и проверка баланса"):
            st.markdown(f"Озеленение: **{p.green_area:g} / {p.site_area:g} × 100 = {t['green_percent']:g}%**.")
            st.markdown(f"Целевая площадь: **{p.site_area:g} × {p.green_target:g}% = {t['green_required']:g} м²**.")
            if p.parking_coefficient is not None:
                st.markdown(f"Парковки: **ceil({p.apartments} × {p.parking_coefficient:g}) = {t['parking_required']}**.")
            st.write(f"Остаток после вычета застройки и озеленения: {t['unallocated_area']:g} м². Проезды, площадки и парковки в этот остаток ещё не распределены.")

elif page == "3  Чек-лист и чат":
    st.subheader("03  План исправлений")
    if "checks" not in st.session_state or "tep" not in st.session_state:
        st.info("Сначала выполните архитектурную проверку на этапе 1 и расчёт ТЭП на этапе 2.")
    else:
        if st.button("Сформировать чек-лист", type="primary"):
            st.session_state.steps = checklist(p, st.session_state.checks, st.session_state.tep)
        if "steps" in st.session_state:
            for i, step in enumerate(st.session_state.steps, 1):
                st.markdown(f"**{i:02d}. {step['title']}**")
                st.write(step["action"])
            st.caption("Чек-лист создаётся детерминированно на основе последних сохранённых результатов; ИИ может дать пояснение ниже.")
        st.divider()
        a, b = st.columns([1, 1.4])
        with a:
            st.markdown("#### Пояснить результаты")
            st.write("Получите краткий разбор приоритетов. Режим ответа будет указан явно.")
            if st.button("Объяснить результаты", width="stretch"):
                with st.spinner("Подготавливаем пояснение…"):
                    st.session_state.explanation = generate_answer("Объясни итоги проверки, ТЭП и приоритетные исправления проекта.")
        with b:
            if "explanation" in st.session_state:
                show_answer(st.session_state.explanation)
        st.divider()
        st.markdown("#### Вопрос по проекту")
        with st.form("question_form", clear_on_submit=False):
            question = st.text_area("Что хотите уточнить?", value="Сколько озеленения и парковочных мест нужно добавить в нашем учебном примере?", max_chars=1500, height=90)
            sent = st.form_submit_button("Задать вопрос")
        if sent:
            if not question.strip():
                st.warning("Введите вопрос.")
            else:
                with st.spinner("Подготавливаем ответ…"):
                    result = generate_answer(question)
                st.session_state.chat = {"question": question, "result": result}
        if "chat" in st.session_state:
            with st.chat_message("user"):
                st.write(st.session_state.chat["question"])
            with st.chat_message("assistant"):
                show_answer(st.session_state.chat["result"])

else:
    st.subheader("04  Отчёт проверки")
    if "checks" not in st.session_state or "tep" not in st.session_state:
        st.info("Для экспорта сначала выполните проверку параметров и расчёт ТЭП.")
    else:
        steps = st.session_state.get("steps") or checklist(p, st.session_state.checks, st.session_state.tep)
        ai_result = st.session_state.get("chat", {}).get("result") or st.session_state.get("explanation")
        report = build_report(p, st.session_state.checks, st.session_state.tep, steps, ai_result)
        st.success("TXT и JSON готовы к скачиванию. В отчёте сохранены параметры, результаты, ограничения и источники.")
        a, b = st.columns(2)
        with a:
            st.download_button("Скачать отчёт TXT", report_text(report).encode("utf-8-sig"), file_name="ArchiNorm_report.txt", mime="text/plain", width="stretch", type="primary")
        with b:
            st.download_button("Скачать данные JSON", json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8"), file_name="ArchiNorm_report.json", mime="application/json", width="stretch")
        st.caption(f"Версия входных данных: {fingerprint(p)}. Изменения параметров требуют повторной проверки и расчёта.")
        with st.expander("Предпросмотр текстового отчёта", expanded=True):
            st.text(report_text(report))
    st.divider()
    st.markdown("#### В разработке к КТ 4")
    st.write("Экспорт PDF внутри приложения, загрузка и автоматическое чтение чертежей, расширение проверенной нормативной базы. Эти функции в текущем прототипе не реализованы.")

st.markdown('<div class="an-footer">ArchiMind · ArchiNorm AI · учебная версия 0.1 · 27 ноября 2026<br>Проверяет отдельные параметры и помогает подготовить вопросы к проекту. Итоговое соответствие и безопасность здания не оцениваются.</div>', unsafe_allow_html=True)

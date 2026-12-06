"""Deterministic calculations. No network, secrets, or model-generated numbers."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
SCHEMA_VERSION = "2.0"
EPS = 1e-8


@dataclass(frozen=True)
class Project:
    name: str = "Жилой дом в Алматы — учебный пример"
    city: str = "Алматы"
    seismicity: int = 9
    site_area: float = 2400.0
    footprint: float = 720.0
    floor_area: float = 3600.0
    apartments: int = 40
    green_area: float = 480.0
    parking_spaces: int = 24
    green_target: float = 25.0
    parking_coefficient: float | None = 1.0
    building_height: float = 15.0
    clear_height: float = 2.7
    floor_height: float = 3.0
    floor_apartments_area: float = 600.0
    exits: int = 1
    corridor_type: str = "Секционный"
    corridor_length: float = 28.0
    corridor_width: float = 1.1
    accessible_apartments: bool = False
    stair_width: float = 1.1
    dead_end: float = 28.0
    fire_drive: float = 3.5
    insolation_hours: float = 2.0
    complex_plan: bool = True
    section_length: float = 65.0
    tutorial_criteria: bool = False
    floors: int | None = None
    evacuation_height: float | None = None
    through_passage_width: float | None = None
    through_passage_height: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Check:
    id: str
    parameter: str
    actual: str
    target: str
    deviation: str
    level: str
    status: str
    note: str
    source_id: str | None = None
    educational: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate(p: Project) -> list[str]:
    errors = []
    if not isinstance(p.name, str) or not p.name.strip() or len(p.name) > 160:
        errors.append("Название проекта должно содержать от 1 до 160 символов.")
    if not isinstance(p.city, str) or not p.city.strip() or len(p.city) > 100:
        errors.append("Название города должно содержать от 1 до 100 символов.")
    for key in ("accessible_apartments", "complex_plan", "tutorial_criteria"):
        if not isinstance(getattr(p, key), bool):
            errors.append(f"Поле {key}: требуется логическое значение.")
    nonnegative = ("footprint", "floor_area", "green_area", "parking_spaces",
                   "floor_apartments_area", "corridor_length", "dead_end", "insolation_hours")
    positive = ("site_area", "building_height", "clear_height", "floor_height",
                "corridor_width", "stair_width", "fire_drive", "section_length", "apartments", "exits")
    for key in nonnegative + positive + ("green_target",):
        value = getattr(p, key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            errors.append(f"Поле {key}: требуется конечное число.")
        elif value < 0 or (key in positive and value <= 0):
            errors.append(f"Поле {key}: недопустимое нулевое или отрицательное значение.")
    if errors:
        return errors
    for key in ("apartments", "parking_spaces", "exits", "seismicity"):
        if not isinstance(getattr(p, key), int) or isinstance(getattr(p, key), bool):
            errors.append(f"Поле {key}: требуется целое число.")
    if p.seismicity not in (0, 6, 7, 8, 9, 10):
        errors.append("Сейсмичность: выберите 6–10 баллов или «не определена».")
    if not 0 <= p.green_target <= 100:
        errors.append("Цель озеленения должна находиться в диапазоне 0–100%.")
    if p.parking_coefficient is not None:
        coefficient = p.parking_coefficient
        if isinstance(coefficient, bool) or not isinstance(coefficient, (int, float)) or not math.isfinite(coefficient) or coefficient <= 0 or coefficient > 10:
            errors.append("Коэффициент парковок должен быть больше 0 и не больше 10, либо не задан.")
    if p.footprint + p.green_area > p.site_area + EPS:
        errors.append("Сумма пятна застройки и озеленения превышает площадь участка; введите непересекающиеся площади.")
    if p.floor_area < p.footprint - EPS:
        errors.append("Общая надземная площадь не может быть меньше пятна застройки в принятой модели.")
    if p.floor_apartments_area > p.floor_area + EPS:
        errors.append("Сумма площадей квартир на проверяемом этаже не может превышать общую площадь здания.")
    if p.clear_height > p.floor_height + EPS:
        errors.append("Высота помещения в чистоте не может превышать высоту этажа.")
    if p.insolation_hours > 24:
        errors.append("Продолжительность инсоляции не может превышать 24 часа в сутки.")
    if p.corridor_type not in ("Секционный", "Коридорный"):
        errors.append("Неизвестный тип жилого здания.")
    if p.floors is not None and (isinstance(p.floors, bool) or not isinstance(p.floors, int) or not 1 <= p.floors <= 100):
        errors.append("Этажность: целое число от 1 до 100 либо значение не задано.")
    for key in ("evacuation_height", "through_passage_width", "through_passage_height"):
        value = getattr(p, key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0 or value > 100):
            errors.append(f"Поле {key}: положительный размер в метрах не более 100 либо значение не задано.")
    return errors


def fingerprint(p: Project) -> str:
    return sha256(json.dumps(p.to_dict(), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def load_knowledge() -> list[dict[str, Any]]:
    try:
        raw = json.loads((BASE_DIR / "knowledge_base.json").read_text(encoding="utf-8"))
        return raw.get("cards", [])
    except (OSError, ValueError, TypeError):
        return []


def retrieve(query: str, cards: list[dict] | None = None, limit: int = 4) -> list[dict]:
    """Catalogue FTS5 retrieval or transparent lexical ranking of supplied cards."""
    from knowledge import rank_cards, search_knowledge
    if cards is None or cards == load_knowledge():
        indexed = search_knowledge(query, limit=limit)
        return indexed if indexed else rank_cards(query, load_knowledge(), limit)
    return rank_cards(query, cards, limit)


def _verified(card_id: str, cards: list[dict]) -> bool:
    return any(c.get("id") == card_id and c.get("verified") is True and c.get("kind") == "rule" for c in cards)


def _check(id_: str, title: str, actual: float, threshold: float, unit: str,
           at_least: bool, note: str, source: str | None = None,
           educational: bool = False) -> Check:
    passed = actual >= threshold - EPS if at_least else actual <= threshold + EPS
    delta = actual - threshold
    prefix = "≥" if at_least else "≤"
    status = ("Соответствует учебному критерию" if passed else "Отклонение от учебного критерия") if educational else ("Соответствует проверенному критерию" if passed else "Нарушение проверенного критерия")
    return Check(id_, title, f"{actual:g} {unit}", f"{prefix} {threshold:g} {unit}",
                 f"{delta:+g} {unit}", "pass" if passed else "fail", status, note, source, educational)


def architecture_checks(p: Project, cards: list[dict] | None = None) -> list[Check]:
    if validate(p):
        raise ValueError("Сначала исправьте исходные параметры проекта.")
    cards = load_knowledge() if cards is None else cards
    checks: list[Check] = []
    # Applicability is deliberately narrow: residential apartment building <= 75 m.
    in_scope = p.building_height <= 75
    if in_scope and p.corridor_type == "Секционный" and _verified("residential_exits", cards) and p.floor_apartments_area > 500:
        checks.append(_check("exits", "Эвакуационные выходы", p.exits, 2, "шт.", True,
            f"Сумма площадей квартир этажа / этажа секции — {p.floor_apartments_area:g} м² (>500). Проверяется только число выходов, без проверки их независимости и геометрии.", "residential_exits"))
    else:
        checks.append(Check("exits", "Эвакуационные выходы", f"{p.exits} шт.", "По условиям применения", "—", "review", "Требует уточнения",
            ("При коридорном типе отдельно применяется п. 4.2.26; автоматическая проверка выходов ограничена секционным типом." if p.corridor_type != "Секционный" else "При площади квартир ≤500 м² нельзя автоматически подтвердить достаточность одного выхода. Нужны отметка этажа, аварийные выходы и план эвакуации.") if in_scope else "Высота более 75 м выходит за область встроенной проверки.", "residential_exits" if _verified("residential_exits", cards) else None))
    if in_scope and _verified("residential_corridors", cards):
        minimum = 1.2 if p.corridor_type == "Секционный" else (1.4 if p.corridor_length <= 40 else 1.6)
        if p.accessible_apartments:
            minimum = max(minimum, 1.8)
        checks.append(_check("corridor", "Ширина общего коридора", p.corridor_width, minimum, "м", True,
            f"Тип здания: {p.corridor_type.lower()}; длина коридора {p.corridor_length:g} м. Учитывается только ширина в свету; эвакуационная схема требует отдельной проверки.", "residential_corridors"))
    else:
        checks.append(Check("corridor", "Ширина общего коридора", f"{p.corridor_width:g} м", "Нужен подтверждённый пункт", "—", "review", "Требует уточнения", "Нет применимого подтверждённого правила для выбранного объекта."))

    stairs_applicable = in_scope and (p.corridor_type == "Коридорный" or (p.floors is not None and p.floors >= 2))
    if stairs_applicable and _verified("residential_stairs", cards):
        checks.append(_check("stair", "Ширина лестничного марша", p.stair_width,
            1.05 if p.corridor_type == "Секционный" else 1.2, "м", True,
            "Проверяется только марш к жилым этажам и ширина между ограждениями. Уклон, площадки, число ступеней и схема эвакуации требуют отдельной проверки.", "residential_stairs"))
    else:
        checks.append(Check("stair", "Ширина лестничного марша", f"{p.stair_width:g} м", "По типу лестницы и этажности", "—", "review", "Требует уточнения",
            "Укажите этажность секционного дома и убедитесь, что это марш к жилым этажам. При высоте здания более 75 м встроенное правило не применяется.", "residential_stairs" if _verified("residential_stairs", cards) else None))

    optional_dimensions = (
        ("evacuation_height", "Высота пути эвакуации", p.evacuation_height, 2.0, "residential_egress_height",
         "Свободная высота измеряется с учётом спринклеров и оборудования; это не высота жилого помещения.",
         "Введите свободную высоту пути эвакуации с учётом оборудования."),
        ("through_width", "Ширина сквозного проезда", p.through_passage_width, 3.5, "residential_passage",
         "Проверен только габарит сквозного проезда в здании, а не наружного пожарного проезда. Необходимость и расположение проездов проверяются отдельно.",
         "Если в проекте есть сквозной проезд в здании, введите его ширину. Наличие и необходимость проезда требуют проверки по плану."),
        ("through_height", "Высота сквозного проезда", p.through_passage_height, 4.25, "residential_passage",
         "Проверен свободный габарит по высоте сквозного проезда в здании. Положение и доступ техники требуют проверки по плану.",
         "Если предусмотрен сквозной проезд в здании, введите его свободную высоту."),
    )
    for check_id, label, value, minimum, source, note, missing in optional_dimensions:
        if in_scope and value is not None and _verified(source, cards):
            checks.append(_check(check_id, label, value, minimum, "м", True, note, source))
        else:
            explanation = missing if value is None else "Нет применимого подтверждённого правила: проверьте область применения и источник."
            checks.append(Check(check_id, label, "Не задано" if value is None else f"{value:g} м",
                "По условиям применения", "—", "review", "Требует уточнения", explanation,
                source if _verified(source, cards) else None))

    if p.tutorial_criteria:
        checks.extend([
            _check("clear_height", "Высота помещения в чистоте", p.clear_height, 2.7, "м", True,
                   "Учебная цель 2,7 м из задания, не подтверждённый универсальный минимум СП. Высота этажа и высота помещения — разные величины.", educational=True),
            _check("dead_end", "Длина тупикового коридора", p.dead_end, 25, "м", False,
                   "25 м — учебный ориентир из задания. Номер пункта и применимость не подтверждены.", educational=True),
            _check("fire_drive", "Ширина пожарного проезда", p.fire_drive, 3.5, "м", True,
                   "3,5 м — учебный ориентир из задания. Полная пожарная проверка требует актуального документа, высоты здания, схемы проезда и доступа техники.", educational=True),
        ])
    else:
        checks.extend([
            Check("clear_height", "Высота жилого помещения", f"{p.clear_height:g} м", "По классу жилья и условиям", "—", "review", "Требует уточнения",
                "Нужны класс жилья, назначение помещения и применимые примечания. Универсальный минимум 2,7 м не используется.", "residential_height_classes"),
            Check("dead_end", "Длина тупикового коридора", f"{p.dead_end:g} м", "По пожарным условиям", "—", "review", "Требует уточнения",
                "Нужны класс функциональной пожарной опасности, огнестойкость и схема путей эвакуации; один общий лимит 25 м не применяется.", "fire_reference"),
            Check("fire_drive", "Наружный пожарный проезд", f"{p.fire_drive:g} м", "По схеме пожарного доступа", "—", "review", "Требует уточнения",
                "Этот размер нельзя оценивать по пункту о сквозном проезде в здании. Нужны высота здания, расположение проезда и условия доступа техники.", "fire_reference"),
        ])
    checks.append(Check("seismic", "Сейсмичность площадки", "Не определена" if p.seismicity == 0 else f"{p.seismicity} баллов", "По изысканиям и картам", "—", "review", "Требует уточнения",
        f"Город {p.city} не задаёт балльность автоматически. Значение введено пользователем; нужны координаты, грунты и материалы микрозонирования. Отсек {p.section_length:g} м и сложная форма не оцениваются универсальным лимитом 60 м.", "seismic_scope" if p.city == "Алматы" else None))
    checks.append(Check("insolation", "Инсоляция", f"{p.insolation_hours:g} ч", "По расчёту и условиям", "—", "review", "Требует уточнения",
        "Нельзя подтвердить соответствие только по числу часов: нужны ориентация, период расчёта, тип помещений и действующая методика."))
    return checks


def tep(p: Project) -> dict[str, Any]:
    errors = validate(p)
    if errors:
        raise ValueError(" ".join(errors))
    green_percent = 100 * p.green_area / p.site_area
    targets = sorted(set((25.0, 30.0, p.green_target)))
    green_scenarios = [{"target_percent": t, "required_area": round(p.site_area*t/100, 2),
                        "deviation_area": round(p.green_area-p.site_area*t/100, 2)} for t in targets]
    required = None if p.parking_coefficient is None else int((Decimal(p.apartments)*Decimal(str(p.parking_coefficient))).to_integral_value(rounding=ROUND_CEILING))
    selected_area = p.site_area * p.green_target / 100
    return {"green_percent": round(green_percent, 4), "green_required": round(selected_area, 2),
            "green_deviation": round(p.green_area - selected_area, 2), "green_scenarios": green_scenarios,
            "parking_required": required,
            "parking_deviation": None if required is None else p.parking_spaces-required,
            "coverage_percent": round(100*p.footprint/p.site_area, 4),
            "floor_area_ratio": round(p.floor_area/p.site_area, 4),
            "unallocated_area": round(p.site_area-p.footprint-p.green_area, 2),
            "basis": "Цели пользователя для учебного сценария; нормативные коэффициенты СП РК не подтверждены."}


def checklist(p: Project, checks: list[Check], numbers: dict) -> list[dict[str, str]]:
    steps = []
    for c in checks:
        if c.level == "fail":
            steps.append({"priority": "01 • исправить", "title": c.parameter,
                          "action": f"На соответствующем плане проверьте значение {c.actual}; целевой критерий {c.target}. {'Это учебное допущение; согласуйте критерий с преподавателем.' if c.educational else 'Сверьте применимость указанного пункта и переработайте решение.'}",
                          "source_id": c.source_id or ""})
    if numbers["green_deviation"] < -EPS:
        steps.append({"priority": "02 • генплан", "title": "Добавить озеленение",
                      "action": f"Для выбранной учебной цели {p.green_target:g}% добавьте {-numbers['green_deviation']:g} м². Пересчитайте баланс территории и проверьте, что площади не пересекаются.", "source_id": ""})
    if numbers["parking_required"] is None:
        steps.append({"priority": "02 • генплан", "title": "Уточнить парковочный коэффициент",
                      "action": "Найдите применимый коэффициент и условия для вашего объекта; без него требуемое количество мест не рассчитывается.", "source_id": ""})
    elif numbers["parking_deviation"] < 0:
        steps.append({"priority": "02 • генплан", "title": "Согласовать парковки",
                      "action": f"По выбранному учебному коэффициенту {p.parking_coefficient:g} нужно {numbers['parking_required']} мест; не хватает {-numbers['parking_deviation']}. Нанесите места на генплан и отдельно проверьте размеры и подъезды.", "source_id": ""})
    for c in checks:
        if c.level == "review":
            steps.append({"priority": "03 • уточнить", "title": c.parameter, "action": c.note, "source_id": c.source_id or ""})
    if not steps:
        steps.append({"priority": "03 • проверить", "title": "Сверить исходники", "action": "Проверенные параметры не имеют выявленных отклонений. Остальные требования к проекту этим прототипом не проверяются.", "source_id": ""})
    return steps


def build_report(p: Project, checks: list[Check], numbers: dict, steps: list[dict], ai_result: dict | None = None) -> dict:
    from knowledge import knowledge_stats
    return {"app": "ArchiNorm AI", "schema_version": SCHEMA_VERSION,
            "input_fingerprint": fingerprint(p), "project": p.to_dict(),
            "scope": "Учебная предварительная проверка отдельных параметров. Не заключение о безопасности или соответствии всего проекта.",
            "checks": [c.to_dict() for c in checks], "tep": numbers, "checklist": steps,
            "ai": ai_result or {"mode": "rules", "text": "ИИ не вызывался"},
            "sources": load_knowledge(), "knowledge": knowledge_stats()}


def report_text(report: dict) -> str:
    p = report["project"]
    lines = ["ARCHINORM AI — ОТЧЁТ УЧЕБНОЙ ПРОВЕРКИ", p["name"], f"Идентификатор входных данных: {report['input_fingerprint']}", report["scope"], "", "АРХИТЕКТУРНЫЕ ПРОВЕРКИ"]
    for c in report["checks"]:
        lines += [f"{c['parameter']}: {c['status']}", f"  Факт: {c['actual']}; критерий: {c['target']}; разница: {c['deviation']}", f"  {c['note']}"]
        if c["source_id"]:
            card = next((s for s in report["sources"] if s["id"] == c["source_id"]), None)
            if card:
                page = f"#page={card['pdf_page']}" if card.get("pdf_page") else ""
                lines.append(f"  Источник: {card['title']}; {card.get('clause', '')}; {card.get('page', '')} — {card.get('url', '')}{page}")
    t = report["tep"]
    lines += ["", "ТЭП", t["basis"], f"Озеленение: {t['green_percent']:g}%; цель {p['green_target']:g}%; разница {t['green_deviation']:+g} м².", f"Парковки: {p['parking_spaces']}; требуется по коэффициенту: {t['parking_required'] if t['parking_required'] is not None else 'не определено'}.", "", "ЧЕК-ЛИСТ"]
    lines += [f"{i}. {s['title']}: {s['action']}" for i, s in enumerate(report["checklist"], 1)]
    lines += ["", "ПОЯСНЕНИЕ", f"Режим: {report['ai'].get('mode', 'rules')}", report["ai"].get("text", "")]
    return "\n".join(lines)

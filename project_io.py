"""Portable projects. Only validated input fields are loaded; reports are recomputed."""
from __future__ import annotations
from dataclasses import fields
from datetime import datetime, timezone
import json
from engine import Project, validate

FORMAT = "archinorm-project"
VERSION = 2
MAX_BYTES = 1024 * 1024


def dump_project(project: Project, completed: list[str] | None = None) -> bytes:
    errors = validate(project)
    if errors:
        raise ValueError(" ".join(errors))
    return json.dumps({"format": FORMAT, "version": VERSION,
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "project": project.to_dict(), "completed_tasks": completed or []},
        ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def load_project(data: bytes) -> tuple[Project, list[str]]:
    if len(data) > MAX_BYTES:
        raise ValueError("Файл проекта слишком большой. Максимум — 1 МБ.")
    try:
        raw = json.loads(data.decode("utf-8-sig"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("Не удалось прочитать JSON. Загрузите файл проекта, сохранённый в ArchiNorm AI.") from None
    if not isinstance(raw, dict) or not isinstance(raw.get("project"), dict):
        raise ValueError("В файле отсутствуют параметры проекта.")
    if raw.get("format") not in (FORMAT, None):
        raise ValueError("Это файл другого приложения.")
    if raw.get("format") == FORMAT and raw.get("version") != VERSION:
        raise ValueError("Версия файла проекта не поддерживается.")
    if raw.get("format") is None and raw.get("app") != "ArchiNorm AI":
        raise ValueError("В файле нет подписи ArchiNorm AI.")
    allowed = {f.name for f in fields(Project)}
    source = raw["project"]
    if any(k not in allowed for k in source):
        raise ValueError("В файле есть неизвестные поля. Сохраните проект в текущей версии приложения.")
    defaults = Project().to_dict()
    for key, value in source.items():
        default = defaults[key]
        if isinstance(default, str) and not isinstance(value, str):
            raise ValueError("Текстовые поля проекта имеют неверный формат.")
        if isinstance(default, bool) and not isinstance(value, bool):
            raise ValueError("Логические поля проекта имеют неверный формат.")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) > 1e9:
            raise ValueError("Числовой параметр превышает поддерживаемый предел 1 000 000 000.")
        if isinstance(value, (dict, list)):
            raise ValueError("Параметры проекта должны быть простыми значениями.")
    if not isinstance(source.get("city", defaults["city"]), str) or len(source.get("city", defaults["city"])) > 80:
        raise ValueError("Некорректное название города.")
    try:
        project = Project(**source)
        errors = validate(project)
    except (TypeError, AttributeError, OverflowError, ValueError):
        raise ValueError("В проекте найдены данные неверного типа.") from None
    if errors:
        raise ValueError(" ".join(errors))
    completed = raw.get("completed_tasks", [])
    if not isinstance(completed, list) or len(completed) > 100 or any(not isinstance(x, str) or len(x) > 200 for x in completed):
        raise ValueError("Некорректный список выполненных задач.")
    return project, completed

"""Server-side Gemini adapter with deterministic fallback and injected tests."""
from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
from typing import Any, Callable

from engine import Project, Check, retrieve

SYSTEM_PROMPT = (Path(__file__).parent / "system_prompt.txt").read_text(encoding="utf-8")
DEFAULT_MODEL = "gemini-2.5-flash"
RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "actions": {"type": "ARRAY", "items": {"type": "STRING"}},
        "source_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["summary", "actions", "source_ids"],
}


def read_configuration(secret_reader: Callable[[str], Any] | None = None) -> tuple[str, str]:
    """No printing, logging, or caching of credentials. Missing Secrets is normal."""
    def read(name: str) -> str:
        if secret_reader is not None:
            try:
                value = secret_reader(name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            except Exception:
                pass
        return os.getenv(name, "").strip()
    key = read("GEMINI_API_KEY") or read("GOOGLE_API_KEY")
    if key.startswith(("YOUR_", "ВСТАВЬТЕ", "PASTE_")):
        key = ""
    return key, read("GEMINI_MODEL") or DEFAULT_MODEL


def fallback_answer(question: str, p: Project, checks: list[Check], numbers: dict,
                    cards: list[dict], reason: str = "API не подключён") -> dict:
    q = question.lower()
    selected = retrieve(question, cards)
    lines = []
    if any(term in q for term in ("озелен", "теп", "исправ", "чек", "итог", "объяс")):
        lines.append(f"Озеленение составляет {numbers['green_percent']:g}% участка. При выбранной учебной цели {p.green_target:g}% разница равна {numbers['green_deviation']:+g} м².")
    if any(term in q for term in ("парков", "машино", "теп", "исправ", "чек", "итог", "объяс")):
        if numbers["parking_required"] is None:
            lines.append("Количество парковочных мест не рассчитано: коэффициент не задан.")
        else:
            lines.append(f"По введённому учебному коэффициенту {p.parking_coefficient:g} требуется {numbers['parking_required']} машино-мест; запроектировано {p.parking_spaces}.")
    if not lines and selected:
        lines = [card["text"] for card in selected[:2]]
    if not lines:
        lines = ["Для этого вопроса нет подходящей карточки в небольшой базе прототипа. Уточните раздел проекта и приложите применимый нормативный источник команде разработчиков."]
    actions = []
    for check in checks:
        if check.level == "fail" and len(actions) < 3:
            actions.append(f"{check.parameter}: {check.actual}; критерий {check.target}. {'Учебное допущение — согласовать с преподавателем.' if check.educational else 'Сверить применимость указанного пункта.'}")
    return {"mode": "rules", "reason": reason, "model": None,
            "summary": " ".join(lines), "actions": actions,
            "source_ids": [card["id"] for card in selected[:2]],
            "text": " ".join(lines) + ("\n" + "\n".join(f"• {a}" for a in actions) if actions else "")}


def _generate(key: str, model: str, payload: dict) -> str:
    # Imported only when needed so the fallback works even if the optional SDK is missing.
    from google import genai
    from google.genai import types
    with genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=20000, retry_options=types.HttpRetryOptions(attempts=1))) as client:
        response = client.models.generate_content(
            model=model,
            contents=json.dumps(payload, ensure_ascii=False),
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=RESPONSE_SCHEMA,
                max_output_tokens=1800,
            ),
        )
        return response.text or ""


def _validate_payload(raw: str, permitted_ids: set[str]) -> dict:
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str) or not data["summary"].strip():
        raise ValueError("Empty response")
    if len(data["summary"]) > 1800:
        raise ValueError("Oversized summary")
    for key in ("actions", "source_ids"):
        if not isinstance(data.get(key), list) or not all(isinstance(x, str) for x in data[key]):
            raise ValueError("Invalid response schema")
    if len(data["actions"]) > 8 or any(len(x) > 700 for x in data["actions"]):
        raise ValueError("Oversized actions")
    if not set(data["source_ids"]).issubset(permitted_ids):
        raise ValueError("Unknown citation")
    body = data["summary"] + " ".join(data["actions"])
    # Only the app, never the model, renders actual legal references and source links.
    if re.search(r"https?://|СП\s*РК|СН\s*РК|п\.\s*\d|пункт\w*\s+\d", body, re.I):
        raise ValueError("Uncontrolled citation")
    if re.search(r"(полностью|всем)\s+(соответствует|нормам)|гарантиру\w+\s+(безопасность|соответствие)", body, re.I):
        raise ValueError("Overbroad conclusion")
    if re.search(r"безопас\w*|утверд\w*|одобр\w*|можно\s+строить|соответству\w*\s+(всем|норм)|разреш\w*|допуска\w*|допустим\w*", body, re.I):
        raise ValueError("Approval or safety conclusion")
    # The model is confined to qualitative guidance. All numerical facts and statuses
    # are rendered from the deterministic engine, never from generated prose.
    if re.search(r"\d|минимальн\w*|максимальн\w*|не\s+менее|не\s+более|\bметр\w*\b|\bсантиметр\w*\b|\bпроцент\w*\b|\bбалл\w*\b", body, re.I):
        raise ValueError("Generated numerical or prescriptive statement")
    data["source_ids"] = list(dict.fromkeys(data["source_ids"]))
    return data


def answer(question: str, p: Project, checks: list[Check], numbers: dict,
           cards: list[dict], key: str = "", model: str = DEFAULT_MODEL,
           generator: Callable[[str, str, dict], str] | None = None) -> dict:
    if not key:
        return fallback_answer(question, p, checks, numbers, cards)
    if not question.strip() or len(question) > 1500:
        return fallback_answer(question[:1500], p, checks, numbers, cards, "Вопрос должен содержать от 1 до 1500 символов")
    selected = retrieve(question, cards)
    # Include references attached to numerical findings, even when lexical terms differ.
    required = {c.source_id for c in checks if c.source_id}
    selected = selected + [c for c in cards if c["id"] in required and c not in selected]
    payload = {"question": question, "project": p.to_dict(),
               "deterministic_checks": [c.to_dict() for c in checks], "tep": numbers,
               "retrieved_cards": selected[:8]}
    permitted = {c["id"] for c in payload["retrieved_cards"]}
    try:
        data = _validate_payload((generator or _generate)(key, model, payload), permitted)
        return {**data, "mode": "gemini", "reason": "Ответ модели получен; качественное пояснение требует сверки", "model": model,
                "text": data["summary"] + ("\n" + "\n".join(f"• {a}" for a in data["actions"]) if data["actions"] else "")}
    except Exception:
        # Do not expose raw API exceptions: they may include request URLs or credentials.
        return fallback_answer(question, p, checks, numbers, cards,
                               "ИИ временно недоступен или ответ не прошёл проверку; расчёты сохранены")

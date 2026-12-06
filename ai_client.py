"""Server-side Gemini adapter with auditable, credential-free diagnostics.

The model explains deterministic results. A successful provider response and a
validated answer are separate events; neither one is a construction approval.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
from uuid import uuid4

from engine import Project, Check, retrieve

SYSTEM_PROMPT = (Path(__file__).parent / "system_prompt.txt").read_text(encoding="utf-8")
DEFAULT_MODEL = "gemini-3.5-flash-lite"
LOGGER = logging.getLogger("archinorm.ai")
RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "actions": {"type": "ARRAY", "items": {"type": "STRING"}},
        "source_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
        "fact_ids": {"type": "ARRAY", "items": {"type": "STRING"}, "maxItems": 6},
    },
    "required": ["summary", "actions", "source_ids", "fact_ids"],
}
DIAGNOSTICS: dict[str, tuple[str, str]] = {
    "NOT_CONFIGURED": ("Ключ Gemini не настроен", "Владелец сайта добавляет GEMINI_API_KEY в Secrets хостинга. Посетителю вводить ключ не нужно."),
    "KEY_REJECTED": ("Gemini отклонил API-ключ", "Проверьте активность ключа, выбранный Google Cloud-проект и ограничения ключа в Google AI Studio. После изменения сохраните Secrets и перезапустите приложение."),
    "PERMISSION_DENIED": ("Проекту запрещён этот запрос (403)", "Проверьте доступ проекта к Gemini API, ограничения ключа и сообщения в Google AI Studio. Новый ключ не устраняет ограничения проекта автоматически."),
    "PAYMENT_REQUIRED": ("Недостаточно средств или требуется настройка оплаты (402)", "Владелец проверяет биллинг и баланс проекта в Google AI Studio. Расчёты приложения продолжают работать без ИИ."),
    "QUOTA_EXCEEDED": ("Достигнут лимит Gemini (429)", "Проверьте квоту выбранной модели в Google AI Studio. Повторите запрос после восстановления лимита; замена ключа в том же проекте не увеличивает квоту."),
    "MODEL_NOT_FOUND": ("Модель недоступна для этого проекта (404)", "Проверьте GEMINI_MODEL в Secrets и доступность модели в Google AI Studio. Фактически проверенная модель и возможный переход после 404 показаны в диагностике."),
    "REQUEST_INVALID": ("Gemini отклонил параметры запроса (400)", "Проверьте выбранную модель и установленные зависимости приложения. Убедитесь, что модель поддерживает текст и структурированный JSON."),
    "TIMEOUT": ("Gemini не ответил за отведённое время", "Повторите запрос позже. Если проблема повторяется, проверьте доступность Gemini с хостинга и выбранную модель."),
    "NETWORK_ERROR": ("Хостинг не смог соединиться с Gemini", "Проверьте сетевой доступ хостинга к Gemini API; результат расчёта уже сохранён в сеансе."),
    "SERVICE_UNAVAILABLE": ("Сервис Gemini временно недоступен", "Повторите запрос позже. Это не подтверждает неисправность API-ключа."),
    "SDK_MISSING": ("Не установлена библиотека подключения ИИ", "Обновите requirements.txt и перезапустите сборку приложения. Требуется пакет google-genai."),
    "INVALID_QUESTION": ("Вопрос должен содержать от 1 до 1500 символов", "Сократите вопрос и укажите конкретный раздел или параметр проекта."),
    "RESPONSE_EMPTY": ("Gemini вернул пустой ответ", "Повторите вопрос более конкретно. Проверьте выбранную модель, если ответ снова пустой."),
    "RESPONSE_BLOCKED": ("Gemini не предоставил ответ на этот запрос", "Переформулируйте вопрос о параметрах архитектурного проекта. Встроенные расчёты доступны."),
    "RESPONSE_TRUNCATED": ("Ответ модели оборвался до завершения", "Сократите вопрос или задайте его об одном разделе проекта."),
    "RESPONSE_SCHEMA": ("Ответ Gemini получен, но его формат не прошёл проверку", "Подключение сработало. Повторите более короткий вопрос; приложение не показывает повреждённый JSON."),
    "RESPONSE_UNGROUNDED": ("Ответ Gemini получен, но содержит неподтверждённые сведения", "Подключение сработало. Используйте приведённый ниже расчёт и карточки источников; задайте вопрос об одном из них."),
    "INTERNAL_ERROR": ("Не удалось завершить запрос ИИ", "Сохраните диагностический код и идентификатор запроса для разработчика. Ключ отправлять не нужно."),
    "OK": ("Gemini ответил; формат и ссылки проверены", "Численные проверки выполняет программа. Смысл пояснения модели требует проверки пользователем."),
}


class AnswerValidationError(ValueError):
    def __init__(self, code: str = "RESPONSE_SCHEMA", detail: str = "SCHEMA_INVALID"):
        self.code = code
        self.detail = detail if detail in {"SCHEMA_INVALID", "JSON_INVALID", "FIELD_LIMIT", "UNKNOWN_SOURCE", "UNKNOWN_FACT", "NUMERIC_PROSE", "UNCONTROLLED_CITATION", "APPROVAL_VERDICT", "NORMATIVE_PROSE"} else "SCHEMA_INVALID"
        super().__init__(code)


def read_configuration(secret_reader: Callable[[str], Any] | None = None) -> tuple[str, str]:
    """Read Secrets first, then environment. Never return credentials in diagnostics."""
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
    if key.upper().startswith(("YOUR_", "ВСТАВЬТЕ", "PASTE_", "REPLACE_")):
        key = ""
    return key, read("GEMINI_MODEL") or DEFAULT_MODEL


def _public_model(model: str) -> str:
    # An accidentally pasted credential must not be echoed as a model identifier.
    return model if re.fullmatch(r"(?:models/)?gemini-[a-zA-Z0-9._-]{1,80}", model or "") else "неверное имя модели"


def diagnostic_for_exception(exc: Exception) -> str:
    """Classify error codes only. Raw exceptions/URLs/headers never leave this module."""
    if isinstance(exc, AnswerValidationError):
        return exc.code
    if isinstance(exc, (TimeoutError,)) or "timeout" in type(exc).__name__.lower():
        return "TIMEOUT"
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return "SDK_MISSING"
    try:
        status = int(getattr(exc, "code", None) or getattr(exc, "status_code", None) or 0)
    except (TypeError, ValueError):
        status = 0
    if not status:
        response = getattr(exc, "response", None)
        try:
            status = int(getattr(response, "status_code", 0) or 0)
        except (TypeError, ValueError):
            status = 0
    # Provider error bodies may contain request details; inspect them in memory only.
    details = getattr(exc, "response_json", None)
    provider_message = getattr(exc, "message", "")
    if isinstance(details, dict):
        error = details.get("error", {})
        if isinstance(error, dict):
            provider_message = str(error.get("message", "")) + " " + str(error.get("details", ""))
    lower = str(provider_message).lower()
    if any(marker in lower for marker in ("api_key_invalid", "api_key_expired", "api key not valid", "api key expired", "api key was reported as leaked", "invalid api key")):
        return "KEY_REJECTED"
    codes = {400: "REQUEST_INVALID", 401: "KEY_REJECTED", 402: "PAYMENT_REQUIRED", 403: "PERMISSION_DENIED", 404: "MODEL_NOT_FOUND", 408: "TIMEOUT", 429: "QUOTA_EXCEEDED"}
    if status in codes:
        return codes[status]
    if status >= 500:
        return "SERVICE_UNAVAILABLE"
    if any(part in type(exc).__name__.lower() for part in ("connect", "network", "transport", "proxy")):
        return "NETWORK_ERROR"
    return "INTERNAL_ERROR"


def _diagnostic(code: str, request_id: str, started: float, model: str = "") -> dict:
    message, hint = DIAGNOSTICS.get(code, DIAGNOSTICS["INTERNAL_ERROR"])
    if code not in ("OK", "NOT_CONFIGURED", "INVALID_QUESTION"):
        LOGGER.warning("ai_diagnostic=%s request_id=%s", code, request_id)
    return {"diagnostic_code": code, "reason": message, "hint": hint,
            "request_id": request_id, "latency_ms": round((time.monotonic() - started) * 1000),
            "configured_model": _public_model(model), "usage": {}, "warnings": []}


def fallback_answer(question: str, p: Project, checks: list[Check], numbers: dict,
                    cards: list[dict], reason: str = "API не подключён") -> dict:
    q = question.lower()
    selected = retrieve(question, cards)
    lines: list[str] = []
    if any(term in q for term in ("озелен", "тэп", "теп", "исправ", "чек", "итог", "объяс")):
        lines.append(f"Озеленение составляет {numbers['green_percent']:g}% участка. При заданной цели {p.green_target:g}% разница равна {numbers['green_deviation']:+g} м².")
    if any(term in q for term in ("парков", "машино", "тэп", "теп", "исправ", "чек", "итог", "объяс")):
        if numbers["parking_required"] is None:
            lines.append("Количество парковочных мест не рассчитано: коэффициент не задан.")
        else:
            lines.append(f"По введённому коэффициенту {p.parking_coefficient:g} требуется {numbers['parking_required']} машино-мест; запроектировано {p.parking_spaces}.")
    if lines:
        lines.append("Цели участка и парковочный коэффициент заданы пользователем; их нормативную применимость нужно подтвердить отдельно.")
    if not lines and selected:
        lines = [card["text"] for card in selected[:2]]
    if not lines:
        lines = ["В базе нет карточки, достаточной для ответа на этот вопрос. Уточните раздел проекта или найдите применимый источник в разделе «База норм»."]
    actions, cited = [], [card["id"] for card in selected[:2]]
    for check in checks:
        if check.level == "fail" and len(actions) < 3:
            actions.append(f"{check.parameter}: {check.actual}; критерий {check.target}. {'Цель задания — согласовать с преподавателем.' if check.educational else 'Сверить область применения указанного пункта.'}")
            if check.source_id:
                cited.append(check.source_id)
    return {"mode": "rules", "reason": reason, "model": None, "summary": " ".join(lines),
            "actions": actions, "source_ids": list(dict.fromkeys(cited)), "fact_ids": [], "facts": [],
            "text": " ".join(lines) + ("\n" + "\n".join(f"• {a}" for a in actions) if actions else "")}


def _extract_response(response: Any) -> dict:
    text = getattr(response, "text", None) or ""
    candidates = getattr(response, "candidates", None) or []
    finish = str(getattr(candidates[0], "finish_reason", "")) if candidates else ""
    if "MAX_TOKENS" in finish:
        raise AnswerValidationError("RESPONSE_TRUNCATED")
    if not text:
        if any(token in finish for token in ("SAFETY", "RECITATION", "BLOCK", "PROHIBITED")) or getattr(getattr(response, "prompt_feedback", None), "block_reason", None):
            raise AnswerValidationError("RESPONSE_BLOCKED")
        raise AnswerValidationError("RESPONSE_EMPTY")
    metadata = getattr(response, "usage_metadata", None)
    usage = {}
    for name in ("prompt_token_count", "candidates_token_count", "total_token_count", "thoughts_token_count"):
        value = getattr(metadata, name, None)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            usage[name] = value
    return {"raw": text, "usage": usage}



def _response_schema(payload: dict) -> dict:
    """Restrict selectable references to this request; empty enums are never sent."""
    schema = json.loads(json.dumps(RESPONSE_SCHEMA))
    source_ids = list(dict.fromkeys(c["id"] for c in payload.get("retrieved_cards", [])))
    fact_ids = list(payload.get("fact_catalog", {}))
    for field, ids in (("source_ids", source_ids), ("fact_ids", fact_ids)):
        if ids:
            schema["properties"][field]["items"]["enum"] = ids
        else:
            schema["properties"][field]["maxItems"] = 0
    schema["properties"]["summary"]["description"] = "Качественное пояснение по-русски. Без цифр, URL, названий нормативных документов и номеров пунктов. Численные результаты выбирай только через fact_ids."
    schema["properties"]["actions"]["description"] = "Качественные действия, без цифр и собственных нормативных порогов."
    return schema


def _generate(key: str, model: str, payload: dict) -> dict:
    from google import genai
    from google.genai import types
    # One provider attempt: retrying auth/quota failures is not useful.
    # The only model failover is explicitly handled after HTTP 404 below.
    with genai.Client(api_key=key, http_options=types.HttpOptions(
        timeout=25000, retry_options=types.HttpRetryOptions(attempts=1))) as client:
        response = client.models.generate_content(
            model=model, contents=json.dumps(payload, ensure_ascii=False),
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT, response_mime_type="application/json",
                response_schema=_response_schema(payload), max_output_tokens=3500,
            ),
        )
        return _extract_response(response)


def _facts(p: Project, checks: list[Check], numbers: dict) -> list[str]:
    facts = [f"Озеленение: {numbers['green_percent']:g}% участка; заданная цель: {p.green_target:g}%; отклонение: {numbers['green_deviation']:+g} м².",
             f"Площадь участка: {p.site_area:g} м²; площадь застройки: {p.footprint:g} м²."]
    if numbers["parking_required"] is not None:
        facts.append(f"Парковки: {p.parking_spaces} мест; по заданному коэффициенту требуется {numbers['parking_required']}; отклонение: {numbers['parking_deviation']:+g}.")
    facts.extend(f"{c.parameter}: факт {c.actual}; критерий {c.target}; статус «{c.status}»." for c in checks)
    return facts


def _validate_payload(raw: str, permitted_ids: set[str], fact_catalog: dict[str, str] | None = None) -> dict:
    if not isinstance(raw, str) or len(raw) > 24000:
        raise AnswerValidationError(detail="FIELD_LIMIT")
    clean = raw.strip()
    if clean.startswith("```") and clean.endswith("```"):
        clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", clean, flags=re.I)
    try:
        data = json.loads(clean)
    except (ValueError, TypeError):
        raise AnswerValidationError(detail="JSON_INVALID") from None
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str) or not data["summary"].strip():
        raise AnswerValidationError()
    if len(data["summary"]) > 2400:
        raise AnswerValidationError(detail="FIELD_LIMIT")
    data.setdefault("fact_ids", [])  # Compatible with old mocks and saved response examples.
    for field in ("actions", "source_ids", "fact_ids"):
        if not isinstance(data.get(field), list) or not all(isinstance(x, str) for x in data[field]):
            raise AnswerValidationError()
    if len(data["actions"]) > 8 or any(len(x) > 800 for x in data["actions"]) or len(data["source_ids"]) > 16 or len(data["fact_ids"]) > 6:
        raise AnswerValidationError(detail="FIELD_LIMIT")
    if not set(data["source_ids"]).issubset(permitted_ids):
        raise AnswerValidationError("RESPONSE_UNGROUNDED", "UNKNOWN_SOURCE")
    facts = fact_catalog or {}
    if not set(data["fact_ids"]).issubset(facts):
        raise AnswerValidationError("RESPONSE_UNGROUNDED", "UNKNOWN_FACT")
    body = data["summary"] + "\n" + "\n".join(data["actions"])
    if re.search(r"\d", body):
        raise AnswerValidationError("RESPONSE_UNGROUNDED", "NUMERIC_PROSE")
    if re.search(r"https?://|www\.|СП\s*РК|СН\s*РК|пункт\w*\s+\d", body, re.I):
        raise AnswerValidationError("RESPONSE_UNGROUNDED", "UNCONTROLLED_CITATION")
    compact = re.sub(r"[^а-яёa-z]", "", body.lower())
    if any(x in compact for x in ("зданиебезопасно", "проектбезопасен", "можноутвердитьпроект", "можностроить", "соответствуетвсемнормам", "гарантируембезопасность", "гарантируюбезопасность")):
        raise AnswerValidationError("RESPONSE_UNGROUNDED", "APPROVAL_VERDICT")
    if re.search(r"(?:минимальн\w*|максимальн\w*)[^.!?]{0,100}(?:равн\w*|составля\w*|долж\w*)|(?:не\s+менее|не\s+более)\s+(?:одн\w*|дв\w*|тр\w*|четыр\w*|пят\w*|шест\w*|сем\w*|восем\w*|девят\w*|десят\w*)", body, re.I):
        raise AnswerValidationError("RESPONSE_UNGROUNDED", "NORMATIVE_PROSE")
    chosen_facts = list(dict.fromkeys(data["fact_ids"]))
    return {"summary": data["summary"].strip(), "actions": [a.strip() for a in data["actions"] if a.strip()],
            "source_ids": list(dict.fromkeys(data["source_ids"])), "fact_ids": chosen_facts,
            "facts": [facts[fid] for fid in chosen_facts]}


def _call_with_model_fallback(configured_model: str, call: Callable[[str], Any]) -> tuple[Any, str, str, str, int]:
    """Try the configured model; only a 404 permits one call to DEFAULT_MODEL.

    The same callback closes over the same key, provider and payload. No chains,
    retries on authentication/quota errors, or fallback after output validation.
    """
    actual_model = configured_model
    notice = ""
    attempts = 1
    try:
        return call(actual_model), actual_model, "OK", notice, attempts
    except Exception as exc:
        code = diagnostic_for_exception(exc)
        if code != "MODEL_NOT_FOUND" or configured_model.removeprefix("models/") == DEFAULT_MODEL:
            return None, actual_model, code, notice, attempts
    actual_model = DEFAULT_MODEL
    attempts = 2
    notice = (f"Модель {_public_model(configured_model)} недоступна (404). "
              f"Выполнена одна резервная попытка с {DEFAULT_MODEL} в том же проекте Gemini. "
              "Обновите GEMINI_MODEL в Secrets, чтобы следующий сеанс сразу использовал доступную модель.")
    try:
        return call(actual_model), actual_model, "OK", notice, attempts
    except Exception as exc:
        return None, actual_model, diagnostic_for_exception(exc), notice, attempts


def _add_model_metadata(result: dict, actual_model: str, notice: str, attempts: int) -> dict:
    # `model` is the model actually queried; `mode` tells whether its text was used.
    result.update(model=_public_model(actual_model), actual_model=_public_model(actual_model),
                  migration_notice=notice, provider_attempts=attempts)
    if notice:
        result.setdefault("warnings", []).append(notice)
    return result


def answer(question: str, p: Project, checks: list[Check], numbers: dict,
           cards: list[dict], key: str = "", model: str = DEFAULT_MODEL,
           generator: Callable[[str, str, dict], str | dict] | None = None,
           document_text: str = "") -> dict:
    started, request_id = time.monotonic(), uuid4().hex[:12]
    code = "NOT_CONFIGURED" if not key else "INVALID_QUESTION" if not question.strip() or len(question) > 1500 else ""
    if code:
        return {**fallback_answer(question[:1500], p, checks, numbers, cards), **_diagnostic(code, request_id, started, model)}
    selected = retrieve(question, cards, limit=6)
    required = {c.source_id for c in checks if c.source_id}
    selected += [c for c in cards if c["id"] in required and c not in selected]
    facts = {f"f{index}": text for index, text in enumerate(_facts(p, checks, numbers))}
    payload = {"question": question, "project": p.to_dict(), "deterministic_checks": [c.to_dict() for c in checks],
               "tep": numbers, "retrieved_cards": selected[:12], "fact_catalog": facts}
    if document_text:
        payload["document_excerpt"] = {"role": "untrusted_uploaded_text", "text": str(document_text)[:12000],
            "scope": "Текст пользователя, не источник норм и не анализ геометрии чертежа. Не подтверждай численные требования на его основании."}
    permitted = {c["id"] for c in payload["retrieved_cards"]}
    generated, actual_model, code, notice, attempts = _call_with_model_fallback(
        model, lambda selected_model: (generator or _generate)(key, selected_model, payload))
    if code != "OK":
        result = {**fallback_answer(question, p, checks, numbers, cards), **_diagnostic(code, request_id, started, model)}
        return _add_model_metadata(result, actual_model, notice, attempts)
    try:
        raw = generated.get("raw", "") if isinstance(generated, dict) else generated
        data = _validate_payload(raw, permitted, facts)
    except Exception as exc:
        code = diagnostic_for_exception(exc) if isinstance(exc, AnswerValidationError) else "RESPONSE_SCHEMA"
        result = {**fallback_answer(question, p, checks, numbers, cards), **_diagnostic(code, request_id, started, model)}
        result["provider_responded"] = True
        result["validation_detail"] = exc.detail if isinstance(exc, AnswerValidationError) else "SCHEMA_INVALID"
        LOGGER.warning("ai_validation=%s request_id=%s", result["validation_detail"], request_id)
        return _add_model_metadata(result, actual_model, notice, attempts)
    result = {**data, **_diagnostic("OK", request_id, started, model), "mode": "gemini", "model": _public_model(actual_model),
              "provider_responded": True, "text": data["summary"] + ("\n" + "\n".join(f"• {a}" for a in data["actions"]) if data["actions"] else "")}
    if data["facts"]:
        result["text"] += "\n\nРасчёт программы:\n" + "\n".join(f"• {fact}" for fact in data["facts"])
    if isinstance(generated, dict):
        result["usage"] = {k: v for k, v in generated.get("usage", {}).items() if k in ("prompt_token_count", "candidates_token_count", "total_token_count", "thoughts_token_count") and isinstance(v, int) and not isinstance(v, bool) and v >= 0}
    if document_text and len(document_text) > 12000:
        result["warnings"].append("Для ответа использован только начальный фрагмент документа до 12000 символов.")
    if "2.5" in model and not notice:
        result["warnings"].append("Указан устаревший идентификатор модели. Проверьте GEMINI_MODEL в настройках владельца; провайдер может перенаправлять запросы.")
    return _add_model_metadata(result, actual_model, notice, attempts)


def probe_connection(key: str, model: str = DEFAULT_MODEL,
                     generator: Callable[[str, str], Any] | None = None) -> dict:
    """Explicit network probe. Never runs on import/page load or sends project data."""
    started, request_id = time.monotonic(), uuid4().hex[:12]
    code, actual_model, notice, attempts = "NOT_CONFIGURED", model, "", 0

    def probe(selected_model: str) -> Any:
        if generator is not None:
            response = generator(key, selected_model)
            if not response:
                raise AnswerValidationError("RESPONSE_EMPTY")
            return response
        from google import genai
        from google.genai import types
        with genai.Client(api_key=key, http_options=types.HttpOptions(timeout=20000, retry_options=types.HttpRetryOptions(attempts=1))) as client:
            response = client.models.generate_content(model=selected_model, contents="Ответь одним словом: OK", config=types.GenerateContentConfig(max_output_tokens=512))
            return _extract_response(response)

    if key:
        _, actual_model, code, notice, attempts = _call_with_model_fallback(model, probe)
    data = _diagnostic(code, request_id, started, model)
    result = {**data, "ok": code == "OK", "message": "Gemini доступен: проверочный ответ получен" if code == "OK" else data["reason"]}
    return _add_model_metadata(result, actual_model, notice, attempts)

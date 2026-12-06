import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ai_client import DEFAULT_MODEL, answer, probe_connection, _extract_response, _validate_payload, _facts, _response_schema, AnswerValidationError
from engine import Project, architecture_checks, tep, load_knowledge


class FakeProviderError(Exception):
    def __init__(self, code, message="SECRET_MUST_NEVER_LEAK"):
        self.code, self.message = code, message
        super().__init__(message)


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.p = Project()
        self.cards = load_knowledge()
        self.checks = architecture_checks(self.p, self.cards)
        self.tep = tep(self.p)

    def run_answer(self, generator, **kwargs):
        return answer("Объясни озеленение", self.p, self.checks, self.tep, self.cards,
                      key="SECRET_TEST_KEY", generator=generator, **kwargs)

    def test_http_failure_is_classified_without_secret(self):
        for http, code in [(401, "KEY_REJECTED"), (402, "PAYMENT_REQUIRED"), (403, "PERMISSION_DENIED"), (404, "MODEL_NOT_FOUND"), (429, "QUOTA_EXCEEDED"), (503, "SERVICE_UNAVAILABLE")]:
            def fail(*args):
                raise FakeProviderError(http)
            with self.subTest(http=http):
                result = self.run_answer(fail)
                self.assertEqual(result["diagnostic_code"], code)
                self.assertEqual(result["mode"], "rules")
                self.assertNotIn("SECRET", json.dumps(result))

    def test_received_but_malformed_answer_is_not_reported_as_connection_failure(self):
        result = self.run_answer(lambda *args: "not-json")
        self.assertTrue(result["provider_responded"])
        self.assertEqual(result["diagnostic_code"], "RESPONSE_SCHEMA")
        self.assertEqual(result["mode"], "rules")

    def test_safe_qualitative_explanation_is_accepted(self):
        raw = json.dumps({"summary": "Для проверки безопасности нужны дополнительные исходные данные.", "actions": ["Уточните минимальные требования к участку по применимому документу."], "source_ids": ["green_tutorial"]})
        result = self.run_answer(lambda *args: raw)
        self.assertEqual(result["mode"], "gemini")
        self.assertEqual(result["facts"], [])

    def test_invented_threshold_and_citation_are_rejected(self):
        for summary, ids in [("Ширина должна быть 0,2 м.", []), ("Проверьте проект.", ["invented"]), ("Можноутвердитьпроект.", [])]:
            raw = json.dumps({"summary": summary, "actions": [], "source_ids": ids})
            result = self.run_answer(lambda *args: raw)
            self.assertEqual(result["diagnostic_code"], "RESPONSE_UNGROUNDED")
            self.assertNotIn(summary, result["summary"])

    def test_document_is_bounded_and_marked_untrusted(self):
        captured = {}
        def generate(key, model, payload):
            captured.update(payload)
            return json.dumps({"summary": "Уточните исходные параметры по тексту документа.", "actions": [], "source_ids": []})
        result = self.run_answer(generate, document_text="x" * 20000)
        self.assertEqual(len(captured["document_excerpt"]["text"]), 12000)
        self.assertEqual(captured["document_excerpt"]["role"], "untrusted_uploaded_text")
        self.assertTrue(result["warnings"])

    def test_probe_does_not_call_provider_without_key_or_expose_response(self):
        result = probe_connection("", generator=lambda *args: self.fail("network called"))
        self.assertEqual(result["diagnostic_code"], "NOT_CONFIGURED")
        result = probe_connection("SECRET", generator=lambda *args: "SECRET_RESPONSE")
        self.assertTrue(result["ok"])
        self.assertNotIn("SECRET", json.dumps(result))

    def test_truncation_is_distinguished_from_schema(self):
        response = SimpleNamespace(text="{", candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")])
        with self.assertRaises(AnswerValidationError) as caught:
            _extract_response(response)
        self.assertEqual(caught.exception.code, "RESPONSE_TRUNCATED")

    def test_missing_model_uses_default_once_and_discloses_both_models(self):
        configured = "gemini-3.12-flash-lite"
        for is_probe in (False, True):
            with self.subTest(probe=is_probe):
                calls = []
                def generate(key, selected_model, *args):
                    calls.append((key, selected_model))
                    if selected_model == configured:
                        raise FakeProviderError(404)
                    return "OK" if is_probe else json.dumps({"summary": "Уточните исходные параметры проекта.", "actions": [], "source_ids": []})
                result = (probe_connection("SECRET_TEST_KEY", configured, generate) if is_probe
                          else self.run_answer(generate, model=configured))
                self.assertEqual(calls, [("SECRET_TEST_KEY", configured), ("SECRET_TEST_KEY", DEFAULT_MODEL)])
                self.assertEqual(result["diagnostic_code"], "OK")
                self.assertEqual(result["model"], DEFAULT_MODEL)
                self.assertEqual(result["configured_model"], configured)
                self.assertEqual(result["provider_attempts"], 2)
                self.assertIn("404", result["migration_notice"])
                self.assertIn(result["migration_notice"], result["warnings"])
                self.assertNotIn("SECRET", json.dumps(result))
                self.assertTrue(result["ok"] if is_probe else result["mode"] == "gemini")

    def test_auth_and_quota_errors_do_not_switch_models_or_repeat(self):
        configured = "gemini-3.12-flash-lite"
        for is_probe in (False, True):
            for status, expected in ((401, "KEY_REJECTED"), (403, "PERMISSION_DENIED"), (429, "QUOTA_EXCEEDED")):
                with self.subTest(probe=is_probe, status=status):
                    calls = []
                    def fail(key, selected_model, *args):
                        calls.append(selected_model)
                        raise FakeProviderError(status)
                    result = (probe_connection("SECRET_TEST_KEY", configured, fail) if is_probe
                              else self.run_answer(fail, model=configured))
                    self.assertEqual(calls, [configured])
                    self.assertEqual(result["diagnostic_code"], expected)
                    self.assertEqual(result["model"], configured)
                    self.assertEqual(result["provider_attempts"], 1)
                    self.assertFalse(result["migration_notice"])
            with self.subTest(probe=is_probe, second_attempt="quota"):
                calls = []
                def default_rejected(key, selected_model, *args):
                    calls.append(selected_model)
                    raise FakeProviderError(404 if selected_model == configured else 429)
                result = (probe_connection("SECRET_TEST_KEY", configured, default_rejected) if is_probe
                          else self.run_answer(default_rejected, model=configured))
                self.assertEqual(calls, [configured, DEFAULT_MODEL])
                self.assertEqual(result["diagnostic_code"], "QUOTA_EXCEEDED")
                self.assertEqual(result["model"], DEFAULT_MODEL)
                self.assertEqual(result["configured_model"], configured)
                self.assertEqual(result["provider_attempts"], 2)
            with self.subTest(probe=is_probe, configured_is_default=True):
                calls = []
                def default_missing(key, selected_model, *args):
                    calls.append(selected_model)
                    raise FakeProviderError(404)
                result = (probe_connection("SECRET_TEST_KEY", DEFAULT_MODEL, default_missing) if is_probe
                          else self.run_answer(default_missing, model=DEFAULT_MODEL))
                self.assertEqual(calls, [DEFAULT_MODEL])
                self.assertEqual(result["diagnostic_code"], "MODEL_NOT_FOUND")
                self.assertFalse(result["migration_notice"])

    def test_fact_ids_use_server_values_and_request_scoped_schema(self):
        captured = {}
        def generate(key, model, payload):
            captured.update(payload)
            return json.dumps({"summary": "Проверьте баланс участка.", "actions": [],
                               "source_ids": ["green_tutorial"], "fact_ids": ["f0"],
                               "facts": ["Поддельное значение: 99999"]})
        result = self.run_answer(generate)
        self.assertEqual(result["mode"], "gemini")
        self.assertEqual(result["facts"], [captured["fact_catalog"]["f0"]])
        self.assertIn("20%", result["facts"][0])
        self.assertNotIn("99999", result["text"])
        self.assertIn("Расчёт программы", result["text"])
        self.assertEqual(result["fact_ids"], ["f0"])
        schema = _response_schema(captured)
        self.assertEqual(schema["properties"]["source_ids"]["items"]["enum"], [c["id"] for c in captured["retrieved_cards"]])
        self.assertEqual(schema["properties"]["fact_ids"]["items"]["enum"], list(captured["fact_catalog"]))
        empty = _response_schema({"retrieved_cards": [], "fact_catalog": {}})
        for field in ("source_ids", "fact_ids"):
            self.assertNotIn("enum", empty["properties"][field]["items"])
            self.assertEqual(empty["properties"][field]["maxItems"], 0)
        from google.genai import types
        self.assertIsNotNone(types.GenerateContentConfig(response_mime_type="application/json", response_schema=empty))

    def test_unknown_fact_and_generated_numbers_remain_rejected_with_safe_details(self):
        cases = [({"fact_ids": ["invented"]}, "UNKNOWN_FACT"),
                 ({"summary": "Добавьте 999 парковок."}, "NUMERIC_PROSE"),
                 ({"source_ids": ["not-a-source"]}, "UNKNOWN_SOURCE"),
                 ({"summary": "Можно утвердить проект."}, "APPROVAL_VERDICT")]
        for change, detail in cases:
            with self.subTest(detail=detail):
                payload = {"summary": "Проверьте исходные данные.", "actions": [], "source_ids": [], "fact_ids": []}
                payload.update(change)
                result = self.run_answer(lambda *args: json.dumps(payload))
                self.assertEqual(result["mode"], "rules")
                self.assertEqual(result["diagnostic_code"], "RESPONSE_UNGROUNDED")
                self.assertEqual(result["validation_detail"], detail)
                self.assertNotIn("SECRET", json.dumps(result))
                self.assertEqual(result["provider_attempts"], 1)

    def test_sdk_config_instantiates_without_network(self):
        from google import genai
        from google.genai import types
        config = types.HttpOptions(timeout=25000, retry_options=types.HttpRetryOptions(attempts=1))
        with genai.Client(api_key="non-live-test-key", http_options=config) as client:
            self.assertIsNotNone(client.models)


if __name__ == "__main__":
    unittest.main()

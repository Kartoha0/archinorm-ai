import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ai_client import DEFAULT_MODEL, answer, probe_connection, _extract_response, _validate_payload, _facts, AnswerValidationError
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

    def test_safe_qualitative_explanation_and_exact_facts_are_accepted(self):
        facts = _facts(self.p, self.checks, self.tep)
        raw = json.dumps({"summary": "Для проверки безопасности нужны дополнительные исходные данные. " + facts[0], "actions": ["Уточните минимальные требования к участку по применимому документу."], "source_ids": ["green_tutorial"]})
        result = self.run_answer(lambda *args: raw)
        self.assertEqual(result["mode"], "gemini")
        self.assertIn("20%", result["summary"])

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

    def test_sdk_config_instantiates_without_network(self):
        from google import genai
        from google.genai import types
        config = types.HttpOptions(timeout=25000, retry_options=types.HttpRetryOptions(attempts=1))
        with genai.Client(api_key="non-live-test-key", http_options=config) as client:
            self.assertIsNotNone(client.models)


if __name__ == "__main__":
    unittest.main()

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ai_client import answer, probe_connection, _extract_response, _validate_payload, _facts, AnswerValidationError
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

    def test_sdk_config_instantiates_without_network(self):
        from google import genai
        from google.genai import types
        config = types.HttpOptions(timeout=25000, retry_options=types.HttpRetryOptions(attempts=2, initial_delay=1, max_delay=2))
        with genai.Client(api_key="non-live-test-key", http_options=config) as client:
            self.assertIsNotNone(client.models)


if __name__ == "__main__":
    unittest.main()

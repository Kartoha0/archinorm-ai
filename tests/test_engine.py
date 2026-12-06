import json
import math
import os
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from engine import (Project, architecture_checks, build_report, checklist,
                    fingerprint, load_knowledge, report_text, retrieve, tep, validate)
from ai_client import answer, read_configuration


class CalculationTests(TestCase):
    def setUp(self):
        self.p = Project()
        self.cards = load_knowledge()

    def test_demo_calculation(self):
        t = tep(self.p)
        self.assertEqual(t["green_percent"], 20)
        self.assertEqual(t["green_required"], 600)
        self.assertEqual(t["green_deviation"], -120)
        self.assertEqual(t["parking_required"], 40)
        self.assertEqual(t["parking_deviation"], -16)
        self.assertEqual(t["green_scenarios"][1]["deviation_area"], -240)

    def test_decimal_parking_rounding(self):
        self.assertEqual(tep(replace(self.p, apartments=10, parking_coefficient=1.1))["parking_required"], 11)
        self.assertEqual(tep(replace(self.p, apartments=11, parking_coefficient=1.1))["parking_required"], 13)

    def test_missing_coefficient_is_not_assumed(self):
        t = tep(replace(self.p, parking_coefficient=None))
        self.assertIsNone(t["parking_required"])
        self.assertIsNone(t["parking_deviation"])

    def test_invalid_and_nonfinite_inputs(self):
        for change in ({"site_area": 0}, {"green_area": 2000}, {"site_area": math.nan},
                       {"clear_height": 4}, {"parking_spaces": -1}, {"parking_coefficient": math.inf}):
            with self.subTest(change=change):
                p = replace(self.p, **change)
                self.assertTrue(validate(p))
                with self.assertRaises(ValueError):
                    tep(p)

    def test_exits_boundary_and_scope(self):
        for area, layout, height, expected in [(500, "Секционный", 15, "review"), (500.01, "Секционный", 15, "fail"), (600, "Коридорный", 15, "review"), (600, "Секционный", 76, "review")]:
            with self.subTest(area=area, layout=layout, height=height):
                p = replace(self.p, floor_apartments_area=area, corridor_type=layout, building_height=height)
                self.assertEqual(architecture_checks(p)[0].level, expected)

    def test_corrected_confirmed_rules_pass(self):
        p = replace(self.p, exits=2, corridor_width=1.2)
        results = architecture_checks(p)
        self.assertEqual([x.level for x in results[:2]], ["pass", "pass"])
        self.assertTrue(all("критерию" in x.status for x in results[:2]))

    def test_corridor_conditional_boundaries(self):
        for length, width, accessible, expected in [(40, 1.4, False, "pass"), (40.01, 1.4, False, "fail"), (40.01, 1.6, False, "pass"), (20, 1.6, True, "fail"), (20, 1.8, True, "pass")]:
            with self.subTest(length=length, width=width, accessible=accessible):
                p = replace(self.p, corridor_type="Коридорный", corridor_length=length, corridor_width=width, accessible_apartments=accessible)
                self.assertEqual(architecture_checks(p)[1].level, expected)

    def test_unverified_card_never_creates_normative_pass(self):
        c = architecture_checks(self.p, cards=[])
        self.assertEqual(c[0].level, "review")
        self.assertEqual(c[1].level, "review")

    def test_educational_targets_labelled(self):
        c = architecture_checks(replace(self.p, tutorial_criteria=True))
        tutorial = [x for x in c if x.educational]
        self.assertEqual(len(tutorial), 3)
        self.assertTrue(all("учебно" in x.status for x in tutorial))
        self.assertTrue(all(x.source_id is None for x in tutorial))

    def test_checklist_has_actual_deficits(self):
        t = tep(self.p)
        steps = checklist(self.p, architecture_checks(self.p), t)
        self.assertTrue(any("120" in s["action"] for s in steps))
        self.assertTrue(any("16" in s["action"] and "парков" in s["title"].lower() for s in steps))

    def test_report_is_portable_and_fingerprinted(self):
        c = architecture_checks(self.p)
        t = tep(self.p)
        report = build_report(self.p, c, t, checklist(self.p, c, t))
        self.assertEqual(report["input_fingerprint"], fingerprint(self.p))
        self.assertIn("ТЭП", report_text(report))
        self.assertIn("Жилой дом", json.dumps(report, ensure_ascii=False))
        self.assertNotIn("GEMINI_API_KEY", report_text(report))

    def test_retrieval_is_relevant(self):
        self.assertIn("green_tutorial", [x["id"] for x in retrieve("озеленение участок")])
        self.assertEqual(retrieve("абракадабра"), [])


class AdapterTests(TestCase):
    def setUp(self):
        self.p = Project()
        self.checks = architecture_checks(self.p)
        self.numbers = tep(self.p)
        self.cards = load_knowledge()

    def run_answer(self, generator=None, key="not-a-real-key"):
        return answer("Объясни ТЭП и озеленение", self.p, self.checks, self.numbers, self.cards, key=key, generator=generator)

    def test_no_key_uses_offline_math_without_client(self):
        def forbidden(*args):
            raise AssertionError("Client should not be called")
        result = self.run_answer(forbidden, key="")
        self.assertEqual(result["mode"], "rules")
        self.assertIn("20%", result["text"])
        self.assertIn("-120", result["text"])

    def test_timeout_falls_back_without_leaking_exception(self):
        def timeout(*args):
            raise TimeoutError("SECRET_TOKEN_MUST_NOT_LEAK")
        result = self.run_answer(timeout)
        self.assertEqual(result["mode"], "rules")
        self.assertNotIn("SECRET_TOKEN", json.dumps(result))

    def test_approved_schema_and_sources(self):
        def valid(*args):
            return json.dumps({"summary": "Нужно уточнить применимость выбранной цели озеленения.", "actions": ["Сверьте баланс территории."], "source_ids": ["green_tutorial"]})
        self.assertEqual(self.run_answer(valid)["mode"], "gemini")

    def test_plausible_source_does_not_allow_unsafe_or_numeric_claims(self):
        for summary in ["Здание безопасно. Минимальная ширина пожарного проезда равна 1 метру.", "Можно утвердить проект.", "Минимальная ширина проезда равна одному метру.", "Добавьте 999 парковок."]:
            with self.subTest(summary=summary):
                raw = json.dumps({"summary": summary, "actions": [], "source_ids": ["residential_corridors"]})
                self.assertEqual(self.run_answer(lambda *a: raw)["mode"], "rules")

    def test_invented_source_or_malformed_json_falls_back(self):
        for bad in ["not json", json.dumps({"summary": "Ответ", "actions": [], "source_ids": ["invented-999"]}), json.dumps({"summary": "СП РК 999 п. 99", "actions": [], "source_ids": []})]:
            with self.subTest(bad=bad):
                self.assertEqual(self.run_answer(lambda *a: bad)["mode"], "rules")

    def test_secrets_missing_uses_environment(self):
        def missing(name):
            raise FileNotFoundError()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-env", "GEMINI_MODEL": "test-model"}):
            self.assertEqual(read_configuration(missing), ("test-env", "test-model"))

"""End-to-end state checks for the actual Streamlit app, no API key required."""
from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from streamlit.testing.v1 import AppTest
from engine import Project

APP = Path(__file__).resolve().parents[1] / "app.py"

class UIFlowTests(TestCase):
    def app(self):
        at = AppTest.from_file(str(APP), default_timeout=30).run()
        self.assertFalse(at.exception)
        return at

    def navigate(self, at, page):
        at.sidebar.radio[0].set_value(page).run()
        self.assertFalse(at.exception, str([x.value for x in at.exception]))
        return at

    def test_main_scenario_and_saved_project_changes(self):
        at = self.app()
        for page in ["Проверка норм", "ТЭП участка", "План исправлений", "База норм", "Документы", "ИИ-помощник"]:
            self.navigate(at, page)
        self.assertEqual(at.session_state.result["tep"]["green_percent"], 20)
        next(b for b in at.button if b.label == "Разобрать выбранный вопрос").click().run()
        self.assertEqual(at.session_state.messages[-1]["answer"]["mode"], "rules")
        self.navigate(at, "Параметры проекта")
        next(n for n in at.number_input if n.label == "Площадь озеленения, м²").set_value(600.0)
        next(b for b in at.button if b.label == "Сохранить и проверить").click().run()
        self.assertFalse(at.exception, str([x.value for x in at.exception]))
        self.assertEqual(at.session_state.result["tep"]["green_percent"], 25)
        self.assertEqual(at.session_state.messages, [])
        self.navigate(at, "Документы")
        next(b for b in at.button if b.label == "Подготовить PDF-отчёт").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(at.session_state.pdf_bytes.startswith(b"%PDF"))
        self.assertGreaterEqual(len(at.get("download_button")), 5)

    def test_invalid_form_keeps_last_valid_project(self):
        at = self.navigate(self.app(), "Параметры проекта")
        next(n for n in at.number_input if n.label == "Площадь озеленения, м²").set_value(2400.0)
        next(b for b in at.button if b.label == "Сохранить и проверить").click().run()
        self.assertFalse(at.exception)
        self.assertTrue(at.error)
        self.assertEqual(at.session_state.project.green_area, 480.0)

    def test_zero_remaining_site_and_imported_ranges_render(self):
        at = self.app()
        at.session_state.project = replace(Project(), footprint=2400, green_area=0)
        self.navigate(at, "ТЭП участка")
        at.session_state.project = replace(Project(), corridor_width=31.0, parking_coefficient=0.05, site_area=2400.0)
        at.session_state.revision += 1
        self.navigate(at, "Параметры проекта")

    def test_loading_example_clears_previous_document(self):
        at = self.app()
        at.session_state.document = {"ok": True, "text": "Другой проект"}
        next(b for b in at.button if b.label == "Пример с исправлениями").click().run()
        self.assertFalse(at.exception)
        self.assertNotIn("document", at.session_state)

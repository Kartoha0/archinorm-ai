import csv
from io import BytesIO, StringIO
import unittest
from pypdf import PdfReader, PdfWriter

from documents import extract_pdf, extract_text, MAX_BYTES
from engine import Project, architecture_checks, tep, checklist, build_report
from exports import report_pdf, report_csv


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p = Project()
        c, t = architecture_checks(p), tep(p)
        cls.report = build_report(p, c, t, checklist(p, c, t))
        cls.pdf = report_pdf(cls.report)

    def test_pdf_embeds_cyrillic_text_and_sources(self):
        reader = PdfReader(BytesIO(self.pdf))
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertTrue(self.pdf.startswith(b"%PDF"))
        self.assertIn("Отчёт проверки", text)
        self.assertIn("Озеленение", text)
        self.assertIn("120", text)
        self.assertIn("СП РК", text)
        self.assertIn("Встроенные правила", text)
        self.assertTrue(any(p.get("/Annots") for p in reader.pages))

    def test_csv_neutralizes_formula_in_project_name(self):
        bad = {**self.report, "project": {**self.report["project"], "name": "=WEBSERVICE(\"https://invalid.example\")"}}
        data = report_csv(bad)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(StringIO(data.decode("utf-8-sig")), delimiter=";"))
        self.assertTrue(rows[1][1].startswith("'="))

    def test_pdf_extraction_and_corrupt_or_scanned_documents(self):
        result = extract_pdf(self.pdf)
        self.assertTrue(result["ok"])
        self.assertIn("Отчёт проверки", result["text"])
        self.assertTrue(result["warnings"])
        self.assertFalse(extract_pdf(b"not a PDF")["ok"])
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        buffer = BytesIO()
        writer.write(buffer)
        self.assertFalse(extract_pdf(buffer.getvalue())["ok"])

    def test_limits_encryption_and_unsupported_extension(self):
        self.assertFalse(extract_pdf(b"x" * (MAX_BYTES + 1))["ok"])
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.encrypt("secret")
        buffer = BytesIO()
        writer.write(buffer)
        self.assertIn("паролем", extract_pdf(buffer.getvalue())["error"])
        self.assertFalse(extract_text(b"data", "bad.exe")["ok"])
        self.assertEqual(extract_text("Привет".encode(), "notes.txt")["text"], "Привет")


if __name__ == "__main__":
    unittest.main()

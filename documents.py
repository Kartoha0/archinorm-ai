"""Bounded local PDF/TXT text extraction. No uploads, OCR, or network calls."""
from __future__ import annotations

from io import BytesIO
import json
import os
import subprocess
import sys
from pathlib import Path
import re
from typing import Any

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 40
MAX_TEXT = 50000
MAX_PAGE_STREAM = 6 * 1024 * 1024


def _result(error: str = "", *, text: str = "", pages: int = 0, warnings: list[str] | None = None, processed_pages: int = 0) -> dict[str, Any]:
    return {"ok": not error, "text": text, "pages": pages, "processed_pages": processed_pages,
            "preview": text[:4000], "warnings": warnings or [], "error": error}


def _clean(text: str) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text).strip()


def _extract_pdf_local(data: bytes) -> dict[str, Any]:
    if not isinstance(data, bytes) or not data:
        return _result("Файл пустой. Выберите PDF с текстовым слоем.")
    if len(data) > MAX_BYTES:
        return _result("PDF больше 10 МБ. Уменьшите файл или загрузите отдельный раздел.")
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        return _result("Файл не похож на PDF. Проверьте формат документа.")
    try:
        from pypdf import PdfReader
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted:
            return _result("PDF защищён паролем. Загрузите незашифрованную копию, которую имеете право использовать.")
        pages = len(reader.pages)
        if pages == 0:
            return _result("В PDF нет страниц.")
        warnings = []
        if pages > MAX_PAGES:
            warnings.append(f"Обработаны только первые {MAX_PAGES} страниц из {pages}. Для остальных загрузите отдельный раздел.")
        chunks, length, processed = [], 0, 0
        for index, page in enumerate(reader.pages[:MAX_PAGES], 1):
            # Compressed streams can be much larger than the uploaded PDF itself.
            contents = page.get_contents()
            if contents is not None and len(contents.get_data()) > MAX_PAGE_STREAM:
                warnings.append(f"Страница {index} слишком сложная для текстового разбора и пропущена.")
                continue
            try:
                text = _clean(page.extract_text() or "")
            except Exception:
                warnings.append(f"Не удалось извлечь текст со страницы {index}.")
                continue
            processed += 1
            if text:
                chunk = f"[Страница {index}]\n{text}"
                remaining = MAX_TEXT - length
                chunks.append(chunk[:remaining])
                length += min(len(chunk), remaining)
                if len(chunk) > remaining or length >= MAX_TEXT:
                    warnings.append(f"Текст ограничен {MAX_TEXT} символами. Остальная часть не анализировалась.")
                    break
        text = "\n\n".join(chunks)
        if not text.strip():
            return _result("Текстовый слой не найден. Вероятно, это скан или чертёж без текста. OCR и распознавание геометрии в этой версии не реализованы.", pages=pages, warnings=warnings, processed_pages=processed)
        warnings.append("Извлечён только текст: размеры, геометрия, линии и условные обозначения чертежа автоматически не проверяются.")
        return _result(text=text[:MAX_TEXT], pages=pages, warnings=warnings, processed_pages=processed)
    except ImportError:
        return _result("Модуль чтения PDF не установлен. Владелец должен обновить зависимости приложения.")
    except Exception:
        return _result("PDF повреждён или имеет неподдерживаемую структуру. Попробуйте сохранить его заново как обычный PDF.")



def extract_pdf(data: bytes) -> dict[str, Any]:
    """Parse in a short-lived process so a difficult PDF cannot freeze the app."""
    if not isinstance(data, bytes) or not data:
        return _result("Файл пустой. Выберите PDF с текстовым слоем.")
    if len(data) > MAX_BYTES:
        return _result("PDF больше 10 МБ. Уменьшите файл или загрузите отдельный раздел.")
    if not data[:1024].lstrip().startswith(b"%PDF-"):
        return _result("Файл не похож на PDF. Проверьте формат документа.")
    try:
        run = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--extract-pdf"],
                             input=data, capture_output=True, timeout=12, check=False)
        if run.returncode != 0:
            return _result("PDF слишком сложный или повреждён. Загрузите отдельные страницы либо текстовый файл.")
        result = json.loads(run.stdout.decode("utf-8"))
        if not isinstance(result, dict) or not {"ok", "text", "pages", "preview", "warnings", "error"}.issubset(result):
            return _result("Не удалось прочитать PDF. Попробуйте пересохранить документ.")
        return result
    except subprocess.TimeoutExpired:
        return _result("Разбор PDF занял слишком много времени. Загрузите отдельные страницы или TXT.")
    except Exception:
        return _result("Не удалось запустить чтение PDF. Попробуйте текстовый файл TXT.")


def extract_text(data: bytes, filename: str = "document.pdf") -> dict[str, Any]:
    extension = Path(filename).suffix.lower()
    if extension == ".pdf":
        return extract_pdf(data)
    if extension != ".txt":
        return _result("Поддерживаются PDF и TXT. DOCX и изображения загрузите после преобразования в текстовый PDF.")
    if not isinstance(data, bytes) or not data:
        return _result("Текстовый файл пустой.")
    if len(data) > MAX_BYTES:
        return _result("Файл больше 10 МБ. Загрузите нужный фрагмент.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("cp1251")
        except UnicodeDecodeError:
            return _result("Не удалось прочитать кодировку TXT. Сохраните файл в UTF-8.")
    text = _clean(text)
    if not text:
        return _result("В файле нет текста.")
    warnings = [f"Использованы первые {MAX_TEXT} символов."] if len(text) > MAX_TEXT else []
    return _result(text=text[:MAX_TEXT], pages=1, warnings=warnings, processed_pages=1)


if __name__ == "__main__" and "--extract-pdf" in sys.argv:
    # Linux hosting: hard memory and CPU bounds apply to the parser process only.
    # No file is written; bytes enter stdin and a bounded JSON result leaves stdout.
    if os.name == "posix":
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
            resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
        except (ImportError, ValueError, OSError):
            pass
    data = sys.stdin.buffer.read(MAX_BYTES + 1)
    sys.stdout.buffer.write(json.dumps(_extract_pdf_local(data), ensure_ascii=False).encode("utf-8"))

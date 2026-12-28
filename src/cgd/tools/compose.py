"""Turns text written by the model into Word, OpenDocument, PDF and Excel files."""

import csv
import re
import subprocess
from importlib import import_module
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from cgd.domain.errors import ToolError

CONVERT_SECONDS = 50
FILTERS = {
    ".docx": "docx:MS Word 2007 XML",
    ".odt": "odt:writer8",
    ".pdf": "pdf:writer_pdf_Export",
}
COMPOSED = frozenset({*FILTERS, ".xlsx"})
# Text with such a name would be a broken file.
NOT_TEXT = frozenset(
    {
        ".doc", ".xls", ".ppt", ".pptx", ".ods", ".odp", ".epub", ".rtf", ".db", ".sqlite",
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".heic", ".mp3", ".wav", ".ogg",
        ".flac", ".mp4", ".mkv", ".mov", ".avi", ".zip", ".gz", ".tar", ".7z", ".exe",
    }
)  # fmt: skip
STYLE = "body{font-family:'Liberation Sans',sans-serif} td,th{border:1px solid #888;padding:4px}"
NUMBER = re.compile(r"-?(0|[1-9]\d*)([.,]\d+)?")


def compose(content: str, suffix: str) -> bytes:
    return _workbook(content) if suffix == ".xlsx" else _document(content, FILTERS[suffix])


def _document(markdown: str, target: str) -> bytes:
    parser: Any = import_module("markdown_it").MarkdownIt("commonmark", {"html": False})
    # Without images, because loading them could reach the internet or other files.
    body = parser.enable(["table", "strikethrough"]).disable("image").render(markdown)
    page = f"<html><head><meta charset='utf-8'><style>{STYLE}</style></head><body>{body}</body>"
    with TemporaryDirectory() as name:
        folder = Path(name)
        (folder / "text.html").write_text(page + "</html>", "utf-8")
        command = [
            "soffice", f"-env:UserInstallation={(folder / 'profile').as_uri()}", "--headless",
            "--infilter=HTML (StarWriter)", "--convert-to", target, "--outdir", name,
            str(folder / "text.html"),
        ]  # fmt: skip
        try:
            subprocess.run(command, capture_output=True, timeout=CONVERT_SECONDS, check=False)
        except FileNotFoundError as e:
            raise ToolError(
                "Für Word-, OpenDocument- und PDF-Dateien fehlt LibreOffice. Möglich ist .md."
            ) from e
        except subprocess.TimeoutExpired as e:
            raise ToolError("LibreOffice hat zu lange gebraucht.") from e
        result = folder / f"text.{target.partition(':')[0]}"
        if not result.is_file():
            raise ToolError("LibreOffice konnte das Dokument nicht erstellen.")
        return result.read_bytes()


def _workbook(text: str) -> bytes:
    openpyxl: Any = import_module("openpyxl")
    fonts: Any = import_module("openpyxl.styles")
    book = openpyxl.Workbook()
    sheet = book.active
    first = text.partition("\n")[0]
    delimiter = max(";,\t", key=first.count)
    for row in csv.reader(StringIO(text), delimiter=delimiter):
        sheet.append([_cell(value.strip()) for value in row])
    for cell in sheet[1]:
        cell.font = fonts.Font(bold=True)
    for column in sheet.columns:
        width = max(len(str(cell.value or "")) for cell in column)
        sheet.column_dimensions[column[0].column_letter].width = min(60, width + 3)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def _cell(value: str) -> str | int | float:
    if not (number := NUMBER.fullmatch(value)):
        return value
    return float(value.replace(",", ".")) if number[2] else int(value)

"""Turns one file into text or images. Runs as a program of its own inside a sandbox.

Usage: extract.py FILE SUFFIX PAGE, prints JSON. It must not import anything from `cgd`.
"""

import ast
import base64
import io
import json
import posixpath
import re
import resource
import sqlite3
import struct
import subprocess
import sys
import tarfile
import zipfile
from collections.abc import Iterable, Iterator
from email import message_from_bytes, policy
from email.message import EmailMessage
from html.parser import HTMLParser
from importlib import import_module
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

MAX_CHARS = 5_000_000
MAX_PART_BYTES = 200_000_000  # of one file inside an archive, which could be a zip bomb
MAX_MEMORY_BYTES = 6_000_000_000
MAX_PIXELS = 1_800_000  # what the model sees of an image, about 1800 tokens
MAX_PAGES = 3  # shown at once
MAX_NAMES = 500
CONVERT_SECONDS = 35
# What LibreOffice has to convert first, and into what.
OLD_FORMATS = {
    ".doc": "docx", ".dot": "docx", ".rtf": "docx", ".wps": "docx", ".xls": "xlsx",
    ".xlt": "xlsx", ".xlsb": "xlsx", ".ods": "xlsx", ".ots": "xlsx", ".ppt": "pptx",
    ".pps": "pptx", ".pot": "pptx",
}  # fmt: skip


class Unreadable(Exception):
    """The message is shown to the user."""


def extract(path: Path, suffix: str, page: int) -> dict[str, Any]:
    with path.open("rb") as file:
        head = file.read(512)
    if head.startswith(b"%PDF"):
        return _pdf(path, page)
    if page:
        if suffix not in OLD_FORMATS and _zip_kind(path, head) not in ("docx", "pptx", "odf"):
            raise Unreadable("Einzelne Seiten gibt es nur bei PDF- und Office-Dateien.")
        return _pdf(_convert(path, suffix, "pdf"), page)
    if image := _image(path):
        return image
    return {"text": "\n".join(_limited(_lines(path, suffix, head)))}


def _lines(path: Path, suffix: str, head: bytes) -> Iterable[str]:
    if suffix == ".ipynb":
        return _notebook(path)
    if suffix == ".eml":
        return _mail(path)
    if head.startswith(b"{\\rtf"):
        return _lines_of_converted(path, ".rtf")
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        if b"E\0n\0c\0r\0y\0p\0t\0e\0d\0P\0a\0c\0k\0a\0g\0e" in path.read_bytes():
            raise Unreadable("Die Datei ist mit einem Passwort geschützt.")
        if suffix not in OLD_FORMATS:
            raise Unreadable("Dieses ältere Office-Format wird nicht unterstützt.")
        return _lines_of_converted(path, suffix)
    match _zip_kind(path, head):
        case "docx" | "pptx" | "odf":
            return _document(path)
        case "xlsx":
            return _workbook(path)
        case "convert":
            return _lines_of_converted(path, suffix if suffix in OLD_FORMATS else ".ods")
        case "epub":
            return _book(path)
        case "zip":
            return _zip_names(path)
        case _:
            pass
    if head.startswith(b"SQLite format 3\0"):
        return _database(path)
    if head.startswith(b"\x93NUMPY"):
        return _array(path)
    if tarfile.is_tarfile(path):
        return _tar_names(path)
    raise Unreadable("Dieses Dateiformat enthält keinen Text und kein Bild, das ich lesen kann.")


def _limited(lines: Iterable[str]) -> Iterator[str]:
    used = 0
    for line in lines:
        used += len(line) + 1
        if used > MAX_CHARS:
            yield "[… Rest ausgelassen, die Datei ist zu lang]"
            return
        yield line


# PDF and images


def _pdf(path: Path, page: int) -> dict[str, Any]:
    pypdfium2: Any = import_module("pypdfium2")  # has no type information
    try:
        pdf = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as e:
        if "password" in str(e).lower():
            raise Unreadable("Die PDF-Datei ist mit einem Passwort geschützt.") from e
        raise Unreadable("Die PDF-Datei ist beschädigt.") from e
    total = len(pdf)
    if page > total:
        raise Unreadable(f"Die Datei hat nur {total} Seiten.")
    if not page:
        lines: list[str] = []
        scanned: list[int] = []
        for number in range(1, total + 1):
            text = str(pdf[number - 1].get_textpage().get_text_bounded()).strip()
            lines.append(f"— Seite {number} von {total} —")
            if len(text) < 20:
                scanned.append(number)
                lines.append(f"[wenig oder kein Text; als Bild ansehen mit page={number}]")
            lines += text.splitlines()
        if len(scanned) < total:
            return {"text": "\n".join(_limited(lines))}
        page = 1  # scanned as a whole
    last = min(page + MAX_PAGES - 1, total)
    images: list[str] = []
    for number in range(page, last + 1):
        width, height = pdf[number - 1].get_size()
        scale = min((MAX_PIXELS / max(width * height, 1)) ** 0.5, 8)
        images.append(_encoded(pdf[number - 1].render(scale=scale).to_pil()))
    more = f" Weiter mit page={last + 1}." if last < total else ""
    shown = f"Seite {page}" if page == last else f"Seiten {page} bis {last}"
    return {"text": f"[{shown} von {total} als Bild.{more}]", "images": images}


def _image(path: Path) -> dict[str, Any] | None:
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with Image.open(path) as image:
            kind, size = image.format, image.size
            image.draft("RGB", (2000, 2000))  # decodes large photos much faster
            shown = ImageOps.exif_transpose(image)
            return {
                "text": f"[Bild, {kind}, {size[0]} × {size[1]} Pixel]",
                "images": [_encoded(shown)],
            }
    except UnidentifiedImageError:
        return None
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        raise Unreadable("Das Bild ist beschädigt oder zu groß.") from e


def _encoded(image: Any) -> str:
    from PIL import Image

    if image.mode in ("RGBA", "LA", "PA", "P"):
        image = image.convert("RGBA")
        white = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(white, image)
    elif image.mode.startswith("I;16"):
        image = image.convert("I").point([value // 256 for value in range(65536)], "L")
    image = image.convert("RGB")
    if (factor := (MAX_PIXELS / (image.width * image.height)) ** 0.5) < 1:
        size = (max(1, int(image.width * factor)), max(1, int(image.height * factor)))
        image = image.resize(size, Image.Resampling.LANCZOS)
    data = io.BytesIO()
    image.save(data, "JPEG", quality=90)
    return base64.b64encode(data.getvalue()).decode()


# Office


def _zip_kind(path: Path, head: bytes) -> str:
    if not head.startswith(b"PK") or not zipfile.is_zipfile(path):
        return ""
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        kind = _part(archive, "mimetype")[:100].decode("ascii", "replace")
    if "word/document.xml" in names:
        return "docx"
    if "xl/workbook.xml" in names:
        return "xlsx"
    if "ppt/presentation.xml" in names:
        return "pptx"
    if "xl/workbook.bin" in names or "opendocument.spreadsheet" in kind:
        return "convert"
    if "opendocument" in kind and "content.xml" in names:
        return "odf"
    return "epub" if "epub" in kind or "META-INF/container.xml" in names else "zip"


def _part(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return b""
    if info.flag_bits & 1:
        raise Unreadable("Die Datei ist mit einem Passwort geschützt.")
    if info.file_size > MAX_PART_BYTES:
        raise Unreadable("Die Datei ist ausgepackt zu groß.")
    return archive.read(info)


def _document(path: Path) -> Iterator[str]:
    with zipfile.ZipFile(path) as archive:
        if slides := _slides(archive):
            for number, name in enumerate(slides, 1):
                yield f"— Folie {number} von {len(slides)} —"
                yield from _blocks(ElementTree.fromstring(_part(archive, name)))
            return
        for name in ("word/document.xml", "word/footnotes.xml", "content.xml"):
            if data := _part(archive, name):
                yield from _blocks(ElementTree.fromstring(data))


def _slides(archive: zipfile.ZipFile) -> list[str]:
    """In the order in which they are presented, which is not the order of the file names."""
    if not (data := _part(archive, "ppt/presentation.xml")):
        return []
    links = ElementTree.fromstring(_part(archive, "ppt/_rels/presentation.xml.rels"))
    targets = {link.get("Id"): link.get("Target", "") for link in links}
    slides: list[str] = []
    for slide in ElementTree.fromstring(data).iter():
        if _name(slide) == "sldId":
            key = next((v for k, v in slide.attrib.items() if k.endswith("}id")), "")
            slides.append(posixpath.normpath(posixpath.join("/ppt", targets.get(key, "")))[1:])
    return slides


def _name(element: ElementTree.Element) -> str:
    return element.tag.rpartition("}")[2]


def _blocks(element: ElementTree.Element) -> Iterator[str]:
    """Paragraphs, and each table row as one line. The formats use almost the same names."""
    for child in element:
        match _name(child):
            case "p" | "h":
                if text := _text(child).strip():
                    yield text
            case "tr" | "table-row":
                cells = [" ".join(_blocks(c)) for c in child if _name(c) in ("tc", "table-cell")]
                if any(cells):
                    yield " | ".join(cells)
            case "Fallback" | "tracked-changes":  # repeated or deleted text
                pass
            case _:
                yield from _blocks(child)


def _text(element: ElementTree.Element) -> str:
    in_open_document = "opendocument" in element.tag
    parts: list[str] = []

    def collect(node: ElementTree.Element) -> None:
        name = _name(node)
        if name in ("Fallback", "delText", "instrText"):
            return
        if name in ("tab", "br", "line-break"):
            parts.append("\t" if name == "tab" else " ")
        elif name == "s" and in_open_document:
            parts.append(" ")
        if node.text and (in_open_document or name == "t"):
            parts.append(node.text)
        for child in node:
            collect(child)
            if name != "p" and _name(child) == "p":
                parts.append(" ")
            if in_open_document and child.tail:
                parts.append(child.tail)

    collect(element)
    return "".join(parts)


def _workbook(path: Path) -> Iterator[str]:
    from openpyxl import load_workbook

    # Results are only stored if a spreadsheet program has calculated them.
    results = load_workbook(path.open("rb"), read_only=True, data_only=True)
    formulas = load_workbook(path.open("rb"), read_only=True)
    for sheet, source in zip(results.worksheets, formulas.worksheets, strict=True):
        yield f"— Tabelle „{sheet.title}“, Spalten durch Tabulator getrennt —"
        for part in (sheet, source):
            part.reset_dimensions()
        rows = zip(sheet.iter_rows(values_only=True), source.iter_rows(values_only=True))  # noqa: B905
        for values, originals in rows:
            cells = [
                _cell(original if value is None else value)
                for value, original in zip(values, originals)  # noqa: B905
            ]
            while cells and not cells[-1]:
                cells.pop()
            if cells:
                yield "\t".join(cells)


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    return " ".join(text.removesuffix(" 00:00:00").split())


def _lines_of_converted(path: Path, suffix: str) -> Iterable[str]:
    kind = OLD_FORMATS[suffix]
    converted = _convert(path, suffix, kind)
    return _workbook(converted) if kind == "xlsx" else _document(converted)


def _convert(path: Path, suffix: str, kind: str) -> Path:
    folder = Path("/tmp/converted")
    folder.mkdir()
    # LibreOffice partly decides by the name how to read a file.
    source = folder / f"source{suffix}"
    source.write_bytes(path.read_bytes())
    profile = f"-env:UserInstallation=file://{folder}/profile"
    command = ["soffice", profile, "--headless", "--norestore", "--convert-to", kind]
    try:
        subprocess.run(
            [*command, "--outdir", str(folder / "out"), str(source)],
            capture_output=True,
            timeout=CONVERT_SECONDS,
        )
    except FileNotFoundError as e:
        raise Unreadable("Für dieses Format muss LibreOffice installiert sein.") from e
    except subprocess.TimeoutExpired as e:
        raise Unreadable("Das Umwandeln der Datei dauert zu lange.") from e
    result = folder / "out" / f"source.{kind}"
    if not result.exists():
        raise Unreadable("LibreOffice konnte die Datei nicht öffnen.")
    return result


# Other formats


class _Html(HTMLParser):
    BLOCKS = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "title"})

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: object) -> None:
        self._hidden += tag in ("script", "style")
        if tag in self.BLOCKS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        self._hidden -= tag in ("script", "style") and self._hidden > 0

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def _html(text: str) -> list[str]:
    parser = _Html()
    parser.feed(text)
    return [line for part in "".join(parser.parts).splitlines() if (line := part.strip())]


def _book(path: Path) -> Iterator[str]:
    with zipfile.ZipFile(path) as archive:
        container = ElementTree.fromstring(_part(archive, "META-INF/container.xml"))
        name = next(
            (e.get("full-path", "") for e in container.iter() if _name(e) == "rootfile"), ""
        )
        if not (data := _part(archive, name)):
            raise Unreadable("Das E-Book ist beschädigt.")
        package = ElementTree.fromstring(data)
        files = {e.get("id"): e.get("href", "") for e in package.iter() if _name(e) == "item"}
        for entry in package.iter():
            if _name(entry) == "itemref":
                part = posixpath.join(posixpath.dirname(name), files.get(entry.get("idref"), ""))
                yield from _html(
                    _part(archive, posixpath.normpath(part)).decode("utf-8", "replace")
                )


def _mail(path: Path) -> Iterator[str]:
    mail = message_from_bytes(path.read_bytes(), EmailMessage, policy=policy.default)
    for name, label in (("From", "Von"), ("To", "An"), ("Date", "Datum"), ("Subject", "Betreff")):
        if value := mail.get(name):
            yield f"{label}: {value}"
    if names := [part.get_filename() or "ohne Namen" for part in mail.iter_attachments()]:
        yield f"Anhänge (nicht gelesen): {', '.join(names)}"
    yield ""
    if body := mail.get_body(("plain", "html")):
        text = str(body.get_content())
        yield from _html(text) if body.get_content_subtype() == "html" else text.splitlines()


def _notebook(path: Path) -> Iterator[str]:
    try:
        cells = json.loads(path.read_bytes())["cells"]
    except (ValueError, KeyError, TypeError) as e:
        raise Unreadable("Das Notebook ist beschädigt.") from e
    for number, cell in enumerate(cells, 1):
        yield f"— Zelle {number} ({cell.get('cell_type')}) —"
        yield from _joined(cell.get("source")).splitlines()
        for output in cell.get("outputs", ()):
            data = output.get("data", {})
            text = _joined(output.get("text") or data.get("text/plain"))
            if output.get("output_type") == "error":
                text = f"{output.get('ename')}: {output.get('evalue')}"
            yield from (f"> {line[:500]}" for line in text.splitlines()[:50])
            if any(kind.startswith("image/") for kind in data):
                yield "> [Bild ausgelassen]"


def _joined(text: object) -> str:
    return "".join(map(str, text)) if isinstance(text, list) else str(text or "")  # type: ignore


def _zip_names(path: Path) -> Iterator[str]:
    with zipfile.ZipFile(path) as archive:
        entries = [(i.filename, i.file_size) for i in archive.infolist()]
    return _names(entries)


def _tar_names(path: Path) -> Iterator[str]:
    with tarfile.open(path) as archive:
        entries = [(member.name, member.size) for member in archive]
    return _names(entries)


def _names(entries: list[tuple[str, int]]) -> Iterator[str]:
    yield f"Archiv mit {len(entries)} Einträgen, nur Namen und Größen:"
    for name, size in entries[:MAX_NAMES]:
        yield f"{name}  ({size} Bytes)"
    if len(entries) > MAX_NAMES:
        yield f"… und {len(entries) - MAX_NAMES} weitere"


def _database(path: Path) -> Iterator[str]:
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
        tables = connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        yield f"SQLite-Datenbank mit {len(tables)} Tabellen, je Tabelle die ersten 20 Zeilen:"
        for name, sql in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            yield f"— {name} —"
            yield " ".join((sql or "").split())
            for row in connection.execute(f"SELECT * FROM {quoted} LIMIT 20"):
                yield "\t".join(
                    f"[{len(v)} Bytes]" if isinstance(v, bytes) else _cell(v)[:200] for v in row
                )
    except sqlite3.Error as e:
        raise Unreadable("Die Datenbank ist beschädigt oder nutzt Erweiterungen.") from e


def _array(path: Path) -> Iterator[str]:
    with path.open("rb") as file:
        version = file.read(8)[6]
        size = (
            struct.unpack("<H", file.read(2)) if version == 1 else struct.unpack("<I", file.read(4))
        )
        header = ast.literal_eval(file.read(min(size[0], 100_000)).decode("latin-1"))
    yield f"NumPy-Datei: Form {header['shape']}, Datentyp {header['descr']}. Werte nicht gelesen."


def main() -> None:
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
    try:
        result = extract(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))
    except Unreadable as e:
        result = {"error": str(e)}
    except (ElementTree.ParseError, zipfile.BadZipFile, tarfile.TarError) as e:
        result = {"error": f"Die Datei ist beschädigt ({type(e).__name__})."}
    except (MemoryError, RecursionError):
        result = {"error": "Die Datei ist zu groß oder zu verschachtelt."}
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()

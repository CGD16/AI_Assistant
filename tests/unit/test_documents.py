import io
import json
import shutil
import sqlite3
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook
from PIL import Image, ImageDraw

from cgd.domain.errors import ToolError
from cgd.domain.models import Origin, ToolCall, ToolOutput
from cgd.policy.files import FileScope
from cgd.tools import documents
from cgd.tools.files import FileTools, ReadFile, SearchFiles

pytestmark = pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bubblewrap")
needs_office = pytest.mark.skipif(not shutil.which("soffice"), reason="needs LibreOffice")

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class Reader:
    def __init__(self, folder: Path):
        self.folder = folder
        self.tools = FileTools(FileScope([], folder, folder / "data"), folder / "data" / "undo")

    def output(self, name: str, **arguments: int) -> ToolOutput:
        values = ReadFile.model_validate({"path": name, **arguments})
        action = self.tools.prepare(ToolCall("read_file", {}), values)
        return self.tools.execute(action, values, lambda _: None)

    def text(self, name: str, **arguments: int) -> str:
        return self.output(name, **arguments).text

    def search(self, query: str) -> str:
        values = SearchFiles(path=".", query=query, search_in="contents")
        action = self.tools.prepare(ToolCall("search_files", {}), values)
        return self.tools.execute(action, values, lambda _: None).text


@pytest.fixture
def reader(tmp_path: Path) -> Reader:
    return Reader(tmp_path.resolve())


def pack(path: Path, parts: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)


def pdf(*pages: str) -> bytes:
    """A small PDF; an empty page has no text, like a scan."""
    objects = [b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids: list[str] = []
    for text in pages:
        lines = "".join(f"({line}) Tj 0 -20 Td " for line in text.splitlines())
        stream = f"BT /F1 14 Tf 50 700 Td {lines} ET".encode()
        objects.append(b"<< /Length %d >> stream\n%s\nendstream" % (len(stream), stream))
        kids.append(f"{len(objects) + 1} 0 R")
        objects.append(
            f"<< /Type /Page /Parent PARENT /MediaBox [0 0 595 842] /Contents {len(objects)} 0 R"
            " /Resources << /Font << /F1 1 0 R >> >> >>".encode()
        )
    number = len(objects) + 1
    objects = [o.replace(b"PARENT", b"%d 0 R" % number) for o in objects]
    objects.append(f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode())
    objects.append(b"<< /Type /Catalog /Pages %d 0 R >>" % number)
    data = b"%PDF-1.4\n"
    offsets: list[int] = []
    for i, content in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj %s endobj\n" % (i, content)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    start, count = len(data), len(objects) + 1
    data += b"xref\n0 %d\n0000000000 65535 f \n%s" % (count, table)
    data += b"trailer << /Size %d /Root %d 0 R >>\n" % (count, len(objects))
    return data + b"startxref\n%d\n%%%%EOF" % start


def word(path: Path, body: str) -> None:
    pack(
        path,
        {
            "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
            'content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-'
            'package.relationships+xml"/><Override PartName="/word/document.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
            "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            f'relationships"><Relationship Id="r1" Type="{R}/officeDocument" '
            'Target="word/document.xml"/></Relationships>',
            "word/document.xml": f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>',
        },
    )


def paragraph(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def test_pdf_text_and_pages(reader: Reader):
    (reader.folder / "a.pdf").write_bytes(
        pdf("Mietvertrag\nMiete 850 Euro im Monat", "", "Ende " * 9)
    )
    text = reader.text("a.pdf")
    assert "Mietvertrag\nMiete 850 Euro" in text and "Seite 3 von 3" in text
    assert "page=2" in text and "page=1" not in text
    shown = reader.output("a.pdf", page=2)
    assert len(shown.images) == 2 and shown.origin is Origin.PRIVATE
    assert Image.open(io.BytesIO(shown.images[0])).height > 1400
    with pytest.raises(ToolError, match="nur 3 Seiten"):
        reader.text("a.pdf", page=4)


def test_scanned_pdf_is_shown_as_images(reader: Reader):
    (reader.folder / "scan.pdf").write_bytes(pdf(*[""] * 5))
    output = reader.output("scan.pdf")
    assert len(output.images) == 3 and "page=4" in output.text
    assert len(reader.output("scan.pdf", page=4).images) == 2


@pytest.mark.parametrize(("name", "mode"), [("a.png", "RGBA"), ("a.jpg", "L"), ("a.webp", "RGB")])
def test_images_are_reduced(reader: Reader, name: str, mode: str):
    Image.new(mode, (4000, 3000)).save(reader.folder / name)
    output = reader.output(name)
    image = Image.open(io.BytesIO(output.images[0]))
    assert "4000 × 3000" in output.text and image.width * image.height <= 1_800_000


def test_unusual_images(reader: Reader):
    Image.new("I;16", (50, 50), 65535).save(reader.folder / "tief.png")
    image = Image.open(io.BytesIO(reader.output("tief.png").images[0]))
    assert image.getpixel((5, 5)) == (255, 255, 255)
    (reader.folder / "kaputt.jpg").write_bytes(b"\xff\xd8\xff\xe0\0\x10JFIF\0" + b"\0" * 50)
    with pytest.raises(ToolError):
        reader.text("kaputt.jpg")


def test_word_with_table_and_deleted_text(reader: Reader):
    cells = "".join(f"<w:tc>{paragraph(c)}</w:tc>" for c in ("Strom", "83 Euro"))
    gone = "<w:p><w:del><w:r><w:delText>geheim</w:delText></w:r></w:del></w:p>"
    body = f"{paragraph('Grüße &amp; Dank')}<w:tbl><w:tr>{cells}</w:tr></w:tbl>{gone}"
    word(reader.folder / "a.docx", body)
    assert reader.text("a.docx").splitlines()[1:] == ["Grüße & Dank", "Strom | 83 Euro"]


def test_excel_shows_results_dates_and_uncalculated_formulas(reader: Reader):
    book = Workbook()
    sheet = book.active
    assert sheet
    sheet.title = "Kosten"
    for row in (["Monat", "Betrag"], ["Januar", 12.5], [None, "=B2*2"]):
        sheet.append(row)
    book.create_sheet("Zwei").append(["x"])
    book.save(reader.folder / "a.xlsx")
    lines = reader.text("a.xlsx").splitlines()
    assert "Kosten" in lines[1] and lines[2:5] == ["Monat\tBetrag", "Januar\t12.5", "\t=B2*2"]
    assert "Zwei" in lines[5] and lines[6] == "x"


def test_slides_are_in_order_of_presentation(reader: Reader):
    def slide(text: str) -> str:
        return f'<p:sld xmlns:p="{P}" xmlns:a="{A}"><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>'

    links = "".join(f'<Relationship Id="r{i}" Target="slides/slide{i}.xml"/>' for i in (1, 2))
    ids = '<p:sldId id="256" r:id="r2"/><p:sldId id="257" r:id="r1"/>'
    pack(
        reader.folder / "a.pptx",
        {
            "ppt/presentation.xml": f'<p:presentation xmlns:p="{P}" xmlns:r="{R}"><p:sldIdLst>'
            f"{ids}</p:sldIdLst></p:presentation>",
            "ppt/_rels/presentation.xml.rels": f"<Relationships>{links}</Relationships>",
            "ppt/slides/slide1.xml": slide("Zuletzt"),
            "ppt/slides/slide2.xml": slide("Zuerst"),
        },
    )
    text = reader.text("a.pptx")
    assert text.index("Zuerst") < text.index("Folie 2") < text.index("Zuletzt")


@needs_office
@pytest.mark.parametrize("kind", ["doc", "rtf", "odt"])
def test_other_office_formats(reader: Reader, kind: str):
    source = reader.folder / "brief.docx"
    word(source, paragraph("Sehr geehrte Grüße") + paragraph("Zweiter Absatz"))
    profile = f"-env:UserInstallation=file://{reader.folder}/profile"
    command = ["soffice", profile, "--headless", "--convert-to", kind, "--outdir"]
    subprocess.run([*command, reader.folder, source], capture_output=True, check=True)
    assert "Sehr geehrte Grüße\nZweiter Absatz" in reader.text(f"brief.{kind}")
    assert len(reader.output(f"brief.{kind}", page=1).images) == 1


def test_books_mails_and_notebooks(reader: Reader):
    pack(
        reader.folder / "a.epub",
        {
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": '<c><rootfile full-path="O/b.opf"/></c>',
            "O/b.opf": '<p><item id="k" href="k.html"/><itemref idref="k"/></p>',
            "O/k.html": "<style>x{}</style><h1>Kapitel</h1><p>Es   war\neinmal</p>",
        },
    )
    assert reader.text("a.epub").splitlines()[1:] == ["Kapitel", "Es war einmal"]
    (reader.folder / "a.eml").write_text(
        "From: a@example.org\nSubject: =?utf-8?q?Gr=C3=BC=C3=9Fe?=\n"
        "Content-Type: text/html\n\n<p>Hallo</p>"
    )
    assert "Betreff: Grüße" in reader.text("a.eml") and "Hallo" in reader.text("a.eml")
    output = {"output_type": "stream", "text": ["42\n"]}
    cell = {"cell_type": "code", "source": ["print(", "42)"], "outputs": [output]}
    (reader.folder / "a.ipynb").write_text(json.dumps({"cells": [cell]}))
    assert "print(42)\n> 42" in reader.text("a.ipynb")


def test_archives_databases_and_arrays(reader: Reader):
    pack(reader.folder / "a.zip", {"ordner/x.txt": "geheim"})
    assert "ordner/x.txt  (6 Bytes)" in reader.text("a.zip")
    assert "geheim" not in reader.text("a.zip")
    with tarfile.open(reader.folder / "a.tar.gz", "w:gz") as archive:
        archive.add(reader.folder / "a.zip", "innen.zip")
    assert "innen.zip" in reader.text("a.tar.gz")
    with sqlite3.connect(reader.folder / "a.db") as db:
        db.execute("CREATE TABLE kunden (name TEXT)")
        db.execute("INSERT INTO kunden VALUES ('Orion')")
    db.close()
    assert "— kunden —" in reader.text("a.db") and "Orion" in reader.text("a.db")
    header = b"{'descr': '<f4', 'fortran_order': False, 'shape': (3, 4), }\n"
    start = b"\x93NUMPY\x01\0" + len(header).to_bytes(2, "little")
    (reader.folder / "a.npy").write_bytes(start + header + bytes(48))
    assert "(3, 4)" in reader.text("a.npy")


def test_text_in_utf16_and_damaged_or_unknown_files(reader: Reader):
    (reader.folder / "w.txt").write_text("Grüße", "utf-16")
    assert "Grüße" in reader.text("w.txt")
    (reader.folder / "a.mp3").write_bytes(b"ID3\x04" + bytes(5000))
    (reader.folder / "b.pdf").write_bytes(b"%PDF-1.4\nkaputt")
    (reader.folder / "c.docx").write_bytes(b"PK\x03\x04" + bytes(100))
    word(reader.folder / "d.docx", "<w:p>")
    for name in ("a.mp3", "b.pdf", "c.docx", "d.docx"):
        with pytest.raises(ToolError, match=name):
            reader.text(name)


def test_search_looks_into_documents(reader: Reader):
    (reader.folder / "a.pdf").write_bytes(pdf("Der Kater heisst Orion und schläft gern"))
    word(reader.folder / "b.docx", paragraph("Projekt Orion"))
    (reader.folder / "c.txt").write_text("orion")
    hits = reader.search("ORION").splitlines()
    assert hits[0].startswith("c.txt:") and {h.split(":")[0] for h in hits[1:]} == {
        "a.pdf",
        "b.docx",
    }


def test_parser_sees_only_the_file(
    reader: Reader, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
):
    (reader.folder / "nachbar.txt").write_text("geheim")
    (reader.folder / "a.zip").write_bytes(b"PK\0\0")
    program = tmp_path_factory.mktemp("p") / "extract.py"
    program.write_text(
        "import json,os,socket\nfrom pathlib import Path\nseen=[]\n"
        f"for p in ({str(reader.folder / 'nachbar.txt')!r}, {str(Path.home() / '.ssh')!r}, "
        f"{str(Path.home() / 'Documents')!r}):\n  seen.append(os.path.exists(p))\n"
        "try: socket.create_connection(('1.1.1.1', 53), 1); seen.append(True)\n"
        "except OSError: seen.append(False)\n"
        "try: Path('/input').write_text('x'); seen.append(True)\n"
        "except OSError: seen.append(False)\nprint(json.dumps({'text': str(seen)}))"
    )
    monkeypatch.setattr(documents, "PROGRAM", program)
    assert reader.text("a.zip").endswith("[False, False, False, False, False]")


def test_reading_in_parts_parses_only_once(reader: Reader, monkeypatch: pytest.MonkeyPatch):
    (reader.folder / "a.pdf").write_bytes(pdf(*["Zeile mit etwas Text\n" * 30] * 20))
    assert "Weiter mit start_line=" in reader.text("a.pdf")
    monkeypatch.setattr(documents, "PROGRAM", Path("/gibt/es/nicht"))
    assert "Zeilen 300" in reader.text("a.pdf", start_line=300)


def test_photo_with_drawing_is_not_empty(reader: Reader):
    image = Image.new("RGB", (300, 300), "white")
    ImageDraw.Draw(image).rectangle((100, 100, 200, 200), fill="red")
    image.save(reader.folder / "rot.gif")
    shown = Image.open(io.BytesIO(reader.output("rot.gif").images[0])).convert("RGB")
    red, green, _ = shown.getpixel((150, 150))  # type: ignore
    assert red > 200 and green < 60

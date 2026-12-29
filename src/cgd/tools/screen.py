"""Reads what is on a picture of the screen, and hides credentials on it."""

import csv
import io
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby

from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

from cgd.domain.errors import ToolError
from cgd.domain.grants import Grant
from cgd.policy.secrets import without_secrets
from cgd.tools.extract import MAX_PIXELS

OCR_SECONDS = 20
MAX_DOUBLED = 5_000_000  # pixels; larger screens have text that is large enough
FRAMES = frozenset("|[]{}()_—-=")  # borders of buttons and fields look like these
MIN_CONFIDENCE = 35
MAX_ITEMS = 160
# A wider gap than this, in heights of a line, separates two buttons or columns.
GAP = 1.6
SURROUNDINGS = (90, 30)  # pixels around a place that must not have changed before a click
MAX_DIFFERENCE = 12  # of 255, on average
VISIBLE = 40  # of 255, for a single point


@dataclass(frozen=True, slots=True)
class Item:
    """A piece of text on the screen."""

    text: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def centre(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


@dataclass(frozen=True, slots=True)
class View:
    image: Image.Image  # credentials are painted over
    items: tuple[Item, ...]
    is_sensitive: bool = False  # something is visible only because of a grant

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    def label_at(self, x: int, y: int) -> str:
        """The text at a place, or close to it."""
        near = [
            i
            for i in self.items
            if i.left - 12 <= x <= i.right + 12 and i.top - 12 <= y <= i.bottom + 12
        ]
        return (
            min(near, key=lambda i: abs(i.centre[0] - x) + abs(i.centre[1] - y)).text
            if near
            else ""
        )

    def contains(self, text: str) -> bool:
        """Whether the beginning of a text can be read on the screen, as far as recognised."""
        found = _letters("".join(item.text for item in self.items))
        wanted = _letters(text)[:20]
        return len(wanted) > 3 and wanted in found

    def describe(self) -> str:
        """Every text with its number and its place, from 0 to 1000 in both directions."""
        width, height = self.size
        lines = [
            f"[{n}] {i.text} ({i.centre[0] * 1000 // width}, {i.centre[1] * 1000 // height})"
            for n, i in enumerate(self.items, 1)
        ]
        return "\n".join(lines) or "(kein Text erkannt)"

    def jpeg(self) -> bytes:
        image = self.image
        if (factor := (MAX_PIXELS / (image.width * image.height)) ** 0.5) < 1:
            size = int(image.width * factor), int(image.height * factor)
            image = image.resize(size, Image.Resampling.LANCZOS)
        data = io.BytesIO()
        image.save(data, "JPEG", quality=88)
        return data.getvalue()


def read(png: bytes, grant: Grant | None = None) -> View:
    image = decode(png)
    items: list[Item] = []
    is_sensitive = False
    painter = ImageDraw.Draw(image)
    for words in _lines(*_recognise(image)):
        text = " ".join(word.text for word in words)
        is_sensitive |= without_secrets(text) != without_secrets(text, grant)
        if (safe := without_secrets(text, grant)) != text:
            # Rather too much than too little: the whole line disappears.
            box = _around(words)
            painter.rectangle((box.left - 4, box.top - 4, box.right + 4, box.bottom + 4), "black")
        if any(c.isalnum() for c in safe):
            box = _around(words)
            items.append(Item(safe[:120], box.left, box.top, box.right, box.bottom))
    return View(image, tuple(items[:MAX_ITEMS]), is_sensitive)


def decode(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def has_changed(view: View, png: bytes, x: int, y: int) -> bool:
    """Whether something else is at this place now than when the model looked at it."""
    now = decode(png)
    if now.size != view.size:
        return True
    dx, dy = SURROUNDINGS
    box = max(0, x - dx), max(0, y - dy), min(now.width, x + dx), min(now.height, y + dy)
    difference = ImageChops.difference(view.image.crop(box), now.crop(box)).convert("L")
    return ImageStat.Stat(difference).mean[0] > MAX_DIFFERENCE


def differs(before: bytes, view: View) -> bool:
    """Whether anything visible has changed since a picture was taken."""
    old = decode(before)
    if old.size != view.size:
        return True
    difference = ImageChops.difference(old, view.image).convert("L")
    return ImageStat.Stat(difference).extrema[0][1] > VISIBLE


def _letters(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _recognise(image: Image.Image) -> tuple[str, int]:
    """The words as a table, and how much larger the picture was in which they were found."""
    # Twice the size, tesseract also finds the labels of buttons.
    factor = 2 if image.width * image.height <= MAX_DOUBLED else 1
    grey = ImageOps.autocontrast(image.convert("L"))
    data = io.BytesIO()
    grey.resize((image.width * factor, image.height * factor), Image.Resampling.BICUBIC).save(
        data, "PNG", compress_level=1
    )
    command = ["tesseract", "stdin", "stdout", "-l", _languages(), "--psm", "11", "tsv"]
    try:
        done = subprocess.run(
            command, input=data.getvalue(), capture_output=True, timeout=OCR_SECONDS, check=False
        )
    except FileNotFoundError as e:
        raise ToolError(
            "Zum Lesen des Bildschirms fehlt tesseract. Installieren: "
            "sudo dnf install tesseract tesseract-langpack-deu"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise ToolError("Das Lesen des Bildschirms hat zu lange gedauert.") from e
    if done.returncode:
        raise ToolError("Der Text auf dem Bildschirm ließ sich nicht lesen.")
    return done.stdout.decode("utf-8", "replace"), factor


def _languages() -> str:
    done = subprocess.run(
        ["tesseract", "--list-langs"], capture_output=True, text=True, timeout=5, check=False
    )
    return "+".join(name for name in ("deu", "eng") if name in done.stdout.split()) or "eng"


def _lines(table: str, factor: int) -> Iterator[list[Item]]:
    """Words that belong together, from left to right."""
    rows = [
        row
        for row in csv.DictReader(io.StringIO(table), delimiter="\t", quoting=csv.QUOTE_NONE)
        if (row.get("text") or "").strip() and float(row["conf"]) >= MIN_CONFIDENCE
    ]
    for _, group in groupby(rows, key=lambda r: (r["block_num"], r["par_num"], r["line_num"])):
        line: list[Item] = []
        for row in group:
            text = row["text"].strip()
            if FRAMES.issuperset(text):
                if line:
                    yield line
                line = []
                continue
            left, top = int(row["left"]) // factor, int(row["top"]) // factor
            right = left + int(row["width"]) // factor
            bottom = top + int(row["height"]) // factor
            word = Item(text, left, top, right, bottom)
            if line and left - line[-1].right > GAP * (line[-1].bottom - line[-1].top):
                yield line
                line = []
            line.append(word)
        if line:
            yield line


def _around(words: Sequence[Item]) -> Item:
    return Item(
        "",
        min(w.left for w in words),
        min(w.top for w in words),
        max(w.right for w in words),
        max(w.bottom for w in words),
    )

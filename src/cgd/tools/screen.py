"""Reads what is on a picture of the screen, and hides credentials on it."""

import csv
import io
import re
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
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
SURE = 60  # below, a word may have been misread
MAX_ITEMS = 200
ALIKE = 0.8  # of the letters of two texts
# A wider gap than this, in heights of a line, separates two buttons or columns.
GAP = 1.6
SURROUNDINGS = (90, 30)  # pixels around a place that must not have changed before a click
MAX_DIFFERENCE = 12  # of 255, on average
VISIBLE = 40  # of 255, for a single point
MONTHS = "jan|feb|mär|maer|mar|apr|mai|may|jun|jul|aug|sep|okt|oct|nov|dez|dec"  # and what follows
# When something arrived or was changed. Lists of messages and files show it in every entry.
WHEN = re.compile(
    rf"""
    (?:heute|gestern|today|yesterday)?,?\s* \d{{1,2}}[:.]\d{{2}} (?:\s*(?:uhr|am|pm))?
    | heute | gestern | today | yesterday
    | \d{{1,2}}\.?\s* (?:{MONTHS})[a-zä]*\.? (?:\s*\d{{2,4}})?
    | (?:{MONTHS})[a-zä]*\.?\s* \d{{1,2}} (?:,?\s*\d{{4}})?
    | \d{{1,4}}[./-]\d{{1,2}}[./-]\d{{2,4}}
    | (?:vor\s)?\d+\s(?:min|std|minuten|stunden|tagen?|minutes|hours|days)\.?(?:\sago)?
    """,
    re.VERBOSE | re.IGNORECASE,
)
ROW = 2.8  # heights of a line; an entry may have its date one or two lines further up


DAY_BEFORE = re.compile(r"^[^\W\d]+\.?,\s*")  # "Do, 31. Dez."


@dataclass(frozen=True, slots=True)
class Item:
    """A piece of text on the screen."""

    text: str
    left: int
    top: int
    right: int
    bottom: int
    is_unsure: bool = False  # may have been misread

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

    def item_at(self, x: int, y: int) -> Item | None:
        """The text at a place, or close to it."""
        near = [
            i
            for i in self.items
            if i.left - 12 <= x <= i.right + 12 and i.top - 12 <= y <= i.bottom + 12
        ]
        return min(near, key=lambda i: abs(i.centre[0] - x) + abs(i.centre[1] - y), default=None)

    def find(self, text: str) -> list[Item]:
        """The texts that a description means, best those that say exactly this."""
        wanted = letters(text)
        if not can_be_found(text):
            return []
        if not wanted:  # such as ">"
            return [i for i in self.items if i.text.strip() == text.strip()]
        known = [(i, letters(i.text)) for i in self.items]
        if exact := [i for i, found in known if found == wanted]:
            return exact
        # "31" stands for "DO 31", but not for "2031".
        words = [i for i in self.items if wanted in map(letters, i.text.split())]
        if len(wanted) <= 2 and words:
            return words
        if len(wanted) > 2 and (longer := [i for i, found in known if wanted in found]):
            return longer
        if alike := [i for i in self.items if is_alike(i.text, text)]:
            return alike
        # "E-Mail von Anna: Einladung" stands for the text "Einladung".
        parts = [(i, len(found)) for i, found in known if len(found) > 5 and found in wanted]
        longest = max((length for _, length in parts), default=0)
        return [i for i, length in parts if length == longest]

    def is_entry(self, item: Item) -> bool:
        """Whether it belongs to a list of messages or files, where a click only opens it."""
        # A date beside a time is a field of a form, not a message.
        if WHEN.fullmatch(DAY_BEFORE.sub("", item.text.strip())):
            return False
        height = max(12, item.bottom - item.top)
        return any(
            other.left > item.right
            and -height <= item.centre[1] - other.centre[1] <= ROW * height
            and WHEN.fullmatch(other.text.strip()) is not None
            for other in self.items
        )

    def contains(self, text: str) -> bool:
        """Whether the beginning of a text can be read on the screen, as far as recognised."""
        found = letters("".join(item.text for item in self.items))
        wanted = letters(text)[:20]
        return len(wanted) > 3 and wanted in found

    def describe(self) -> str:
        """Every text with its number and its place, from 0 to 1000 in both directions."""
        width, height = self.size
        unsure = {True: " (?)", False: ""}
        lines = [
            f"[{n}] {i.text}{unsure[i.is_unsure]} "
            f"({i.centre[0] * 1000 // width}, {i.centre[1] * 1000 // height})"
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


def read(picture: Image.Image, grant: Grant | None = None, *, thorough: bool = False) -> View:
    """With `thorough`, small texts on large screens are found as well, which takes longer."""
    image = picture.copy()
    items: list[Item] = []
    is_sensitive = False
    painter = ImageDraw.Draw(image)
    for words in _lines(*_recognise(image, doubled=thorough)):
        text = " ".join(word.text for word in words)
        is_sensitive |= without_secrets(text) != without_secrets(text, grant)
        if (safe := without_secrets(text, grant)) != text:
            # Rather too much than too little: the whole line disappears.
            box = _around(words)
            painter.rectangle((box.left - 4, box.top - 4, box.right + 4, box.bottom + 4), "black")
        if any(c.isalnum() for c in safe):
            box = _around(words)
            is_unsure = any(word.is_unsure for word in words)
            items.append(Item(safe[:120], box.left, box.top, box.right, box.bottom, is_unsure))
    return View(image, tuple(items if thorough else _most_useful(items)), is_sensitive)


def _most_useful(items: list[Item]) -> list[Item]:
    """If there are too many, scraps are left out before whole words, wherever they are."""
    if (extra := len(items) - MAX_ITEMS) <= 0:
        return items
    scraps = [i for i in items if len(letters(i.text)) < 2 and not i.text.strip().isdigit()]
    scraps += [i for i in items if i.is_unsure and i not in scraps]
    left_out = {id(i) for i in scraps[:extra]}
    return [i for i in items if id(i) not in left_out][:MAX_ITEMS]


def decode(png: bytes) -> Image.Image:
    return Image.open(io.BytesIO(png)).convert("RGB")


def has_changed(view: View, now: Image.Image, x: int, y: int) -> bool:
    """Whether something else is at this place now than when the model looked at it."""
    if now.size != view.size:
        return True
    dx, dy = SURROUNDINGS
    box = max(0, x - dx), max(0, y - dy), min(now.width, x + dx), min(now.height, y + dy)
    difference = ImageChops.difference(view.image.crop(box), now.crop(box)).convert("L")
    return ImageStat.Stat(difference).mean[0] > MAX_DIFFERENCE


def differs(old: Image.Image, now: Image.Image) -> bool:
    """Whether anything visible has changed since a picture was taken."""
    if old.size != now.size:
        return True
    difference = ImageChops.difference(old, now).convert("L")
    return ImageStat.Stat(difference).extrema[0][1] > VISIBLE


def can_be_found(text: str) -> bool:
    """A single letter could be anywhere. A digit is a day or a page, a symbol a button."""
    plain = letters(text)
    return len(plain) != 1 or plain.isdigit() if text.strip() else False


def numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def is_alike(a: str, b: str) -> bool:
    """The same text with a letter read wrongly. Another number is always something else."""
    plain, other = letters(a), letters(b)
    if min(len(plain), len(other)) < 5 or numbers(a) != numbers(b):
        return False
    return SequenceMatcher(None, plain, other).ratio() >= ALIKE


def letters(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _recognise(image: Image.Image, *, doubled: bool) -> tuple[str, int]:
    """The words as a table, and how much larger the picture was in which they were found."""
    # Twice the size, tesseract also finds the labels of buttons.
    factor = 2 if doubled or image.width * image.height <= MAX_DOUBLED else 1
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
            is_unsure = float(row["conf"]) < SURE and sum(map(str.isalnum, text)) > 2
            word = Item(text, left, top, right, bottom, is_unsure)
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

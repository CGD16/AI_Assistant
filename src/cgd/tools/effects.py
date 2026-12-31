"""Tells whether an input had an effect, and remembers what did not work on the same screen."""

from collections.abc import Hashable, Iterable
from dataclasses import dataclass, field

from PIL import Image, ImageChops, ImageStat

from cgd.policy.web import urls_in
from cgd.tools.screen import VISIBLE, Item, letters

THUMBNAIL = (64, 36)
SAME_PICTURE = 3  # of 255, on average, between two thumbnails
FEW_WORDS, FEW_PART = 4, 0.06  # texts may be read a little differently each time
AROUND = (150, 70)  # pixels around a click, where even a small change counts
NEARBY = 30  # changed points around a click, such as a tick in a box
ELSEWHERE = 0.0005  # part of the screen; a clock or a blinking cursor changes less
SAME_PLACE = 0.02  # part of the screen
OTHER_SCREEN = 0.4  # part of the picture
OTHER_SIZE = 0.03  # part of the picture
ATTEMPTS = 2  # the first one, and one in another way


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """What a screen looked like, in short. Contains no readable text."""

    title: int
    address: int
    words: frozenset[int]
    picture: Image.Image = field(repr=False, compare=False)

    def is_like(self, other: "Fingerprint") -> bool:
        if (self.title, self.address) != (other.title, other.address):
            return False
        off = len(self.words ^ other.words)
        if off > max(FEW_WORDS, FEW_PART * len(self.words | other.words)):
            return False
        difference = ImageChops.difference(self.picture, other.picture)
        return ImageStat.Stat(difference).mean[0] < SAME_PICTURE


def fingerprint(title: str, items: Iterable[Item], image: Image.Image) -> Fingerprint:
    items = list(items)
    # The address bar of a browser is at the top.
    top = [url for i in items if i.bottom < image.height * 0.12 for url in urls_in(i.text)]
    words = {letters(word) for i in items for word in i.text.split()}
    return Fingerprint(
        hash(title),
        hash(tuple(top)),
        frozenset(hash(word) for word in words if len(word) > 2),
        image.convert("L").resize(THUMBNAIL, Image.Resampling.BOX),
    )


def is_other_screen(before: Image.Image, now: Image.Image) -> bool:
    """Whether most of the picture is different, not only a clock or a video in a page."""
    if before.size != now.size:
        return True
    small = [i.convert("L").resize(THUMBNAIL, Image.Resampling.BOX) for i in (before, now)]
    counts = ImageChops.difference(*small).histogram()
    return sum(counts[VISIBLE // 2 :]) > OTHER_SCREEN * sum(counts)


def is_changed_view(before: Image.Image, now: Image.Image) -> bool:
    """Whether a considerable part is different, as after a window has got another size."""
    if before.size != now.size:
        return True
    small = [i.convert("L").resize(THUMBNAIL, Image.Resampling.BOX) for i in (before, now)]
    counts = ImageChops.difference(*small).histogram()
    return sum(counts[VISIBLE // 2 :]) > OTHER_SIZE * sum(counts)


def has_reacted(before: Image.Image, after: Image.Image, x: int, y: int) -> bool:
    """Whether a click has changed something. The pointer must already be there in `before`.

    Otherwise, the highlighting under the pointer would look like an effect.
    """
    if before.size != after.size:
        return True
    changed = (
        ImageChops.difference(before, after)
        .convert("L")
        .point([255 if value > VISIBLE else 0 for value in range(256)])
    )
    dx, dy = AROUND
    box = max(0, x - dx), max(0, y - dy), min(after.width, x + dx), min(after.height, y + dy)
    near = changed.crop(box).histogram()[255]
    return near > NEARBY or changed.histogram()[255] > ELSEWHERE * after.width * after.height


def has_changed_at(before: Image.Image, now: Image.Image, x: int, y: int) -> bool:
    """Whether the few pixels at a place look different, before a click on them."""
    if before.size != now.size:
        return True
    box = max(0, x - 6), max(0, y - 6), min(now.width, x + 7), min(now.height, y + 7)
    difference = ImageChops.difference(before.crop(box), now.crop(box)).convert("L")
    return difference.getextrema()[1] > VISIBLE  # type: ignore[operator]


@dataclass(frozen=True, slots=True)
class _Attempt:
    kind: str
    goal: Hashable
    place: tuple[float, float] | None
    screen: Fingerprint
    weight: float


class Attempts:
    """Inputs that led nowhere. Aiming at the same thing on the same screen again is no use."""

    def __init__(self) -> None:
        self._all: list[_Attempt] = []

    def clear(self) -> None:
        self._all.clear()

    def add(
        self,
        kind: str,
        goal: Hashable,
        place: tuple[float, float] | None,
        screen: Fingerprint,
        *,
        is_clear: bool = True,
    ) -> None:
        """If it is not `is_clear` that nothing has happened, twice as many are permitted."""
        self._all.append(_Attempt(kind, goal, place, screen, 1 if is_clear else 0.5))

    def are_used_up(
        self, kind: str, goal: Hashable, place: tuple[float, float] | None, screen: Fingerprint
    ) -> bool:
        return (
            sum(
                a.weight
                for a in self._all
                if a.kind == kind
                and (a.goal == goal or _is_close(a.place, place))
                and a.screen.is_like(screen)
            )
            >= ATTEMPTS
        )


def _is_close(a: tuple[float, float] | None, b: tuple[float, float] | None) -> bool:
    return a is not None and b is not None and max(map(abs, _minus(a, b))) < SAME_PLACE


def _minus(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    return a[0] - b[0], a[1] - b[1]

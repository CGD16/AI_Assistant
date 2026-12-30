"""The areas of the computer that the user opens or closes for the assistant.

What the assistant could do before there were plugins is on at first. Everything that shows more of
the user, or acts in their name, is off until they turn it on.
"""

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cgd.domain.errors import StorageError
from cgd.domain.models import PluginState

log = logging.getLogger(__name__)

READ, WRITE, START = "Lesen", "Schreiben", "Apps starten"
CLOSE = "Apps schließen (fragt immer)"
STEER = "Steuern"  # only together with the plugin CONTROL
CONTROL = "control"
RECALL = "recall"


@dataclass(frozen=True, slots=True)
class Plugin:
    id: str
    name: str
    hint: str
    rights: tuple[str, ...]
    is_on: bool = True  # until the user decides


PLUGINS = {
    plugin.id: plugin
    for plugin in (
        Plugin(
            "files",
            "Dateien & Dateimanager",
            "Nur in deinen freigegebenen Ordnern. Zugangsdaten bleiben gesperrt.",
            (READ, WRITE, START, CLOSE, STEER),
        ),
        Plugin(
            "web",
            "Internetsuche",
            "Suchen und Seiten lesen, ohne deinen Browser und ohne Anmeldungen.",
            (READ,),
        ),
        Plugin(
            RECALL,
            "Gespräche & Dokumente durchsuchen",
            "Findet frühere Gespräche und Stellen in deinen Dokumenten, auch nach Bedeutung. Der "
            "Index bleibt auf diesem Computer. Ausschalten löscht den der Dokumente.",
            (READ,),
        ),
        Plugin("browser", "Browser", "Webseiten öffnen.", (START, CLOSE, STEER)),
        Plugin("editor", "Code-Editor", "Dateien im Editor zeigen.", (START, CLOSE, STEER)),
        Plugin(
            "terminal",
            "Terminal & Befehle",
            "Befehle, die nur nachsehen, laufen sofort. Alle anderen werden dir vorher gezeigt.",
            ("Befehle ausführen (fragt, wenn sie etwas ändern)", START, CLOSE, STEER),
        ),
        Plugin("mail", "E-Mail", "Dein E-Mail-Programm.", (START, CLOSE, STEER), is_on=False),
        Plugin("calendar", "Kalender", "Dein Kalender.", (START, CLOSE, STEER), is_on=False),
        Plugin("apps", "Andere Programme", "Alles, was hier nicht steht.", (START, CLOSE, STEER)),
        Plugin(
            CONTROL,
            "Maus- & Tastatursteuerung",
            "Sieht den Bildschirm, den du freigibst, klickt, scrollt und tippt. "
            "Sobald du Maus oder Tastatur benutzt, lässt CGD los.",
            ("Bildschirm lesen", "Maus & Tastatur"),
            is_on=False,
        ),
    )
}


class Plugins:
    """Implements the `Plugins` port. May be used from several threads."""

    def __init__(self, file: Path):
        self._file = file
        self._lock = threading.Lock()
        self._changed: list[Callable[[str, bool], None]] = []
        self._is_on = self._load()

    def _load(self) -> dict[str, bool]:
        try:
            saved = json.loads(self._file.read_bytes())
            return {name: saved.get(name, plugin.is_on) is True for name, plugin in PLUGINS.items()}
        except FileNotFoundError:
            return {name: plugin.is_on for name, plugin in PLUGINS.items()}
        except (OSError, ValueError, AttributeError) as e:
            # What the user had turned off must not be open again.
            log.warning("%s is damaged, so all plugins are off: %s", self._file, e)
            return dict.fromkeys(PLUGINS, False)

    def on_change(self, listener: Callable[[str, bool], None]) -> None:
        self._changed.append(listener)

    def is_on(self, plugin: str) -> bool:
        return self._is_on[plugin]

    def turn(self, plugin: str, is_on: bool) -> None:
        with self._lock:
            changed = {**self._is_on, plugin: is_on}
            if not is_on:
                self._is_on = changed  # closed in any case, even if it cannot be saved
            temporary = self._file.with_suffix(".tmp")
            try:
                temporary.write_text(json.dumps(changed))
                temporary.replace(self._file)
            except OSError as e:
                raise StorageError(f"Die Freigabe wurde nicht gespeichert: {e.strerror}") from e
            self._is_on = changed
        for listener in self._changed:
            listener(plugin, is_on)

    def state(self, plugin: str) -> PluginState:
        found, is_on = PLUGINS[plugin], self.is_on(plugin)
        rights = tuple(r for r in found.rights if r != STEER or self.is_on(CONTROL))
        return PluginState(found.id, found.name, found.hint, is_on, rights if is_on else ())

    def states(self) -> list[PluginState]:
        return [self.state(plugin) for plugin in PLUGINS]

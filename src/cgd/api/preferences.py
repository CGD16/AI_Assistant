"""What the user chooses in the interface. The app window itself keeps nothing between starts."""

import logging
from pathlib import Path

from cgd import protocol as p
from cgd.domain.errors import StorageError

log = logging.getLogger(__name__)


def load(path: Path) -> p.Preferences:
    try:
        return p.Preferences.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        log.warning("%s is ignored: %s", path, e)
    return p.Preferences()


def save(path: Path, preferences: p.Preferences) -> None:
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(preferences.model_dump_json())
        temporary.replace(path)
    except OSError as e:
        raise StorageError(f"Die Einstellung wurde nicht gespeichert: {e.strerror}") from e

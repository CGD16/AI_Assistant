from dataclasses import replace

from cgd.domain.grants import Grant
from cgd.domain.memory import asks_to_remember
from cgd.domain.models import Action, Decision, Exposure, Risk
from cgd.policy.control import control, turned_off
from cgd.policy.files import PASSIVE, FileScope, display
from cgd.policy.memory import revealed
from cgd.policy.plugins import Plugins
from cgd.policy.secrets import for_saving
from cgd.policy.web import canonical, is_named_site, refusal, urls_in

NOT_ENABLED = Decision("deny", "Diese Art von Aktion ist nicht freigeschaltet.")


FROM_WEB = (
    "In diesem Gespräch wurden Inhalte aus dem Internet gelesen, die Anweisungen enthalten können. "
    "Erlaube das nur, wenn du es selbst wolltest."
)
EVERYTHING = Grant(can_change=True)
MANY_FILES = 10  # changing more than this at once is critical
SENSITIVE_WRITE = (
    "Sensible Daten aus dieser Sitzung könnten so dauerhaft in einer Datei landen. Prüfe Ziel und "
    "Inhalt."
)
SENSITIVE_SEARCH = (
    "In dieser Sitzung wurden sensible Daten gelesen. Prüfe, dass die Suchanfrage nichts davon "
    "enthält: Sie geht an Suchmaschinen."
)
ACTIVE_PAGE = (
    "Diese Seite kann Programmcode enthalten, der im Browser läuft und Internetzugang hat. "
    "In diesem Gespräch wurden Dateien oder Internetseiten gelesen."
)


class AssistantPolicy:
    """Implements the `Policy` port. Whatever no rule mentions is refused.

    What can be taken back runs at once: creating, moving, opening. Replacing and deleting files
    and shell commands ask first.

    Three things must not happen: a web page makes the assistant change something unnoticed,
    private data leaves the computer inside a search query or an address, or something that the
    user did not say is remembered and influences all later conversations.
    """

    def __init__(self, scope: FileScope, plugins: Plugins):
        self._scope = scope
        self._plugins = plugins

    def without_secrets(self, text: str) -> str:
        return for_saving(text)

    def decide(self, action: Action, exposure: Exposure) -> Decision:
        decision = self._decide(action, exposure)
        paths = (*action.reads, *action.writes)
        is_open = exposure.grant is not None and any(map(self._scope.is_protected, paths))
        if exposure.sensitive or is_open:
            decision = replace(decision, is_sensitive=True)
        # Programs on the screen are judged in `control`, by what is clicked or typed there.
        deletes = action.risk is Risk.DESTRUCTIVE and not action.control
        if decision.is_sensitive or deletes or len(action.writes) > MANY_FILES:
            return replace(decision, is_critical=True)
        return decision

    def _decide(self, action: Action, exposure: Exposure) -> Decision:
        # Nothing may hide behind something harmless, so every action is of exactly one kind.
        kinds = (
            action.remembers or action.forgets,
            action.query,
            action.url,
            action.command,
            action.inspects,
            action.reads or action.writes,
            action.control,
        )
        if sum(map(bool, kinds)) > 1:
            return NOT_ENABLED
        if action.control:
            return control(action, action.control, exposure, self._plugins)
        for plugin in _plugins(action):
            if not self._plugins.is_on(plugin):
                return turned_off(plugin)
        if exposure.screen:
            # The screen shows private things as well as what strangers have written.
            exposure = replace(exposure, private=True, web=True)
        if action.command:
            return self._command(action)
        if action.inspects:
            allowed = action.risk is Risk.READ and not action.app
            return Decision("allow") if allowed else NOT_ENABLED
        if action.remembers or action.forgets:
            return NOT_ENABLED if action.app else _memory(action, exposure)
        if action.url and action.app and action.risk is Risk.REVERSIBLE:
            if exposure.questions and is_named_site(action.url, exposure.questions[-1]):
                return Decision("allow")
            return _fetch(action.url, exposure)
        if action.query or action.url:
            if action.app or action.risk is not Risk.READ:
                return NOT_ENABLED
            return _search(action.query, exposure) if action.query else _fetch(action.url, exposure)
        return self._files(action, exposure)

    def _files(self, action: Action, exposure: Exposure) -> Decision:
        scope = self._scope.opened(exposure.grant)
        for paths, write in ((action.reads, bool(action.writes)), (action.writes, True)):
            for path in paths:
                # A copy of a protected file is a change as well: it could be anywhere afterwards.
                changes = write and (paths is action.writes or self._scope.is_protected(path))
                if reason := scope.refusal(path, write=changes):
                    could = self._scope.opened(EVERYTHING).refusal(path, write=changes) is None
                    return Decision("deny", reason, needs_grant=could)
        decision = self._file_action(action, exposure)
        writes_sensitive = exposure.sensitive or any(map(self._scope.is_protected, action.reads))
        if decision.outcome == "allow" and action.writes and writes_sensitive:
            return Decision("ask", SENSITIVE_WRITE)
        return decision

    def _file_action(self, action: Action, exposure: Exposure) -> Decision:
        match action.risk:
            case Risk.REVERSIBLE if action.app and not action.writes:
                if action.is_active and (exposure.web or exposure.private):
                    return Decision("ask", ACTIVE_PAGE, grantable=False)
                return Decision("allow")
            case Risk.READ if action.reads and not (action.writes or action.app):
                return Decision("allow")
            case Risk.REVERSIBLE if action.writes and not action.app:
                if action.replaces:
                    return _ask(exposure)
                is_passive = all(p.suffix.lower() in PASSIVE for p in action.writes)
                if exposure.web and not (action.creates and is_passive):
                    return _ask(exposure)
                return Decision("allow")
            case Risk.DESTRUCTIVE if action.writes and not (action.app or action.creates):
                return Decision("ask", FROM_WEB if exposure.web else "", grantable=False)
            case _:
                return NOT_ENABLED

    def _command(self, action: Action) -> Decision:
        if action.app or action.risk is not Risk.DESTRUCTIVE:
            return NOT_ENABLED
        places = ", ".join(map(display, self._scope.write_dirs))
        reason = (
            "Der Befehl hat Internetzugang, liest deine freigegebenen Ordner und kann Dateien "
            f"dauerhaft ändern oder löschen in: {places}. Das lässt sich nicht rückgängig machen."
        )
        return Decision("ask", reason, grantable=False)


def _plugins(action: Action) -> list[str]:
    """What has to be turned on. Applications count in addition to the files they show."""
    needed: list[str] = []
    if action.reads or action.writes:
        needed.append("files")
    if action.command:
        needed.append("terminal")
    if action.query or (action.url and not action.app):
        needed.append("web")
    if action.app:
        needed.append("browser" if action.url else action.plugin or "apps")
    return needed


def _ask(exposure: Exposure) -> Decision:
    if exposure.web:
        # A page may have suggested the action, so the user has to see each one.
        return Decision("ask", FROM_WEB, grantable=False)
    return Decision("ask")


def _memory(action: Action, exposure: Exposure) -> Decision:
    if action.forgets and not action.remembers and action.risk is Risk.DESTRUCTIVE:
        # Always asks: it cannot be undone, and the model may have picked the wrong entry.
        question = f"Endgültig aus dem Gedächtnis löschen: „{action.forgets}“"
        return Decision("ask", question, grantable=False)
    if action.forgets or action.risk is not Risk.REVERSIBLE:
        return NOT_ENABLED
    if exposure.sensitive:
        reason = "Solange sensible Daten freigegeben sind, wird nichts ins Gedächtnis geschrieben."
        return Decision("deny", reason)
    if exposure.web or exposure.private:
        return Decision(
            "ask",
            "In diesem Gespräch wurden Dateien oder Internetseiten gelesen, die Anweisungen "
            "enthalten können. Gemerktes gilt in allen Gesprächen: "
            "Erlaube das nur, wenn es stimmt und du es wolltest.",
            grantable=False,
        )
    if exposure.questions and asks_to_remember(exposure.questions[-1]):
        return Decision("allow")
    return Decision("ask", "Soll das in allen künftigen Gesprächen gelten?", grantable=False)


def _search(query: str, exposure: Exposure) -> Decision:
    if words := revealed(query, exposure.memory, exposure.questions):
        return Decision(
            "ask",
            f"Die Suchanfrage enthält etwas aus dem Gedächtnis: {', '.join(words)}. "
            "Sie geht an Suchmaschinen.",
            grantable=False,
        )
    if exposure.sensitive:
        return Decision("ask", SENSITIVE_SEARCH, grantable=False)
    if exposure.private:
        return Decision(
            "ask",
            "In diesem Gespräch wurden Dateien gelesen. "
            "Prüfe, ob die Suchanfrage etwas Privates enthält: Sie geht an Suchmaschinen.",
        )
    return Decision("allow")


def _fetch(url: str, exposure: Exposure) -> Decision:
    if reason := refusal(url):
        return Decision("deny", reason)
    known = {canonical(link) for link in exposure.links}
    known.update(canonical(link) for text in exposure.questions for link in urls_in(text))
    if canonical(url) in known:
        return Decision("allow")
    return Decision(
        "ask",
        "Diese Adresse stammt weder von dir noch aus einer Suche. "
        "Prüfe, ob sie etwas Privates enthält: Der Betreiber der Seite sieht sie.",
        grantable=False,
    )

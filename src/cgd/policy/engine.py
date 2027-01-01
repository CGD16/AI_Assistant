from dataclasses import replace

from cgd.domain.grants import Grant
from cgd.domain.memory import asks_to_remember
from cgd.domain.models import Action, Decision, Exposure, Risk
from cgd.domain.orders import orders_store
from cgd.domain.schedule import asks_to_schedule
from cgd.domain.web_apps import ADDRESSES
from cgd.policy.commands import USUAL_HOSTS, is_final, needs_a_look, only_looks
from cgd.policy.control import control, turned_off
from cgd.policy.files import FileScope, display, outermost
from cgd.policy.plugins import RECALL, Plugins
from cgd.policy.secrets import for_saving
from cgd.policy.web import could_reveal, is_known, names_host, refusal

NOT_ENABLED = Decision("deny", "Diese Art von Aktion ist nicht freigeschaltet.")

FROM_WEB = (
    "In diesem Gespräch wurden Inhalte aus dem Internet gelesen, die Anweisungen enthalten können. "
    "Erlaube das nur, wenn du es selbst wolltest."
)
NO_STORE = (
    "Das Software-Center bleibt zu, weil du weder etwas installieren oder aktualisieren noch im "
    "Store suchen wolltest. Installierte Programme öffnet open_app direkt. [STORE_BLOCKED]"
)
PROJECT_FINAL = (
    "Der Befehl löscht etwas endgültig, sendet Daten oder führt Geladenes aus. Das deckt die "
    "Projekt-Freigabe nicht ab. Er sieht nur den Projektordner."
)
UNKNOWN_HOST = (
    "Unbekanntes Ziel im Internet: {hosts}. Der Befehl kann Dateien des Projekts lesen, auch die "
    ".env, und könnte sie dorthin senden."
)
AFTER_WEB = (
    "Der Befehl braucht Internet. In diesem Gespräch wurden Internetseiten gelesen, die "
    "Anweisungen enthalten können, und er kann die .env des Projekts lesen."
)
SECRET_COPY = "Damit lägen Zugangsdaten in einer Datei, die nicht mehr geschützt ist."
EVERYTHING = Grant(can_change=True)
MANY_FILES = 10  # changing more than this at once asks
MANY = "Das ändert viele Dateien auf einmal."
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
    "In diesem Gespräch wurden Internetseiten gelesen, die Anweisungen enthalten können."
)
ADDRESS = (
    "Diese Adresse stammt weder von dir noch aus einer Suche und könnte etwas Privates enthalten. "
    "Der Betreiber der Seite sieht sie."
)

NOT_ALONE = (
    "Eine geplante Aufgabe darf nichts Weiteres planen und nichts am Gedächtnis ändern. Das geht "
    "nur, wenn der Nutzer selbst darum bittet."
)
UNATTENDED = (
    "Das gehört zu einer geplanten Aufgabe, bei der vielleicht niemand zusieht. Allein darf CGD "
    "nur nachsehen, öffnen und neue Dateien anlegen."
)
SCHEDULED_UNASKED = (
    "Darum hast du in deiner Nachricht nicht ausdrücklich gebeten. Soll das zur genannten Zeit von "
    "selbst passieren?"
)


class AssistantPolicy:
    """Implements the `Policy` port. Whatever no rule mentions is refused.

    Whatever belongs to an area that the user has turned on runs at once: reading, searching,
    opening, writing and changing, as there is a backup. Only what cannot be taken back asks:
    deleting, changing many files at once, and shell commands that do more than look.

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
        if exposure.is_unattended:
            decision = _alone(action, decision)
        project = exposure.grant.project if exposure.grant else None
        is_inside = project is not None and all(w.is_relative_to(project) for w in action.writes)
        if decision.outcome == "allow" and len(action.writes) > MANY_FILES and not is_inside:
            decision = Decision("ask", MANY, grantable=False)
        paths = (*action.reads, *action.writes)
        scope = self._scope.opened(exposure.grant)
        is_open = exposure.grant is not None and any(
            scope.is_protected(path) and not scope.is_masked(path) for path in paths
        )
        if exposure.sensitive or is_open:
            decision = replace(decision, is_sensitive=True)
        # Programs on the screen are judged in `control`, by what is clicked or typed there.
        # In a project, `_in_project` says which commands are critical.
        deletes = action.risk is Risk.DESTRUCTIVE and not (action.control or action.folder)
        if decision.is_sensitive or deletes or len(action.writes) > MANY_FILES:
            return replace(decision, is_critical=True)
        return decision

    def _decide(self, action: Action, exposure: Exposure) -> Decision:
        # Nothing may hide behind something harmless, so every action is of exactly one kind.
        kinds = (
            action.remembers or action.forgets,
            action.schedules,
            action.query,
            action.url,
            action.command,
            action.inspects,
            action.recalls,
            action.reads or action.writes,
            action.control,
        )
        if sum(map(bool, kinds)) > 1:
            return NOT_ENABLED
        if action.is_store and not orders_store(exposure.questions):
            return Decision("deny", NO_STORE)
        if action.control:
            return control(action, action.control, exposure, self._plugins)
        for plugin in _plugins(action):
            if not self._plugins.is_on(plugin):
                return turned_off(plugin)
        if exposure.screen:
            # The screen shows private things as well as what strangers have written.
            exposure = replace(exposure, private=True, web=True)
        if action.command:
            return self._command(action, exposure)
        if action.inspects:
            allowed = action.risk is Risk.READ and not action.app
            return Decision("allow") if allowed else NOT_ENABLED
        if action.recalls:
            allowed = action.risk is Risk.READ and not action.app
            return Decision("allow") if allowed else NOT_ENABLED
        if action.schedules:
            return NOT_ENABLED if action.app else _schedule(action, exposure)
        if action.remembers or action.forgets:
            return NOT_ENABLED if action.app else _memory(action, exposure)
        if action.url and action.app and action.risk is Risk.REVERSIBLE:
            if action.url in ADDRESSES:
                return Decision("allow")  # written in the program, so it cannot carry anything
            return _fetch(action.url, exposure)
        if action.query or action.url:
            if action.app or action.risk is not Risk.READ:
                return NOT_ENABLED
            return _search(exposure) if action.query else _fetch(action.url, exposure)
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
        moves = len(action.writes) == 2 and scope.is_masked(action.writes[0])
        copies = moves or any(map(scope.is_masked, action.reads))
        writes_sensitive = exposure.sensitive or any(map(self._scope.is_protected, action.reads))
        # What the user has opened for editing is protected anyway.
        is_new_place = not all(map(self._scope.is_protected, action.writes))
        if decision.outcome == "allow" and action.writes and copies and is_new_place:
            return Decision("ask", SECRET_COPY, grantable=False, is_critical=True)
        if decision.outcome == "allow" and action.writes and writes_sensitive and is_new_place:
            return Decision("ask", SENSITIVE_WRITE)
        return decision

    def _file_action(self, action: Action, exposure: Exposure) -> Decision:
        match action.risk:
            case Risk.REVERSIBLE if action.app and not action.writes:
                if action.is_active and exposure.web:
                    return Decision("ask", ACTIVE_PAGE, grantable=False)
                return Decision("allow")
            case Risk.READ if action.reads and not (action.writes or action.app):
                return Decision("allow")
            case Risk.REVERSIBLE if action.writes and not action.app:
                return Decision("allow")
            case Risk.DESTRUCTIVE if action.writes and not (action.app or action.creates):
                return Decision("ask", FROM_WEB if exposure.web else "", grantable=False)
            case _:
                return NOT_ENABLED

    def _command(self, action: Action, exposure: Exposure) -> Decision:
        if action.app or action.risk is not Risk.DESTRUCTIVE:
            return NOT_ENABLED
        if action.folder:
            return self._in_project(action, exposure)
        if only_looks(action.command) and not exposure.sensitive:
            return Decision("allow")
        places = ", ".join(map(display, outermost(self._scope.write_dirs)))
        reason = (
            "Der Befehl hat Internetzugang, liest deine freigegebenen Ordner und kann Dateien "
            f"dauerhaft ändern oder löschen in: {places}. Das lässt sich nicht rückgängig machen."
        )
        if is_final(action.command):
            return Decision("ask", reason, grantable=False, is_critical=True)
        if exposure.web:
            return Decision("ask", f"{reason} {FROM_WEB}", grantable=False, is_critical=True)
        return Decision("ask", reason, is_critical=True)

    def _in_project(self, action: Action, exposure: Exposure) -> Decision:
        """The user has opened this folder, which is all the command can see. Without a host, it
        is offline, so nothing can get out."""
        if exposure.grant is None or exposure.grant.project != action.folder:
            return NOT_ENABLED
        if needs_a_look(action.command):
            return Decision("ask", PROJECT_FINAL, grantable=False, is_critical=True)
        if not action.hosts:
            return Decision("allow")
        if exposure.sensitive:
            return Decision("ask", SENSITIVE_SEARCH, grantable=False, is_critical=True)
        unknown = [
            host
            for host in action.hosts
            if host not in USUAL_HOSTS and not names_host(host, exposure.questions)
        ]
        if unknown:
            hosts = ", ".join(unknown)
            return Decision("ask", UNKNOWN_HOST.format(hosts=hosts), grant=f"Internet: {hosts}")
        if exposure.web:
            return Decision("ask", AFTER_WEB, grant="Internet im Projekt")
        return Decision("allow")


def _plugins(action: Action) -> list[str]:
    """What has to be turned on. Applications count in addition to the files they show."""
    needed: list[str] = []
    if action.recalls:
        needed.append(RECALL)
    if action.reads or action.writes or action.recalls == "documents":
        needed.append("files")
    if action.command:
        needed.append("terminal")
    if action.query or (action.url and not action.app):
        needed.append("web")
    if action.app:
        needed.append("browser" if action.url else action.plugin or "apps")
    return needed


def _alone(action: Action, decision: Decision) -> Decision:
    """What a scheduled task may do without the user: look, open, and create new files.

    Everything else waits for an approval, also what the order itself would cover in a chat.
    """
    if action.remembers or action.forgets or (action.schedules and action.risk is not Risk.READ):
        return Decision("deny", NOT_ALONE)
    changes = bool(action.writes) and not action.creates
    closes = action.control is not None and action.control.kind == "close"
    if decision.outcome == "allow" and (decision.sends or changes or closes):
        is_critical = decision.is_critical or decision.sends
        return replace(
            decision, outcome="ask", reason=UNATTENDED, grantable=False, is_critical=is_critical
        )
    return decision


def _schedule(action: Action, exposure: Exposure) -> Decision:
    """A page could try to plan something for a time at which nobody is watching."""
    if action.risk is Risk.READ:
        return Decision("allow")
    if action.risk is not Risk.REVERSIBLE:
        return NOT_ENABLED
    if exposure.sensitive:
        return Decision("deny", "Solange sensible Daten freigegeben sind, wird nichts geplant.")
    # The second to last one may be the request, and the last one the answer to a question.
    if any(map(asks_to_schedule, exposure.questions[-2:])):
        return Decision("allow")
    return Decision("ask", SCHEDULED_UNASKED, grantable=False)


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
    if exposure.questions and asks_to_remember(exposure.questions[-1]):
        return Decision("allow")
    if exposure.web or exposure.private:
        return Decision(
            "ask",
            "In diesem Gespräch wurden Dateien oder Internetseiten gelesen, die Anweisungen "
            "enthalten können. Gemerktes gilt in allen Gesprächen: "
            "Erlaube das nur, wenn es stimmt und du es wolltest.",
            grantable=False,
        )
    return Decision("ask", "Soll das in allen künftigen Gesprächen gelten?", grantable=False)


def _search(exposure: Exposure) -> Decision:
    if exposure.sensitive:
        return Decision("ask", SENSITIVE_SEARCH, grantable=False)
    return Decision("allow")


def _fetch(url: str, exposure: Exposure) -> Decision:
    if reason := refusal(url):
        return Decision("deny", reason)
    if could_reveal(url, exposure) or (exposure.sensitive and not is_known(url, exposure)):
        return Decision("ask", ADDRESS, grantable=False)
    return Decision("allow")

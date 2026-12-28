from cgd.domain.models import Action, Decision, Exposure, Risk
from cgd.policy.files import FileScope
from cgd.policy.web import canonical, refusal, urls_in

NOT_ENABLED = Decision("deny", "Diese Art von Aktion ist nicht freigeschaltet.")


FROM_WEB = (
    "In diesem Gespräch wurden Inhalte aus dem Internet gelesen, die Anweisungen enthalten können. "
    "Erlaube das nur, wenn du es selbst wolltest."
)


class AssistantPolicy:
    """Implements the `Policy` port. Whatever no rule mentions is refused.

    Two things must not happen: a web page makes the assistant change something unnoticed, or
    private data leaves the computer inside a search query or an address.
    """

    def __init__(self, scope: FileScope):
        self._scope = scope

    def decide(self, action: Action, exposure: Exposure) -> Decision:
        if action.query or action.url:
            if action.reads or action.writes or action.app or action.risk is not Risk.READ:
                return NOT_ENABLED
            if action.query and action.url:
                return NOT_ENABLED
            return _search(exposure) if action.query else _fetch(action.url, exposure)
        return self._files(action, exposure)

    def _files(self, action: Action, exposure: Exposure) -> Decision:
        for paths, write in ((action.reads, False), (action.writes, True)):
            for path in paths:
                if reason := self._scope.refusal(path, write=write):
                    return Decision("deny", reason)
        match action.risk:
            case Risk.REVERSIBLE if action.app and not action.writes:
                return _ask(exposure)
            case Risk.READ if action.reads and not (action.writes or action.app):
                return Decision("allow")
            case Risk.REVERSIBLE if action.writes and not action.app:
                return _ask(exposure)
            case _:
                return NOT_ENABLED


def _ask(exposure: Exposure) -> Decision:
    if exposure.web:
        # A page may have suggested the action, so the user has to see each one.
        return Decision("ask", FROM_WEB, grantable=False)
    return Decision("ask")


def _search(exposure: Exposure) -> Decision:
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

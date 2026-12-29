"""When the assistant may look at the screen, use mouse and keyboard, and close programs."""

import re
from dataclasses import replace

from cgd.domain.grants import Grant
from cgd.domain.models import Action, Control, Decision, Exposure
from cgd.policy.plugins import CONTROL, PLUGINS, Plugins
from cgd.policy.secrets import is_secret_text

# Programs in which everything is a secret, and windows in which the user grants permissions.
SYSTEM_DIALOGS = re.compile(
    r"gnome-shell|polkit|pinentry|xdg-desktop-portal|gcr-prompter", re.IGNORECASE
)
VAULTS = re.compile(
    r"""
    keyring | seahorse | passwörter\ und\ schlüssel | kwallet
    | keepass | bitwarden | 1password | lastpass | dashlane | enpass | proton\ ?pass | keeper
    | secrets$ | authenticator | ausweisapp
    """,
    re.VERBOSE | re.IGNORECASE,
)
LOGIN_WINDOWS = re.compile(
    r"""
    about:logins | password-manager | passwor[dt](?:s|-?manager|verwaltung)\b | passwörter
    | zugangsdaten | schlüsselbund | \.env\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
MONEY_WINDOWS = re.compile(
    r"""
    \b(?:online|direkt|internet)?-?banking\b | sparkasse
    | volksbank | commerzbank | deutsche\ bank | \bING\b | paypal | ausweis | reisepass
    | kreditkarte
    """,
    re.VERBOSE | re.IGNORECASE,
)
OWN_WINDOW = re.compile(r"(?:^|– )CGD\b|^cgd$", re.IGNORECASE)

# Labels of buttons and links that commit the user to something.
COMMITS = re.compile(
    r"""
    kauf | bestell | bezahl | zahlungspflichtig | buchen | überweis | abonn | spenden
    | \b(?:ab)?senden\b | abschicken | veröffentlich | \bposten\b | teilen | einreichen
    | lösch | entfern | verwerfen | nicht\ speichern | zurücksetzen | formatier | leeren
    | \berlaube | zulassen | zustimm | akzeptier | bestätig | install | anmelden | registrier
    | \bbuy\b | order | \bpay\b | checkout | subscribe | donate | \bsend\b | submit | publish
    | \bpost\b | share | delete | remove | discard | don.t\ save | reset | erase | \bempty\b
    | allow | grant | accept | agree | confirm | sign\ (?:in|up) | log\ ?in | unlock | entsperr
    """,
    re.VERBOSE | re.IGNORECASE,
)
# Labels that show that a click affects many things at once, such as "100 ausgewählt".
BULK = re.compile(
    r"\balle[ns]?\b|\ball\b|\b\d{2,}\b.*\b(?:ausgewählt|markiert|selected)\b|ausgewählte|selected\b",
    re.IGNORECASE,
)
CLOSES = frozenset({"alt+f4", "ctrl+q", "ctrl+w", "ctrl+shift+w", "ctrl+shift+q", "ctrl+f4"})
COMMITTING_KEYS = CLOSES | {
    "delete", "shift+delete", "ctrl+delete", "ctrl+enter", "ctrl+shift+enter", "alt+enter",
    "ctrl+d", "ctrl+p",
}  # fmt: skip
# Everything else with these keys starts programs, runs commands, locks or ends the session.
SYSTEM_KEYS = re.compile(r"(?:.*\+)?super(?:\+.*)?|ctrl\+alt\+.*|alt\+f[1238]|.*sysrq.*|.*print.*")
HARMLESS_SYSTEM_KEYS = frozenset(
    {"super+tab", "shift+super+tab", "super+up", "super+down", "super+left", "super+right"}
)
# Programs that pass on what is typed to others.
SENDING = frozenset({"browser", "mail", "calendar", "apps"})

INTERRUPTED = "Du hast Maus oder Tastatur selbst benutzt. Soll CGD hier weitermachen?"
SENSITIVE_TEXT = (
    "Der Text kann sensible Daten aus dieser Sitzung enthalten. Prüfe Text und Programm: Manche "
    "Programme speichern ihn oder geben ihn weiter."
)
ASSUMED_APP = (
    "{app} verrät nicht, ob es im Vordergrund ist und ob der Cursor in einem Passwortfeld steht. "
    "CGD hat es selbst nach vorn geholt und geht davon aus, dass es dort ist. Prüfe, dass dort "
    "nichts Vertrauliches offen ist. Deine Erlaubnis gilt für {app} bis zum Ende dieser Aufgabe. "
    "Abhilfe: unter „Einstellungen → Plugins“ das Erkennen der Fenster einschalten und das "
    "Programm neu starten."
)
UNKNOWN_APP = (
    "CGD kann nicht erkennen, welches Programm im Vordergrund ist. Prüfe selbst, dass dort nichts "
    "Vertrauliches offen ist. Abhilfe: unter „Einstellungen → Plugins“ das Erkennen der Fenster "
    "einschalten."
)


def control(action: Action, wanted: Control, exposure: Exposure, plugins: Plugins) -> Decision:
    if wanted.kind == "text" and is_secret_text(wanted.text):
        if exposure.grant is None or not exposure.grant.can_change:
            reason = "Der Text sieht nach Zugangs- oder Finanzdaten aus. Das ist gesperrt."
            return Decision("deny", reason, hides=True, needs_grant=True)
        is_secret = True
    else:
        is_secret = False
    for plugin in (CONTROL if wanted.needs_input else "", action.plugin):
        if plugin and not plugins.is_on(plugin):
            return turned_off(plugin)
    if reason := refusal(wanted, exposure.grant):
        could = refusal(wanted, Grant(can_change=True)) is None
        return Decision("deny", reason, needs_grant=could)
    if wanted.kind == "text" and (is_secret or (exposure.sensitive and not wanted.stays_local)):
        return replace(_ask_once(SENSITIVE_TEXT), is_sensitive=True)
    decision = _decide(action, wanted, exposure)
    if exposure.was_interrupted:
        reason = f"{INTERRUPTED} {decision.reason}".strip()
        return replace(decision, outcome="ask", reason=reason, grantable=False)
    return decision


def _decide(action: Action, wanted: Control, exposure: Exposure) -> Decision:
    if wanted.kind == "close":
        reason = "Das Programm wird normal beendet. Ungespeichertes kann verloren gehen."
        return Decision("ask", reason, grantable=False)
    if wanted.kind == "secret":
        return _ask_once(
            f"Nur für dieses eine Mal in „{wanted.window or wanted.app}“. Gib es hier selbst ein: "
            "Es geht direkt in das Passwortfeld, die KI sieht es nicht, und es wird nicht "
            "gespeichert. Prüfe, dass das Fenster das richtige ist.",
            is_critical=True,
        )
    if wanted.kind in ("look", "scroll", "switch"):
        return Decision("allow") if wanted.app else _ask_blindly(wanted)
    return _input(action, wanted, exposure)


def _input(action: Action, wanted: Control, exposure: Exposure) -> Decision:
    """Clicks and keys."""
    decision = _single_input(action, wanted, exposure)
    if wanted.kind == "click" and BULK.search(wanted.text):
        return replace(decision, is_critical=True, grantable=False)
    return decision


def _single_input(action: Action, wanted: Control, exposure: Exposure) -> Decision:
    writes = wanted.kind == "text" or wanted.text.endswith("enter")
    is_sending = action.plugin in SENDING and not wanted.stays_local
    if action.plugin == "terminal":
        reason = "Was hier eingegeben wird, kann im Terminal als Befehl laufen."
        return _ask_once(reason, is_critical=True)
    if wanted.kind == "text":
        if not (wanted.app or wanted.assumed):
            reason = f"{UNKNOWN_APP} Auch ein Passwortfeld würde CGD nicht erkennen."
            return replace(_ask_once(reason), is_blind=True)
        if exposure.private and is_sending:
            return _ask_once(
                "In diesem Gespräch wurden Dateien gelesen. Prüfe, ob der Text etwas Privates "
                "enthält: Das Programm kann ihn weitergeben."
            )
    if wanted.kind == "click" and COMMITS.search(wanted.text):
        reason = "Dieser Klick könnte etwas auslösen, das sich nicht zurücknehmen lässt."
        return _ask_once(reason, is_critical=True)
    is_enter = wanted.enters or (wanted.kind == "keys" and wanted.text == "enter")
    if is_enter and is_sending and (action.plugin != "browser" or exposure.private):
        reason = "Mit der Eingabetaste könnte etwas abgeschickt werden."
        return _ask_once(reason, is_critical=True)
    if wanted.kind == "keys" and wanted.text in COMMITTING_KEYS:
        closes = wanted.text in CLOSES
        return _ask_once(
            "Das schließt etwas. Ungespeichertes kann verloren gehen."
            if closes
            else "Diese Tasten könnten etwas löschen oder abschicken.",
            is_critical=not closes,
        )
    if exposure.web:
        return _ask_for_task(
            "In diesem Gespräch wurden Inhalte aus dem Internet gelesen, die Anweisungen "
            "enthalten können. Erlaube das nur, wenn du es selbst wolltest."
        )
    if writes and action.plugin == "editor" and not wanted.stays_local:
        return _ask_for_task("Im Code-Editor kann auch ein Terminal aktiv sein.")
    return Decision("allow") if wanted.app else _ask_blindly(wanted)


def is_own(app: str, window: str) -> bool:
    return bool(OWN_WINDOW.search(window) or OWN_WINDOW.search(app))


def refusal(wanted: Control, grant: Grant | None = None) -> str | None:
    """What never happens, whatever the user has turned on.

    With a grant for the session, confidential windows may be looked at, but never operated.
    """
    if is_own(wanted.app, wanted.window) and wanted.kind not in ("close", "switch", "look"):
        return (
            "Im Vordergrund ist CGD selbst. Das eigene Fenster bedient CGD nie, damit es sich "
            "nichts selbst erlauben kann. Wechsle zuerst mit switch_to_app zum gewünschten "
            "Programm."
        )
    if _is_forbidden(wanted, grant) and wanted.kind not in ("close", "secret"):
        return (
            "Das ist ein Fenster mit Zugangsdaten, Bank- oder Ausweisdaten oder einer Freigabe des "
            "Systems. Das sieht und bedient CGD nicht."
        )
    if wanted.kind in ("text", "keys") and wanted.is_password and wanted.text != "tab":
        return (
            "Der Cursor steht in einem Passwortfeld. Dort tippt CGD nichts. Der Nutzer kann es "
            "selbst ausfüllen, oder du rufst enter_password auf."
        )
    if wanted.kind == "keys":
        keys = wanted.text
        if SYSTEM_KEYS.fullmatch(keys) and keys not in HARMLESS_SYSTEM_KEYS:
            return f"{keys} ist gesperrt, weil es Programme startet oder die Sitzung beendet."
    return None


def _is_forbidden(wanted: Control, grant: Grant | None) -> bool:
    open_ = grant.on_screen if grant and wanted.kind in ("look", "scroll", "switch") else None
    if SYSTEM_DIALOGS.search(wanted.app):
        return True
    if (
        VAULTS.search(wanted.app or wanted.assumed) or LOGIN_WINDOWS.search(wanted.window)
    ) and not (open_ and open_.logins):
        return True
    return bool(MONEY_WINDOWS.search(wanted.window)) and not (open_ and open_.finances)


def turned_off(plugin: str) -> Decision:
    name = PLUGINS[plugin].name
    return Decision(
        "ask",
        f"Das Plugin „{name}“ ist ausgeschaltet. Du kannst es hier einschalten und jederzeit unter "
        "„Einstellungen → Plugins“ wieder ausschalten.",
        grantable=False,
        plugin=plugin,
    )


def _ask_once(reason: str, *, is_critical: bool = False) -> Decision:
    return Decision("ask", reason, grantable=False, is_critical=is_critical)


def _ask_for_task(reason: str) -> Decision:
    return Decision("ask", reason, grant="control")


def _ask_blindly(wanted: Control) -> Decision:
    if wanted.assumed:
        # The fallback: one answer covers this program, but nothing for which other rules ask.
        reason = ASSUMED_APP.format(app=wanted.assumed)
        return Decision("ask", reason, grant=f"assumed {wanted.assumed}", is_blind=True)
    return replace(_ask_for_task(UNKNOWN_APP), is_blind=True)

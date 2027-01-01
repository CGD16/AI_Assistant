"""When the assistant may look at the screen, use mouse and keyboard, and close programs."""

import re
from dataclasses import replace

from cgd.domain.briefing import only_reads_messages
from cgd.domain.desktop_settings import PANEL, SYSTEM
from cgd.domain.forbidden import MENTIONED
from cgd.domain.grants import Grant
from cgd.domain.models import Action, Control, Decision, Exposure
from cgd.domain.orders import dictates_message, orders_sending
from cgd.domain.overlays import ESSENTIAL, is_button, orders_consent
from cgd.domain.unsaved import orders_discarding
from cgd.policy.commands import is_final, looks_final
from cgd.policy.plugins import CONTROL, PLUGINS, Plugins
from cgd.policy.secrets import is_secret_text
from cgd.policy.web import could_reveal, urls_in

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
    | zugangsdaten | schlüsselbund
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

# Labels of buttons and links whose effect cannot be taken back.
SENDS = re.compile(r"\b(?:ab)?senden\b|abschicken|\bsend\b", re.IGNORECASE)
COMMITS = re.compile(
    r"""
    kauf | bestell | bezahl | zahlungspflichtig | buchen | überweis | abonn | spenden
    | veröffentlich | \bposten\b | einreichen
    | lösch | entfern | verwerfen | nicht\ speichern | zurücksetzen | formatier | leeren
    | \berlaube | zulassen | bestätig | install | registrier
    | \bbuy\b | \border\b | \bpay\b | checkout | subscribe | donate | submit | publish
    | ^\W*post(?:\ now)?\W*$ | delete | remove | discard | don.t\ save | reset | erase | \bempty\b
    | allow | \bgrant | confirm | sign\ up | unlock | entsperr
    """,
    re.VERBOSE | re.IGNORECASE | re.MULTILINE,
)
# In a list of messages or files, "Ihre Bestellung" is a subject. Only a short command is a button.
COMMAND = re.compile(
    r"""
    ^\W*(?:[\w-]+\W+){0,2}
    (?:kaufen|bestellen|bezahlen|buchen|überweisen|abonnieren|spenden|veröffentlichen|posten
    |einreichen|löschen|entfernen|verwerfen|speichern|zurücksetzen|formatieren|leeren|erlauben
    |zulassen|bestätigen|installieren|registrieren|entsperren|(?:ab)?senden|abschicken
    |buy|order|pay|checkout|subscribe|donate|submit|publish|post|delete|remove|discard|save|reset
    |erase|empty|allow|grant|confirm|install|sign\ up|unlock|send)
    (?:\W+(?:now|all|button|knopf|symbol|icon|forever))*\W*$
    """,
    re.VERBOSE | re.IGNORECASE | re.MULTILINE,
)
# Labels that show that a click affects many things at once, such as "100 ausgewählt".
BULK = re.compile(
    r"\b\d{2,}\b.*\b(?:ausgewählt|markiert|selected)\b"
    r"|\b(?:alle[ns]?|ausgewählte\w*|all|selected)\b.*(?:verschieb|archiv|meld|weiterleit|move|forward)",
    re.IGNORECASE,
)
# Where something is dropped to delete it.
TRASH = re.compile(r"papierkorb|\btrash\b|\bbin\b", re.IGNORECASE)
# These close a whole program. A single tab can be opened again.
CLOSES = frozenset({"alt+f4", "ctrl+q", "ctrl+shift+w", "ctrl+shift+q"})
# With these, a question about unsaved changes is left or only looked at.
SAFE_IN_QUESTION = frozenset(
    {"escape", "tab", "shift+tab", "left", "right", "up", "down", "ctrl+s"}
)  # fmt: skip
SENDING_KEYS = frozenset({"ctrl+enter", "ctrl+shift+enter"})
# In a message program, Enter is enough. Browsers name the page in the title.
MESSENGERS = re.compile(
    r"whats\s?app|telegram|signal\b|discord|slack|\bteams\b|messenger|threema|mattermost"
    r"|\belement\b|\bchat\b",
    re.IGNORECASE,
)
# For a dictated message: Enter also opens the chat that was searched for, and there can be two
# recipients. More than that asks.
SENT_AT_MOST = 3
# In a terminal, everything else can run something.
HARMLESS_IN_TERMINAL = frozenset(
    {
        "tab", "escape", "up", "down", "left", "right", "home", "end", "pageup", "pagedown",
        "ctrl+c", "ctrl+shift+c", "ctrl+shift+t", "ctrl+l", "ctrl+shift+f",
    }
)  # fmt: skip
# Everything else with these keys starts programs, runs commands, locks or ends the session.
SYSTEM_KEYS = re.compile(r"(?:.*\+)?super(?:\+.*)?|ctrl\+alt\+.*|alt\+f[1238]|.*sysrq.*|.*print.*")
HARMLESS_SYSTEM_KEYS = frozenset(
    {"super+tab", "shift+super+tab", "super+up", "super+down", "super+left", "super+right"}
)
# What GNOME may do for a shortcut, by its own names. Everything else there ends the session, runs
# a command, takes a picture of the screen or starts a program that is not known here.
CALM = re.compile(
    r"""
    own | toggle-(?!on-all).* | (?:un)?maximize.* | minimize | raise.* | lower | show-desktop
    | (?:switch|cycle|move)-(?:to-workspace|to-monitor|windows|applications|group|panels
        |input-source).*
    | begin-(?:move|resize) | activate-window-menu | close
    | shift-overview.* | focus-active-notification | (?:screen|keyboard)-brightness.*
    | rotate-video-lock | volume-.* | mic-mute | play(?:back-.*)? | pause | stop | next | previous
    | magnifier.* | screenreader | on-screen-keyboard | (?:in|de)crease-text-size
    | toggle-contrast | touchpad-.* | rfkill.* | battery-status | control-center | calculator
    """,
    re.VERBOSE,
)
ENDS = re.compile(
    r"logout|shutdown|reboot|suspend|hibernate|power|screensaver|panel-run-dialog"
    r"|switch-to-session.*"
)
# In the quick settings and the settings, these end the session or stop all work.
SESSION = re.compile(
    r"aus-?schalten|herunterfahren|neu\s?start|abmelden|bereitschaft|ruhezustand|\bsperren\b"
    r"|benutzer\s+wechseln|power\s*off|shut\s*down|restart|log\s*out|suspend|hibernate"
    r"|screen\s*lock|\block\b|switch\s+user",
    re.IGNORECASE,
)
# In the settings, switches are harmless, but not what opens the computer to others, concerns
# accounts, or cannot be taken back.
OPENS_UP = re.compile(
    r"""
    remote\s+(?:login|desktop|control) | secure\s+shell | \bssh\b | fernzugriff | fernsteuer
    | (?:desktop|file|media|screen)\s+sharing | (?:bildschirm|datei|medien)freigabe
    | auto(?:matic|matische\ |-)?\s?(?:login|anmeldung) | administrator | systemverwalter
    | passwor[dt] | fingerprint | fingerabdruck | sperrbildschirm | bildschirmsperre
    | (?:automatic\s+)?screen\s+lock | device\s+security | (?:add|remove)\s+user
    | benutzer\s+(?:hinzufügen|entfernen)
    """,
    re.VERBOSE | re.IGNORECASE,
)
FINAL_SETTINGS = re.compile(
    r"lösch|entfern|zurücksetzen|vergessen|formatier|leeren|entsperr|install|delete|\bremove\b"
    r"|\breset\b|\bforget\b|erase|\bempty\b|unlock|clear\s+history",
    re.IGNORECASE,
)
# Programs that pass on what is typed to others.
SENDING = frozenset({"browser", "mail", "calendar", "apps"})

INTERRUPTED = "Du hast Maus oder Tastatur selbst benutzt. Soll CGD hier weitermachen?"
SENSITIVE_TEXT = (
    "Der Text kann sensible Daten aus dieser Sitzung enthalten. Prüfe Text und Programm: Manche "
    "Programme speichern ihn oder geben ihn weiter."
)
UNKNOWN_APP = (
    "CGD kann nicht erkennen, welches Programm im Vordergrund ist. Prüfe selbst, dass dort nichts "
    "Vertrauliches offen ist, auch kein Passwortfeld. Abhilfe: unter „Einstellungen → Plugins“ das "
    "Erkennen der Fenster einschalten."
)


NO_CONSENT = (
    "Mehr als den notwendigen Cookies stimmt CGD nicht ungefragt zu. Nimm „Nur essenzielle“ oder "
    "„Ablehnen“. Gibt es das nicht, lass das Banner stehen und sag es dem Nutzer. "
    "[CONSENT_BLOCKED]"
)


UNSAVED = (
    "Das Programm fragt gerade, ob etwas gespeichert werden soll. Welchen Knopf eine Taste dort "
    "auslöst, ist nicht sicher. Klicke „Speichern“ oder „Abbrechen“ an, oder drücke escape. "
    "Verworfen wird nur, wenn der Nutzer das sagt. [UNSAVED_CHANGES]"
)


WOULD_MARK_READ = (
    "Der Nutzer wollte nur wissen, was es Neues gibt. Ein Klick oder eine Eingabe in den "
    "Nachrichten könnte sie als gelesen markieren oder beantworten. Nimm check_messages, das liest "
    "nur die Chatliste, und antworte mit dem, was dort steht. [WOULD_MARK_READ]"
)
CHECK_CHAT = (
    "Noch nicht gesendet: Der letzte Schritt hatte keine bestätigte Wirkung, vielleicht ist ein "
    "anderer Chat offen. Sieh mit look_at_screen nach, ob oben im offenen Chat der richtige Name "
    "steht und was im Eingabefeld steht. Stimmt beides, sende, sonst öffne zuerst den richtigen "
    "Chat. [CHECK_CHAT]"
)
# These change which chats are listed, and nothing else.
CHAT_FILTERS = re.compile(
    r"\W*(?:alle|ungelesen|favoriten|gruppen|all|unread|favou?rites|groups)(?:\W+\d{1,3}\+?)?\W*",
    re.IGNORECASE,
)
HARMLESS_IN_MESSAGES = HARMLESS_SYSTEM_KEYS | CLOSES | {
    "escape", "f11", "alt+f10", "alt+tab", "ctrl+t", "ctrl+w", "ctrl+tab", "ctrl+shift+tab",
}  # fmt: skip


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
    if _touches_messages(wanted, action.plugin, action.request):
        return Decision("deny", WOULD_MARK_READ)
    decision = _decide(action, wanted, exposure, is_on=plugins.is_on(CONTROL))
    if exposure.was_interrupted and wanted.kind != "list":  # which touches nothing
        reason = f"{INTERRUPTED} {decision.reason}".strip()
        return replace(decision, outcome="ask", reason=reason, grantable=False)
    return decision


def _touches_messages(wanted: Control, plugin: str, request: str) -> bool:
    """Whether an input could open or change a chat, although the user only asks what is new."""
    if wanted.kind not in ("click", "keys", "text") or wanted.app in (SYSTEM, PANEL):
        return False
    is_untold = not wanted.window and plugin in ("", "browser")  # any page could be in front
    if not (is_untold or MESSENGERS.search(f"{wanted.app or wanted.assumed} {wanted.window}")):
        return False
    if not only_reads_messages(request):
        return False
    if wanted.kind == "keys":
        # Single letters turn the pages of a calendar. In a chat, they send nothing.
        is_letter = is_untold and len(wanted.text) == 1
        return not (is_letter or wanted.text in HARMLESS_IN_MESSAGES)
    lines = [line for line in wanted.text.splitlines() if line.strip()]
    is_filter = bool(lines) and all(map(CHAT_FILTERS.fullmatch, lines))
    return wanted.kind == "text" or wanted.is_drag or not is_filter


def _closing(wanted: Control, *, is_on: bool) -> Decision:
    """Belongs to operating programs: they ask themselves whether to save."""
    is_confidential = is_own(wanted.app, wanted.window) or _is_forbidden(wanted, None)
    if is_on and not is_confidential:
        return Decision("allow")
    reason = "Das Programm wird normal beendet. Ungespeichertes kann verloren gehen."
    return Decision("ask", reason, grantable=False)


def _decide(action: Action, wanted: Control, exposure: Exposure, *, is_on: bool) -> Decision:
    if wanted.kind == "close":
        return _closing(wanted, is_on=is_on)
    if wanted.kind == "secret":
        return _ask_once(
            f"Nur für dieses eine Mal in „{wanted.window or wanted.app}“. Gib es hier selbst ein: "
            "Es geht direkt in das Passwortfeld, die KI sieht es nicht, und es wird nicht "
            "gespeichert. Prüfe, dass das Fenster das richtige ist."
        )
    if wanted.kind in ("list", "arrange", "launch"):
        return Decision("allow")
    if wanted.kind in ("click", "keys", "text") and (question := _final(action, wanted, exposure)):
        return question
    if wanted.app or wanted.assumed:
        # CGD has brought an assumed program to the front itself, and nobody has touched anything.
        return Decision("allow")
    return Decision("ask", UNKNOWN_APP, grant="control", is_blind=True)


def _final(action: Action, wanted: Control, exposure: Exposure) -> Decision | None:
    """A question if an input could have an effect that cannot be taken back, otherwise None.

    Everything else belongs to operating a program, which the user has permitted with the plugins.
    """
    enters = wanted.enters or (wanted.kind == "keys" and wanted.text == "enter")
    is_sending = action.plugin in SENDING and not wanted.stays_local
    is_unknown = not (wanted.app or wanted.assumed)
    request = action.request or "\n".join(exposure.questions[-1:])
    if wanted.asks_to_save and not orders_discarding(request):
        if wanted.loses:
            return _ask_once("Damit geht verloren, was noch nicht gespeichert ist oder noch läuft.")
        if enters or (wanted.kind == "keys" and wanted.text not in SAFE_IN_QUESTION):
            return Decision("deny", UNSAVED)
    if wanted.runs:
        return _ask_once(f"Dieses Tastenkürzel führt einen Befehl aus: {wanted.runs}")
    if wanted.app == PANEL or wanted.is_settings:
        return _in_settings(wanted, request)
    if action.plugin == "terminal" and wanted.kind != "click":
        return _in_terminal(wanted, exposure)
    if wanted.kind == "text":
        could_run = is_unknown or (action.plugin == "editor" and not wanted.stays_local)
        if could_run and looks_final(wanted.text):
            return _ask_once("Vielleicht ist dort ein Terminal aktiv, in dem das als Befehl läuft.")
        if action.plugin == "browser" and any(
            could_reveal(url, exposure) for url in urls_in(wanted.text)
        ):
            return _ask_once(
                "Diese Adresse stammt weder von dir noch aus einer Suche und könnte etwas Privates "
                "enthalten. Der Betreiber der Seite sieht sie."
            )
    if wanted.kind == "keys":
        is_mail = action.plugin in ("mail", "calendar")
        if wanted.text == "shift+delete" and not wanted.stays_local:
            return _ask_once("Diese Tasten könnten etwas endgültig löschen.")
        if wanted.text in ("delete", "ctrl+d") and is_mail:
            return _ask_once("Diese Tasten könnten etwas löschen.")
    if wanted.consents and not orders_consent(request):
        return Decision("deny", NO_CONSENT)
    if wanted.is_drag and TRASH.search(wanted.text):
        return _ask_once("Damit landet etwas im Papierkorb.")
    if wanted.is_drag and action.plugin == "files" and not wanted.window_id:
        return _ask_once(
            "CGD kann nicht erkennen, ob die Datei dabei in einem anderen Programm landet."
        )
    if wanted.kind == "click" and BULK.search(wanted.text):
        return _ask_once("Das betrifft viele Einträge auf einmal.")
    opens = wanted.is_entry and not COMMAND.search(wanted.text)
    # "Nur notwendige Cookies zulassen" is what CGD always chooses.
    is_modest = all(is_button(ESSENTIAL, line) for line in wanted.text.splitlines() if line)
    if (
        wanted.kind == "click"
        and COMMITS.search(wanted.text)
        and not (opens or is_modest or wanted.loses)
    ):
        return _ask_once("Dieser Klick könnte etwas auslösen, das sich nicht zurücknehmen lässt.")
    question = exposure.questions[-1] if exposure.questions else ""
    # Without a title, only the user has said which page it is.
    place = f"{wanted.app or wanted.assumed} {wanted.window or question}"
    is_messenger = bool(MESSENGERS.search(place))
    if (
        (wanted.kind == "click" and SENDS.search(wanted.text) and not opens)
        or (wanted.kind == "keys" and wanted.text in SENDING_KEYS and (is_sending or is_unknown))
        or (enters and is_sending and is_messenger)
    ):
        is_ordered = not exposure.sent and orders_sending(question)
        is_dictated = (
            is_messenger and exposure.sent < SENT_AT_MOST and dictates_message(exposure.questions)
        )
        if (is_ordered or is_dictated) and not is_unknown:
            if is_messenger and exposure.is_unsure:
                return Decision("deny", CHECK_CHAT)
            return Decision("allow", sends=True)
        reason = "Damit geht eine Nachricht an andere hinaus. Prüfe Empfänger und Text."
        return replace(_ask_once(reason), sends=True)
    return None


def _in_settings(wanted: Control, request: str) -> Decision | None:
    """Sound, network, display and the like are everyday matters, and can be set back."""
    if wanted.becomes_command:
        said = f" {' '.join(request.casefold().split())} "
        text = " ".join(wanted.text.casefold().split())
        is_said = len(text) > 2 and re.search(rf"(?<!\w){re.escape(text)}(?!\w)", said)
        if not is_said or is_final(wanted.text) or looks_final(wanted.text):
            return _ask_once(
                "Der Text kann zum Befehl eines Tastenkürzels werden. Er läuft dann bei jedem "
                "Druck auf die Tasten, mit allen deinen Rechten."
            )
    if wanted.kind != "click":
        return None
    text = f"{wanted.text}\n{wanted.beside}"
    if SESSION.search(wanted.text):
        return _ask_once("Das beendet die Sitzung oder sperrt den Bildschirm.")
    if wanted.is_settings and OPENS_UP.search(text):
        return _ask_once("Das betrifft Konten, die Sperre oder den Zugriff von außen.")
    if FINAL_SETTINGS.search(wanted.text):
        return _ask_once("Dieser Klick könnte etwas auslösen, das sich nicht zurücknehmen lässt.")
    return None


def _in_terminal(wanted: Control, exposure: Exposure) -> Decision | None:
    """There, an input can run as a command, with all rights of the user."""
    if wanted.kind == "keys" and wanted.text in HARMLESS_IN_TERMINAL:
        return None
    if wanted.kind == "keys" and CALM.fullmatch(wanted.triggers):
        return None  # GNOME takes these before the terminal sees them
    if wanted.kind == "keys" and wanted.text in CLOSES - {"ctrl+q"}:
        return None  # for the window, not for what runs in it
    if wanted.kind == "text" and MENTIONED.search(wanted.text):
        return Decision("deny", "Auf .env-Dateien und SSH-Schlüssel greift CGD nie zu.")
    reason = "Was hier eingegeben wird, kann im Terminal als Befehl laufen."
    is_single = exposure.web or (wanted.kind == "text" and is_final(wanted.text))
    return Decision("ask", reason, grantable=not is_single, grant="terminal", is_critical=True)


def is_own(app: str, window: str) -> bool:
    return bool(OWN_WINDOW.search(window) or OWN_WINDOW.search(app))


def refusal(wanted: Control, grant: Grant | None = None) -> str | None:
    """What never happens, whatever the user has turned on.

    With a grant for the session, confidential windows may be looked at, but never operated.
    """
    for app, title in wanted.windows:
        if reason := refusal(Control("switch", app, title), grant):
            return reason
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
        is_known = wanted.records or wanted.runs or CALM.fullmatch(wanted.triggers)
        is_closed = SYSTEM_KEYS.fullmatch(keys) and keys not in HARMLESS_SYSTEM_KEYS
        if ENDS.fullmatch(wanted.triggers) or (is_closed and not is_known):
            return (
                f"{keys} ist gesperrt, weil es die Sitzung beendet, Befehle oder unbekannte "
                "Programme startet. Für Programme nimm open_app, für Einstellungen open_settings."
            )
    if wanted.kind == "text" and wanted.app == PANEL:
        return "Im Systempanel gibt es nichts einzutippen. Zugangsdaten gibt der Nutzer selbst ein."
    return None


def _is_forbidden(wanted: Control, grant: Grant | None) -> bool:
    open_ = grant.on_screen if grant and wanted.kind in ("look", "scroll", "switch") else None
    if SYSTEM_DIALOGS.search(wanted.app) or MENTIONED.search(wanted.window):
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


def _ask_once(reason: str) -> Decision:
    return Decision("ask", reason, grantable=False, is_critical=True)

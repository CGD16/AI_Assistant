"""Decides, without a model, which requests need a plan and what an answer admits."""

import re

from cgd.domain.grants import ATTACHED, QUOTED

SOURCES = (
    r"(?:pdfs?|dateien|dokumente?n?|unterlagen|rechnung(?:en)?|belege?n?|verträge?n?|vertrag"
    r"|angebote?n?|berichte?n?|protokolle?n?|mails?|e-?mails|nachrichten|termine?n?|tabellen?"
    r"|ordnern?|fenstern?|seiten|webseiten|quellen|anbietern?|modellen?|produkten?|preise?n?"
    r"|tarife?n?|kontoausz[uü]ge?n?|notizen|anhänge?n?|files|documents|invoices|contracts"
    r"|pages|sources|offers|prices)"
)
COMPARES = re.compile(
    r"\b(?:vergleich\w*|gegenüber(?:zu)?stell\w*|stell\w*\b.*\bgegenüber|gleich\w*\b.*\bab"
    r"|ab(?:zu)?gleich\w*|unterschiede?n?\ zwischen|compare|reconcile)\b",
    re.IGNORECASE,
)
MAKES = (
    r"(?:erstell\w*|schreib\w*|mach\w*|verfass\w*|bereite\w*|fertig\w*|generier\w*|create|write"
    r"|prepare|make)"
)
REPORT = (
    r"(?:\w*bericht|\w*report|\w*auswertung|\w*analyse|\w*übersicht|\w*aufstellung"
    r"|gesamtsumme|steuererklärung|overview|analysis)"
)
REPORTS = re.compile(
    rf"\b{MAKES}\b[^.!?\n]*\b{REPORT}\b|\b{REPORT}\b[^.!?\n]*\b{MAKES}\b"
    r"|\banalysier\w*|\bwerte\b[^.!?\n]*\baus\b|\baus(?:zu)?werten\b|\banaly[sz]e\b",
    re.IGNORECASE,
)
EVERY = re.compile(
    r"\b(?:alle[nr]?|sämtliche[nr]?|jede[nrsm]?|mehrere[nr]?|beide[nr]?|all|every|each|both"
    r"|(?:zwei|drei|vier|fünf|\d+)(?!\.))\b",
    re.IGNORECASE,
)
PROCESSES = re.compile(
    r"\b(?:summier\w*|zusammen(?:zu)?(?:rechn|zähl|fass)\w*|(?:fass|rechne|zähl)\w*\b.*\bzusammen"
    r"|gesamt\w*|insgesamt|durchschnitt\w*|berechne\w*|prüf\w*|überprüf\w*|kontrollier\w*"
    r"|extrahier\w*|sortier\w*|ordnen?\b|total|average|summari[sz]e|check|extract)\b",
    re.IGNORECASE,
)
SOURCE = re.compile(rf"\b\w*{SOURCES}\b", re.IGNORECASE)
NEXT = re.compile(
    r"\b(?:zuerst|zunächst|danach|anschließend|dann|daraufhin|abschließend|zum\ schluss"
    r"|zuletzt|first|then|afterwards|finally)\b",
    re.IGNORECASE,
)
# Different kinds of work, not of handling a program. Three of them make a chain.
WORK = tuple(
    re.compile(rf"\b(?:{words})\b", re.IGNORECASE)
    for words in (
        r"such(?:e|en)?|finde|find|search",
        r"lies|lese|lesen|read|durchgeh\w*|geh\b[^.!?\n]*\bdurch",
        r"erstell\w*|schreib\w*|mach|mache|verfass\w*|speicher\w*|leg\w*\b[^.!?\n]*\ban"
        r"|bau|baue|programmier\w*|implementier\w*|entwickle|entwickeln|create|write|build",
        r"fass\w*\b[^.!?\n]*\bzusammen|zusammenfass\w*|summari[sz]e",
        r"rechne\w*|berechne\w*|zähl\w*|calculate|count",
        r"teste|testen|probier\w*\b[^.!?\n]*\baus|test\ it",
        r"beheb\w*|reparier\w*|korrigier\w*|debugg?\w*|verbesser\w*|optimier\w*|refa[ck]tor\w*"
        r"|überarbeit\w*|fix|improve",
        r"sortier\w*|ordne|verschieb\w*|kopier\w*|benenn\w*|sort|move|copy",
        r"trag\w*\b[^.!?\n]*\bein|ergänz\w*|aktualisier\w*|update",
    )
)
# The user asks for this way of working. A plan for a holiday is a result, not a way of working.
AGENT = re.compile(
    r"\b(?:arbeite|geh|mach|nutze?|benutze?|verwende|work|use)\b(?![^.!?\n]*\b(?:nicht|kein\w*|ohne"
    r"|not|no)\b)[^.!?\n]{0,40}\b(?:agentisch\w*|agentic\w*|agent(?:en)?[- ]?modus|agent\ mode)\b"
    r"|\b(?:arbeite|geh)\b[^.!?\n]{0,40}\bschritt\ für\ schritt\b"
    r"|\bmach\w*\ (?:(?:dir|zuerst|erst|zunächst|bitte|mal)\ )*einen\ plan\b"
    r"(?!\ (?:für|zu[rm]?|von)\b)"
    r"|\bmake\ a\ plan\ first\b",
    re.IGNORECASE,
)
LISTED = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+\S", re.MULTILINE)
WANTS_ALL = re.compile(
    r"\b(?:alle[nr]?|sämtliche[nr]?|jede[nrsm]?|all|every|each)\b", re.IGNORECASE
)

ADMITS = re.compile(
    r"\bnicht\b[^.!?\n]{0,60}\b(?:vollständig|ganz|alle[sn]?|gelesen|geprüft|gefunden|lesbar"
    r"|öffnen|geöffnet|sicher|belegt|geklappt|möglich|bestätig\w*|erreich\w*|eindeutig)\b"
    r"|\bunvollständig|\bunsicher|\bunklar|\bfehlt\b|\bfehlen\b|\bfehlgeschlagen|\bgescheitert"
    r"|\bkeine?n?\b[^.!?\n]{0,60}\b(?:gefunden|finden|vorhanden|vor)\b"
    r"|\b(?:gibt\ es|es\ gibt)\b[^.!?\n]{0,40}\bkein"
    r"|\b(?:konnte|kann|ließ)\b[^.!?\n]{0,120}\bnicht\b|\bnur\ (?:die\ erste|einen?\ teil|teil)"
    r"|\bteilweise\b|\babgeschnitten|\bschlecht\ (?:zu\ )?les|\boffen\ geblieben|\bohne\ gewähr"
    r"|\b(?:incomplete|missing|could\ not|couldn't|cannot|unable|not\ sure|failed|partially)\b",
    re.IGNORECASE,
)


def needs_plan(question: str) -> str:
    """Why a request is worth a plan, or an empty text. Costs no time, unlike asking a model."""
    files = found[0].count("[Anhang:") if (found := ATTACHED.search(question)) else 0
    text = QUOTED.sub(" ", ATTACHED.sub("", question)).strip()
    has_sources = files > 0 or SOURCE.search(text) is not None
    if AGENT.search(text):
        return "vom Nutzer gewünscht"
    if len(LISTED.findall(text)) >= 3:
        return "mehrere Aufträge"
    if COMPARES.search(text) and (files > 1 or has_sources):
        return "Vergleich"
    if REPORTS.search(text) and has_sources:
        return "Bericht oder Auswertung"
    if has_sources and PROCESSES.search(text) and (files > 1 or EVERY.search(text)):
        return "mehrere Quellen"
    if len({m[0].lower() for m in NEXT.finditer(text)}) >= 2:
        return "mehrere Schritte"
    if sum(kind.search(text) is not None for kind in WORK) >= 3:
        return "mehrere Schritte"
    return ""


def wants_all(question: str) -> bool:
    return WANTS_ALL.search(QUOTED.sub(" ", question)) is not None


def admits_a_gap(answer: str) -> bool:
    """Whether an answer says itself that something is missing, failed or uncertain."""
    return ADMITS.search(answer) is not None

"""Applications that run in the browser, and how to recognise their pages by the title."""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

ALIKE = 0.87  # "Notions" is Notion, but "Nation" is not
SEPARATOR = re.compile(r"\s+[-–—|·•/]\s+|:\s+")
COUNT = re.compile(r"^\s*(?:\(\d+\+?\)|[*●•])\s*")
WRAPPING = re.compile(
    r"^(?:die|the)\s+|[\s-]+(?:web[\s-]?)?(?:app|anwendung|webanwendung|website|webseite)$"
    r"|\s+(?:im\s+(?:browser|web)|web)$",
    re.IGNORECASE,
)
SEARCHES = re.compile(
    r"google[ -](?:suche|search)|\bbing\b|duckduckgo|startpage|ecosia|wikipedia", re.IGNORECASE
)
ADDRESS = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:[/?#]\S*)?", re.IGNORECASE)
LOGIN = re.compile(
    r"\b(?:anmeld(?:en|ung)|einloggen|log\s?in|sign\s?in|signin|google accounts|google konten)\b",
    re.IGNORECASE,
)
BROKEN = re.compile(
    r"^(?:problem loading page|server not found|page not found|404\b|50[0234]\b"
    r"|(?:fehler|error|warnung|warning):"
    r"|fehler: |seiten-ladefehler|seite nicht gefunden|server nicht gefunden|privacy error"
    r"|datenschutzfehler|this site can.t be reached)",
    re.IGNORECASE,
)

Page = Literal["shown", "login", "broken", "other"]


@dataclass(frozen=True, slots=True)
class WebApp:
    name: str
    url: str
    names: frozenset[str]  # what people call it, and what its pages call themselves

    def is_in(self, title: str) -> bool:
        """Whether a title names the application itself, not only something about it."""
        if SEARCHES.search(title):
            return False
        return any(_plain(part) in self.names for part in SEPARATOR.split(title))

    def is_tab(self, title: str) -> bool:
        """Like `is_in`, but also while it loads, or if it asks for a login."""
        host = self.url.partition("://")[2].partition("/")[0].removeprefix("www.")
        text = title.casefold()
        owner = host.split(".")[-2]
        is_login = LOGIN.search(title) is not None and owner in text
        return self.is_in(title) or is_login or text.startswith((host, f"www.{host}"))

    def page(self, title: str) -> Page:
        """What a page shows that was opened for this application."""
        if BROKEN.search(title.strip()):
            return "broken"
        if ADDRESS.fullmatch(title.strip()):
            return "other"  # until it has loaded, a page is called like its address
        if LOGIN.search(title):
            return "login"
        text = title.casefold()
        is_named = any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) for name in self.names)
        return "shown" if is_named else "other"


def _plain(text: str) -> str:
    return " ".join(COUNT.sub("", text).casefold().split())


def web_app(name: str, url: str, *more: str) -> WebApp:
    return WebApp(name, url, frozenset(map(_plain, (name, *more))))


# Fixed addresses without any data in them. Password managers and banks are missing on purpose.
KNOWN = (
    web_app("Gmail", "https://mail.google.com", "google mail", "googlemail"),
    web_app("Google Kalender", "https://calendar.google.com", "google calendar", "gcal"),
    web_app("Google Drive", "https://drive.google.com", "google laufwerk"),
    web_app("Google Docs", "https://docs.google.com/document", "google dokumente"),
    web_app("Google Sheets", "https://docs.google.com/spreadsheets", "google tabellen"),
    web_app("Google Slides", "https://docs.google.com/presentation", "google präsentationen"),
    web_app("Google Maps", "https://www.google.com/maps"),
    web_app("Google Fotos", "https://photos.google.com", "google photos"),
    web_app("Google Notizen", "https://keep.google.com", "google keep"),
    web_app("Google Meet", "https://meet.google.com"),
    web_app("Google Übersetzer", "https://translate.google.com", "google translate"),
    web_app("Google Kontakte", "https://contacts.google.com", "google contacts"),
    web_app("Gemini", "https://gemini.google.com", "google gemini"),
    web_app("NotebookLM", "https://notebooklm.google.com"),
    web_app("YouTube Music", "https://music.youtube.com"),
    web_app("YouTube", "https://www.youtube.com"),
    web_app("Outlook", "https://outlook.live.com/mail", "microsoft outlook", "hotmail"),
    web_app("Microsoft Teams", "https://teams.microsoft.com", "teams"),
    web_app("OneDrive", "https://onedrive.live.com", "microsoft onedrive"),
    web_app("Excel", "https://excel.cloud.microsoft", "microsoft excel"),
    web_app("Word", "https://word.cloud.microsoft", "microsoft word"),
    web_app("PowerPoint", "https://powerpoint.cloud.microsoft", "microsoft powerpoint"),
    web_app("Microsoft To Do", "https://to-do.office.com", "to do", "microsoft todo"),
    web_app("iCloud", "https://www.icloud.com", "apple icloud"),
    web_app("Notion", "https://www.notion.so"),
    web_app("Figma", "https://www.figma.com"),
    web_app("Canva", "https://www.canva.com"),
    web_app("Miro", "https://miro.com/app"),
    web_app("Trello", "https://trello.com"),
    web_app("Asana", "https://app.asana.com"),
    web_app("Jira", "https://www.atlassian.com/software/jira"),
    web_app("Linear", "https://linear.app"),
    web_app("Todoist", "https://app.todoist.com"),
    web_app("Airtable", "https://airtable.com"),
    web_app("Dropbox", "https://www.dropbox.com"),
    web_app("Overleaf", "https://www.overleaf.com"),
    web_app("Slack", "https://app.slack.com"),
    web_app("Discord", "https://discord.com/app"),
    web_app("WhatsApp", "https://web.whatsapp.com", "whatsapp web"),
    web_app("Telegram", "https://web.telegram.org", "telegram web"),
    web_app("Zoom", "https://app.zoom.us", "zoom workplace"),
    web_app("Spotify", "https://open.spotify.com", "spotify web player"),
    web_app("SoundCloud", "https://soundcloud.com"),
    web_app("Netflix", "https://www.netflix.com"),
    web_app("Prime Video", "https://www.primevideo.com", "amazon prime video"),
    web_app("Disney+", "https://www.disneyplus.com", "disney plus"),
    web_app("Twitch", "https://www.twitch.tv"),
    web_app("GitHub", "https://github.com"),
    web_app("GitLab", "https://gitlab.com"),
    web_app("Google Colab", "https://colab.research.google.com", "colab"),
    web_app("Kaggle", "https://www.kaggle.com"),
    web_app("Hugging Face", "https://huggingface.co", "huggingface"),
    web_app("ChatGPT", "https://chatgpt.com"),
    web_app("Claude", "https://claude.ai", "claude ai"),
    web_app("Perplexity", "https://www.perplexity.ai"),
    web_app("DeepL", "https://www.deepl.com/translator", "deepl übersetzer"),
    web_app("LinkedIn", "https://www.linkedin.com"),
    web_app("Instagram", "https://www.instagram.com"),
    web_app("Facebook", "https://www.facebook.com"),
    web_app("Reddit", "https://www.reddit.com"),
    web_app("Pinterest", "https://www.pinterest.com"),
    web_app("X", "https://x.com", "twitter"),
    web_app("TikTok", "https://www.tiktok.com"),
    web_app("Amazon", "https://www.amazon.de"),
    web_app("eBay", "https://www.ebay.de"),
)
ADDRESSES = frozenset(app.url for app in KNOWN)


def named(wanted: str) -> WebApp | None:
    """The application of this name, also if it is misheard a little."""
    text = _plain(WRAPPING.sub("", wanted.strip()))
    for app in KNOWN:
        if text in app.names:
            return app
    if len(text) < 5:
        return None
    rated = [
        (SequenceMatcher(None, text, name).ratio(), app)
        for app in KNOWN
        for name in app.names
        if len(name) >= 5
    ]
    best, found = max(rated, key=lambda hit: hit[0])
    return found if best >= ALIKE else None

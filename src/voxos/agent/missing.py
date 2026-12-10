"""An app that isn't installed: ask once before doing something else instead (decision D1).

"open zoom" with no Zoom: "Zoom isn't installed. Open Zoom's website instead?" Yes opens zoom.us in the browser; no,
or no answer, does nothing. A browser that isn't installed ("open chrome and go to github" with only Safari) offers
the browser that is: "Google Chrome isn't installed. Use Safari instead?", and the rest of the request happens there.
Nothing is substituted silently: the user said one app, so anything else is their call.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from voxos.core.types import Action

BROWSERS = ("Safari", "Google Chrome", "Firefox", "Arc", "Microsoft Edge", "Brave Browser", "Opera", "Vivaldi")

# the web version of apps people open (only these are offered: a name that isn't a known app offers nothing)
WEBSITES = {
    "spotify": "https://open.spotify.com", "zoom.us": "https://zoom.us", "zoom": "https://zoom.us",
    "discord": "https://discord.com/app", "notion": "https://www.notion.so", "whatsapp": "https://web.whatsapp.com",
    "slack": "https://app.slack.com", "figma": "https://www.figma.com", "telegram": "https://web.telegram.org",
    "microsoft teams": "https://teams.microsoft.com", "microsoft word": "https://www.office.com",
    "microsoft excel": "https://www.office.com", "microsoft powerpoint": "https://www.office.com",
    "microsoft outlook": "https://outlook.live.com", "outlook": "https://outlook.live.com",
    "trello": "https://trello.com", "todoist": "https://app.todoist.com", "evernote": "https://evernote.com",
    "skype": "https://web.skype.com", "obsidian": "https://obsidian.md", "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai", "dropbox": "https://www.dropbox.com", "1password": "https://my.1password.com",
    "canva": "https://www.canva.com", "asana": "https://app.asana.com", "postman": "https://web.postman.co",
    "webex": "https://web.webex.com", "tidal": "https://listen.tidal.com",
}
# how an app is said back ("zoom.us" is the app's file name, not what people call it)
SPOKEN = {"zoom.us": "Zoom", "Google Chrome": "Chrome"}
# apps that are only on the Mac: there is no website to offer
_NO_WEB = {"terminal", "finder", "xcode", "calculator", "photos", "preview", "textedit", "system settings", "iterm",
           "activity monitor", "keynote", "pages", "numbers", "garageband", "imovie", "quicktime player", "automator",
           "notes", "messages", "facetime", "reminders", "calendar", "music", "mail", "voxos", "visual studio code",
           "cursor", "docker", "warp"}


def spoken(app: str) -> str:
    return SPOKEN.get(app, app)


def website(app: str) -> str | None:
    """The web version of an app, or None when it has none (a Mac-only app)."""
    low = re.sub(r"\.app$", "", (app or "").strip().lower())
    if not low or low in _NO_WEB:
        return None
    return WEBSITES.get(low)             # only apps known to have one: "sleep" or "report.docx" isn't an app


def is_browser(app: str) -> bool:
    low = (app or "").strip().lower()
    return any(low == b.lower() or low == b.lower().split()[-1] for b in BROWSERS) or low in ("chrome", "edge", "brave")


def substitute(app: str, installed: list[str]) -> tuple[str, Action] | None:
    """(the question, the step that replaces opening app) for an app that isn't installed, or None when there is
    nothing to offer instead."""
    name = spoken(app)
    if is_browser(app):
        other = next((b for b in BROWSERS if b in installed), None)
        if other is None:
            return None
        return (f"{name} isn't installed. Use {spoken(other)} instead?",
                Action("open_app", {"name": other}, why=f"{name} isn't installed; the user said to use {other}"))
    site = website(app)
    if site is None:
        return None
    return (f"{name} isn't installed. Open {name}'s website instead?",
            Action("open_url", {"url": site}, why=f"{name} isn't installed; the user said to use its website"))


def missing_app(step_error: str | None) -> str | None:
    """The app a failed open_app / focus_app named, when it failed for not being installed."""
    m = re.search(r"no app named '([^']+)' is installed", step_error or "")
    return m.group(1) if m else None


def site_of(url: str) -> str:
    host = (urlparse(url if "//" in url else "https://" + url).hostname or "").lower()
    return host.removeprefix("www.")


def same_app(a: str, b: str) -> bool:
    x, y = (a or "").strip().lower(), (b or "").strip().lower()
    if not x or not y:
        return False
    return x == y or x.split()[-1] == y.split()[-1]


def retarget(rest: list[Action], app: str, other: str) -> None:
    """The rest of the plan, in the app used instead: 'open chrome and go to github' goes to github in Safari."""
    for a in rest:
        for k in ("app", "browser", "name"):
            v = (a.args or {}).get(k)
            if isinstance(v, str) and same_app(v, app):
                a.args[k] = other


def named_missing(text: str, installed: list[str], catalog: dict[str, str]) -> list[str]:
    """Apps the request names that aren't installed ("play something on spotify" with no Spotify): catalog maps
    what people say to an app's name."""
    from voxos.executors.apps import resolve_app
    low = (text or "").lower()
    out: list[str] = []
    for said, app in sorted(catalog.items(), key=lambda kv: -len(kv[0])):
        if not re.search(rf"(?<![\w.]){re.escape(said)}(?![\w.])", low):
            continue
        if resolve_app(app, installed) is not None or resolve_app(said, installed) is not None:
            continue
        if app not in out and (website(app) or is_browser(app)):
            out.append(app)
    return out


def stands_in_for(action: Action, app: str, installed: list[str]) -> bool:
    """Whether an LLM step does something else in place of the missing app: its website, another browser, or another
    installed app of the same kind (Music for Spotify)."""
    a = action.args or {}
    if action.tool == "open_url":
        host = site_of(str(a.get("url") or ""))
        slug = re.sub(r"[^a-z0-9]+", "", spoken(app).lower())
        site = website(app)
        return bool(host) and (bool(slug) and slug in host.replace(".", "") or (site is not None and site_of(site) == host))
    if action.tool in ("open_app", "focus_app"):
        name = str(a.get("name") or "")
        return bool(name) and not same_app(name, app) and (
            (is_browser(app) and is_browser(name)) or (app.lower() == "spotify" and name.lower() == "music"))
    return False

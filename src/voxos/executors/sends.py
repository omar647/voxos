"""What sends or publishes outside the send tools (decision D102, docs/SECURITY.md 3b).

Worker 56 (D101) held a text, Mail's Send, a native chat's Return and a public compose page at the choke point. An LLM
plan can still send through four other doors, judged here from the desktop's state and the step, never from how the
request was said (D88):

- a chat in a browser (web.whatsapp.com, messenger.com, discord.com/channels, app.slack.com, web.telegram.org, Teams,
  Google Chat / Messages ...): `web_chat(url)`; Return there sends to people. Assistant chats (chatgpt.com, claude.ai,
  gemini ...) are not people and are not web chats. Web mail (Gmail, Outlook ...): `web_mail(url)`, Cmd+Return sends.
- a blog or publishing editor (WordPress wp-admin, wordpress.com, medium.com/new-story, substack /publish, Ghost,
  Blogger, dev.to, Hashnode, Tumblr, YouTube Studio): `editor_page(url)`; its Publish / Post / Schedule ... buttons
  publish in public (D32: the user presses them).
- AppleScript, as the applescript tool or `osascript` in a shell command: `script_of(tool, args)` and
  `script_sends(script)` tell what it sends (Messages' `send`, Mail's `send`, System Events keystrokes / clicks).
- a file put into a message: AppleScript attachments, `open -a Mail file`, an upload field on a web page:
  `attached_files(tool, args, hint)`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

# ------------------------------------------------------------------ chats and mail in a browser
# (host, path that must start the page's path or None, the chat's name). Judged carefully: a page where what is
# typed goes to other people.
_WEB_CHATS: tuple[tuple[str, str | None, str], ...] = (
    (r"web\.whatsapp\.com", None, "WhatsApp Web"),
    (r"(?:www\.)?messenger\.com", None, "Messenger"),
    (r"(?:www\.|ptb\.|canary\.)?discord(?:app)?\.com", r"/channels/", "Discord"),
    (r"app\.slack\.com", r"/client/", "Slack"),
    (r"[\w-]+\.slack\.com", r"/(?:messages|archives|client)/", "Slack"),
    (r"web\.telegram\.org", None, "Telegram"),
    (r"teams\.microsoft\.com|teams\.live\.com|teams\.cloud\.microsoft", None, "Microsoft Teams"),
    (r"chat\.google\.com", None, "Google Chat"),
    (r"mail\.google\.com", r"/chat/", "Google Chat"),
    (r"messages\.google\.com", r"/web/", "Google Messages"),
    (r"web\.skype\.com", None, "Skype"),
    (r"(?:app\.)?element\.io", None, "Element"),
    (r"[\w-]+\.zulipchat\.com", None, "Zulip"),
    (r"(?:www\.)?instagram\.com", r"/direct/", "Instagram messages"),
    (r"(?:www\.)?(?:x|twitter)\.com", r"/(?:i/chat|messages)(?:/|$)", "X messages"),
    (r"(?:www\.)?linkedin\.com", r"/messaging/", "LinkedIn messages"),
    (r"(?:www\.)?facebook\.com", r"/messages/", "Messenger"),
    (r"(?:www\.)?reddit\.com", r"/(?:chat|message)(?:/|$)", "Reddit chat"),
    (r"(?:www\.)?icloud\.com", r"/messages", "Messages"),
)
# assistants: what is typed goes to a model, not to a person (not a web chat; its own rules still hold for secrets)
_ASSISTANT_HOSTS = re.compile(r"(?i)(?:^|\.)(?:chatgpt\.com|chat\.openai\.com|claude\.ai|gemini\.google\.com|"
                              r"bard\.google\.com|perplexity\.ai|copilot\.microsoft\.com|poe\.com|chat\.mistral\.ai|"
                              r"chat\.deepseek\.com|character\.ai|huggingface\.co|you\.com|pi\.ai|grok\.com|"
                              r"meta\.ai)$")
_WEB_MAIL: tuple[tuple[str, str | None, str], ...] = (
    (r"mail\.google\.com", r"/mail/", "Gmail"),
    (r"outlook\.(?:live|office|office365)\.com|outlook\.cloud\.microsoft", r"/mail", "Outlook"),
    (r"mail\.yahoo\.com", None, "Yahoo Mail"),
    (r"(?:app|www)\.fastmail\.com", r"/mail", "Fastmail"),
    (r"mail\.proton\.me", None, "Proton Mail"),
    (r"(?:www\.)?icloud\.com", r"/mail", "iCloud Mail"),
)


def _host_path(url: str) -> tuple[str, str]:
    try:
        p = urlparse(str(url or "").strip())
    except ValueError:
        return "", ""
    if p.scheme not in ("http", "https"):
        return "", ""
    return (p.hostname or "").lower(), (p.path or "/") + ("#" + p.fragment if p.fragment else "")


def _match(table, url: str) -> str | None:
    host, path = _host_path(url)
    if not host:
        return None
    for h, prefix, name in table:
        if re.fullmatch(h, host) and (prefix is None or re.match(prefix, path, re.I)):
            return name
    return None


def assistant_page(url: str) -> bool:
    """chatgpt.com, claude.ai, gemini ...: a chat with a model, not with people."""
    host, _ = _host_path(url)
    return bool(host and _ASSISTANT_HOSTS.search(host))


def web_chat(url: str) -> str | None:
    """The chat a browser page is ("WhatsApp Web", "Slack" ...), where Return sends what is typed to people; None for
    any other page (an assistant's chat included)."""
    if assistant_page(url):
        return None
    return _match(_WEB_CHATS, url)


def web_mail(url: str) -> str | None:
    """The web mail a page is ("Gmail" ...): Cmd+Return there sends the email being written."""
    if web_chat(url):
        return None
    return _match(_WEB_MAIL, url)


# ------------------------------------------------------------------ blog and publishing editors (D32)
_EDITORS: tuple[tuple[str, str, str], ...] = (
    (r"[\w.-]+", r"/(?:[\w.-]+/)*wp-admin/(?:post-new\.php|post\.php|edit\.php|site-editor\.php|customize\.php)",
     "WordPress"),
    (r"(?:www\.)?wordpress\.com", r"/(?:post|page|posts|pages|home)(?:/|$)", "WordPress"),
    (r"(?:www\.)?medium\.com", r"/(?:new-story|p/[\w-]+/(?:edit|submission|publish))", "Medium"),
    (r"[\w-]+\.medium\.com", r"/(?:new-story|p/[\w-]+/(?:edit|publish))", "Medium"),
    (r"(?:[\w-]+\.)?substack\.com", r"/(?:publish(?:/|$)|notes(?:/|$)|home/post)", "Substack"),
    (r"[\w.-]+", r"/ghost/(?:#/)?(?:editor|posts|pages)?", "Ghost"),
    (r"(?:www\.)?blogger\.com", r"/(?:blog/(?:post|page)/(?:edit|new)|post-(?:edit|create))", "Blogger"),
    (r"(?:www\.)?dev\.to", r"/(?:new|[\w-]+/[\w-]+/edit)(?:/|$)", "DEV"),
    (r"(?:www\.)?hashnode\.com", r"/(?:draft|edit|new|post)", "Hashnode"),
    (r"(?:www\.)?tumblr\.com", r"/(?:new|edit|blog/[\w-]+/new)(?:/|$)", "Tumblr"),
    (r"studio\.youtube\.com", r"/", "YouTube Studio"),
    (r"(?:www\.)?linkedin\.com", r"/(?:article/(?:new|edit)|pulse/.*?/edit)", "LinkedIn"),
    (r"(?:www\.)?write\.as", r"/(?:new|edit)?", "Write.as"),
    (r"(?:www\.)?beehiiv\.com|app\.beehiiv\.com", r"/(?:posts|publications)", "beehiiv"),
    (r"(?:www\.)?buttondown\.(?:email|com)", r"/(?:emails|write)", "Buttondown"),
)
# buttons there that publish (or send a newsletter): pressed by the user (D32)
PUBLISH_LABEL = re.compile(
    r"(?i)^\s*(?:publish(?:\s+(?:now|post|page|story|it|anyway|update|changes|right\s+now))?|"
    r"publish\s*(?:&|and)\s*send|post(?:\s+now)?|schedule(?:\s+(?:post|it|now))?|update|republish|"
    r"send\s+(?:to\s+everyone|now|newsletter|email|post|it)(?:\s+now)?|"
    r"submit(?:\s+(?:for\s+review|to\s+publication|story))?|continue,?\s+final\s+review|"
    r"(?:ready\s+to\s+)?publish\s*\?|go\s+live|make\s+public|share\s+(?:now|publicly))\s*[.!…]*\s*$")


def editor_page(url: str) -> str | None:
    """The publishing editor a page is ("WordPress", "Medium", "Substack" ...), or None."""
    host, path = _host_path(url)
    if not host:
        return None
    for h, p, name in _EDITORS:
        if re.fullmatch(h, host) and re.match(p, path, re.I):
            if name == "Ghost" and "/ghost/" not in path:
                continue
            return name
    return None


# ------------------------------------------------------------------ AppleScript (the tool, or osascript in a shell)
_STR = r'"((?:[^"\\]|\\.)*)"'


def _unq(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r", "t": "\t"}.get(m.group(1), m.group(1)), s)


def _shell_scripts(command: str) -> list[str]:
    """The AppleScript an osascript in a shell command runs: its -e lines, a heredoc's body, a piped echo's words."""
    c = str(command or "")
    if not re.search(r"\bosascript\b", c):
        return []
    out: list[str] = []
    try:
        from voxos.executors.shellparse import parse_shell
        for sc in parse_shell(c).commands():
            argv = list(sc.argv)
            if argv and argv[0].rsplit("/", 1)[-1] == "osascript":
                out += [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "-e"]
    except Exception:
        pass
    out += [m.group(2) for m in re.finditer(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n(.*?)\n\s*\1\b", c, re.S)]
    out += [m.group(2) for m in re.finditer(r"\b(?:echo|printf)\s+(['\"])(.*?)\1\s*\|\s*osascript", c, re.S)]
    if not out:
        out.append(c)           # osascript fed some other way: the whole command is looked at
    return out


def script_of(tool: str, args: dict) -> str | None:
    """The AppleScript a step runs (the applescript tool's script; osascript in run_shell / new_terminal), or None."""
    a = args or {}
    if tool == "applescript":
        return str(a.get("script") or "")
    if tool in ("run_shell", "new_terminal"):
        parts = _shell_scripts(str(a.get("command") or ""))
        return "\n".join(parts) if parts else None
    return None


_SENDING_APP_NAMES = ("Messages", "Mail", "Slack", "Discord", "WhatsApp", "Telegram", "Signal", "Microsoft Teams",
                      "Messenger", "Outlook", "Microsoft Outlook", "Spark", "Airmail", "Skype", "Viber", "Zoom")
_BUNDLE_APPS = {"com.apple.mobilesms": "Messages", "com.apple.ichat": "Messages", "com.apple.mail": "Mail",
                "com.tinyspeck.slackmacgap": "Slack", "com.hnc.discord": "Discord", "net.whatsapp.whatsapp": "WhatsApp",
                "ru.keepcoder.telegram": "Telegram", "com.microsoft.teams": "Microsoft Teams"}


@dataclass
class ScriptSend:
    """What an AppleScript sends. `kind`: "text" (Messages' send), "email" (Mail's send), "keys" (a Return / Cmd+
    Return keystroke, `app` the app it goes to), "click" (a button clicked by name); empty when it sends nothing."""
    kinds: list[str] = field(default_factory=list)
    apps: list[str] = field(default_factory=list)       # the apps it tells, first first
    to: list[str] = field(default_factory=list)
    words: list[str] = field(default_factory=list)       # strings it sends or types
    files: list[str] = field(default_factory=list)       # files it sends or attaches
    clicks: list[str] = field(default_factory=list)      # labels of buttons / menu items it clicks
    urls: list[str] = field(default_factory=list)        # pages it opens (open location, set URL ...)
    front: str | None = None                             # the app activated last before a keystroke

    @property
    def sends(self) -> bool:
        return bool(self.kinds)

    def goes_out(self, front: str | None = None, page: str | None = None) -> bool:
        """Does it send something to someone: a text, an email, a Send click, or Return typed into a chat app, Mail
        or a chat / mail page (`front` / `page`: where keystrokes go when the script doesn't say)? Return in
        Terminal is not a send."""
        if any(k in self.kinds for k in ("text", "email", "click")):
            return True
        if "keys" not in self.kinds:
            return False
        app = self.front or front or ""
        where = (self.urls[-1] if self.urls else "") or page or ""
        return app in _SENDING_APP_NAMES or bool(where and (web_chat(where) or web_mail(where)))


def _vars(script: str) -> dict[str, list[str]]:
    """set x to "..." (& "...") -> {x: [the strings]}; set x to POSIX file "..." too."""
    out: dict[str, list[str]] = {}
    for m in re.finditer(r"(?im)^\s*set\s+(\w+)\s+to\s+(.+)$", script):
        out.setdefault(m.group(1).lower(), []).extend(_unq(s) for s in re.findall(_STR, m.group(2)))
    return out


def _strings_in(expr: str, vars_: dict[str, list[str]]) -> list[str]:
    lits = [_unq(s) for s in re.findall(_STR, expr)]
    for w in re.findall(r"\b([a-zA-Z_]\w*)\b", re.sub(_STR, " ", expr)):
        lits += vars_.get(w.lower(), [])
    return lits


_FILE_REF = re.compile(r'(?i)\b(?:POSIX\s+file|file|alias)\s+' + _STR)
_RETURN_KEY = re.compile(r"(?i)\bkeystroke\s+(?:return|enter|\(?ASCII\s+character\s+(?:13|10|3)\)?)\b|"
                         r"\bkey\s+code\s+(?:36|76)\b|&\s*(?:return|linefeed)\b\s*(?:using|$|\n|\))|"
                         r"keystroke\s+\"[^\"]*\\[rn]\"|\.keyCode\(\s*(?:36|76)\s*\)|\.keystroke\(\s*['\"]\\[rn]['\"]")


def script_sends(script: str) -> ScriptSend:
    """Read an AppleScript (or JXA) for what it sends: Messages `send "..." to buddy "..."` (also a file), Mail's
    outgoing message (`content:`, `address:`, attachments) and its `send`, System Events keystrokes ending in Return
    and button clicks, and the pages it opens."""
    s = str(script or "")
    r = ScriptSend()
    if not s.strip():
        return r
    v = _vars(s)
    for m in re.finditer(r'(?i)\b(?:tell\s+)?(?:application|app)\s+(?:id\s+)?"([^"]+)"|Application\(\s*[\'"]([^\'"]+)',
                         s):
        name = m.group(1) or m.group(2)
        name = _BUNDLE_APPS.get(name.lower(), name)
        if name not in r.apps:
            r.apps.append(name)
    told = {a.lower() for a in r.apps}
    # Messages: send <what> to <who>
    if "messages" in told or re.search(r"(?i)\bbuddy\b|\bparticipant\b|text\s+chat\b|\biMessage\b", s):
        for m in re.finditer(r"(?im)\bsend\s+((?:" + _STR + r"|[^\"\n])+?)\s+to\s+((?:" + _STR + r"|[^\"\n])+?)\s*"
                             r"(?:$|\bend\s+tell\b)", s):
            what, who = m.group(1), m.group(3)
            r.kinds.append("text")
            r.files += [_unq(f) for f in _FILE_REF.findall(what)]
            r.files += [x for w in re.findall(r"\b(\w+)\b", what) for x in v.get(w.lower(), [])
                        if re.search(r"(?i)POSIX\s+file|alias", s) and x.startswith(("/", "~"))]
            r.words += [x for x in _strings_in(_FILE_REF.sub(" ", what), v) if not x.startswith(("/", "~"))]
            r.to += [x for x in _strings_in(who, v) if not re.fullmatch(r"(?i)i?message|sms|e:|any", x)]
        for m in re.finditer(r"(?i)\.send\(\s*(.+?)\s*,\s*\{\s*to\s*:\s*(.+?)\}", s):        # JXA
            r.kinds.append("text")
            r.words += re.findall(r"['\"]([^'\"]*)['\"]", m.group(1))
            r.to += re.findall(r"['\"]([^'\"]*)['\"]", m.group(2))
    # Mail (or another mail app): an outgoing message, and its send
    if re.search(r"(?i)outgoing\s+message|\bto\s+recipient\b", s):
        for m in re.finditer(r"(?is)\bwith\s+properties\s*\{(.*?)\}", s):
            props = m.group(1)
            for k, val in re.findall(r"(?i)\b(subject|content|address|name)\s*:\s*" + _STR, props):
                (r.to if k.lower() == "address" else r.words).append(_unq(val))
            for k, var in re.findall(r"(?i)\b(subject|content|address)\s*:\s*([a-zA-Z_]\w*)\b", props):
                (r.to if k.lower() == "address" else r.words).extend(v.get(var.lower(), []))
        if re.search(r"(?im)^\s*(?:tell\s+\w+\s+to\s+)?send\b(?!\s+(?:\".*\"\s+)?to\b)|\bsend\s+(?:it|the\s+result|"
                     r"newMessage|theMessage|msg|the\s+message|outgoing\s+message\s+1)\b", s):
            r.kinds.append("email")
    for m in re.finditer(r"(?is)make\s+new\s+attachment\s+with\s+properties\s*\{\s*file\s+name\s*:\s*(.+?)\}", s):
        r.files += [_unq(f) for f in re.findall(_STR, m.group(1))] or \
            [x for w in re.findall(r"\b(\w+)\b", m.group(1)) for x in v.get(w.lower(), [])]
    # System Events: keystrokes and clicks
    keys = list(re.finditer(r"(?i)\bkeystroke\s+(" + _STR + r"|\w+)(\s*&\s*(?:return|linefeed))?", s))
    for m in keys:
        if m.group(2) is not None:
            text = _unq(m.group(2))
            if not re.search(r"(?i)using\s+\{?\s*command\s+down", s[m.end():m.end() + 40]):
                r.words.append(text)
    if _RETURN_KEY.search(s):
        r.kinds.append("keys")
        acts = [(m.start(), m.group(1) or m.group(2)) for m in
                re.finditer(r'(?i)\btell\s+application\s+"([^"]+)"\s+to\s+activate\b|\bactivate\s+application\s+'
                            r'"([^"]+)"', s)]
        for m in re.finditer(r'(?is)\btell\s+application\s+"([^"]+)"\s*\n\s*activate\b', s):
            acts.append((m.start(), m.group(1)))
        first_key = _RETURN_KEY.search(s).start()
        before = [name for pos, name in sorted(acts) if pos < first_key]
        if before:
            r.front = _BUNDLE_APPS.get(before[-1].lower(), before[-1])
        for m in re.finditer(r'(?i)\bset\s+frontmost\s+of\s+(?:application\s+)?process\s+"([^"]+)"\s+to\s+true|'
                             r'\btell\s+process\s+"([^"]+)"', s):
            if m.start() < first_key:
                r.front = m.group(1) or m.group(2)
    for m in re.finditer(r'(?i)\bclick\s+(?:\(?\s*(?:first|1st|last)\s+)?(?:button|menu\s+item|UI\s+element|'
                         r'checkbox|link|static\s+text)\s+(?:whose\s+(?:name|title|description)\s+(?:is|contains)\s+)?'
                         + _STR, s):
        r.clicks.append(_unq(m.group(1)))
    if any(re.fullmatch(r"(?i)\s*send(?:\s+(?:message|email|now))?\s*", c) for c in r.clicks):
        r.kinds.append("click")
    r.urls += [_unq(u) for u in re.findall(r"(?i)\bopen\s+location\s+" + _STR, s)]
    r.urls += [_unq(u) for u in re.findall(r"(?i)\bURL\s*(?:of\s+[^\n]*?\s+)?(?:to|:)\s*" + _STR, s)]
    r.files = list(dict.fromkeys(f for f in r.files if f))
    return r


# ------------------------------------------------------------------ a file put into a message
_UPLOAD_FIELD = re.compile(r"(?i)\b(?:attach|attachment|upload|choose\s+files?|file|files|add\s+files?|browse|"
                           r"photo|image|document)s?\b")
_PATHLIKE = re.compile(r"^\s*(?:~|/|\$HOME)[^\n]*?[^/\s]\s*$")


def attached_files(tool: str, args: dict, hint: dict | None = None) -> list[tuple[str, str]]:
    """(file, where it goes) for each file a step puts into a message, an email, a chat or a web page: AppleScript
    that sends or attaches a file, `open -a Mail / Messages / Slack ... <file>`, a path set in a web page's upload
    field. Nothing for a file opened on the Mac."""
    a, h = args or {}, hint or {}
    out: list[tuple[str, str]] = []
    script = script_of(tool, a)
    if script:
        ss = script_sends(script)
        where = next((x for x in ss.apps if x in _SENDING_APP_NAMES), None) or "a message"
        out += [(f, where) for f in ss.files]
    if tool in ("run_shell", "new_terminal"):
        try:
            from voxos.executors.shellparse import parse_shell
            cmds = list(parse_shell(str(a.get("command") or "")).commands())
        except Exception:
            cmds = []
        for sc in cmds:
            argv = list(sc.argv)
            if not argv or argv[0].rsplit("/", 1)[-1] != "open":
                continue
            app, files, i = None, [], 1
            while i < len(argv):
                x = argv[i]
                if x in ("-a", "-b") and i + 1 < len(argv):
                    app = _BUNDLE_APPS.get(argv[i + 1].lower(), argv[i + 1].removesuffix(".app"))
                    i += 2
                    continue
                if x == "--args":
                    break
                if not x.startswith("-"):
                    files.append(x)
                i += 1
            if app and any(app.lower() == n.lower() for n in _SENDING_APP_NAMES):
                out += [(f, app) for f in files if not re.match(r"^[a-z][\w+.-]*:", f)]
    if tool == "set_field":
        label = " ".join(str(x or "") for x in (h.get("label"), a.get("path"), h.get("role")))
        value = str(a.get("value") or "")
        app = str(a.get("app") or h.get("app") or "")
        from voxos.executors.safety import _BROWSERS
        if (app in _BROWSERS or h.get("page_url")) and _UPLOAD_FIELD.search(label) and _PATHLIKE.match(value):
            out.append((value.strip(), "a web page"))
    return out

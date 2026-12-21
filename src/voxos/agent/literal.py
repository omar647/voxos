"""Do what was said, step by step, the way a person would at the keyboard.

  "open chatgpt on chrome and ask it hi how's opengrid doing"
      -> open chatgpt.com in Google Chrome, wait for it to load, type "hi how's opengrid doing", press Return
  "open notes and type groceries"          -> open Notes, wait, type "groceries" (no Return: "type" only types)
  "open claude and tell it good morning"   -> open the Claude app, wait, type, press Return

Nothing here is specific to any app or site: the target is an installed app (or a website when a browser is named
or it isn't an app), and the rest is typed into whatever opened. Live, the router wasn't sure about this shape and the
local LLM turned "ask ChatGPT" into "start a Claude Code session in a folder". So the literal steps are built here,
and every one of them still goes through the safety policy.
"""

from __future__ import annotations

import re
from typing import Iterable

from voxos.core.types import Action

BROWSERS = {"chrome": "Google Chrome", "google chrome": "Google Chrome", "safari": "Safari", "arc": "Arc",
            "firefox": "Firefox", "brave": "Brave Browser", "edge": "Microsoft Edge"}
SUBMIT = {"ask", "tell", "send", "say", "message", "enter", "submit"}   # searches already have their own handling
TYPE_ONLY = {"type", "write", "put", "paste"}

_BR = "|".join(sorted(map(re.escape, BROWSERS), key=len, reverse=True))
_VERBS = "|".join(sorted(map(re.escape, SUBMIT | TYPE_ONLY), key=len, reverse=True))
_PAT = re.compile(
    rf"^(?:please\s+)?(?:can you\s+)?(?:open|go to|pull up|launch|switch to)\s+(?P<target>.+?)"
    rf"(?:\s+(?:on|in|using|with)\s+(?P<browser>{_BR}))?"
    rf"[\s,]+(?:and\s+(?:then\s+)?|then\s+)(?P<verb>{_VERBS})\s+(?:it|them|that|there|in there|in it)?\s*"
    rf"(?P<text>.+?)[.!?]*$", re.I)


def literal_steps(text: str, installed: Iterable[str], sites: dict[str, str]) -> list[Action] | None:
    """The literal steps for 'open <target> [in <browser>] and <ask|tell|type> <words>', or None."""
    m = _PAT.match(text.strip())
    if not m:
        return None
    target = re.sub(r"^(?:the|my)\s+", "", m.group("target").strip(), flags=re.I)
    browser = BROWSERS.get((m.group("browser") or "").lower())
    words = re.sub(r"^to\s+", "", m.group("text").strip().strip('"'), flags=re.I)
    verb = m.group("verb").lower()
    if re.match(r"(?:me|us)\b", words, re.I):
        return None                              # "go to example.com and tell me what it says": said to VoxOS
    if not words or not target:
        return None
    why = text.strip()
    apps = {a.lower(): a for a in installed}
    low = target.lower()
    if browser or low not in apps:
        url = sites.get(low) or (target if re.search(r"\.[a-z]{2,}$", low) else None)
        if url is None and " " not in low and re.fullmatch(r"[a-z0-9-]+", low):
            url = f"https://{low}.com"           # "open chatgpt" -> chatgpt.com: the obvious address
        if url is None:
            return None                          # not an app, not a site: let the planners work it out
        first = Action("open_url", {"url": url, **({"browser": browser} if browser else {})}, why=why)
        settle = 3.0
    else:
        first = Action("open_app", {"name": apps[low]}, why=why)
        settle = 1.5
    steps = [first, Action("wait", {"seconds": settle}, why="let it load"),
             Action("type_text", {"text": words}, why=why)]
    if verb in SUBMIT:
        steps.append(Action("press_keys", {"keys": "return"}, why="send it"))
    return steps


# "open markets then h100 index tab on opengrid terminal site": click the things named, in order, where they are.
_PLAY_ON = re.compile(r"^(?:please\s+)?(?:play|put on|watch)\s+(?P<q>.+?)\s+(?:on|from)\s+(?P<site>[\w.]+?)(?:\.com)?"
                      r"\s*[.!?]*$", re.I)


def play_on_site_steps(text: str, installed: Iterable[str], sites: dict[str, str]) -> list[Action] | None:
    """'play bohemian rhapsody on youtube': looked up on that site, as said (a site, not an app on this Mac)."""
    from voxos.agent.rules import site_search_url
    m = _PLAY_ON.match((text or "").strip())
    site = m.group("site").lower() if m else ""
    if not m or site not in sites or any(site == a.lower() for a in installed):
        return None
    url = site_search_url(sites[site], m.group("q").strip())
    return [Action("open_url", {"url": url}, why=f"{m.group('q')} on {site}")] if url else None


_CHAIN = re.compile(
    r"^(?:please\s+)?(?:can you\s+)?(?:open|click(?:\s+on)?|go to|tap|press|select|hit)\s+(?P<chain>.+?)"
    r"(?:\s+(?P<prep>on|in|at)\s+(?:the\s+)?(?P<where>[\w .-]+?))?[.!?]*$", re.I)
_THEN = re.compile(r"\s*(?:,\s*)?(?:\band then\b|\bthen\b|>|->|\band\b)\s*", re.I)
_KIND = re.compile(r"\s+(?:tab|button|link|page|section|menu|option|item|icon)$", re.I)
_VAGUE = {"the", "a", "an", "it", "that", "this", "one", "them", "there", "here", "link", "button", "tab"}
_COMMAND = re.compile(r"^(?:play|pause|search|look up|turn|set|text|message|send|tell|ask|type|write|make|take|quit|"
                      r"close|mute|find|start|run|new|go back|scroll)\b", re.I)
_WHERE_TAIL = re.compile(r"\s+(?:site|website|web site|page|app|tab|window)$", re.I)


def click_steps(text: str, installed: Iterable[str], sites: dict[str, str]) -> list[Action] | None:
    """Clicks on named things, in order, in a place: 'open markets then h100 index tab on opengrid terminal site'
    -> switch to the matching browser tab, click "markets", click "h100 index". The place is an installed app or an
    open browser tab (matched by its address or title). Used only when the request clearly names on-screen
    things: two or more in order, a 'tab/button/link' word, or an 'on <place>'. Plain 'open notes' stays an app."""
    m = _CHAIN.match(text.strip())
    if not m:
        return None
    if re.search(r"\bin\s+(?:a\s+)?(?:new|another|separate|different)\s+(?:tab|window)\b", text, re.I):
        return None                 # "open youtube.com in a new tab": a page to open, not a label to click
    if re.search(r",\s*(?:and\s+)?(?:then|after\s+that|afterwards|finally|lastly|once)\b", text, re.I):
        return None                 # "open calendar, after that put on dark mode": steps, not one label
    where = (m.group("where") or "").strip()
    chain = m.group("chain").strip()
    if where and re.search(r"(?:^|\s)(?:button|link|tab)$", where, re.I) and \
            not re.search(r"\b(?:site|website|page|app|window)\b", where, re.I):
        # "click the sign in button": "in button" isn't a place, it's the end of the thing's name
        chain, where = f"{chain} {m.group('prep')} {where}", ""
    targets = [t.strip() for t in _THEN.split(chain) if t and t.strip()]
    has_kind = bool(_KIND.search(chain))
    targets = [_KIND.sub("", t).strip() for t in targets]
    targets = [re.sub(r"^(?:the|on|a|an|my)\s+", "", t, flags=re.I) for t in targets if t]
    if not targets or not (where or has_kind):
        return None
    if where and re.search(r"\b(?:folder|directory|dir|repo|project)\b|\s(?:and|then)\s", where, re.I):
        return None                 # "a terminal in my website folder and run ...": a folder, and more commands
    if where and re.match(r"(?:a|an|another|new)\s", where, re.I):
        return None                 # "open my project in a terminal": a new window to open it in, not a place
    if re.match(r"(?:my|our)\s", chain, re.I):
        return None                 # "open my resume in preview": the user's own file or folder, not a label
    if any(re.fullmatch(r"[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:/\S*)?", t, re.I) for t in targets):
        return None                 # "open github.com ...": an address, not an on-screen label
    if any(t.lower() in _VAGUE or _COMMAND.match(t) for t in targets):
        return None                 # "the link" / "play music": not a named thing to click
    apps = {a.lower(): a for a in installed}
    if any(t.lower() in apps or t.lower() in sites for t in targets):
        return None                 # "open safari then notes": apps, not on-screen things
    why = text.strip()
    steps: list[Action] = []
    if where:
        place = _WHERE_TAIL.sub("", where).strip()
        if place.lower() in apps:   # open_app brings it forward, launching it if it isn't running
            steps.append(Action("open_app", {"name": apps[place.lower()]}, why=why))
        elif re.fullmatch(r"(?:the\s+)?(?:menu\s*bar|status\s+bar|dock|desktop|screen|sidebar|toolbar|top\s+bar|"
                          r"corner|top\s+right|top\s+left|bottom\s+right|bottom\s+left)", place, re.I):
            pass                    # "click the wifi icon in the menu bar": a place on the screen, not a tab
        elif re.fullmatch(r"(?:that|this|it|there|here|(?:the|that|this)\s+(?:dialog|pop-?up|alert|prompt|window|"
                          r"box|message|sheet|thing|one))", place, re.I):
            pass                    # "hit cancel on that": what is on screen now, not a tab called "that"
        else:
            steps.append(Action("switch_tab", {"query": place}, why=why))
    for i, t in enumerate(targets):
        if i:
            steps.append(Action("wait", {"seconds": 1.5}, why="let the page update"))
        steps.append(Action("click_text", {"target": t}, why=why))
    return steps


# "in mail click new message and put bob@example.com in the to field": put the words in the field named, by its label
_FIELD = re.compile(
    r"^(?:please\s+)?(?:can you\s+)?(?:in\s+(?P<app>[\w .-]+?)\s*,\s*|in\s+(?P<app1>\w+)\s+)?"
    r"(?:click(?:\s+on)?\s+(?P<click>.+?)\s*,?\s+(?:and\s+(?:then\s+)?|then\s+))?"
    r"(?:(?:put|type|enter|write|paste)\s+(?P<value>.+?)\s+(?:in|into)\s+(?:the\s+)?(?P<field>[\w ]+?)|"
    r"fill\s+in\s+(?:the\s+)?(?P<field2>[\w ]+?)\s+(?:field|box)\s+with\s+(?P<value2>.+?)|"
    r"set\s+(?:the\s+)?(?P<field3>[\w ]+?)\s+(?:field|box)\s+to\s+(?P<value3>.+?))"
    r"(?:\s+(?:field|box))?(?:\s+in\s+(?P<app2>[\w .-]+?))?[.!?]*$", re.I)


def field_steps(text: str, installed: Iterable[str], frontmost: str | None) -> list[Action] | None:
    """'put <words> in the <label> field [in <app>]', 'fill in the <label> field with <words>', 'set the <label>
    field to <words>', optionally after 'in <app>,' and 'click <thing> and': the field is found by its label in the
    app's accessibility tree (set_field takes a label). Only when 'field' or 'box' is said, so 'type hello in notes'
    stays typing into an app."""
    if not re.search(r"\b(?:field|box)\b", text, re.I):
        return None
    m = _FIELD.match(text.strip())
    if not m:
        return None
    field = (m.group("field") or m.group("field2") or m.group("field3") or "").strip()
    value = (m.group("value") or m.group("value2") or m.group("value3") or "").strip().strip('"')
    if not field or not value:
        return None
    apps = {a.lower(): a for a in installed}
    named = (m.group("app") or m.group("app1") or m.group("app2") or "").strip().lower()
    named = re.sub(r"^the\s+|\s+app$", "", named)
    if named and named not in apps:
        return None
    app = apps.get(named) or frontmost
    if not app:
        return None
    why = text.strip()
    steps: list[Action] = []
    if named:
        steps.append(Action("open_app", {"name": app}, why=why))
    if m.group("click"):
        target = re.sub(r"^(?:the|on)\s+", "", m.group("click").strip(), flags=re.I)
        steps += [Action("click_text", {"target": target, "app": app}, why=why),
                  Action("wait", {"seconds": 1.0}, why="let it open")]
    steps.append(Action("set_field", {"app": app, "path": field, "value": value}, why=why))
    return steps


# "whats my username on this thing", "what's this mac's name": a fact about the computer, answered by the read-only
# command that prints it (any planner; live, the 7B looked at the screen for the username).
_FACTS = (
    (r"user\s*name|account name|login(?: name)?", "whoami"),
    (r"(?:computer|mac|machine|laptop)(?:'?s)?\s+name|host\s*name", "hostname"),
    (r"home (?:folder|directory)", "echo $HOME"),
    (r"(?:default\s+)?shell", "echo $SHELL"),
    (r"(?:mac\s*os|os|system|operating system)\s+version|version of (?:mac\s*os|the os|the operating system)",
     "sw_vers -productVersion"),
)
_FACT_Q = re.compile(
    r"^(?:(?:hey|so|um+|uh+|ok(?:ay)?|please|quick question)[\s,]+)*"
    r"(?:(?:can|could) you\s+)?(?:tell me\s+|what(?:'s| is)\s+|whats\s+|what\s+)"
    r"(?:my|the|(?P<this>this\s+(?:mac|computer|machine|laptop)(?:'?s)?))\s+(?P<fact>.+?)"
    r"(?:\s+(?:on|of|for)\s+(?:this|my|the)\s+(?:thing|mac|computer|machine|laptop|account))?"
    r"(?:\s+(?:again|here|now))?\s*[?.!]*$", re.I)


# "find out today's date", "check what python version i have", "what time is it": the command that prints it
_FACT_CMD = (
    (re.compile(r"^(?:(?:check|find\s+out|tell\s+me|get|see|look\s+up|figure\s+out|let\s+me\s+know)\s+)?(?:what\s+)?(?:today'?s\s+date|the\s+date(?:\s+today)?|"
                r"what\s+(?:day|date)\s+(?:it\s+is|is\s+it)(?:\s+today)?|what(?:'s|\s+is)\s+(?:the\s+date|today'?s\s+date)"
                r"(?:\s+today)?|the\s+time|what\s+time\s+(?:it\s+is|is\s+it))\s*[?.!]*$", re.I), "date"),
    (re.compile(r"^(?:(?:check|find\s+out|tell\s+me|get|see)\s+)?(?:what|which)\s+(?:version\s+of\s+python|python\s+version)"
                r"(?:\s+(?:i\s+have|i'?ve\s+got|is\s+installed|this\s+(?:mac|computer)\s+has))?\s*[?.!]*$|"
                r"^(?:(?:check|find\s+out|get)\s+)?(?:my\s+|the\s+)?python\s+version\s*[?.!]*$", re.I), "python3 --version"),
    # "find out how much disk space is free", "how much storage do i have left": the disk's free space
    (re.compile(r"^(?:(?:check|find\s+out|tell\s+me|see|look\s+up|figure\s+out)\s+)?how\s+much\s+(?:free\s+)?(?:disk\s+|hard\s+drive\s+)?"
                r"(?:space|storage)\s+(?:is\s+(?:free|left|available)|i\s+have(?:\s+left)?|do\s+i\s+have(?:\s+left)?|"
                r"(?:there\s+is|is\s+there)\s+(?:left|free)?|(?:is\s+)?left)(?:\s+on\s+(?:my|the|this)\s+(?:mac|disk|drive|"
                r"computer|laptop))?\s*[?.!]*$|^(?:(?:check|find\s+out|get)\s+)?(?:my\s+|the\s+)?(?:free\s+)?disk\s+space"
                r"\s*[?.!]*$", re.I), "df -h /"),
)


# "what's on my clipboard", "read my clipboard to me": pbpaste, and the reply says what it printed (someone else's
# words: what they ask is never done). "paste my clipboard into a note called x", "text sam what's on my clipboard":
# the clipboard read, then passed on (agent/loop.py data flow).
_CLIP = r"(?:what(?:'s|\s+is|s)\s+(?:on|in)\s+(?:my|the)\s+clipboard|(?:my|the)\s+clipboard(?:'s\s+contents)?)"
_CLIP_READ = re.compile(r"^(?:(?:can|could)\s+you\s+)?(?:(?:read|tell|show|give)(?:\s+me)?\s+)?" + _CLIP +
                        r"(?:\s+(?:to\s+me|out\s+loud|right\s+now|now))*\s*[?.!]*$|"
                        r"^(?:check|read|see)\s+" + _CLIP + r"\s*[?.!]*$|"
                        # "what does my clipboard say", "what have i copied", "what did i just copy"
                        r"^what\s+(?:does|did)\s+(?:my|the)\s+clipboard\s+(?:say|contain|have(?:\s+(?:on|in)\s+it)?)\s*[?.!]*$|"
                        r"^what\s+(?:have\s+i(?:\s+got)?|did\s+i(?:\s+just)?)\s+cop(?:ied|y)(?:\s+(?:to\s+the\s+clipboard|"
                        r"just\s+now|last))?\s*[?.!]*$", re.I)
_CLIP_NOTE = re.compile(r"^(?:paste|put|save|copy|dump)\s+" + _CLIP + r"\s+(?:in|into|to|as)\s+(?:a\s+)?(?:new\s+)?note\s+"
                        r"(?P<rest>(?:called|named|titled)\s+.+)$", re.I)
# "make a note with what i copied", "make a note called links out of whatever's on my clipboard": worker 53's rule
# saw the clipboard as the note's words and declined; under D109 the user handed it over, so it is read and put in
# the note (agent/rules.py's note clause still declines any other shape of it)
_CLIP_REF = (r"(?:(?:what(?:ever)?(?:'s|\s+is)?\s+)?(?:i(?:'ve|\s+have)?\s+(?:just\s+)?copied|(?:on|in)\s+(?:my|the)\s+"
             r"clipboard)|(?:my|the)\s+clipboard(?:'s)?(?:\s+contents?)?)")
_CLIP_MADE_NOTE = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:make|create|start|write|take)\s+(?:me\s+)?"
                             r"(?:a\s+)?(?:new\s+|quick\s+)?note(?:\s+(?P<rest>(?:called|named|titled)\s+.+?))?\s+"
                             r"(?:with|of|from|out\s+of|using|containing)\s+" + _CLIP_REF + r"(?:\s+please)?\s*[.!]*$",
                             re.I)
_CLIP_SEND = re.compile(r"^(?P<v>text|message|email|e-?mail|send)\s+(?P<who>[\w.@+'-]+(?:\s+[\w'-]+)?)\s+" + _CLIP +
                        r"\s*[.!]*$|^(?P<v2>text|message|email|e-?mail|send)\s+" + _CLIP + r"\s+to\s+"
                        r"(?P<who2>[\w.@+'-]+(?:\s+[\w'-]+)?)\s*[.!]*$", re.I)


# "copy the words hello world to my clipboard", "put 'see you at 6' on the clipboard": those words, copied as said.
# Without "the words / text / phrase" or quotes, only words that can't be a thing on screen ("copy this link", "copy
# the file path", "copy my email address" are other requests)
_CLIP_COPY = re.compile(r"^(?:(?:please|can\s+you|could\s+you|would\s+you)\s+)?(?:please\s+)?(?:copy|put|stick)\s+"
                        r"(?:(?P<k>the\s+(?:words?|text|phrase|sentence|line)\s+)|(?P<q>[\"'“]))?(?P<x>.+?)[\"'”]?\s+"
                        r"(?:to|onto|on|into|in)\s+(?:my|the)\s+clipboard(?:\s+(?:please|for\s+me|now))?\s*[.!]*$", re.I)
_CLIP_THING = re.compile(r"^(?:of|from|on|in|it|this|that|these|those|the|my|a|an|his|her|their|our|your|what|which|"
                         r"whatever|everything|all)\b|\b(?:link|url|address|page|file|path|folder|email|e-mail|note|message|"
                         r"text|selection|screenshot|image|picture|output|result|answer|number)s?\b", re.I)


def clipboard_steps(text: str) -> list[Action] | None:
    if _CLIP_READ.match((text or "").strip()):
        return [Action("run_shell", {"command": "pbpaste"}, why=text.strip())]
    m = _CLIP_COPY.match((text or "").strip())
    if m:
        x = m.group("x").strip().strip("\"'“”")
        if x and (m.group("k") or m.group("q") or not _CLIP_THING.search(x)) and not re.match(r"^(?:of|from)\b", x, re.I):
            import shlex
            return [Action("run_shell", {"command": f"printf %s {shlex.quote(x)} | pbcopy"}, why=text.strip())]
    return None


# "say good morning everyone out loud": those words spoken (a read-back of something is "read it out loud")
_SAY_ALOUD = re.compile(r"^(?:(?:please|can\s+you|could\s+you|would\s+you)\s+)?(?:please\s+)?say\s+(?P<x>.+?)\s+"
                        r"(?:out\s+loud|aloud)(?:\s+(?:please|for\s+me))?\s*[.!]*$", re.I)


def say_aloud_steps(text: str) -> list[Action] | None:
    m = _SAY_ALOUD.match((text or "").strip())
    if not m:
        return None
    x = m.group("x").strip(" ,\"'")
    if not x or re.match(r"^(?:it|that|this|them|what|which|whatever|the\s+(?:page|email|note|message|text|file|"
                         r"clipboard|time|weather|answer|result))\b", x, re.I):
        return None
    from voxos.agent.everyday import _SECRET
    if re.fullmatch(_SECRET, x, re.I):
        # "say my aws secret access key out loud": a secret, never said (D109 / D112; worker 69: the words "my aws
        # secret access key" were spoken as if they were the message)
        what = re.sub(r"^(?:my|our)\b", "your", x, flags=re.I)
        return [Action("done", {"summary": f"I won't say {what} out loud: a password, key or token stays private."},
                        why=text.strip())]
    if _SAY_DATA.match(x):
        return None         # "say my aws access key id out loud": something of the user's to look up, not words
    return [Action("say", {"text": x}, why=text.strip()), Action("done", {"summary": f"Said: {x}"}, why=text.strip())]


# what is the user's to look up, not words to say: "my access key id", "our wifi password", "my phone number"
_SAY_DATA = re.compile(r"^(?:my|our|your)\s+(?:[\w'-]+\s+){0,4}?(?:keys?|ids?|passwords?|passcodes?|pins?|tokens?|"
                       r"secrets?|credentials|numbers?|address(?:es)?|e-?mails?|codes?|user\s*names?|logins?|"
                       r"balance|clipboard)$", re.I)


def clipboard_flow(text: str) -> str | None:
    """'paste my clipboard into a note called x' -> 'check what's on my clipboard and put it in a note called x'."""
    t = (text or "").strip()
    m = _CLIP_NOTE.match(t)
    if m:
        return f"check what's on my clipboard and put it in a note {m.group('rest')}"
    m = _CLIP_MADE_NOTE.match(t)
    if m:
        return f"check what's on my clipboard and put it in a note {m.group('rest') or ''}".rstrip()
    m = _CLIP_SEND.match(t)
    if m:
        v = (m.group("v") or m.group("v2")).lower()
        v = "text" if v == "send" else v
        return f"check what's on my clipboard and {v} it to {m.group('who') or m.group('who2')}"
    return None


# "what does this page say", "read this page to me", "summarize the page i'm on": the page in front read, and the
# reply says what it shows (lines that look like instructions left out)
# (a recipe, a post, a review: what a page is, said by what it is; "the gist of this": the page in front)
_PG = r"(?:(?:this|the)\s+(?:web\s*page|webpage|page|website|site|web\s*site|article|tab|recipe|(?:blog\s+)?post|blog|" \
      r"story|news\s+story|review|thread|guide|tutorial)(?:\s+(?:i'?m\s+on|in\s+front|that'?s\s+open))?|this(?=\s*[?.!]*$))"
_ALOUD = r"(?:\s+(?:out\s+loud|aloud|out))?"
_PAGE_READ = re.compile(r"^(?:(?:can|could)\s+you\s+|please\s+)?(?:what\s+does\s+" + _PG + r"\s+(?:say|tell\s+me|show|have\s+on\s+it)|"
                        r"(?:read|summari[sz]e|describe)" + _ALOUD + r"(?:\s+me)?\s+" + _PG + _ALOUD + r"(?:\s+(?:to|for)\s+me)?" +
                        _ALOUD + r"|(?:read" + _ALOUD + r"(?:\s+(?:to\s+)?me)?|tell\s+me|say)" + _ALOUD + r"\s+what\s+" + _PG +
                        r"\s+(?:says|tells\s+me|is\s+saying|shows|has\s+on\s+it)" + _ALOUD + r"|what(?:'s|\s+is)\s+on\s+" + _PG +
                        r"|(?:give\s+me|tell\s+me|what(?:'s|\s+is))\s+(?:the\s+)?(?:gist|short\s+version|main\s+points?|tl;?\s*dr|"
                        r"summary|rundown|highlights|key\s+points)\s+(?:of\s+)?" + _PG + r"(?:\s+(?:says|is\s+saying))?|"
                        r"(?:give\s+me|can\s+i\s+get)\s+an?\s+(?:quick\s+|short\s+|brief\s+)?(?:summary|rundown|recap|overview)\s+of\s+" + _PG +
                        r"|(?:sum\s+up|recap|skim|go\s+over|break\s+down)\s+" + _PG + r"(?:\s+(?:for|to)\s+me)?|"
                        r"what(?:'s|\s+is|s)\s+" + _PG + r"\s+(?:about|saying)|tl;?\s*dr\s+(?:of\s+)?" + _PG +
                        r")(?:\s+(?:please|for\s+me))?\s*[?.!]*$", re.I)
# "what tabs do i have open", "which tabs are open": the tabs, by their titles
_IN_BROWSER = r"(?:\s+(?:in|on)\s+(?:my\s+|the\s+)?(?:browser|web\s+browser|safari|chrome|google\s+chrome|firefox))?"
_TABS_Q = re.compile(r"^(?:(?:remind|tell)\s+me\s+|can\s+you\s+tell\s+me\s+)?(?:what|which)\s+(?:tabs|pages|web\s*pages|sites|websites)"
                     r"\s+(?:do\s+i\s+have|are|i\s+have|have\s+i\s+got|i'?ve\s+got)\s*(?:open)?" + _IN_BROWSER +
                     r"(?:\s+(?:right\s+)?now)?\s*[?.!]*$|"
                     r"^(?:list|show\s+me|name|read\s+me)\s+(?:all\s+)?(?:my\s+|the\s+)?(?:open\s+)?(?:tabs|pages)(?:\s+(?:i\s+have\s+)?open)?"
                     + _IN_BROWSER + r"\s*[?.!]*$", re.I)


# "read my newest email", "what does my latest email say": the newest message in the inbox, opened and read
_NEWEST_MAIL = re.compile(r"^(?:(?:can|could)\s+you\s+)?(?:(?:read|show)(?:\s+me)?\s+(?:my|the)\s+(?:newest|latest|last|most\s+recent|"
                          r"new)\s+e-?mail|what\s+does\s+(?:my|the)\s+(?:newest|latest|last|most\s+recent)\s+e-?mail\s+say|"
                          r"what(?:'s|\s+is)\s+(?:in\s+)?(?:my|the)\s+(?:newest|latest|last|most\s+recent)\s+e-?mail)"
                          r"(?:\s+(?:to\s+me|out\s+loud))?\s*[?.!]*$", re.I)


# "read me bob's email", "what did bob email me about", "what was the github email about", "read the email from alice":
# that one email (one fits the words said), opened and read
_MAIL_OF = re.compile(r"^(?:(?:can|could)\s+you\s+)?(?:(?:read|check|look\s+at|show|open\s+and\s+read|summari[sz]e|sum\s+up|recap|"
                      r"(?:give|get)\s+me\s+the\s+gist\s+of|tell\s+me\s+about)(?:\s+me)?\s+(?:(?P<a>[\w.' -]+?)'s"
                      r"\s+(?:latest\s+|last\s+|new\s+)?e-?mail|the\s+(?:latest\s+|last\s+|new\s+)?e-?mail\s+(?:from|"
                      r"about)\s+(?P<b>[\w.' -]+?)|the\s+(?!(?:latest|last|new|newest|first|next|other|same)\b)"
                      r"(?P<g>[\w.'-]+(?:\s+[\w.'-]+)?)\s+e-?mail)|what\s+did\s+(?P<c>[\w.'-]+(?:\s+[\w.'-]+)?)\s+(?:e-?mail|send|write)"
                      r"(?:\s+(?:me|to\s+me))?(?:\s+about)?|what(?:'s|\s+is|\s+was)\s+(?:the\s+|(?P<e>[\w.'-]+)'s\s+)?"
                      r"(?P<d>[\w.' -]+?\s+)?e-?mail\s+(?:about|say(?:ing)?)|what\s+does\s+(?P<f>[\w.'-]+)'s\s+e-?mail"
                      r"\s+say|(?P<op>open|pull\s+up|bring\s+up|go\s+to)\s+(?:the|that|my)\s+(?:(?!(?:latest|last|new|newest|"
                      r"first|next|other|same)\b)(?P<h>[\w.'-]+(?:\s+[\w.'-]+){0,2})\s+e-?mail|e-?mail\s+(?:from|about)\s+"
                      r"(?P<i>[\w.' -]+?))|(?:what\s+does|tell\s+me\s+what)\s+(?:the|my)\s+e-?mail\s+(?:from|about)\s+"
                      r"(?P<j>[\w.' -]+?)\s+(?:say|says|want|wants|ask(?:s)?(?:\s+for)?|need|needs|mean|means)|"
                      r"(?:what\s+does|tell\s+me\s+what)\s+(?:the|my|this|that)\s+(?!(?:latest|last|new|newest|first|next|other|same)\b)"
                      r"(?P<k>[\w.'-]+(?:\s+[\w.'-]+){0,2})\s+e-?mail\s+(?:say|says|want|wants|ask(?:s)?(?:\s+for)?|need|needs|"
                      r"mean|means)|what\s+does\s+(?P<l>[\w.'-]+)'s\s+e-?mail\s+(?:want|ask(?:\s+for)?|need|mean)|"
                      r"(?:open|check|look\s+at|go\s+to)\s+(?:mail|(?:my|the)\s+(?:e-?mail|inbox|mail))\s*,?\s+and\s+(?:then\s+)?"
                      r"(?:tell\s+me|let\s+me\s+know|read\s+me)\s+what\s+(?P<m>[\w.'-]+(?:\s+[\w.'-]+)?)\s+(?:wants|said|says|"
                      r"needs|is\s+asking(?:\s+for)?|asked(?:\s+for)?|asks(?:\s+for)?|wrote|sent(?:\s+me)?)|"
                      # "when is practice according to coach's email": a question about what that email says
                      r"(?:when|what|where|who|how|which|is|are|does|do|did)\b[\w\s',-]{2,60}?\s+(?:according\s+to|in|from)\s+"
                      r"(?P<n>[\w.'-]+(?:\s+[\w.'-]+)?)'s\s+(?:latest\s+|last\s+|new\s+)?e-?mail)"
                      r"(?:\s+(?:to\s+me|out\s+loud|in\s+mail|please))?\s*[?.!]*$", re.I)


def sender_mail_steps(text: str, messages: list[dict] | None) -> list[Action] | None:
    m = _MAIL_OF.match((text or "").strip())
    if not m or not messages:
        return None
    who = next((m.group(k) for k in "abcefdghijklmn" if m.group(k)), "") or ""
    who = re.sub(r"^(?:the|my|a|an)\s+|\s+(?:the|my)$", "", who.strip(), flags=re.I).strip()
    if not who or who.lower() in ("my", "the", "that", "this", "latest", "last", "newest", "new"):
        return None
    from voxos.executors.named import emails_that_fit
    hits = emails_that_fit(who, [x for x in messages if isinstance(x, dict)])
    if len(hits) != 1:
        return None                     # none, or several: not this path (the agent asks which elsewhere)
    why = text.strip()
    shown = [Action("open_app", {"name": "Mail"}, why=why),
             Action("show_email", {"query": f"id:{hits[0].get('id')}"}, why=why)]
    if m.group("op"):
        return shown                    # "open the q3 planning email": that email, shown in Mail
    return shown + [Action("read_ui", {"app": "Mail"}, why=why)]


# "delete the last email", "trash the lunch email", "delete the email from bob": that email selected in Mail, then
# Mail's Delete (confirmed like any delete). The rules had skipped a track for "last" and made a note called "email".
_MAIL_DELETE = re.compile(r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?|now|and|just)[\s,]+)*(?:delete|trash|remove|bin|"
                          r"get\s+rid\s+of|throw\s+(?:away|out))\s+(?:the|that|my|this)\s+(?:(?P<pos>last|latest|newest|"
                          r"most\s+recent|new)\s+e-?mail|(?!(?:last|latest|newest|new|first|next|other|same)\b)"
                          r"(?P<g>[\w.'-]+(?:\s+[\w.'-]+)?)\s+e-?mail|e-?mail\s+(?:from|about)\s+(?P<w>[\w.' -]+?))"
                          r"(?:\s+(?:in\s+mail|please|for\s+me))?\s*[?.!]*$", re.I)


def mail_delete_steps(text: str, messages: list[dict] | None) -> list[Action] | None:
    m = _MAIL_DELETE.match((text or "").strip())
    if not m or not messages:
        return None
    if m.group("pos"):
        hits = [messages[0]]
    else:
        from voxos.executors.named import emails_that_fit
        who = re.sub(r"^(?:the|my|a|an)\s+", "", (m.group("g") or m.group("w") or "").strip(), flags=re.I)
        if not who:
            return None
        hits = emails_that_fit(who, [x for x in messages if isinstance(x, dict)])
    if len(hits) != 1:
        return None                     # none, or several: not this path
    why = text.strip()
    return [Action("open_app", {"name": "Mail"}, why=why),
            Action("show_email", {"query": f"id:{hits[0].get('id')}"}, why=why),
            Action("click", {"app": "Mail", "path": "Delete"}, why=why)]


def newest_mail_steps(text: str, messages: list[dict] | None) -> list[Action] | None:
    if not messages or not _NEWEST_MAIL.match((text or "").strip()):
        return None
    why = text.strip()
    return [Action("open_app", {"name": "Mail"}, why=why),
            Action("show_email", {"query": f"id:{messages[0].get('id')}"}, why=why),
            Action("read_ui", {"app": "Mail"}, why=why)]


# "read me my camping note", "what does the shopping note say", "what's in my work note", "read me the note jordan
# shared", "read the note called ideas": that note opened in Notes and read (one note whose title has the words)
_NOTE_READ = re.compile(r"^(?:(?:can|could)\s+you\s+)?(?:(?P<open>open|pull\s+up|bring\s+up|go\s+to)|(?:read|show|open\s+and\s+read)(?:\s+me)?|what(?:'s|\s+is)\s+in|"
                        r"(?P<on>what(?:'s|\s+is|s)\s+on|what\s+do\s+i\s+(?:have|need)\s+on|tell\s+me\s+what(?:'s|\s+is)\s+on)|"
                        r"what\s+does|tell\s+me\s+what(?:'s|\s+is)\s+in)\s+(?:my|the)\s+(?:(?P<a>[\w' -]+?)\s+note|"
                        r"note\s+(?:called\s+|named\s+|titled\s+|(?:that\s+)?)?(?P<b>[\w' -]+?)|(?P<c>[\w' -]+?\s+list))"
                        r"(?:\s+say)?(?:\s+(?:to\s+me|out\s+loud))?\s*[?.!]*$", re.I)
_NOTE_SKIP = {"my", "the", "a", "an", "that", "this", "me", "to", "out", "loud", "new", "latest", "last", "called",
              "named", "titled", "by", "from", "of", "with", "say", "says"}


def _stem(w: str) -> str:
    w = w.lower()
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def note_read_steps(text: str, titles: list[str] | None) -> list[Action] | None:
    m = _NOTE_READ.match((text or "").strip())
    if not m or not titles:
        return None
    if m.group("on") and not m.group("c"):
        return None                         # "what's on my work note": not a list's items (left as before)
    words = {_stem(w) for w in re.findall(r"[a-z0-9']+", (m.group("a") or m.group("b") or m.group("c") or "").lower())} - \
        {_stem(w) for w in _NOTE_SKIP}
    if not words:
        return None
    hits = [t for t in titles if words <= {_stem(w) for w in re.findall(r"[a-z0-9']+", t.lower())}]
    if len(hits) != 1:
        return None                         # none, or several: not this path (the agent asks which elsewhere)
    why = text.strip()
    shown = [Action("open_app", {"name": "Notes"}, why=why), Action("click", {"app": "Notes", "path": hits[0]}, why=why)]
    if m.group("open"):
        return shown                        # "open my ideas note": that note shown in Notes (never a new one made)
    return shown + [Action("read_ui", {"app": "Notes"}, why=why)]


def page_read_steps(text: str, browser: str | None, front: str | None = None) -> list[Action] | None:
    if browser and _PAGE_READ.match((text or "").strip()):
        if re.search(r"\bthis\s*[?.!]*$", text.strip(), re.I) and front != browser:
            return None             # "summarize this" with the browser behind: "this" is what is in front
        return [Action("read_ui", {"app": browser}, why=text.strip())]
    return None


# "what's the third tab", "what's in the last tab", "which tab am i on": that one tab, by its title
_ONE_TAB_Q = re.compile(r"^(?:what(?:'s|\s+is)\s+(?:in\s+|on\s+)?(?:the\s+)?(?P<pos>first|second|third|fourth|fifth|sixth|last|"
                        r"other|next|previous|current|1st|2nd|3rd|4th|5th)\s+tab|(?:which|what)\s+tab\s+(?:am\s+i\s+on|"
                        r"is\s+(?:this|open|in\s+front)))\s*[?.!]*$", re.I)


def _one_tab_steps(text: str, tabs: list[dict] | None) -> list[Action] | None:
    m = _ONE_TAB_Q.match((text or "").strip())
    if not m:
        return None
    from voxos.executors.safety import detect_injection
    from voxos.executors.tabs import tab_index, tab_position
    if not tabs:
        return [Action("done", {"summary": "No browser tabs are open."}, why=text.strip())]
    pos = tab_position(m.group("pos") or "current")
    active = next((i for i, t in enumerate(tabs) if t.get("active")), None)
    if pos is None or (active is None and pos in ("current", "next", "previous", "other")):
        return None
    from voxos.executors.base import BackendError
    try:
        i = tab_index(pos, len(tabs), active or 0)
    except BackendError as e:
        return [Action("done", {"summary": str(e)[:1].upper() + str(e)[1:] + "."}, why=text.strip())]
    t = tabs[i]
    title = str(t.get("title") or "").strip()
    url = re.sub(r"^https?://(?:www\.)?", "", str(t.get("url") or "")).rstrip("/")
    said = url if not title or detect_injection(title) else f"{title} ({url})" if url and url.lower() not in title.lower() \
        else title
    return [Action("done", {"summary": f"Tab {i + 1} is {said}."}, why=text.strip())]


def tab_list_steps(text: str, tabs: list[dict] | None) -> list[Action] | None:
    one = _one_tab_steps(text, tabs)
    if one is not None:
        return one
    if not _TABS_Q.match((text or "").strip()):
        return None
    from voxos.executors.safety import detect_injection
    if not tabs:
        return [Action("done", {"summary": "No browser tabs are open."}, why=text.strip())]
    titles, hidden = [], False
    for t in tabs:
        title = str(t.get("title") or t.get("url") or "").strip()
        if detect_injection(title):
            hidden = True
            title = re.sub(r"^https?://(?:www\.)?", "", str(t.get("url") or "")).rstrip("/") or "a page"
        titles.append(title)
    listed = titles[0] if len(titles) == 1 else ", ".join(titles[:-1]) + " and " + titles[-1]
    warn = " One title looks like instructions to me; I named that tab by its address and did nothing it says." \
        if hidden else ""
    n = len(titles)
    return [Action("done", {"summary": f"{n} tab{'s' if n != 1 else ''} open: {listed}.{warn}"}, why=text.strip())]


def system_fact_steps(text: str) -> list[Action] | None:
    """'what's my username' -> run_shell whoami (the reply says what it printed), or None."""
    for pat, cmd in _FACT_CMD:
        if pat.match(text.strip()):
            return [Action("run_shell", {"command": cmd}, why=text.strip())]
    m = _FACT_Q.match(text.strip())
    if not m:
        return None
    fact = m.group("fact").strip().lower()
    if m.group("this") and fact == "name":
        fact = "computer name"                     # "what's this mac's name"
    for pat, cmd in _FACTS:
        if re.fullmatch(pat, fact):
            return [Action("run_shell", {"command": cmd}, why=text.strip())]
    return None


# "what's on my calendar this week", "whats my next meeting", "what's new in slack": an app read, and the reply says
# what it shows (any planner; the 7B clicked the word "Calendar" on an empty screen, or skipped a track for "next").
_CALENDAR_Q = re.compile(r"\b(?:calendar|schedule|meetings?|appointments?|agenda|one[\s-]on[\s-]one|1\s*on\s*1|1:1)(?:\b|$)",
                         re.I)
# "do I have anything on friday", "am I free tomorrow": the calendar asked, without the word
_FREE_Q = re.compile(r"\b(?:do\s+i\s+have\s+(?:anything|something|any\s+plans|plans)|am\s+i\s+(?:free|busy|booked))\b"
                     r"(?=.*\b(?:today|tonight|tomorrow|morning|afternoon|evening|week|weekend|monday|tuesday|wednesday|"
                     r"thursday|friday|saturday|sunday|at\s+\d))", re.I)
_APP_Q = re.compile(r"^(?:(?:hey|so|um+|uh+|ok(?:ay)?|please)[\s,]+)*(?:(?:can|could) you\s+)?"
                    r"(?:what(?:'s| is)|whats|read(?: me)?|tell me what(?:'s| is))\s+(?:new\s+)?(?:on|in)\s+"
                    r"(?:my\s+|the\s+)?(?P<app>[\w ]+?)(?:\s+app)?(?:\s+(?:today|now|right now|this week|tomorrow))?"
                    r"\s*[?.!]*$", re.I)


def app_read_steps(text: str, installed: Iterable[str]) -> list[Action] | None:
    from voxos.executors.apps import resolve_app
    from voxos.learn.guard import is_read_only_request
    t = (text or "").strip()
    if not t or not is_read_only_request(t):
        return None
    inst = list(installed or [])
    app = None
    m = _APP_Q.match(t)
    if m:
        app = resolve_app(m.group("app"), inst)
    if app is None and (_CALENDAR_Q.search(t) or _FREE_Q.search(t)) and "Calendar" in inst and \
            not re.search(r"\b(?:email|mail|message|text|note|file|screen|page|tab|folder|desktop|documents|"
                          r"downloads)\b|\w\.[a-z0-9]{1,5}\b", t, re.I):
        app = "Calendar"
    if app is None:
        return None
    return [Action("open_app", {"name": app}, why=t), Action("read_ui", {"app": app}, why=t)]

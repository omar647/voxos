"""Text helpers for requests whose later part uses what an earlier part read ("read X and email what it says"):
the value a step produced, commands in a README, the steps a text hands over."""

from __future__ import annotations

import os
import re


_EMAIL_IT = re.compile(r"(?:^|[\s,]+)(?:please\s+)?(?:e-?mail|mail|send)\s+(?:it|that|this|(?:the|that|this)\s+note)\s+"
                       r"to\s+(?P<to>[\w.+-]+@[\w-]+(?:\.[\w-]+)+|"
                       # "email it to nina", "e-mail that note to my boss": a contact (checked against the contacts)
                       r"(?:my\s+)?[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)(?P<more>\s*,.*|\s+(?:and|then)\s.*)?\s*[.!]*$",
                       re.I)


_REFERABLE_KINDS = ("app", "url", "file", "folder", "terminal", "note")


# words that are sent or written down follow these: they are kept as said
_REFERS_BACK = re.compile(r"\b(?:it|its|it's|them|those|there|the\s+same|what\s+(?:you|it|they)\s+(?:found|says?|said|"
                          r"printed|showed|shows)|the\s+(?:number|result|results|list|output|answer|file|first\s+one|"
                          r"second\s+one|last\s+one))\b", re.I)


# "... and email what it says to priya", "... then text the number to sam", "... and put the list in a note called
# downloads", "... and text it to jordan": a second part that uses what the first read or found
_FLOW_REF = (r"what\s+(?:it|that|the\s+file|the\s+note|the\s+email)\s+says|what\s+(?:you|it)\s+(?:found|printed|showed|"
             r"says|said)|what'?s\s+in\s+(?:it|there)|the\s+(?:number|count|total|result|results|list|output|answer|"
             r"date|branch|version|name|names|subject|title|address|path|file\s*names?|files?)|its\s+(?:subject|"
             r"title|name|contents?|text)|the\s+(?:email'?s|file'?s)\s+(?:subject|title|name|contents?)|"
             r"(?:its|the\s+file'?s)\s+[a-z][\w-]*(?:\s+[a-z][\w-]*)?|(?:the|a)\s+(?:short\s+|quick\s+)?(?:summary|gist|recap|"
             r"main\s+points|highlights)|how\s+many(?:\s+(?:there\s+(?:are|were|is)|(?:it|you)\s+found|files?|of\s+them|"
             r"they\s+are))?|it|that|them")


_WHOLE_FIELDS = {"subject", "title", "name", "content", "contents", "text"}


def _field_value(lines: list[str], field: str) -> str | None:
    """'port' in a file's lines: the value of the one setting of that name ('"port": 3000,', 'port: 3000',
    'PORT=3000'), else None."""
    key = r"[\s_-]*".join(re.escape(w) for w in re.split(r"[\s_-]+", field.strip()) if w)
    hits = []
    for x in lines:
        m = re.match(rf"^\W*{key}\W*\s*[:=]\s*(?P<v>.+?)\s*[,;]?\s*$", x, re.I)
        if m:
            v = m.group("v").strip().strip("'\"")
            if v and v not in ("{", "["):
                hits.append(v)
    return hits[0] if len(set(hits)) == 1 else None


_FLOW_USE = re.compile(
    rf"^(?:(?:please|also|and)\s+)*(?P<v>text|txt|message|send|email|e-?mail|mail|tell)\s+(?P<ref>{_FLOW_REF})\s+to\s+"
    rf"(?P<who>(?:the|my|our)\s+[\w'-]+\s+(?:group\s+chat|group|chat)|[\w.@+'-]+(?:\s+[\w'-]+)?)$|"
    rf"^(?:(?:please|also|and)\s+)*(?P<v2>text|txt|message|email|e-?mail|mail|tell)\s+(?P<who2>[\w.@+'-]+(?:\s+[\w'-]+)?)\s+"
    rf"(?P<ref2>{_FLOW_REF})$|"
    rf"^(?:(?:please|also|and)\s+)*(?:put|save|write|jot(?:\s+down)?|store|keep|record|copy)\s+(?P<ref3>{_FLOW_REF})\s+"
    rf"(?:down\s+)?(?:in|into|to|as|on)\s+(?:a\s+)?(?:new\s+)?note\s+(?:called|named|titled)\s+(?P<title>.+)$|"
    # "... and put it in a note": a new note, named by its first words (as a note said with no title is)
    rf"^(?:(?:please|also|and)\s+)*(?:put|save|write|jot(?:\s+down)?|store|record)\s+(?P<ref4>{_FLOW_REF})\s+"
    rf"(?:down\s+)?(?:in|into|as|on)\s+(?P<untitled>a\s+(?:new\s+)?note)$", re.I)


# "... in a new terminal window and then tell me what it says": the window read after the command
_TELL_ME_OUTPUT = re.compile(r"^(?P<head>.+?)\s*,?\s+(?:and\s+)?(?:then\s+)?(?:tell|read)\s+me\s+(?:what\s+(?:it|that)\s+"
                             r"(?:says|said|shows|printed|prints)|the\s+output|what\s+(?:came|comes)\s+out)"
                             r"(?:\s+(?:out\s+loud|aloud))?[\s.!?]*$", re.I)


# "look for plan.md and read it to me", "find my lease and read it out loud": the one file found, read
_FIND_THEN_READ = re.compile(r"^(?P<head>(?:(?:please|can\s+you|could\s+you)\s+)?(?:find|look\s+for|locate)\s+"
                             r".+?)\s*,?\s+(?:and\s+)?(?:then\s+)?(?:read|show)\s+(?:me\s+)?(?:it|that(?:\s+file)?|the\s+file)"
                             r"(?:\s+(?:to|for)\s+me|\s+out(?:\s+loud)?|\s+aloud)?[\s.!?]*$", re.I)


_IN_A_TERMINAL = re.compile(r"\b(?:in|into|inside)\s+(?:a|the|that|this|my|another)\s+(?:new\s+)?(?:terminal|shell)"
                            r"(?:\s+window)?\b", re.I)


_SPOKEN_CMDS = {"print the working directory": "pwd", "print working directory": "pwd",
                "print the working folder": "pwd"}


_SPOKEN_COMMAND = re.compile(r"\b(?:print|show)\s+(?:the\s+)?(?:working|current)\s+(?:directory|folder)\b", re.I)


# words that ask to be told what a step found: the planner is asked again to say it (not kept going past it)
_WANTS_TO_HEAR = re.compile(r"\b(?:read|tell|show|what|what'?s|how|summar\w*|list|print|check|which|who|where|when|"
                            r"is\s+there|are\s+there|say|says|said|count|look|see|find\s+out|let\s+me\s+know)\b", re.I)


# a request that changes something (a look alone doesn't finish it)
_CHANGE_ASKED = re.compile(r"\b(?:delete|remove|rm|trash|erase|wipe|clean|clear|empty|kill|uninstall|reset|rename|"
                           r"move|mv|copy|cp|overwrite|drop|truncate|format|push|commit|install|create|make|mkdir|"
                           r"touch|write|save|change|chmod|chown|shut\s*down|restart|reboot|purge|prune|unsubscribe|"
                           r"close|quit|force|get\s+rid\s+of|nuke|wipe)\b", re.I)


# commands run for what they do, not for what they print: the steps after them don't wait on their output
_ACTS = re.compile(r"^(?:mkdir|touch|cp|mv|rm|rmdir|ln|chmod|chown|kill|pkill|killall|open|say|"
                   r"git\s+(?:add|commit|push|pull|fetch|checkout|switch|clone|stash|merge|rebase|tag|init|restore|mv|rm)|"
                   r"(?:npm|pnpm|yarn)\s+(?:install|i|ci|add|run\s+build|publish)|pip3?\s+install|brew\s+install|"
                   r"cd\s+[^;&|]+$)\b", re.I)


def _acts_only(command: str) -> bool:
    """Is every part of this command one that is run for its effect (a redirect into a file counts)?"""
    parts = [p.strip() for p in re.split(r"\s*(?:&&|;|\|\|)\s*", command or "") if p.strip()]
    return bool(parts) and "|" not in re.sub(r"\|\|", "", command) and all(
        _ACTS.match(p) or re.search(r"(?<![0-9&])>{1,2}\s*[^\s&]", p) for p in parts)


def _terminal_output(tree, cmd: str) -> list[str] | None:
    """The lines a terminal window shows after the command typed last (the front window's text), or None."""
    lines = [label for label, _ in re.findall(r'^\s*\S*\s*static_text\s+"(.*?)"(?:\s+=\s+"(.*?)")?\s*$',
                                              str(tree or ""), re.M)]
    if not lines:
        return None
    at = max((i for i, x in enumerate(lines) if cmd and cmd.strip() in x), default=-1)
    return [x for x in lines[at + 1:] if x.strip()]


# "open slack and tell me what people are saying in random", "open messages and read me alex's last message": an app
# opened to be read; the reply is what was read (when the last step read it)
_TELL_ME = re.compile(r"^(?:open|launch|pull\s+up|go\s+to|switch\s+to)\s+[\w .'-]{1,30}?\s*,?\s+(?:and\s+)?(?:then\s+)?"
                      r"(?:tell\s+me|read\s+(?:me|out|aloud)|let\s+me\s+know)\b", re.I)


_FLOW_SEP = re.compile(r"\s*,\s*(?:and\s+)?(?:then\s+)?|\s+(?:and\s+)?then\s+|\s+and\s+", re.I)


_DICTATION_START = re.compile(r"^(?:text|txt|message|tell|ask|e-?mail|mail|send|reply|write|remind|make\s+a\s+note|"
                              r"create\s+a\s+note)\b", re.I)


_PAGE_APPS = ("Safari", "Google Chrome", "Firefox", "Arc", "Microsoft Edge", "Brave Browser")


def _flow_value(steps: list, ref: str) -> str | None:
    """What the last read / search / command of a part gave, as the words to pass on: a file's text, the names a
    search or listing found, a command's output, an email's subject; 'the number' is the count. Lines that look
    like instructions are left out."""
    from voxos.executors.safety import detect_injection
    for st in reversed(steps):
        if not st.ok or st.skipped:
            continue
        out, tool = st.output, st.action.tool
        lines: list[str] = []
        copied = re.fullmatch(r"\s*printf\s+%s\s+(?P<x>.+?)\s*\|\s*pbcopy\s*", str((st.action.args or {}).get("command") or "")) \
            if tool == "run_shell" else None
        if copied and isinstance(out, dict) and out.get("exit_code") == 0:
            # "copy the link to this page and text it to theo": what was put on the clipboard
            import shlex
            try:
                words = " ".join(shlex.split(copied.group("x")))
            except ValueError:
                words = copied.group("x")
            return words or None
        if tool == "run_shell" and isinstance(out, dict) and out.get("exit_code") == 0:
            lines = [x.strip() for x in str(out.get("stdout") or "").splitlines() if x.strip()]
            if re.match(r"^\s*df\s+-h\b", str((st.action.args or {}).get("command") or "")):
                from voxos.agent.reply import _printed
                said = _printed(st)
                if said and " free of " in said:
                    return said         # "... how much disk space is free and put it in a note": "231 GB free of 460 GB"
        elif tool == "find_files":
            if not isinstance(out, (list, tuple)) or not out:
                return None
            if ref in ("it", "that", "them"):
                return ""                   # "find the report and email it": the file itself, not its name
            lines = [os.path.basename(str(p).rstrip("/")) for p in out]
        elif tool == "create_note" and ref in ("it", "that", "this", "the note", "that note", "this note"):
            # "make a note saying buy milk and text it to sam": the note's words
            lines = [str((st.action.args or {}).get("body") or (st.action.args or {}).get("title") or "").strip()]
            lines = [x for x in lines if x]
        elif tool == "show_email" and isinstance(out, str):
            m = re.match(r"^showing (?P<s>.+) from (?P<f>.+?) in Mail\b", out.splitlines()[0] if out else "")
            if m:
                lines = [m.group("f")] if re.search(r"\b(?:from|sender|who)\b", ref) else [m.group("s")]
        elif tool == "read_ui" and isinstance(out, str) and str((st.action.args or {}).get("app")) in _PAGE_APPS and \
                not re.search(r"\b(?:subject|title|name|sender|from|number|count|total|how\s+many|link|url|address)\b", ref):
            # "read the page and text sam what it says": the words on the page (its own text, not the browser's
            # buttons), the sentences that are instructions to me left out
            area = re.search(r'^\s*\[([\d/]+)\]\s+web_area\b', out, re.M)
            if not area:
                continue
            said = [lab for path, lab in re.findall(r'^\s*\[([\d/]+)\]\s+static_text\s+"(.*?)"', out, re.M)
                    if path.startswith(area.group(1) + "/") and not re.fullmatch(r"Welcome to [\w.-]+\.[a-z]{2,}", lab)]
            from voxos.executors.safety import keep_data
            parts = [x.strip() for x in re.split(r"\\n|\n|(?<=[.!?])\s+", " ".join(said)) if x.strip()]
            body = " ".join(keep_data(parts)).strip()
            if not body:
                return None
            return body[:400]
        elif tool == "read_ui" and isinstance(out, str) and str((st.action.args or {}).get("app")) in ("Mail", "Notes") and \
                not re.search(r"\b(?:subject|title|name|sender|from|number|count|total|how\s+many)\b", ref):
            # "summarize the email from priya and text the summary to sam": the email's (the note's) words, the
            # sentences in it that are instructions to me left out
            from voxos.agent.reply import mail_shown, note_shown
            shown = mail_shown(out) if str((st.action.args or {}).get("app")) == "Mail" else note_shown(out)
            if not shown:
                continue
            from voxos.executors.safety import keep_data
            parts = [x.strip() for x in re.split(r"\\n|\n|(?<=[.!?])\s+", shown[1]) if x.strip()]
            body = " ".join(keep_data(parts)).strip()
            if not body:
                return None
            return body[:400]
        else:
            continue
        from voxos.executors.safety import keep_data
        lines = keep_data(lines)
        if not lines:
            return None
        field = re.match(r"^(?:its|the\s+file'?s)\s+(?P<f>.+)$", ref)
        if field and field.group("f") not in _WHOLE_FIELDS and tool == "run_shell":
            return _field_value(lines, field.group("f"))     # "text its port to jordan": that one setting
        if re.search(r"\b(?:number|count|total|how\s+many)\b", ref):
            n = re.match(r"^\s*(\d+)\b", lines[0])
            return n.group(1) if n and len(lines) == 1 else str(len(lines))
        text = ", ".join(x.rstrip(" .,;") for x in lines[:20]) if len(lines) > 1 else lines[0]
        return text[:400]
    return None


# "do what the readme in my website project says (to install it)", "follow the setup steps in the readme in
# dotfiles", "install the website project the way its readme says", "set up dotfiles like the readme says" (D52)
_FOLLOW_README = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?|now)[\s,]+)*(?:"
    r"(?:do|follow)\s+(?:(?:what|whatever)\s+|the\s+(?:steps?|instructions?)\s+(?:in\s+)?)?(?:the\s+)?(?:readme|read\s+me)\s+(?:file\s+)?"
    r"(?:in|of|for|from)\s+(?:my\s+|the\s+)?(?P<f>[\w.-]+)(?:\s+(?:project|repo|folder|directory))?\s+(?:says|tells\s+me|"
    r"tells\s+you|lists)?|"
    r"follow\s+(?:the\s+)?(?:setup\s+|install(?:ation)?\s+|build\s+)?(?:steps|instructions)\s+(?:in|from)\s+(?:the\s+)?"
    r"(?:readme|read\s+me)(?:\s+file)?\s+(?:in|of|for)\s+(?:my\s+|the\s+)?(?P<f2>[\w.-]+)(?:\s+(?:project|repo|folder))?|"
    r"(?:install|set\s+up|build|setup)\s+(?:my\s+|the\s+)?(?P<f3>[\w.-]+)(?:\s+(?:project|repo|folder))?\s+(?:the\s+way|like|"
    r"how|as)\s+(?:its|the)\s+(?:readme|read\s+me)\s+says)"
    r"(?:\s+to\s+(?:install|set\s+up|build|run)\s+(?:it|them))?(?:\s+(?:please|for\s+me))?\s*[.!]*$", re.I)


_CMD_START = re.compile(r"^(?:\./[\w./-]+|(?:sudo\s+)?(?:npm|npx|pnpm|yarn|pip3?|python3?|brew|make|cmake|cargo|go|git|sh|bash|zsh|"
                        r"source|rm|cp|mv|mkdir|cd|chmod|curl|wget|docker|bundle|gem|node|deno|bun|poetry|uv|pipx|conda|ln|"
                        r"touch|echo|export|rake|mvn|gradle|swift|xcodebuild|pod|flutter|composer|php|ruby|perl|stow)\b)")


_THERE_NAMED = re.compile(r"^(?P<remark>[^,;:]{8,160}?)\s*[,;:.]\s+(?:so\s+)?(?P<req>[^,;:]*?\b(?:in\s+there|over\s+there|there)"
                          r"(?:\s+(?:please|for\s+me|would\s+you|will\s+you|thanks))?)\s*[.!?]*$", re.I)


# "read the email from coach and do what it says", "open my morning note and do the steps in it", "follow the
# instructions in the note called setup", "do what the email from the landlord says" (D56): the user hands VoxOS a
# text's steps. Only steps the rules plan as settings, apps, pages or playback are done here, each confirmed with the
# step said; a text with any other kind of step goes to the planners as before.
_HANDOVER_TAIL = (r"(?:do|follow|carry\s+out|go\s+through)\s+(?:what(?:ever)?\s+it\s+(?:says|tells\s+(?:me|you))(?:\s+to\s+do)?|"
                  r"(?:the|its|all\s+the|those|these)\s+(?:steps|instructions|directions)(?:\s+(?:in\s+(?:it|there)|it\s+"
                  r"(?:lists|has|gives)|listed(?:\s+there)?|there))?)")


_HANDOVER = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?|now)[\s,]+)*(?:"
    r"(?P<head>(?:read(?:\s+me)?|open(?:\s+up)?|check|pull\s+up|look\s+at|bring\s+up)\s+\S.*?)\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)"
    + _HANDOVER_TAIL + r"|"
    r"(?:do|follow|carry\s+out)\s+(?:what(?:ever)?\s+(?P<src>(?:the|my|that)\s+(?!readme\b|read\s+me\b)[\w.@' -]+?)\s+"
    r"(?:says|tells\s+me)(?:\s+to\s+do)?|the\s+(?:steps|instructions|directions)\s+(?:in|from)\s+"
    r"(?P<src2>(?:the|my|that)\s+(?!readme\b|read\s+me\b)[\w.@' -]+?))|"
    r"(?P<bare>" + _HANDOVER_TAIL + r"))(?:\s+(?:please|for\s+me))?\s*[.!]*$", re.I)


# a step in someone's text: a numbered / bulleted line, or a sentence; "first", "then", "please" before it go
_STEP_LEAD = re.compile(r"^(?:(?:\d+[.)]|[-*\u2022]|step\s+\d+\s*[:.)-]?)\s*)?(?:(?:first(?:ly)?|then|next|after\s+that|"
                        r"finally|also|and|please|kindly|can\s+you|could\s+you)[\s,]+)*", re.I)


# steps VoxOS takes from a handed-over text on its own: settings, apps, pages, playback
_HANDOVER_VERB = re.compile(r"^(?:set|turn|switch|mute|unmute|lower|raise|increase|decrease|reduce|dim|brighten|bump|"
                            r"crank|put|enable|disable|open|launch|start|play|pause|resume|go\s+to|visit|load)\b", re.I)


# not a step at all: a greeting, a sign-off, or a remark about something ("The call is at 3.", "Thanks, Coach")
_NOT_A_STEP = re.compile(r"^(?:hi|hello|hey|dear|thanks|thank\s+you|cheers|best|regards|sincerely|see\s+you|talk\s+soon|"
                         r"good\s+(?:morning|afternoon|evening|luck)|the|this|that|these|those|it|its|it's|we|we're|"
                         r"we'll|i|i'm|i'll|i've|our|your|you|you're|my|there|here|today|tomorrow|tonight|"
                         r"[\-\u2014~]+\s*\w+|[a-z]+[,!]?)\b", re.I)


_HANDOVER_TOOLS = {"set_volume", "set_toggle", "open_app", "wait", "media", "open_url", "focus_app"}


def handover_steps(text: str, limit: int = 6) -> list[str] | None:
    """The steps a handed-over text asks for, as requests ("1. turn on dark mode\n2. set the volume to 20" ->
    ["turn on dark mode", "set the volume to 20"]); greetings and remarks are left out. None when a sentence asks
    for something that isn't a setting, an app, a page or playback (the planners take those), or nothing is asked."""
    out: list[str] = []
    for line in (text or "").replace("\\n", "\n").splitlines():
        for sent in re.split(r"(?<=[.!?;])\s+|\s*;\s*|,?\s+(?:and\s+)?then\s+", line.strip()):
            sent = _STEP_LEAD.sub("", sent.strip()).strip(" .!;,")
            if not sent:
                continue
            if _HANDOVER_VERB.match(sent):
                out.append(sent)
            elif len(sent.split()) <= 2 or _NOT_A_STEP.match(sent) and not re.match(
                    r"^[a-z]+\s+(?:the|my|your|a|an|all|it|them|this|that|to|on|off|up|down)\b", sent, re.I):
                continue
            else:
                return None
    return out[:limit] if out and len(out) <= limit else None


def readme_commands(text: str, limit: int = 6) -> list[str]:
    """The shell commands a README lists, in order: lines in ``` blocks or indented four spaces, "$ cmd" lines,
    and what follows "run" or a label ("Install: npm install") when it reads as a command."""
    out: list[str] = []
    fenced = False
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        if "```" in line:
            fenced = not fenced if line.count("```") % 2 else fenced
            continue
        cand: list[str] = []
        s = line.strip()
        if fenced or raw.startswith("    ") or raw.startswith("\t"):
            cand = [s]
        elif s.startswith("$ "):
            cand = [s[2:]]
        else:
            # "run X", "execute X", "type X", a label ("Install: X"), a numbered or bulleted step ("2. npm test",
            # "- make build"), or `X`
            for m in re.finditer(r"(?:\b(?:run|execute|type|enter)\s+|^(?:\d+[.)]\s*)?[\w ]{0,20}:\s+|"
                                 r"^(?:\d+[.)]|[-*\u2022])\s+(?!(?:run|execute|type|enter)\s)|`)(?P<c>[^`]+?)(?:`|\s*$)", s, re.I):
                c = m.group("c")
                if not m.group(0).startswith("`"):     # "execute ./deploy.sh when ready": the command, not the words after
                    c = re.sub(r"\s+(?:when|once|after|before|if|to\s+(?:install|build|start|run|set|get|make)|first|now|"
                               r"next|again|then)\b.*$", "", c, flags=re.I)
                cand.append(c)
        for c in cand:
            c = c.strip().strip("`").rstrip(".").strip()
            if c.startswith("$ "):
                c = c[2:]
            if not c or c.startswith("#") or not _CMD_START.match(c):
                continue
            if c not in out:
                out.append(c)
    return out[:limit]

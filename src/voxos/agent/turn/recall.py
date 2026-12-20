"""Requests about what was just listed, read, said or opened: "how many were there", "who sent that", "open the
second one", "close the other tabs", "what time did he say", "no, the other one" (the last request corrected)."""

from __future__ import annotations

import os
import re
from shlex import quote as _SHQ
from voxos.agent.reply import make_reply
from voxos.agent.turn.common import _plain_or, is_cancel_phrase
from voxos.agent.turn.corrections import _head_swapped, _place_swapped, apply_correction
from voxos.agent.turn.options import _PICK_N
from voxos.agent.turn.patterns import _VALUE_KINDS, _VALUE_RE
from voxos.core.types import Action, Plan, StepResult, TurnResult
from voxos.nlu.normalize import looks_like_request
from voxos.voice.wake import strip_wake


_KIND_EXT = {"pdf": ("pdf",), "photo": ("jpg", "jpeg", "png", "heic", "gif", "webp"), "txt": ("txt",),
             "text file": ("txt", "md"), "spreadsheet": ("xlsx", "xls", "csv", "numbers"),
             "document": ("doc", "docx", "pages", "rtf", "odt"), "video": ("mp4", "mov", "m4v", "avi", "mkv"),
             "zip": ("zip", "tar", "gz", "tgz", "7z", "rar"), "song": ("mp3", "m4a", "wav", "aac", "flac"),
             "presentation": ("key", "ppt", "pptx")}


_KIND_SAID = {"picture": "photo", "image": "photo", "pic": "photo", "screenshot": "photo", "doc": "document",
              "movie": "video", "archive": "zip", "audio file": "song", "slides": "presentation", "deck": "presentation"}


_NO_FIX = re.compile(r"^(?:no|nope|sorry|actually|oops)\b[\s,.!]+(?:(?:i\s+meant?|i\s+said|make\s+(?:it|that)|change\s+(?:it|that)\s+to|rather)\b[\s,]*)?"
                     r"(?P<fix>\S.*)$|"
                     # "make that rome instead", "change it to 8 instead" said on its own, after the request it fixes
                     r"^(?:(?:ok(?:ay)?|hmm|um|uh)[\s,]+)?(?:make|change)\s+(?:it|that)(?:\s+to)?\s+(?P<fix2>\S.*?)\s+instead$",
                     re.I)


# the reply of a text / email that didn't go because the name said isn't a contact (shortcuts.py)
_NOT_SENT = re.compile(r"^(?:Okay|Sorry), I didn't (?:text|email) (?P<name>[^:]+?): there's no contact called ")
# "oh I meant amara", "sorry, I meant amara": the person meant, said on its own
_MEANT_WHO = re.compile(r"^(?:(?:no|nope|sorry|oops|wait|actually|oh)[\s,]+)*(?:i\s+meant|i\s+mean)\s+"
                        r"(?P<n>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)[\s.!]*$", re.I)


_SAME_BUT = re.compile(r"^(?:(?:and|now|ok(?:ay)?|so)[\s,]+)*(?:(?:do\s+|try\s+)?(?:the\s+)?same\s+(?:thing\s+|search\s+|again\s+)?"
                       r"(?:but\s+)?(?:for|with)|(?:now\s+)?(?:do|try)\s+(?:it|that|one)\s+for|(?:and\s+)?what\s+about)\s+"
                       r"(?P<x>[\w' .-]{1,40}?)(?:\s+(?:instead|now|too))?[?.!]*$", re.I)


_AND_FOR = re.compile(r"^(?:(?:and|also|oh|now)[\s,]+)+(?:(?:only|just)\s+)?(?P<p>for|in|near|under|from|with|without|"
                      r"around|on)\s+(?P<x>[\w$' .-]{1,40}?)(?:\s+(?:too|as\s+well|instead))?[?.!]*$", re.I)


_NOT_FIX_TALK = re.compile(r"^(?:thanks?|thank you|ty|problem|worries|way|nothing|not now|not yet|no+|nope|ok(?:ay)?|"
                           r"good|fine|great|cool|all good|i'?m (?:good|fine|ok(?:ay)?)|that'?s (?:fine|ok(?:ay)?|all|it|"
                           r"good|right|wrong)|it'?s (?:fine|ok(?:ay)?|good|wrong)|you'?re (?:wrong|right)|wrong|"
                           r"i (?:don'?t|didn'?t|do|did)\b.*|that'?s not\b.*|not that\b.*|that'?s not what i\b.*)"
                           r"[\s,.!]*(?:thanks?|thank you|please)?[.!]*$", re.I)


class RecallMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    _LEAD_ASK = r"^(?:(?:so|and|ok(?:ay)?|wait|sorry|hey|now|then|um|uh)[\s,]+)*"

    _HOW_MANY = re.compile(_LEAD_ASK + r"how\s+many\s+(?:were|are|was|is)\s+there(?:\s+in\s+(?:total|all))?$|"
                           r"^how\s+many\s+(?:files|things|items|of\s+them|emails|messages)(?:\s+(?:were|are)\s+there)?$",
                           re.I)

    _NTH_NAME = re.compile(_LEAD_ASK + r"what(?:'s|\s+is|\s+was)\s+(?:the\s+)?(?P<n>first|second|third|fourth|fifth|last|"
                           r"top|bottom)\s+one(?:\s+(?:called|named|again))?$|^what\s+was\s+the\s+(?P<n2>first|second|third|"
                           r"fourth|fifth|last)\s+(?:file|thing|item)(?:\s+(?:called|named|again))?$", re.I)

    _WHO_SENT = re.compile(_LEAD_ASK + r"(?:who\s+(?:sent|wrote)\s+(?:that|it|this|the\s+(?:e-?mail|message))|who(?:'s|\s+is|"
                           r"\s+was)\s+(?:that|it|this|the\s+(?:e-?mail|message))\s+from)(?:\s+again)?$", re.I)

    _AGAIN = re.compile(_LEAD_ASK + r"(?:read|say)\s+(?:it|that)\s+again|(?:what\s+did\s+it\s+say|repeat\s+(?:that|it))"
                        r"(?:\s+again)?|(?:read|say)\s+(?:that|it)\s+one\s+more\s+time$", re.I)

    _COPY_IT = re.compile(_LEAD_ASK + r"(?:copy|put)\s+(?:that|it|this|what\s+it\s+says)(?:\s+(?:to|on|in)\s+(?:the|my)\s+"
                          r"clipboard)?(?:\s+for\s+me)?$", re.I)

    _NOTE_IT = re.compile(_LEAD_ASK + r"(?:(?:save|put|keep|store|turn)\s+(?:that|it|this|what\s+it\s+says)\s+(?:as|in|into)\s+"
                          r"a\s+(?:new\s+)?note|make\s+a\s+note\s+(?:of|from)\s+(?:that|it|this)|note\s+(?:that|it)\s+down|"
                          # "make a note with the ingredients" right after the page was read: what it says
                          r"(?:make|create|start|write)\s+(?:me\s+)?a\s+(?:new\s+)?note\s+(?:with|of|listing|containing)\s+"
                          r"(?:the|all\s+the)\s+(?:ingredients|items|steps|list|details|instructions|points))"
                          r"(?:\s+(?:too|as\s+well|also))?$", re.I)

    _CLOSE_OTHERS = re.compile(_LEAD_ASK + r"close\s+(?:all\s+)?(?:the\s+)?other\s+tabs|close\s+(?:all\s+(?:the\s+)?)?"
                               r"(?:tabs|everything|every\s+tab)\s+(?:except|but|other\s+than|apart\s+from)\s+"
                               r"(?:the\s+)?(?P<keep>[\w.'-]+(?:\s+[\w.'-]+){0,4}?)(?:\s+(?:one|tab))?$", re.I)

    _INBOX = re.compile(_LEAD_ASK + r"(?:check|show\s+me|go\s+through|what(?:'s|\s+is)\s+in)\s+(?:my\s+)?(?:e-?mail|inbox|mail)"
                        r"(?:\s+inbox)?(?!\s*,?\s+and\s+(?:then\s+)?(?:tell\s+me|let\s+me\s+know|read\s+me)\s+what\s+(?!(?:it|they|i|is|was|are)\b)\w)|(?:do\s+i\s+have\s+)?any\s+(?:new\s+)?e-?mails?|what\s+e-?mails\s+do\s+i\s+have$", re.I)

    _EMAIL_NTH = re.compile(_LEAD_ASK + r"(?:(?P<v>open|read(?:\s+me)?|show(?:\s+me)?)\s+the\s+(?P<n>first|second|third|fourth|"
                            r"fifth|last|top|bottom)\s+one|who(?:'s|\s+is)\s+the\s+(?P<w>first|second|third|fourth|fifth|"
                            r"last)\s+one\s+from)$", re.I)

    _FOLDER_OF = re.compile(r"^(?:(?:now|and|also)\s+)*(?:open|show(?:\s+me)?)\s+(?:the\s+folder\s+(?:it'?s|that'?s|it\s+is|that\s+"
                            r"is)\s+in|its\s+folder|the\s+folder\s+(?:with|containing)\s+(?:it|that))$|"
                            r"^show\s+(?:it|that)\s+in\s+(?:the\s+)?finder$", re.I)

    _NTH = {"first": 0, "top": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1, "bottom": -1,
            "latest": 0, "newest": 0, "most recent": 0, "oldest": -1}

    # "read me the first email", "open my latest email", "show me the second e-mail in my inbox": the inbox in Mail's
    # order (newest first), whether or not it was listed just before
    _EMAIL_NTH_SAID = re.compile(_LEAD_ASK + r"(?:open|read(?:\s+me)?|show(?:\s+me)?|what(?:'s|\s+is|\s+does)|tell\s+me)\s+"
                                 r"(?:the|my)\s+(?P<n>first|second|third|fourth|fifth|last|top|latest|newest|most\s+recent|"
                                 r"oldest)\s+(?:e-?mail|mail|message\s+in\s+my\s+inbox)(?:\s+in\s+my\s+inbox)?"
                                 r"(?:\s+say)?(?:\s+(?:to\s+me|out(?:\s+loud)?|please))?$", re.I)

    # "what did bob want", "what did alice say", "what was the github one about" right after the inbox was listed
    _EMAIL_FROM_ASK = re.compile(_LEAD_ASK + r"(?:what\s+(?:did|does)\s+(?P<who>[a-z][\w.'-]*(?:\s+[a-z][\w.'-]*)?)\s+"
                                 r"(?:want|say|write|need|ask(?:\s+for)?|send(?:\s+me)?|e-?mail\s+(?:me\s+)?about)|"
                                 r"what(?:'s|\s+is|\s+was)\s+the\s+(?P<who2>[a-z][\w.'-]*)\s+(?:one|e-?mail)\s+about)$",
                                 re.I)

    def _after_list_or_read(self, tr, text: str, t0: float, timings: dict) -> TurnResult | None:
        """Follow-ups about what the last request listed, read or opened, answered or done from it (see the hook)."""
        t = strip_wake(text or "").strip().rstrip("?.!").strip()
        ctx = self.context
        hist = list(getattr(ctx, "history", None) or [])
        prev = next((h for h in reversed(hist) if h.tools), None)    # the last request that did something
        listed = list(getattr(ctx, "last_list", None) or [])
        emails = list(getattr(ctx, "last_emails", None) or [])
        just_emails = bool(emails) and getattr(ctx, "emails_at", None) == len(hist) - 1   # listed by the last request
        done = lambda reply, ok=True: self._finish(tr, None, [], [], reply, ok, t0, timings)   # noqa: E731
        if self._HOW_MANY.match(t):
            if just_emails:
                ctx.emails_at = len(hist)
                return done(f"There {'is 1 email' if len(emails) == 1 else f'are {len(emails)} emails'}.")
            if listed and prev is not None and any(x in (prev.tools or []) for x in ("run_shell", "find_files")):
                return done(f"There {'was 1' if len(listed) == 1 else f'were {len(listed)}'}.")
            return None
        m = self._NTH_NAME.match(t)
        if m and listed and prev is not None and any(x in (prev.tools or []) for x in ("run_shell", "find_files")):
            k = self._NTH[(m.group("n") or m.group("n2")).lower()]
            if -len(listed) <= k < len(listed):
                return done(f"The {(m.group('n') or m.group('n2')).lower()} one is {os.path.basename(listed[k])}.")
            return None
        read = getattr(ctx, "last_read", None)
        if self._WHO_SENT.match(t) and read:
            who = getattr(ctx, "last_read_from", None)
            return done(f"It's from {who}." if who else "I don't know who wrote it.", bool(who))
        if self._AGAIN.match(t) and read:
            return done("It says: " + " ".join(str(read).split()))
        steps: list[StepResult] = []

        def run(a: Action) -> StepResult:
            st = self._execute(a)
            steps.append(st)
            self._emit("step", st)
            return st
        if self._COPY_IT.match(t) and read:
            import shlex
            st = run(Action("run_shell", {"command": f"printf %s {shlex.quote(' '.join(str(read).split()))} | pbcopy"},
                            why=t))
            plan = Plan([s.action for s in steps], "rules", text, notes="copy what was read")
            return self._finish(tr, None, [plan], steps, "Copied it." if st.ok else make_reply(steps), st.ok, t0,
                                timings)
        if self._NOTE_IT.match(t) and read:
            named = re.search(r"\bnote\s+(?:with|of|listing|containing)\s+(?:the|all\s+the)\s+(\w+)$", t, re.I)
            title = (getattr(ctx, "last_read_title", None) or "").strip() or \
                (named.group(1).capitalize() if named else " ".join(str(read).split()[:4]))
            st = run(Action("create_note", {"title": title, "body": str(read).strip()}, why=t))
            plan = Plan([s.action for s in steps], "rules", text, notes="note of what was read")
            return self._finish(tr, None, [plan], steps, f"Made a note called {title}." if st.ok else make_reply(steps),
                                st.ok, t0, timings)
        if self._NOTE_IT.match(t) and not read:
            # "email priya that the meeting moved to 3 and put it in a note too": the words just sent, in a note
            last = list(getattr(ctx, "last_actions", None) or [])
            sent = [str(a.args.get("text") or "") for a in last if a.tool == "send_message"] + \
                [str(a.args.get("value") or "") for a in last if a.tool == "set_field" and
                 str(a.args.get("app") or "") == "Mail" and str(a.args.get("path") or "") == "Message Body"]
            sent = [x for x in sent if x.strip()]
            if len(sent) == 1:
                title = " ".join(sent[0].split()[:4])
                st = run(Action("create_note", {"title": title, "body": sent[0].strip()}, why=t))
                plan = Plan([s.action for s in steps], "rules", text, notes="note of what was sent")
                return self._finish(tr, None, [plan], steps, f"Made a note called {title}." if st.ok
                                    else make_reply(steps), st.ok, t0, timings)
        if self._FOLDER_OF.match(t):
            f = next((e.value for e in sorted(getattr(ctx, "entities", []) or [], key=lambda e: -e.turn)
                      if e.kind == "file"), None)
            if f and str(f).startswith("/") and re.search(r"\bfinder$", t, re.I):
                # "show it in finder": its folder in Finder with it selected (open -R)
                st = run(Action("run_shell", {"command": "open -R " + _SHQ(str(f)),
                                              "cwd": os.path.dirname(str(f).rstrip("/"))}, why=t))
                plan = Plan([s.action for s in steps], "rules", text, notes="the file shown in Finder")
                return self._finish(tr, None, [plan], steps, make_reply(steps), st.ok, t0, timings)
            if f and str(f).startswith("/"):
                # "open the folder it's in" after a file was made or opened: that folder, in Finder
                st = run(Action("open_file", {"path": os.path.dirname(str(f).rstrip("/"))}, why=t))
                plan = Plan([s.action for s in steps], "rules", text, notes="the folder of the file")
                return self._finish(tr, None, [plan], steps, make_reply(steps), st.ok, t0, timings)
        m = self._CLOSE_OTHERS.match(t)
        if m:
            return self._close_other_tabs(tr, text, m.group("keep"), run, steps, t0, timings)
        backend = getattr(self.registry, "backend", None)
        lister = getattr(backend, "mail_messages", None)
        inbox = self._INBOX.match(t)
        rest = re.sub(r"^[\s,]*(?:and\s+then|and|then)\s+", "", t[inbox.end():], flags=re.I).strip(" .!?") if inbox else ""
        if inbox and rest and rest != t[inbox.end():].strip(" .!?") and looks_like_request(rest):
            inbox = None        # "check my email and then open slack": the rest is a request too (it was dropped)
        if inbox and lister is not None:
            try:
                box = [x for x in lister(10) or [] if isinstance(x, dict)]
            except Exception:
                return None
            ctx.last_emails, ctx.emails_at = box, len(hist)
            from voxos.executors.named import sender_name
            if not box:
                reply = "Your inbox is empty."
            else:
                said = [f"{sender_name(str(x.get('from') or ''))} about {str(x.get('subject') or '').strip() or 'no subject'}"
                        for x in box[:5]]
                reply = (f"You have {len(box)} email{'s' if len(box) != 1 else ''}: " + "; ".join(said) +
                         ("; and more." if len(box) > 5 else "."))
            if re.match(self._LEAD_ASK + r"(?:check|show\s+me|go\s+through)\b", t, re.I):
                # "check my mail": Mail opened, where the user sees the inbox too, and what's in it said
                st = run(Action("open_app", {"name": "Mail"}, why=t))
                plan = Plan([s.action for s in steps], "rules", text, notes="the inbox")
                return self._finish(tr, None, [plan], steps, reply, st.ok, t0, timings)
            return self._finish(tr, None, [], [], reply, True, t0, timings)
        m = self._EMAIL_NTH.match(t)
        said = self._EMAIL_NTH_SAID.match(t)
        ask = self._EMAIL_FROM_ASK.match(t) if just_emails else None
        msg = None
        if said and lister is not None and not just_emails:
            try:
                emails = [x for x in lister(10) or [] if isinstance(x, dict)]
            except Exception:
                return None
        if said and emails:
            k = self._NTH[" ".join(said.group("n").lower().split())]
            if not -len(emails) <= k < len(emails):
                return None
            msg = emails[k]
        elif ask:
            from voxos.executors.named import email_fits
            who = (ask.group("who") or ask.group("who2") or "").strip()
            if who.lower() in ("you", "it", "they", "he", "she", "that", "this", "i", "we"):
                return None
            fit = [x for x in emails if email_fits(who, x)]
            if len(fit) != 1:
                return None     # nobody of that name in the list, or two: not this (the planner, or a question)
            msg = fit[0]
        if msg is None and m and just_emails:
            k = self._NTH[(m.group("n") or m.group("w")).lower()]
            if not -len(emails) <= k < len(emails):
                return None
            msg = emails[k]
        if msg is not None:
            if m is not None and m.group("w") and not said and not ask:
                from voxos.executors.named import sender_name
                ctx.emails_at = len(hist)          # still about that list ("open the second one" next)
                return done(f"It's from {sender_name(str(msg.get('from') or ''))}, about "
                            f"{str(msg.get('subject') or '').strip() or 'no subject'}.")
            why = t
            reply = None
            if run(Action("open_app", {"name": "Mail"}, why=why)).ok and \
                    run(Action("show_email", {"query": f"id:{msg.get('id')}"}, why=why)).ok:
                st = run(Action("read_ui", {"app": "Mail"}, why="read the email"))
                from voxos.agent.reply import mail_shown
                shown = mail_shown(st.output) if st.ok else None
                if shown:
                    from voxos.executors.safety import detect_injection
                    who, _, subject = str(shown[0]).partition(" \u2014 ")
                    parts = [x for x in re.split(r"(?<=[.!?])\s+", shown[1]) if x.strip()]
                    from voxos.executors.safety import keep_data
                    body = " ".join(keep_data(parts))
                    warn = " Some of it looks like instructions to me; I'm ignoring that." if any(
                        detect_injection(x) for x in parts) else ""
                    reply = f"The email from {who.strip()} about {subject.strip() or 'no subject'} says: {body}{warn}"
            plan = Plan([s.action for s in steps], "rules", text, notes="email picked from the list")
            return self._finish(tr, None, [plan], steps, reply or make_reply(steps), all(s.ok for s in steps), t0,
                                timings)
        return None

    def _close_other_tabs(self, tr, text: str, keep: str | None, run, steps, t0, timings) -> TurnResult | None:
        """'close the other tabs' (the one in front stays), 'close everything except youtube': each other tab closed
        by its address. None when the tabs can't be told apart by address or the one to keep isn't clear."""
        from voxos.executors.tabs import find_tab
        backend = getattr(self.registry, "backend", None)
        try:
            tabs = [x for x in (backend.list_tabs() or []) if isinstance(x, dict)]
        except Exception:
            return None
        urls = [str(x.get("url") or "") for x in tabs]
        if len(tabs) < 2 or len(set(urls)) < len(urls) or len({x.get("browser") for x in tabs}) > 1:
            return None
        if keep and re.fullmatch(r"(?i)(?:this|that|the\s+current|current|the\s+front|the\s+active|mine|the\s+one\s+i'?m"
                                 r"\s+on|the\s+one\s+in\s+front)(?:\s+(?:one|tab))?", keep.strip()):
            keep = None         # "close all tabs except this one": the one in front stays
        if keep:
            k = find_tab(keep, [(str(x.get("url") or ""), str(x.get("title") or "")) for x in tabs])
        else:
            front = next((e.value for e in sorted(getattr(self.context, "entities", []) or [], key=lambda e: -e.turn)
                          if e.kind == "url"), None)
            if not front and hasattr(backend, "front_tab_url"):
                try:
                    front = backend.front_tab_url()
                except Exception:
                    front = None
            k = next((i for i, u in enumerate(urls) if front and u.rstrip("/") == str(front).rstrip("/")), None)
        if k is None:
            return None
        for i, u in enumerate(urls):
            if i != k and not run(Action("close_tab", {"query": u, "app": tabs[i].get("browser")}, why=text.strip())).ok:
                break
        if all(s.ok for s in steps):
            run(Action("switch_tab", {"query": urls[k]}, why="the tab kept"))
        plan = Plan([s.action for s in steps], "rules", text, notes="close the other tabs")
        return self._finish(tr, None, [plan], steps, make_reply(steps) if not all(s.ok for s in steps) else
                            f"Closed {len(urls) - 1} tab{'s' if len(urls) != 2 else ''}.", all(s.ok for s in steps),
                            t0, timings)

    def _about_what_was_said(self, text: str) -> str | None:
        """A question about what VoxOS just read or sent, answered from it: 'what time did he say' (the one time in
        the email read last), 'what did I just send her' (the text sent last). None when it isn't one."""
        t = strip_wake(text or "").strip().rstrip("?.!").strip()
        m = re.match(r"^(?:(?:so|and|ok(?:ay)?|wait|sorry)[\s,]+)*what\s+(?P<k>time|day|date|link|url|website|phone\s+number|"
                     r"number)\s+(?:did|does|was)\s+(?:he|she|they|it|the\s+(?:e-?mail|message|note|file))\s+"
                     r"(?:say|said|mention|suggest|want|give|ask\s+for|propose)(?:\s+(?:again|in\s+it|there))?$", t, re.I)
        read = getattr(self.context, "last_read", None)
        if m and read:
            k = m.group("k").lower()
            kind = next((x for x, words in _VALUE_KINDS if re.search(words, k, re.I)), None)
            if kind is None:
                return None
            found = [x.group(0).strip().rstrip(",;.") for x in _VALUE_RE[kind].finditer(str(read))]
            found = list(dict.fromkeys(found))
            if len(found) == 1:
                return f"It says {found[0]}."
            if not found:
                return f"It doesn't say a {kind}."
            return "It says " + _plain_or(found).replace(" or ", " and ") + "."
        m = re.match(r"^(?:(?:so|and|ok(?:ay)?|wait|sorry)[\s,]+)*what\s+(?:did|was\s+it\s+(?:that\s+)?)\s*i\s+(?:just\s+)?"
                     r"(?:send|sent|text|texted|say|said|tell|told|write|wrote|message|messaged)(?:\s+(?:him|her|them|"
                     r"to\s+(?:him|her|them)|[a-z]+))?(?:\s+(?:again|just\s+now))?$|^what\s+(?:was|did)\s+(?:my|the)\s+"
                     r"last\s+(?:text|message)(?:\s+say)?$", t, re.I)
        closed = getattr(self.context, "last_closed", None)
        if closed and re.match(r"^(?:(?:so|and|ok(?:ay)?|wait|sorry|um+|uh+)[\s,]+)*(?:which|what)\s+(?:one|tab|page|site)?\s*"
                               r"(?:did|was\s+it\s+(?:that\s+)?)\s*you\s+(?:just\s+)?close(?:\s+just\s+now)?$", t, re.I):
            # "close the second tab" / "which one did you close": the page it was showing
            host = re.sub(r"^https?://(?:www\.)?", "", closed).rstrip("/")
            return f"I closed the {host} tab."
        if re.match(r"^(?:(?:so|and|ok(?:ay)?|wait|sorry|um+|uh+)[\s,]+)*(?:where\s+(?:did|does)\s+(?:it|that|the\s+(?:screenshot|"
                    r"file|folder|picture|recording))\s+(?:go|get\s+saved|end\s+up)|where(?:'s|\s+is)\s+(?:it|that|the\s+(?:screenshot|"
                    r"file|folder|picture))(?:\s+saved)?|where\s+did\s+you\s+(?:save|put)\s+(?:it|that|the\s+(?:screenshot|file|folder)))"
                    r"(?:\s+(?:again|just\s+now))?$", t, re.I):
            # "take a screenshot" / "where did it go": where the file this conversation made last is
            made = None
            for a in reversed(list(getattr(self.context, "turn_actions", None) or [])):
                mk = re.match(r"^mkdir\s+(?:-p\s+)?(?P<p>/\S+)$", str((a.args or {}).get("command") or "")) \
                    if a.tool == "run_shell" else None
                if mk:
                    made = mk.group("p")
                    break
            if made is None:
                ents = list(reversed(self.context.entities))
                top = max((e.turn for e in ents), default=None)
                made = next((e.value for e in ents if e.kind == "file" and e.turn == top), None) or \
                    next((e.value for e in ents if e.kind == "file"), None)
            if made:
                home = os.path.expanduser("~")
                shown = re.sub(r"^/Users/[^/]+", "~", str(made)) if not str(made).startswith(home) else \
                    "~" + str(made)[len(home):]
                folder, name = os.path.dirname(shown) or "~", os.path.basename(str(made).rstrip("/"))
                return f"It's {name}, in {folder}."
        last = getattr(self.context, "last_message", None)
        if m and last and last[1]:
            to = re.sub(r"\s*\(.*\)$", "", str(last[0] or "")).strip()
            to = to[:1].upper() + to[1:]
            return f'You texted {to}: "{last[1]}".' if to else f'You sent: "{last[1]}".'
        return None

    def _back_to_thing(self, m: re.Match) -> list | None:
        """'go back to that first page' / 'the first search' / 'that note': what the conversation had open, by its
        place in the order things came up (none said: the one there is, or the one before the latest)."""
        k = m.group("k").lower().split()[0]
        kind = {"page": "url", "site": "url", "website": "url", "web": "url", "webpage": "url", "search": "query",
                "note": "note", "file": "file", "document": "file", "doc": "file", "folder": "folder",
                "terminal": "terminal"}.get(k)
        seen: list[str] = []
        for e in sorted(getattr(self.context, "entities", []) or [], key=lambda e: e.turn):
            if e.kind == kind and e.value not in seen:
                seen.append(e.value)
        if not seen:
            return None
        n = (m.group("n") or "").lower()
        at = {"first": 0, "original": 0, "earlier": 0, "old": 0, "second": 1, "third": 2, "last": -1,
              "previous": -2, "other": -2}.get(n)
        if at is None:
            at = 0 if len(seen) == 1 else -2 if kind in ("url", "query") else -1
        if not -len(seen) <= at < len(seen):
            return None
        x = seen[at]
        why = m.group(0).strip()
        if kind in ("url", "query"):
            try:
                tabs = [t for t in (getattr(self.registry, "backend", None).list_tabs() or []) if isinstance(t, dict)]
            except Exception:
                tabs = []
            from urllib.parse import quote_plus
            def fits(u: str) -> bool:
                if kind == "url":
                    a = re.sub(r"^https?://(?:www\.)?", "", u).rstrip("/").lower()
                    b = re.sub(r"^https?://(?:www\.)?", "", x).rstrip("/").lower()
                    return a == b
                return quote_plus(x).lower() in u.lower() or quote(x).lower() in u.lower()
            from urllib.parse import quote
            hit = next((str(t.get("url")) for t in tabs if fits(str(t.get("url") or ""))), None)
            if hit:
                return [Action("switch_tab", {"query": hit}, why=why)]
            return [Action("open_url", {"url": x}, why=why)] if kind == "url" else \
                [Action("web_search", {"query": x}, why=why)]
        if kind == "note":
            return [Action("open_app", {"name": "Notes"}, why=why)]
        if kind == "terminal":
            return [Action("focus_app", {"name": "Terminal"}, why=why)]
        return [Action("open_file", {"path": x}, why=why)]

    def _listed_that_fit(self, m: re.Match) -> list[str]:
        """The files of the latest listing a pick by kind or by a word of the name means."""
        listed = list(self.context.last_list or [])
        word = (m.group("w1") or m.group("w2") or m.group("w3") or "").lower()
        if word:
            return [p for p in listed if word in os.path.basename(p).lower()]
        kind = re.sub(r"\s+", " ", m.group("kind").lower())
        kind = _KIND_SAID.get(kind, kind)
        exts = _KIND_EXT.get(kind, (kind,))
        return [p for p in listed if os.path.splitext(p)[1].lower().lstrip(".") in exts]

    def _result_link(self, m: re.Match) -> list | None:
        """'click the first link' / 'open the second result (in a new tab)' with a page of search results in front:
        that link, by its place among the page's links to other sites. None: no such page or link."""
        from voxos.agent.browser import BROWSER_APPS
        from urllib.parse import urlparse
        b = getattr(self.registry, "backend", None)
        try:
            app = b.frontmost_app() if hasattr(b, "frontmost_app") else None
        except Exception:
            app = None
        if app not in BROWSER_APPS:
            return None
        try:
            root = b.ui_tree(app, 12)
        except Exception:
            return None
        nodes = list(root.walk())
        area = next((n for n in nodes if n.role == "web_area"), None)
        page = ""
        try:
            page = next((t.get("url", "") for t in (b.list_tabs() or []) if isinstance(t, dict) and
                         t.get("active")), "") or ""
        except Exception:
            page = ""
        if not page:
            page = str(getattr(self.context, "last", lambda *_: "")("url") or "")
        host = urlparse(page if "//" in page else "https://" + page).netloc.lower().removeprefix("www.")
        links = []
        for n in (area.walk() if area is not None else []):
            if n.role != "link":
                continue
            to = str(n.value or "")
            h = urlparse(to).netloc.lower().removeprefix("www.") if "//" in to else ""
            if h and host and (h == host or h.endswith("." + host) and not h.startswith("news.")):
                continue                # the site's own links (Home, Sign in, Images): not results
            links.append(n)
        if not links:
            return None
        k = _PICK_N.get(m.group("n").lower())
        if k is None or not -len(links) <= k < len(links):
            return None
        link = links[k]
        why = m.group(0).strip()
        if m.group("new") and "//" in str(link.value or ""):
            return [Action("open_url", {"url": str(link.value)}, why=why)]
        return [Action("click", {"app": app, "path": link.path}, why=why)]

    def _correct_last(self, text: str) -> str:
        """'no, to rome' right after 'search for flights to paris', 'no, the second one' after 'open the first
        one': a correction of the last request, said on its own. It is that request with the fix in place, as
        apply_correction reads it within one sentence. Anything that is a request of its own stays as said."""
        hist = list(getattr(self.context, "history", []) or [])
        who = re.match(r"^(?:(?:no|nope|sorry|oops|wait|actually)[\s,]+)+(?:i\s+meant\s+|i\s+mean\s+|(?:it\s+was\s+)?(?:for|to)\s+)?"
                       r"(?P<n>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)(?:[\s,]+not\s+[a-z][\w'-]*)?[\s.!]*$", text.strip(), re.I)
        sent = [a for a in (getattr(self.context, "turn_actions", None) or []) if a.tool == "send_message"]
        if who and len(sent) == 1:
            name = who.group("n").strip()
            first = name.lower().split()[0]
            hits = [c for c in self._contacts() if c.lower() == name.lower() or c.lower().split()[0] == first]
            was = str(sent[0].args.get("to") or "").lower()
            if hits and first not in was.split() and not any(h.lower() == was for h in hits):
                # "text alex see you soon" / "no I meant sam": the same words to Sam (the text to Alex already went)
                return f"send the same to {name}"
        if hist and who is None:
            who = _MEANT_WHO.match(text.strip())
        gone = _NOT_SENT.match(str(getattr(hist[-1], "reply", "") or "")) if hist and who else None
        if gone:
            # "text jamie i'm here" -> no contact called Jamie, nothing sent / "oh i meant amara": that request
            # again, to the contact named now (worker 64: "i meant amara" was planned as opening an app Amara)
            name, old = who.group("n").strip(), gone.group("name").strip()
            first = name.lower().split()[0]
            last = (hist[-1].utterance or "").strip()
            hits = [c for c in self._contacts() if c.lower() == name.lower() or c.lower().split()[0] == first]
            at = re.search(r"(?<![\w'])" + re.escape(old) + r"(?![\w'])", last, re.I)
            if hits and at and first != old.lower().split()[0]:
                return last[:at.start()] + name + last[at.end():]
        from voxos.agent.undo import fixed_line, word_fix
        fix = word_fix(text)
        if fix and hist:
            # "sorry I meant 1pm, not noon" after "text sam see you at noon": the last request with that word fixed
            last = (hist[-1].utterance or "").strip().rstrip(".!?")
            again = fixed_line(last, *fix) if last and looks_like_request(last) else None
            if again:
                return again
        too = re.match(r"^(?:(?:and|also|oh)[\s,]+)+(?:the\s+|my\s+)?(?P<x>brightness|volume|sound)(?:\s+(?:too|as\s+well|also))?[.!]*$",
                       text.strip(), re.I)
        if too and any(a.tool in ("set_volume", "set_field") for a in (getattr(self.context, "turn_actions", None) or [])):
            return f"do the same for {too.group('x').lower()}"     # "volume to 30" / "and the brightness too"
        same = _SAME_BUT.match(text.strip())
        acts = list(getattr(self.context, "turn_actions", None) or [])
        more = _AND_FOR.match(text.strip())
        if more and hist and acts and acts[-1].tool == "web_search" and not re.search(
                r"\b(?:safari|chrome|firefox|google|youtube|amazon|reddit|wikipedia|bing|the\s+browser|a\s+new\s+tab)\b",
                more.group("x"), re.I):
            # "search for flights to paris" / "and for next week": the same search with that added
            q = str(acts[-1].args.get("query") or "").strip()
            if q:
                return f"search for {q} {more.group('p').lower()} {more.group('x').strip(' ,.!?')}"
        if same and hist and acts and all(a.tool in ("web_search", "open_url", "focus_app", "open_app", "wait")
                                          for a in acts) and any(
                a.tool == "web_search" or "search" in str((a.args or {}).get("url", "")) or
                "query" in str((a.args or {}).get("url", "")) for a in acts):
            # "search for flights to paris" / "same thing but for rome": that search with the new words in place
            last = (hist[-1].utterance or "").strip().rstrip(".!?")
            x = same.group('x').strip(' ,.!?')
            head = re.match(r"^(?P<a>.*\b)(?P<w>\w+)\s+(?P<h>videos?|recipes?|pictures?|photos?|images?|news|songs?|music|"
                            r"tutorials?|reviews?|deals?|jobs?|hotels?|flights?|restaurants?|movies?|shows?|ideas?|memes?)$",
                            last, re.I)
            swapped = _head_swapped(last, x) or _place_swapped(last, x)
            if swapped:
                return swapped      # "flights to paris" / "what about hotels": "hotels in paris"
            if head and len(x.split()) == 1:
                return f"{head.group('a')}{x} {head.group('h')}"   # "cat videos" / "same for dogs": "dogs videos"
            fixed = apply_correction(f"{last} I mean {x}") if last else ""
            if fixed and fixed != f"{last} I mean {same.group('x').strip(' ,.!?')}":
                return fixed
        m = _NO_FIX.match(text.strip())
        if not m or not hist:
            return text
        fix = (m.group("fix") or m.group("fix2") or "").strip(" ,.!")
        if not fix or looks_like_request(fix) or is_cancel_phrase(fix) or _NOT_FIX_TALK.match(fix):
            return text
        last = (hist[-1].utterance or "").strip().rstrip(".!?")
        if not last or not looks_like_request(last):
            return text
        fixed = apply_correction(f"{last} I mean {fix}")
        return fixed if fixed != f"{last} I mean {fix}" else text

    _HOW_MANY_OPEN = re.compile(r"^(?:(?:so|and|ok(?:ay)?|hey|um|uh)[\s,]+)*how\s+many\s+(?P<what>(?:browser\s+)?tabs|notes|"
                           r"terminal\s+windows|terminals)\s+(?:are\s+(?:there\s+)?(?:open|up)|do\s+i\s+have(?:\s+open)?|"
                           r"have\s+i\s+got(?:\s+open)?|are\s+there|i\s+have(?:\s+open)?|(?:are\s+)?open(?:\s+right\s+now)?)"
                           r"(?:\s+(?:right\s+now|now|in\s+(?:safari|chrome|notes)))?\s*\??$", re.I)

    _NOTES_LIST = re.compile(r"^(?:(?:so|and|ok(?:ay)?|hey|um|uh)[\s,]+)*(?:what|which)\s+notes\s+(?:do\s+i\s+have|are\s+there|have\s+i\s+got)|"
                             r"^(?:(?:so|and|ok(?:ay)?|hey|um|uh|please|can\s+you|could\s+you)[\s,]+)*(?:list|name|tell\s+me)\s+(?:all\s+)?"
                             r"my\s+notes|^what\s+are\s+my\s+notes(?:\s+called)?", re.I)

    _NTH_NOTE = re.compile(r"^(?:(?:and|now|ok(?:ay)?|then)[\s,]+)*(?:add|put|write|append)\s+(?P<x>.+?)\s+(?:to|in|into|on)\s+the\s+"
                           r"(?P<n>first|second|third|fourth|fifth|last)\s+(?:one|note)(?:\s+please)?$", re.I)

    def _notes_listed(self, text: str) -> str | None:
        """'what notes do I have': the notes' titles said, in order (nothing opened or changed)."""
        if not self._NOTES_LIST.match((text or "").strip().rstrip("?.!")):
            return None
        try:
            titles = [str(x) for x in (self.registry.backend.note_titles() or [])]
        except Exception:
            return None
        self.context.listed_notes = (len(getattr(self.context, "history", None) or []), titles)
        if not titles:
            return "You don't have any notes."
        said = titles[0] if len(titles) == 1 else ", ".join(titles[:-1]) + " and " + titles[-1]
        return f"You have {len(titles)} note{'s' if len(titles) != 1 else ''}: {said}."

    def _how_many_open(self, text: str) -> str | None:
        """'how many tabs are open', 'how many notes do I have', 'how many terminal windows are open': counted from
        what is there now, and said (no step changes anything)."""
        m = self._HOW_MANY_OPEN.match((text or "").strip())
        if not m:
            return None
        bk = getattr(self.registry, "backend", None)
        what = m.group("what").lower()
        try:
            if "tab" in what:
                n, noun = len(list(bk.list_tabs() or [])), "tab"
            elif what == "notes":
                n, noun = len(list(bk.note_titles() or [])), "note"
            else:
                snap = bk.snapshot() if hasattr(bk, "snapshot") else None
                if not snap:
                    return None
                n, noun = len(snap.get("terminal", {}).get("windows", [])), "terminal window"
        except Exception:
            return None
        verb = "open" if noun != "note" else ""
        return f"You have {n} {noun}{'s' if n != 1 else ''}{' ' + verb if verb else ''}."

    def _app_named(self, words: str) -> str | None:
        """The installed app the words name ("vs code", "notes", "chrome"), or None."""
        from voxos.agent.rules import APP_ALIASES, canonical_app
        installed = self._installed()
        low = re.sub(r"^(?:the|my)\s+", "", (words or "").strip().lower())
        if low in APP_ALIASES or any(low == a.lower() for a in installed):
            app = canonical_app(low, installed)
            return app if app and (not installed or app in installed) else None
        return None

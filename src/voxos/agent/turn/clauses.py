"""Splitting the router's clauses where one request ran into the next ("open spotify play music and turn it up"),
and a verb said once for several parts ("go to wikipedia, then the github homepage")."""

from __future__ import annotations

import re
from voxos.agent.turn.rewrite import _LEAD_VERB
from voxos.core.types import Clause, RouterResult, Span
from voxos.nlu.normalize import looks_like_request


# a note's clause that stops where its words should start ("make a note saying", "a note that says")
_SAYING_END = re.compile(r"\bnote\s+(?:saying|that\s+says|which\s+says|to\s+say|reading)\s*:?$", re.I)


_SLOTLESS = frozenset({"volume_up", "volume_down", "mute", "media_play", "media_pause", "media_next", "media_previous",
                       "new_tab", "close_window", "screenshot"})


_OPEN_AND = re.compile(r"^(?P<head>(?:go to|open|launch|pull up|switch to)\s+\S.*?)\s*,?\s+(?:and then|and|then)\s+"
                       r"(?P<tail>\w.*)$", re.I)


class ClauseSplitMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _split_run_on(self, router: RouterResult | None) -> RouterResult | None:
        """"open spotify play music and turn it up": the router kept "play music" inside the open_app clause. When
        an app clause has words after its app that start a request of their own, those are parsed as their own
        clauses, in order."""
        if router is None or not router.clauses:
            return router
        out: list = []
        changed = False
        clauses = list(router.clauses)
        k = 0
        while k + 1 < len(clauses):
            c, nxt = clauses[k], clauses[k + 1]
            if c.intent == "create_note" and _SAYING_END.search(c.text) and \
                    not re.match(r"^\W*(?:and|then|also)\b", nxt.text, re.I):
                # "make a note saying | bring snacks": the router cut the note's words off as a request of their own
                # ("bring" read as "bring up" an app); what follows "saying" is the note's words
                body = nxt.text.strip()
                joined = f"{c.text.rstrip()} {body}"
                slots = tuple(c.slots) + (Span("text", body, len(c.text.rstrip()) + 1, len(joined)),)
                clauses[k:k + 2] = [Clause(joined, c.intent, c.confidence, slots)]
                changed = True
                continue
            k += 1
        for c in clauses:
            span = next((s for s in c.slots if s.label == "app" and s.end > 0), None)
            rest = c.text[span.end:].strip(" ,.") if span is not None and c.intent in ("open_app", "switch_app",
                                                                                         "quit_app") else ""
            m = _OPEN_AND.match(c.text) if not rest else None
            if m and c.intent not in ("open_app", "open_url", "switch_app") and looks_like_request(m.group("tail")):
                # "go to github and click explore" came back as one click clause: the opening is its own step
                parts = [self.router.parse(m.group("head")), self.router.parse(m.group("tail"))]
                if all(p.clauses and all(x.intent not in ("unknown", "complex") and x.confidence >= 0.8
                                         for x in p.clauses) for p in parts):
                    out.extend(x for p in parts for x in p.clauses)
                    changed = True
                    continue
            if c.intent in _SLOTLESS:
                # "turn the volume down and put it in dark mode" came back as one volume clause: a command with
                # nothing to fill in ends where "and <a request>" starts, and the rest is parsed on its own
                mm = re.search(r"\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)(?P<tail>\S.*)$", c.text, re.I)
                head = re.sub(r"^(?:(?:and|then|also|so|now|after\s+that)[\s,]+)*(?:and|then|also)?$", "",
                              c.text[:mm.start()].strip(), flags=re.I) if mm else ""
                # Only for a rest that is a System Settings switch: any other rest can point back at the first
                # part ("take a screenshot and send it to mom") and is left to the whole-clause paths
                from voxos.agent.settings import settings_steps
                if mm and head.strip() and settings_steps(mm.group("tail")) is not None:
                    more = self.router.parse(mm.group("tail"))
                    if more.clauses and all(m.intent not in ("unknown", "complex") for m in more.clauses):
                        out.append(Clause(c.text[:mm.start()].strip(), c.intent, c.confidence, ()))
                        out.extend(more.clauses)
                        changed = True
                        continue
            cut = self._note_run_on(c) if c.intent == "create_note" else None
            if cut is not None:
                out.extend(cut)
                changed = True
                continue
            if rest and len(rest.split()) >= 2 and looks_like_request(rest):
                more = self.router.parse(rest)
                if more.clauses and all(m.intent not in ("unknown", "complex") for m in more.clauses):
                    head = c.text[:span.end]
                    out.append(Clause(head, c.intent, c.confidence, tuple(s for s in c.slots if s.end <= span.end)))
                    out.extend(more.clauses)
                    changed = True
                    continue
            out.append(c)
        out, said_again = self._verb_said_once(out)
        changed = changed or said_again
        return RouterResult(router.text, tuple(out), router.latency_ms) if changed else router

    def _verb_said_once(self, clauses: list) -> tuple[list, bool]:
        """"go to wikipedia, then the github homepage": a part with no verb of its own takes the verb of the part
        before it ("go to the github homepage"); "run git status and git log in the dotfiles folder": a command run
        in a folder said once at the end, for both. Only when the part re-parses as one clear request."""
        out = list(clauses)
        changed = False
        for k in range(1, len(out)):
            c, prev = out[k], out[k - 1]
            if c.intent not in ("complex", "unknown") or c.slots:
                continue
            bare = re.sub(r"^[\s,]*(?:(?:and|then|also|after\s+that|next)\s+)*", "", c.text, flags=re.I).strip(" ,.")
            if not bare or looks_like_request(bare) or len(bare.split()) > 8 or \
                    re.match(r"^(?:thanks?|thank\s+you|please|cheers|ty|thx|appreciate\s+it|that'?s\s+all|bye)\b", bare, re.I):
                continue
            v = _LEAD_VERB.match(prev.text.strip())
            if not v:
                continue
            again = f"{v.group('v')} {bare}"
            try:
                more = self.router.parse(again)
            except Exception:
                continue
            if len(more.clauses) != 1 or more.clauses[0].intent in ("complex", "unknown") or \
                    more.clauses[0].confidence < 0.8 or \
                    not (more.clauses[0].slots or more.clauses[0].intent == "open_url"):
                continue
            if more.clauses[0].intent in ("open_app", "switch_app", "quit_app", "open_url") and \
                    not re.search(r"\.[a-z]{2,}\b", bare, re.I):
                from voxos.agent.rules import APP_ALIASES, SITES
                known = {a.lower() for a in self._installed()} | set(APP_ALIASES) | set(SITES)
                said = re.sub(r"^(?:the|my)\s+", "", bare.lower())
                said = re.sub(r"\s+(?:app|homepage|home\s+page|website|site|page)$", "", said)
                if said not in known:
                    continue        # "..., and thank you" isn't an app to open
            out[k] = more.clauses[0]
            changed = True
            where = re.search(r"\s+(?:in|inside)\s+(?:the\s+|my\s+)?[\w.-]+(?:\s+[\w.-]+)?\s+(?:folder|project|repo|directory)$",
                              bare, re.I)
            if where and prev.intent in ("run_command", "new_terminal") and \
                    not re.search(r"\b(?:in|inside)\s+\S", prev.text[v.end():], re.I):
                try:
                    both = self.router.parse(prev.text.strip() + where.group(0))
                except Exception:
                    both = None
                if both is not None and len(both.clauses) == 1 and both.clauses[0].intent == prev.intent:
                    out[k - 1] = both.clauses[0]
        return out, changed

    def _note_run_on(self, c: Clause) -> list | None:
        """"make a note called q3 with the body revenue up, email it to alice@example.com": a note's words run to
        the end of its clause, so a request after a comma that the router left inside it ate the request. A comma
        followed by something the router reads as a request of its own ends the note there."""
        for m in re.finditer(r",\s*(?:(?:and then|then|and)\s+)?", c.text):
            rest = c.text[m.end():].strip()
            if not looks_like_request(rest) or len(rest.split()) < 2:
                continue
            try:
                more = self.router.parse(rest)
            except Exception:
                return None
            if more.clauses and all(x.intent not in ("unknown", "complex", "create_note") and x.confidence >= 0.8
                                    for x in more.clauses):
                at = m.start()
                head = c.text[:at]
                slots = tuple(s if s.end <= at else Span(s.label, head[s.start:].strip(), s.start, at)
                              for s in c.slots if s.start < at)
                return [Clause(head, c.intent, c.confidence, slots), *more.clauses]
        return None

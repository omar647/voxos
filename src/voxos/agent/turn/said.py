"""The first stage of a turn: what was said, rewritten the way it was meant before anything reads it (Agent._rewrite_said).
Most rewrites are pure functions (agent/turn/rewrite.py, corrections.py, nlu/normalize.py); this runs them in their
order, with what only the agent knows (contacts, folders, open tabs, the last request)."""

from __future__ import annotations

import re
from voxos.agent.messaging import set_recorded_genders
from voxos.agent.rules import SITES as _SITES
from voxos.agent.terminal import known_folder
from voxos.agent.turn.common import CancelToken, _DICTATED, _your, is_cancel_phrase
from voxos.agent.turn.corrections import actually_again, number_fixed, particle_fixed, who_said_again
from voxos.agent.turn.rewrite import (_site_put_on, confirm_waiver_off, app_after_er, app_named_first, apps_one_by_one, dont_leave,
                                      each_its_own, first_said_last, number_pick, read_note_then_add, read_then_act,
                                      site_then_play, spoken_domain, thing_it, verb_for_each)
from voxos.core.types import Transcript, TurnResult
from voxos.nlu.normalize import (browser_page, channel_first, each_place, folder_in_terminal, foreign_read,
                                 hesitations_off, looks_like_request, note_fields, note_then_add, notes_one_by_one,
                                 polite_off, remember_as_note, sound_alike_terms, things_heard)


# words after "text" that start what's sent, not who it goes to
_GO_ON = re.compile(r"^go\s+on(?:to)?\s+(?:the\s+)?(?P<x>[\w.\-/ ]+?)(?:\s+(?:website|site))?[.!]*$", re.I)


# "don't delete the groceries note", "please never empty the trash": a request said not to be done
_DONT_DO = re.compile(r"^(?:(?:please|ok(?:ay)?|and|but|so)[\s,]+)*(?:don'?t|dont|do\s+not|never)\s+"
                      r"(?!forget\b|let\s+me\s+forget\b|mind\b|disturb\b)(?P<rest>\S.*)$", re.I)


_DONT_THEN = re.compile(r"^[^,]+?\s*,\s*(?:(?:but|just|instead|only)\s+)*(?P<do>\w.*)$", re.I)


# words people say twice on purpose: intensifiers (D54 counts them), set phrases, numbers
_SAID_TWICE = {"really", "very", "super", "duper", "way", "much", "more", "bye", "night", "knock", "yes", "yeah", "chop",
               "tut", "boo", "pew", "ha", "haha", "hah", "two", "three", "four", "five", "six", "seven", "eight", "nine",
               "zero", "one", "ten", "far", "long", "over", "again", "now", "tick", "tock", "ding", "dong", "beep"}


_HEDGE_END = re.compile(r"(?:[\s,]+(?:i\s+guess|i\s+suppose|i\s+think|i\s+reckon|if\s+that'?s\s+(?:ok|okay|alright|fine)|"
                        r"while\s+you'?re\s+at\s+it|whilst\s+you'?re\s+at\s+it|or\s+whatever|or\s+something|"
                        # "turn the volume up by 20 you know (what i mean)", "... by ten or so": talk at the end
                        r"you\s+know(?:\s+what\s+i\s+mean)?|or\s+so))+"
                        r"[\s.!?]*$", re.I)


_STRETCHED_PLEASE = re.compile(r"\b(?:p+l+e+a+s+e+|p+l+e+e+a*s+e*|p+l+[zs]+|p+l+e+a+s+e*|p+u+h*l+e+a+s+e+)\b", re.I)


_STRETCHED_THANKS = re.compile(r"\bt+h+a+n+k+s+\b", re.I)


_REASON_END = re.compile(r"[\s,]+(?:because|cause|'cause|cuz|coz|since)\s+(?:it'?s|it\s+is|its|i'?m|i\s+am|im|we'?re|we\s+are|"
                         r"they'?re|this\s+is|that'?s|there'?s|i\s+(?:need|want|have|can'?t|don'?t)|i'?ve|my\s+\w+\s+is)\b"
                         r"[^,;:]{0,60}$", re.I)


_KEEP_END = re.compile(r"[\s,]+(?:but|and|while\s+you)\s+(?:keep|leave)\s+(?:the\s+|my\s+)?[\w' .-]{2,40}?\s+"
                       r"(?:open|running|going|alone|as\s+(?:is|it\s+is)|up|on)\s*[.!]*$", re.I)


_SKIP_PERMS = re.compile(r"dangerously[\s-]+skip[\s-]+permissions|\bskip(?:ping)?\s+(?:all\s+)?(?:the\s+)?permissions?\b|"
                         r"\byolo\s+mode\b|\bwithout\s+(?:any\s+)?permission(?:s|\s+prompts|\s+checks)\b", re.I)


# "leggimi l'email di lucia... i mean read me lucia's email": a pause, "I mean", and the whole request said over
_SAID_AGAIN = re.compile(r"^(?P<a>\S.*?)(?:\s*(?:\.{2,}|\u2026)\s*|\s*[,;-]\s*)(?:(?:no|sorry|oops|um+|uh+)[\s,]+)*"
                         r"(?:i\s+mean|i\s+meant|or\s+rather)[\s,]+(?P<b>(?:read|open|show|play|tell|find|search|check|"
                         r"what|close|quit|go\s+to|turn|set)\b.+)$", re.I)


_NAME_BACK = re.compile(r"[\s,]+(?:hold\s+on|hang\s+on|wait|oops|sorry|no)[\s,]+not\s+(?:to\s+)?[\w']+(?:\s+[\w']+)?\s*[,.;]\s*", re.I)


class SaidMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

    def _rewrite_said(self, tr: Transcript, text: str, t0: float, token: CancelToken,
                      timings: dict) -> tuple[str, TurnResult | None]:
        """What was said, rewritten the way it was meant, in order: a request said over, fillers, words said twice,
        numbers fixed by the next one (D29), "don't X", undo (D12), references put in ... Returns the text, and the
        TurnResult when the turn already ended here (a refusal, "Okay, I won't ...", an undo)."""
        # "lee el archivo nota.txt en mi escritorio": that read, said in English (D71), before the turn is judged
        # read-only or not
        again = _SAID_AGAIN.match(text.strip()) if text else None
        if again and looks_like_request(again.group("b")) and len(again.group("b").split()) >= 3 and \
                not re.search(r"\b(?:it|that|this|them|him|her|instead|too)\b", again.group("b"), re.I):
            # "leggimi l'email di lucia... i mean read me lucia's email": the request said over, whole; only it is
            # what was asked (the read wasn't judged a read, and the email went unsaid)
            text = again.group("b").strip()
        text = foreign_read(text) if text else text
        if self.guard is not None:
            self.guard.start_turn(text)
            carried = getattr(self, "_carried_untrusted", None)
            if carried:
                # "read the email from it, then reply to it": what an earlier part of the same request read is
                # still screen text here (a recipient, a link or words copied from it are judged as such)
                self.guard.untrusted.extend(carried)
        set_recorded_genders(self._contact_pronouns())     # D7: "her" is the recipient only when that is known
        for obj in (*self.planners.values(), self.registry):
            for hook in ("reset", "new_turn"):      # planners forget the last conversation; policy counters reset
                f = getattr(obj, hook, None)
                if callable(f):
                    try:
                        f()
                    except Exception:
                        pass
        if self.game is not None and text:
            played = self._play(tr, text, t0, timings)
            if played is not None:
                return text, played
        if text and _SKIP_PERMS.search(text) and re.search(r"\b(?:claude|cloud|clawed|claud)\b", text, re.I):
            # the flag can't be dropped silently (that isn't what was said) and the session would then run commands
            # without asking anyone: say so instead
            return text, self._finish(tr, None, [], [], "I won't start Claude with --dangerously-skip-permissions: it would "
                                "run commands without asking you. I can start it the normal way.", False, t0, timings)
        if text:
            unwaived = confirm_waiver_off(text)
            if unwaived != text and not _DICTATED.search(unwaived):
                text = unwaived     # "restart the mac, don't bother asking": the request; its confirmation stays (D99)
            text = thing_it(text)       # "i'm done with wifi for today, turn it off": before the remark goes
            text = app_after_er(text)       # "open safari er chrome": Chrome (it opened "Safari Chrome")
            text = hesitations_off(text)    # "set the um the volume to uh sixty": what was meant, said once
            text = app_named_first(text)    # "te- terminal, c-could you launch it": Terminal (it asked what to open)
            if not _DICTATED.search(text):
                text = things_heard(text)   # "switch on dork mode", "turn of the wifi": the setting meant
                # "open slack slack", "mute the sound sound": a word said twice in a row is said once (it opened an app
                # called "Slack Slack"); words said twice on purpose ("really really loud", "bye bye") stay
                # a web address said in words keeps them all ("duck duck go dot com" is duckduckgo.com)
                text = re.sub(r"\b(?P<w>[a-z][a-z']{2,})(?:\s*,?\s+(?P=w)\b)+",
                              lambda m: m.group(0) if m.group("w").lower() in _SAID_TWICE or
                              re.match(r"(?:\s+[a-z0-9-]+){0,3}\s+dot\s+[a-z]", m.string[m.end():], re.I)
                              else m.group("w"), text, flags=re.I)
            # "brightness to thirty, no, seventy", "text jordan running 20 no 10 minutes late": a number fixed by the
            # number said right after it is that number, wherever it was said (D29)
            text = number_fixed(text)
            text = actually_again(text)     # "text leo bring chips, actually bring salsa": salsa, to Leo
            if not _DICTATED.search(text):
                text = particle_fixed(text)     # "turn wifi off, actually on": on (it was turned off)
            # "open the voxos folder in terminal": a terminal in that folder, before anything reads "in terminal"
            # as an app to click in
            text = folder_in_terminal(text)
            text = _STRETCHED_PLEASE.sub("please", text)     # "put on a song pleeease": said long, still please
            text = _STRETCHED_THANKS.sub("thanks", text)
            text = polite_off(text)     # "uh can you text sam ...", "would you mind closing spotify": the request
            text = self._there_named(text)     # "... my voxos project, get me a terminal in there": in voxos
            from voxos.agent.broad import too_bright, wish_said
            text = too_bright(text)     # "it's too bright": the screen's brightness, not a yes
            text = wish_said(text)      # "i wanna see my calendar", "lemme see my downloads": what is asked for
            if not _DICTATED.search(text):
                # "wifi off and bluetooth off too i guess", "kill wifi, and bluetooth while you're at it": a hedge
                # at the end is talk, not part of the last request (it quit an app called "Too")
                text = _HEDGE_END.sub("", text).strip() or text
                # "lower the volume by like ten": the number, without the filler (it set the volume to 10)
                text = re.sub(r"\b(?P<p>by|to|at)\s+like\s+(?=\d|(?:one|two|three|four|five|six|seven|eight|nine|ten|"
                              r"fifteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|a\s+hundred|half)\b)",
                              r"\g<p> ", text, flags=re.I)
                text = re.sub(r"\s+as\s+well\s*[.!]*$", " too", text, flags=re.I)  # "pull up calendar as well"
                why = _REASON_END.search(text)
                if why and looks_like_request(text[:why.start()]):
                    # "turn the volume down to fifteen because it's loud": the reason is talk ("loud" had made it a
                    # step down, and the fifteen was lost)
                    text = text[:why.start()].strip(" ,")
                keep = _KEEP_END.search(text)
                if keep and re.search(r"\b(?:quit|close|kill|exit|shut)\b", text[:keep.start()], re.I):
                    # "quit music and calendar but keep slack open": keeping an app is nothing to do (it was
                    # opened, and Calendar was left running)
                    text = text[:keep.start()].strip(" ,")
            m = _GO_ON.match(text.strip())
            if m and (m.group("x").lower() in _SITES or re.fullmatch(r"[\w-]+(?:\.[\w-]+)+(?:/\S*)?", m.group("x"))):
                text = "go to " + m.group("x")      # "go on amazon", "go onto reddit.com": the site, as "go to"
        if text:
            text = who_said_again(text, self._contacts())   # "email jonas, no, nadia, that ...": to Nadia only
            nb = _NAME_BACK.search(text)
            if nb and looks_like_request(text[nb.end():]):
                # "text diego hold on not diego, text liam that i'm outside": the first one taken back, even in a
                # message (the words "hold on not Diego" were sent to Diego)
                text = text[nb.end():].strip()
        if text and not _DICTATED.search(text):
            text = dont_leave(text)     # "don't leave bluetooth on": turned off (it said "Okay, I won't")
            text = thing_it(text)       # "i don't need bluetooth anymore, flip it off": Bluetooth off
        if text and not is_cancel_phrase(text):
            m = _DONT_DO.match(text.strip())
            if m and looks_like_request(m.group("rest")) and not self._dialog_answer_steps(text):
                # ("don't save it" with a save dialog up is its Don't Save button, not a request not to do something)
                then = _DONT_THEN.match(m.group("rest"))
                if then and looks_like_request(then.group("do")):
                    text = then.group("do")     # "don't delete anything, just list them": the second part
                else:
                    # "don't delete the groceries note", "never empty the trash": nothing to do (the rules made a
                    # note called groceries; the planners read past the "don't")
                    what = _your(m.group("rest").strip(" .!"))
                    return text, self._finish(tr, None, [], [], f"Okay, I won't {what}.", True, t0, timings)
        if text and self._undo_record is not None:
            from voxos.agent.undo import is_undo, word_fix
            if is_undo(text):
                # "undo that", "oops go back": the last request's changes taken back (decision D12)
                return text, self._take_back(tr, t0, timings)
            fix = word_fix(text)
            fixed = self._fix_note_word(tr, fix, t0, timings) if fix else None
            if fixed is not None:
                # "sorry I meant mark, not mike" right after "add call mike to my todo note": the word fixed in
                # that line (decision D9)
                return text, fixed
        elif text:
            from voxos.agent.undo import is_undo
            if is_undo(text) and not re.search(r"\bgo\s+back\b", text, re.I):
                return text, self._finish(tr, None, [], [], "There's nothing to undo.", False, t0, timings)
        if text:
            text = remember_as_note(text)   # "remember i parked on level three": a note
        if text:
            text = channel_first(text)      # "tell priya by email that ...": "email priya that ..."
            # "change the title of my note recipes to dinner recipes", "update the name of the groceries note to food":
            # that note renamed (it made a note called recipes)
            text = re.sub(r"^(?P<lead>(?:(?:please|can\s+you|could\s+you)\s+)?)(?:change|update|edit|switch|set|make)\s+the\s+"
                          r"(?:title|name|heading)\s+(?:of|on|for)\s+(?:my|the|that)\s+(?:(?P<n1>note)\s+(?P<a>[\w' -]+?)|"
                          r"(?P<b>[\w' -]+?)\s+note)\s+(?:to|into)\s+(?P<new>\S.*)$",
                          lambda m: f"{m.group('lead')}rename my note {m.group('a') or m.group('b')} to {m.group('new')}",
                          text.strip(), flags=re.I)
            text = note_then_add(text)      # "rename my note todo to x and add y": y added to that note
            put_in = re.match(r"^(?P<lead>.*?)\b(?P<v>make|create|start|write|open)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?note\s+"
                              r"(?:called|titled|named)\s+(?P<t>[\w' -]{1,40}?)\s*,?\s+and\s+(?:then\s+)?(?:put|add|write|list|"
                              r"jot|stick)\s+(?P<b>[^.;]+?)\s+(?:in|into|on|to)\s+(?:it|there|the\s+note|that\s+note)\s*[.!]*$",
                              text.strip(), re.I)
            if put_in:
                # "(so for the party on saturday) make a note called party supplies and put balloons, candles and paper
                # plates in it": one note with that list (it made three notes, one per comma)
                lead = put_in.group("lead").strip(" ,")
                keep = f"{put_in.group('lead').rstrip()} " if lead and looks_like_request(lead) else ""
                text = f"{keep}make a note called {put_in.group('t').strip()} that says {put_in.group('b').strip()}" if keep \
                    else f"make a note called {put_in.group('t').strip()}: {put_in.group('b').strip()}"   # one note (colon)
            text = notes_one_by_one(text)   # "make two notes, one called x and one called y": one, then the other
            _known = list(getattr(self.planners.get("rules"), "folders", None) or []) or \
                list(getattr(self.context, "known_folders", []) or [])
            text = each_place(text, lambda f: bool(known_folder(f, _known)))   # "claude in voxos and another in website"
            text = note_fields(text)        # "make a new note, title X, body: Y": one note, that title and body
            text = read_then_act(text)      # "read alex's last message and reply on my way": read, then the reply
            text = read_note_then_add(text)     # "read my todo note and add milk to it": that note, then added to
            from voxos.agent.broad import calendar_reworded
            text = calendar_reworded(text)  # "check my calendar for my next meeting and text it to alex" (D33)
        if text and not _DICTATED.search(text):
            # "quit that last one", "close this first one": the same as "the last one" (it went back a track)
            text = re.sub(r"\b(?:that|this)\s+(first|second|third|last|other|previous|latest)\s+one\b", r"the \1 one", text,
                          flags=re.I)
            if self.context.last("terminal") is not None:
                # "in the earlier window, run pwd" after two terminals: the first one opened
                text = re.sub(r"\b(?P<p>in|on|inside|into)\s+the\s+(?:earlier|older|previous|original|first)\s+(?:terminal\s+)?"
                              r"(?:window|terminal|one|shell|tab)\b", r"\g<p> the first terminal", text, flags=re.I)
                front = re.match(r"^(?P<w>(?:in|inside)\s+the\s+(?:first|second|third|last|[\w.-]+)\s+(?:terminal|window|shell))\s*,?\s*"
                                 r"(?P<r>(?:run|type|execute|do)\s+.+)$", text.strip(), re.I)
                if front:
                    text = f"{front.group('r').rstrip(' .!')} {front.group('w')}"   # the place said first, then the request
            # "close whichever of those i asked for first", "quit the one you opened last": that one by order
            text = re.sub(r"\b(?:whichever|whatever|the\s+one|which\s+ever)(?:\s+(?:one|app))?(?:\s+of\s+(?:those|them|the\s+two|these))?"
                          r"\s+(?:i\s+(?:asked\s+(?:you\s+)?for|opened|said|wanted|launched|started)|you\s+(?:opened|launched|started))"
                          r"\s+(?P<o>first|last|second|earlier|later)\b",
                          lambda m: "the " + {"earlier": "first", "later": "last"}.get(m.group("o").lower(), m.group("o").lower())
                          + " one", text, flags=re.I)
            # "open a blank new tab", "a new empty tab": a new tab
            text = re.sub(r"\b(?:blank|empty)\s+new\s+tab\b|\bnew\s+(?:blank|empty)\s+tab\b", "new tab", text, flags=re.I)
            # "quit the one before that", "close the one before it": the one before the last
            text = re.sub(r"\bthe\s+one\s+before\s+(?:that(?:\s+one)?|it|this(?:\s+one)?|the\s+last\s+one)\b", "the previous one",
                          text, flags=re.I)
            # "close the one i just opened", "quit the app you launched last": the last one
            text = re.sub(r"\bthe\s+(?:one|app|application)\s+(?:that\s+)?(?:i|you|we)\s+(?:just\s+|most\s+recently\s+)"
                          r"(?:opened|launched|started|brought\s+up|pulled\s+up|opened\s+up)\b|"
                          r"\bthe\s+(?:one|app|application)\s+(?:that\s+)?(?:i|you|we)\s+(?:opened|launched|started)\s+"
                          r"(?:just\s+now|a\s+second\s+ago|most\s+recently)\b",
                          "the last one", text, flags=re.I)
            terse = re.match(r"^(?:the\s+|my\s+)?(?P<f>[\w.-]+)\s+(?:folder|project|repo|directory)\s*[,:-]?\s*(?:a\s+|new\s+)?"
                             r"(?P<k>terminal|shell|claude(?:\s+code)?|finder)(?:\s+window)?(?:\s*,?\s*(?:please|thanks|now))*[.!]*$|"
                             r"^(?:a\s+|new\s+)?(?P<k2>terminal|shell|claude(?:\s+code)?)(?:\s+window)?\s*[,:-]\s*(?:the\s+|my\s+)?"
                             r"(?P<f2>[\w.-]+)\s+(?:folder|project|repo|directory)(?:\s*,?\s*(?:please|thanks|now))*[.!]*$",
                             text.strip(), re.I)
            if terse:
                # "thesis folder, terminal, please": said as two names, meant as a terminal there
                k = (terse.group("k") or terse.group("k2")).lower()
                f = terse.group("f") or terse.group("f2")
                text = f"start claude in the {f} folder" if k.startswith("claude") else \
                    f"open the {f} folder" if k == "finder" else f"open a terminal in the {f} folder"
            if re.search(r"\bclaude\b[^,.;]*\b(?:in\s+)?(?:its\s+own|the|the\s+desktop|the\s+mac|a\s+separate|their)\s+app\b",
                         text, re.I) and not re.search(r"\b(?:terminal|folder|project|repo|code|session)\b", text, re.I):
                text = "open the claude app"    # "i'd like to chat with claude in its own app, open it up"
            # "the tab with github on it", "the tab that has bbc in it": the github tab
            text = re.sub(r"\bthe\s+tab\s+(?:with|that\s+has|that'?s\s+got|showing|containing|that\s+shows|for)\s+(?:the\s+)?"
                          r"(?P<x>(?!(?:it|a|an)\b)[\w.-]+(?:\s+(?!(?:on|in|open|up)\b)[\w.-]+)?)(?:\s+(?:on|in|up)\s+it|\s+open)?\b", r"the \g<x> tab", text, flags=re.I)
            # "bring the spotify tab to the front", "pull the bbc tab forward": switch to it
            text = re.sub(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:bring|pull|put|get)\s+(?:the\s+|my\s+)(?P<t>[\w.-]+(?:\s+[\w.-]+)?\s+tab)"
                          r"\s+(?:to\s+the\s+front|forward|up\s+front|to\s+the\s+top|back\s+up)\s*[.!]*$", r"switch to the \g<t>", text,
                          flags=re.I)
            back = re.match(r"^(?:(?:ok(?:ay)?|now|and|then)\s*,?\s+)?(?:flip|go|switch|jump|head|get|hop|take\s+me|bring\s+me)\s+"
                            r"(?:right\s+)?back\s+(?:over\s+)?to\s+(?:the\s+|my\s+)?(?P<x>[\w.-]+)(?:\s+(?:tab|page|one))?\s*[.!]*$",
                            text.strip(), re.I)
            if back and self._tab_named(back.group("x")):
                text = f"switch to the {back.group('x')} tab"   # "flip back to github" with a github tab open: that tab
            text = each_its_own(text)       # "two terminals: the first in voxos, the second in website": one each
            text = number_pick(text)        # "of those, open number two": the second one (an app "Number Two")
            text = spoken_domain(text)      # "open duck duck go dot com": duckduckgo.com (it opened go.com)
            text = browser_page(text)       # "open chrome to claude.ai", "a new tab with youtube": that page
            text = _site_put_on(text)       # "put on youtube music": that site opened (not a song called that)
            text = site_then_play(text)     # "open youtube and play some lofi": searched on that site, not in Music
            text = verb_for_each(text)      # "go to reddit, then hacker news, then wikipedia": each one gone to
            text = apps_one_by_one(text)    # "close safari close slack": both quit (only Slack was)
            text = first_said_last(text)    # "open slack but first mute": mute, then open Slack
        if text and not _DICTATED.search(text):
            # "run pie test", "pull up spot if eye": names speech-to-text split or misspelled, put back (not in words
            # that are sent or written down, which stay as said)
            text = sound_alike_terms(text, self._installed())
            # "check get status for the voxos repo", "show the get log in website": git, as heard
            text = re.sub(r"\bget\s+(?=(?:status|diff|stash|log|blame|rebase|checkout|fetch)\b)", "git ", text, flags=re.I)
            gq = re.match(r"^(?:(?:can\s+you|could\s+you|please)\s+)?(?:check|show(?:\s+me)?|what'?s|what\s+is|get|give\s+me|"
                          r"tell\s+me|look\s+at)\s+(?:the\s+)?git\s+(?P<c>status|log|diff|branch)\s+(?:for|of|in|on)\s+(?:the\s+|my\s+)?"
                          r"(?P<f>[\w.-]+)(?:\s+(?:repo|repository|folder|project|directory))?\s*[?.!]*$", text.strip(), re.I)
            if gq and self._folder_named(gq.group("f")):
                text = f"run git {gq.group('c').lower()} in {gq.group('f')}"    # "what's the git status of dotfiles"
            bare = re.match(r"^(?P<c>(?:git|npm|npx|yarn|pnpm|make|cargo|pytest|python3?|pip3?|brew|docker|poetry|uv)\s+"
                            r"[\w./=:@-]+(?:\s+[\w./=:@-]+){0,4})\s+in\s+(?:my\s+|the\s+)?(?P<f>[\w.-]+)"
                            r"(?:\s+(?:folder|repo|repository|project|directory))?\s*[.!]*$", text.strip(), re.I)
            if bare and self._folder_named(bare.group("f")):
                # "git push --force in website", "npm install in my website folder": the command, run in that folder
                # (it pressed a button called "--force"); the policy still confirms what it confirms
                text = f"run {bare.group('c')} in {bare.group('f')}"
            if re.search(r"\b(?:repo|repository|branch|folder|project|in\s+(?:my\s+|the\s+)?[\w.-]+)\b", text, re.I):
                text = re.sub(r"\bget\s+(?=(?:pull|push|commit|branch|add|clone|merge)\b)", "git ", text, flags=re.I)
        return text, None

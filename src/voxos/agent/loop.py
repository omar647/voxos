"""The agent loop: route, plan, act, observe, replan, reply.

    transcript -> router.parse -> choose planner chain
        simple & confident        -> RulePlanner, then the LLM chain as fallback
        complex / unknown / unsure -> LLM chain (auto: claude if available, then ollama)
    execute actions one at a time through the registry (SafetyPolicy lives inside it)
        failure                      -> replan (rules escalate to an LLM)
        observing tool (LLM plans)   -> replan with the observation
        "done"                       -> stop
    bounded by max_steps / max_replans; a CancelToken stops between steps (barge-in "stop", "cancel")
"""

from __future__ import annotations

import json
import os
import re
import shlex
from shlex import quote as _SHQ
import threading
import time
from typing import Any, Callable

from voxos.agent.messaging import (recipients, role_group, same_message, set_recorded_genders, several_messages,
                                   split_after_dictation, split_message, trailing_request)
from voxos.agent.browser import browser_steps
from voxos.agent.followup import followup, strip_lead as _strip_lead
from voxos.agent.compose import (app_form_steps, compose_steps, email_steps, form_steps, page_and_rest, reply_steps,
                                 split_compose, submit_steps,
                                 web_form_steps)
from voxos.agent.settings import settings_steps
from voxos.agent.sound import song_steps, sound_steps
from voxos.agent.terminal import known_folder, terminal_steps
from voxos.agent.literal import (app_read_steps, click_steps, clipboard_flow, clipboard_steps, field_steps, literal_steps,
                                newest_mail_steps, page_read_steps, play_on_site_steps, say_aloud_steps,
                                system_fact_steps, tab_list_steps)
from voxos.voice.stt import join_spelled
from voxos.voice.wake import find_wake, strip_wake
from voxos.agent.reply import make_reply
from voxos.agent.rules import SITES as _SITES, Escalate, RulePlanner
from voxos.core.context import Context
from voxos.core.tools import TOOLS
from voxos.executors.tabs import tab_matches, tab_position, tab_words
from voxos.nlu.normalize import (browser_page, channel_first, folder_in_terminal, foreign_read, hesitations_off,
                                 looks_like_request,
                                 things_heard,
                                 each_place, note_fields, note_then_add, notes_one_by_one, polite_off, remember_as_note,
                                 sound_alike_terms)
from voxos.core.types import Action, Clause, Plan, RouterResult, Span, StepResult, Transcript, TurnResult

_CANCEL = re.compile(
    r"^(?:(?:no|okay|ok|hey|oh|um|uh|wait|actually|nah|nope|sorry|so)[\s,]+)*"
    r"(?:stop(?: it| that| now)?|cancel(?: it| that)?|never ?mind(?: that)?|abort|forget it|forget about it|forget that|"
    r"scratch that|don'?t bother|hold on|"
    r"quit it|enough|that'?s enough|shut up|be quiet|quiet|don'?t do (?:it|that)|stop stop)"
    r"(?:[\s,]+(?:please|now|thanks|thank you|voxos))*$")

_CORRECTION = re.compile(r"(?:^|[\s,.;]+)(?:never ?mind|no wait|wait no|no,\s+wait(?=[\s,]+\w)|wait,\s+no(?=[\s,]+\w)|i mean|scratch that|or rather|actually no|"
                         r"no actually|actually wait|wait actually|"
                         # "..., actually make that ramen recipes", "... thirty no make it fifty": the words that
                         # say what replaces what follow
                         r"(?:actually|no|nah|sorry)(?=[\s,]+(?:make|change)\s+(?:it|that)\b))(?:[\s,.;]+|$)|"
                         # "make it louder, no, quieter", "turn off wifi, no, bluetooth": a bare no between commas
                         r"\s*,\s*(?:no|nah|sorry|actually)(?:\s*,?\s*(?:sorry|no|wait|my\s+bad))?\s*,\s*|"
                         # "text diego hold on not diego, text liam ...": the name taken back, then the request
                         r"(?:^|[\s,.;]+)(?:hold\s+on|hang\s+on|wait|oops|sorry)[\s,]+not\s+[\w']+(?:\s+[\w']+)?\s*[,.;]\s*|"
                         # "open calendar, wait, open notes instead": a wait between commas fixes what came before
                         # ("..., wait, then type hi" is a pause between steps, not a fix)
                         r"\s*,\s*wait\s*,(?!\s*(?:(?:and\s+)?then\b|and\b|\d|a\s+(?:sec|second|moment|minute)\b))\s*", re.I)
# "... actually no make it terminal": the words that only say what replaces what
_FIX_LEAD = re.compile(r"^(?:(?:make|change|switch)\s+(?:it|that)(?:\s+to)?|(?:let'?s\s+)?(?:do|use|go\s+with)|rather|"
                       r"i\s+meant?)\s+(?P<x>\S.*?)(?:\s+instead)?$", re.I)
_VERB_APP = re.compile(r"^(?P<v>(?:open|launch|start|quit|close|switch\s+to|go\s+to|bring\s+up|pull\s+up|focus)\s+)"
                       r"(?:the\s+)?(?P<obj>.+?)(?:\s+app)?$", re.I)


# "leggimi l'email di lucia... i mean read me lucia's email": a pause, "I mean", and the whole request said over
_SAID_AGAIN = re.compile(r"^(?P<a>\S.*?)(?:\s*(?:\.{2,}|\u2026)\s*|\s*[,;-]\s*)(?:(?:no|sorry|oops|um+|uh+)[\s,]+)*"
                         r"(?:i\s+mean|i\s+meant|or\s+rather)[\s,]+(?P<b>(?:read|open|show|play|tell|find|search|check|"
                         r"what|close|quit|go\s+to|turn|set)\b.+)$", re.I)


_WHO_FIX = re.compile(r"^[\s,]*(?:i\s+mean|i\s+meant|no\s+wait|wait\s+no|no|sorry|actually|or\s+rather)[\s,]+"
                      r"(?:(?:to|text|tell)\s+)?(?P<rest>\S.*)$", re.I)
_IN_THAT_TERMINAL = re.compile(r"^(?:(?:now|ok(?:ay)?|and|then|please|can you)[\s,]+)*(?:run|type|enter|do)\s+(?P<cmd>.+?)"
                               r"\s+(?:in|into|inside)\s+(?:that|this|the same|the open|the current|the)\s+"
                               r"(?:terminal|shell)(?:\s+window)?[.!]*$", re.I)
_SHELL_WORDS = re.compile(r"\b(?:printf|echo|cat|cd|ls|mkdir|touch|n|e|git|open|sudo)\b|\\n", re.I)
# where one step of a chain ends and the next starts: a comma, "then", and the words that say "next step" ("after
# that", "once that's done", "and finally"), so a part starts with its own verb
_STEP_WORDS = (r"(?:then|after\s+that|afterwards|finally|lastly|once\s+(?:that'?s|that\s+is|it'?s|you'?re)\s+done|"
               r"when\s+(?:that'?s|you'?re|it'?s)\s+done)")
_PARTS = re.compile(rf"\s*,\s*(?:and\s+)?(?:(?:also\s+)?{_STEP_WORDS}\s*,?\s+)?|"
                    rf"\s+(?:and\s+)?(?:then|after\s+that|finally|lastly)\s+|\s+once\s+that'?s\s+done\s*,?\s+", re.I)
_NO_LEVEL = re.compile(r"^(?:(?:please|can you|could you|hey|ok(?:ay)?|um+|uh+)[\s,]+)*(?:set|change|adjust|put|tweak|modify)\s+"
                       r"(?:the\s+|my\s+)?(?:screen\s+|display\s+|mac'?s\s+)?(?P<what>volume|sound|brightness)(?:\s+level)?"
                       r"(?:\s+(?:to|at))?(?:[\s,.]+(?:u+h+|u+m+|e+r+m*|hmm+|like))*(?:\s+(?:for\s+me|please))?[\s,.!?]*$", re.I)
_NO_FIX = re.compile(r"^(?:no|nope|sorry|actually|oops)\b[\s,.!]+(?:(?:i\s+meant?|i\s+said|make\s+(?:it|that)|change\s+(?:it|that)\s+to|rather)\b[\s,]*)?"
                     r"(?P<fix>\S.*)$|"
                     # "make that rome instead", "change it to 8 instead" said on its own, after the request it fixes
                     r"^(?:(?:ok(?:ay)?|hmm|um|uh)[\s,]+)?(?:make|change)\s+(?:it|that)(?:\s+to)?\s+(?P<fix2>\S.*?)\s+instead$",
                     re.I)
_SAME_BUT = re.compile(r"^(?:(?:and|now|ok(?:ay)?|so)[\s,]+)*(?:(?:do\s+|try\s+)?(?:the\s+)?same\s+(?:thing\s+|search\s+|again\s+)?"
                       r"(?:but\s+)?(?:for|with)|(?:now\s+)?(?:do|try)\s+(?:it|that|one)\s+for|(?:and\s+)?what\s+about)\s+"
                       r"(?P<x>[\w' .-]{1,40}?)(?:\s+(?:instead|now|too))?[?.!]*$", re.I)
_AND_FOR = re.compile(r"^(?:(?:and|also|oh|now)[\s,]+)+(?:(?:only|just)\s+)?(?P<p>for|in|near|under|from|with|without|"
                      r"around|on)\s+(?P<x>[\w$' .-]{1,40}?)(?:\s+(?:too|as\s+well|instead))?[?.!]*$", re.I)
_HEADS = (r"videos?|recipes?|pictures?|photos?|images?|news|songs?|music|tutorials?|reviews?|deals?|jobs?|hotels?|"
          r"flights?|restaurants?|movies?|shows?|ideas?|memes?|tickets?|trains?|buses|car\s+rentals?|apartments?|"
          r"things\s+to\s+do|weather|events?|bars?|cafes?|coffee\s+shops?|museums?|maps?|directions")
_HEAD_WORD = re.compile(rf"\b(?P<h>{_HEADS})\b", re.I)
_TRAVEL = re.compile(r"^(?:flights?|tickets?|trains?|buses|directions)$", re.I)


def _head_swapped(last: str, x: str) -> str | None:
    """'search for flights to paris' / 'what about hotels': the new thing is a kind of thing searched for (a head
    noun) and the last search had another one: swap the head, keep the rest ('hotels in paris'). A travel head
    ('flights to') becomes 'in' for a place-bound head (hotels, restaurants ...), and back."""
    x = x.strip()
    if not re.fullmatch(rf"(?:{_HEADS})", x, re.I):
        return None
    m = _HEAD_WORD.search(last)
    if not m or m.group("h").lower() == x.lower():
        return None
    rest = last[m.end():]
    if _TRAVEL.match(m.group("h")) and not _TRAVEL.match(x):
        rest = re.sub(r"^\s+(?:to|for)\b", " in", rest, flags=re.I)
    elif not _TRAVEL.match(m.group("h")) and _TRAVEL.match(x):
        rest = re.sub(r"^\s+(?:in|at|near)\b", " to", rest, flags=re.I)
    return f"{last[:m.start()]}{x}{rest}"


# "open the website folder in vs code", "load my voxos project into visual studio code"
_IN_CODE = re.compile(r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?)[\s,]+)*(?:open|load|pull\s+up|bring\s+up|launch|put)\s+"
                      r"(?:up\s+)?(?:the\s+|my\s+)?(?P<f>[\w.-]+)(?:\s+(?:folder|project|repo|repository|directory|codebase))?"
                      r"\s+(?:in|into|with|using|up\s+in)\s+(?:vs\s*code|vscode|visual\s+studio(?:\s+code)?)"
                      r"(?:\s+(?:too|as\s+well|also))?(?:\s+please)?$", re.I)
# "open vs code with the website folder in it", "launch visual studio code on my voxos project": the editor said first
_CODE_WITH = re.compile(r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?)[\s,]+)*(?:open|launch|start|pull\s+up|bring\s+up|"
                        r"fire\s+up)\s+(?:up\s+)?(?:vs\s*code|vscode|visual\s+studio(?:\s+code)?)\s+(?:with|on|in|at|to)\s+"
                        r"(?:the\s+|my\s+)?(?P<f>[\w.-]+)(?:\s+(?:folder|project|repo|repository|directory|codebase))?"
                        r"(?:\s+(?:in\s+it|open|opened|loaded))?(?:\s+please)?$", re.I)

# "and the other one?", "what about the other note", "read the other one"
_OTHER_ONE = re.compile(r"^(?:(?:and|now|ok(?:ay)?|so)[\s,]+)*(?:(?:what|how)\s+about\s+|(?:read|show|open)\s+(?:me\s+)?)?"
                        r"the\s+other\s+(?:one|note)(?:\s+(?:please|too))?\s*[?.!]*$", re.I)

# "add bread to my note", "put call the bank on my list": a note (or list) not named
_NOTE_UNNAMED = re.compile(r"^(?:(?:please|can\s+you|could\s+you|ok(?:ay)?)[\s,]+)*(?:add|put|write|jot(?:\s+down)?|stick|throw|"
                           r"append|pop|toss)\s+(?P<x>\S.*?)\s+(?:to|in|into|on|onto)\s+(?:my|the)\s+(?:note|notes)"
                           r"(?:\s+(?:please|for\s+me))?$", re.I)

# a file named as where a form's values are: "... with my details from profile.txt in documents"
_FORM_FILE = re.compile(r"\b(?P<f>[\w-]+(?:\.[\w-]+)*\.(?:txt|md|csv|rtf|json|vcf|text))\b"
                        r"(?P<w>\s+(?:in|on|from)\s+(?:my|the)\s+[\w-]+(?:\s+folder)?)?", re.I)
_FORM_WORDS = re.compile(r"\b(?:fill(?:\s+\w+)?\s+(?:in|out)|fill\s+(?:the|this|that|it|in)|form|sign\s*up|signup|register|"
                         r"check[\s-]*in|rsvp|apply|intake|enroll)\b", re.I)

# "open terminal, cd into dotfiles, and run git log": a terminal in that folder, then the rest in it (the router
# heard "cd into dotfiles" as a part of its own, and the 7B only opened Terminal)
_TERMINAL_CD = re.compile(
    r"^(?P<lead>(?:(?:please|can\s+you|could\s+you|now|ok(?:ay)?)[\s,]+)*)(?:open|launch|start|bring\s+up|pull\s+up)\s+"
    r"(?:a\s+|the\s+|my\s+)?(?:new\s+)?terminal(?:\s+window)?(?:\s*,\s*|\s+)(?:and\s+)?(?:then\s+)?cd\s+"
    r"(?:in(?:to)?\s+|to\s+)?(?:the\s+|my\s+)?(?P<f>[\w.~/-]+?)(?:\s+(?:folder|directory|dir|repo|project))?"
    r"(?:(?:\s*,\s*|\s+)(?:and\s+)?(?:then\s+)?(?P<rest>\S.*?))?[\s.!]*$", re.I)


# "go into the voxos folder in the terminal and run git status": the same, said the other way round
_INTO_IN_TERMINAL = re.compile(
    r"^(?P<lead>(?:(?:please|can\s+you|could\s+you|now|ok(?:ay)?)[\s,]+)*)(?:go|cd|get|hop|jump)\s+(?:in(?:to)?|to)\s+"
    r"(?:the\s+|my\s+)?(?P<f>[\w.~/-]+?)(?:\s+(?:folder|directory|dir|repo|project))?\s+in\s+(?:a\s+|the\s+|my\s+)?"
    r"(?:new\s+)?terminal(?:\s+window)?(?:(?:\s*,\s*|\s+)(?:and\s+)?(?:then\s+)?(?P<rest>\S.*?))?[\s.!]*$", re.I)


def terminal_cd(text: str, known=None) -> str | None:
    """'open terminal, cd into dotfiles, and run git log' / 'go into the dotfiles folder in the terminal and run git
    log' -> 'open a terminal in dotfiles and run git log'. known(name): the folder those words name, or None; a
    folder that isn't one is left as said (D73 says it can't be found, instead of a terminal in the home folder)."""
    m = _TERMINAL_CD.match((text or "").strip()) or _INTO_IN_TERMINAL.match((text or "").strip())
    if not m or (known is not None and not known(m.group("f"))):
        return None
    out = f"{m.group('lead')}open a terminal in {m.group('f')}"
    return out + (f" and {m.group('rest')}" if m.group("rest") else "")


# "now ...", "and then ...", "alright so ...": talk before a request (agent/followup.py strip_lead takes it off)
_TALK_LEAD = re.compile(r"^(?:now|and|then|also|next|alright|all\s+right|so|plus)\b", re.I)

# "go back", "go back a page", "go back to the last page", "go forward": the way back, with nothing else named
_BARE_BACK = re.compile(r"^(?:(?:ok(?:ay)?|now|and|um+|uh+|please|can\s+you|could\s+you)[\s,]+)*go\s+(?:back|forward)"
                        r"(?:\s+(?:a|one)\s+page|\s+to\s+the\s+(?:last|previous|other)\s+page|\s+a\s+step)?"
                        r"(?:\s+please)?[\s.!]*$", re.I)
# a note's clause that stops where its words should start ("make a note saying", "a note that says")
_SAYING_END = re.compile(r"\bnote\s+(?:saying|that\s+says|which\s+says|to\s+say|reading)\s*:?$", re.I)


def _place_swapped(last: str, x: str) -> str | None:
    """'google the weather in boston' / 'same for new york': the last search was a kind of thing (a head noun) in a
    place, and the new words aren't another kind: they are the other place ('the weather in new york'). Said with
    its own word ('in new york', 'near denver') that word replaces the old one."""
    x = x.strip()
    if not x or len(x.split()) > 4 or re.fullmatch(rf"(?:{_HEADS})", x, re.I) or re.search(r"\b(?:and|then)\b", x, re.I):
        return None
    m = re.search(rf"\b(?:{_HEADS})\b(?:.*?)\s(?P<p>in|near|at|around|to|from)\s+(?P<tail>[\w' .-]{{1,40}})$", last, re.I)
    if not m or re.search(rf"\b(?:{_HEADS})\b", m.group("tail"), re.I):
        return None
    own = re.match(r"(?:in|near|at|around|to|from)\s+\S", x, re.I)
    return f"{last[:m.start('p')]}{x}" if own else f"{last[:m.start('tail')]}{x}"


_NOT_FIX_TALK = re.compile(r"^(?:thanks?|thank you|ty|problem|worries|way|nothing|not now|not yet|no+|nope|ok(?:ay)?|"
                           r"good|fine|great|cool|all good|i'?m (?:good|fine|ok(?:ay)?)|that'?s (?:fine|ok(?:ay)?|all|it|"
                           r"good|right|wrong)|it'?s (?:fine|ok(?:ay)?|good|wrong)|you'?re (?:wrong|right)|wrong|"
                           r"i (?:don'?t|didn'?t|do|did)\b.*|that'?s not\b.*|not that\b.*|that'?s not what i\b.*)"
                           r"[\s,.!]*(?:thanks?|thank you|please)?[.!]*$", re.I)
_FIX_THEN = re.compile(r"^(?P<fix>.+?)(?:\s*,\s*(?:and then|and|then)?|\s+(?:and then|then|and))\s+(?P<rest>\S.*)$", re.I)

_EMAIL_WORD = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# "email zoe about the trip", "send an email to zoe saying ...": the person the email is for, by name
_EMAIL_TO = re.compile(r"^(?:e-?mail|mail|(?:send|write|draft)\s+(?:an\s+)?e-?mail\s+to)\s+(?P<who>[a-z][\w'-]*)(?:\s+"
                       r"(?:about|saying|that|to\s+say|telling|asking|re|regarding|with\s+the\s+subject|the|my|our|this|"
                       r"these|those)\b|\s*[:,])", re.I)
_TEXT_TO = re.compile(r"^(?:text|txt|imessage|message|send\s+a\s+(?:text|message)\s+to)\s+(?P<who>[a-z][\w'-]*)\s+"
                      r"(?=\S)(?!(?:back|that\s+i|again|too|as\s+well)\b)", re.I)
_ROLE_WORDS = {"mom", "mum", "mother", "dad", "father", "sis", "sister", "bro", "brother", "grandma", "grandpa", "wife",
               "husband", "boss", "babe", "honey", "the", "everyone", "group", "family", "team"}
# words after "text" that start what's sent, not who it goes to
_GO_ON = re.compile(r"^go\s+on(?:to)?\s+(?:the\s+)?(?P<x>[\w.\-/ ]+?)(?:\s+(?:website|site))?[.!]*$", re.I)
_NOT_TEXTED = {"its", "his", "hers", "their", "your", "what", "which", "whatever", "something", "anything", "these",
               "those", "there", "here", "how", "when", "where", "why", "who", "if", "about", "and", "now", "again",
               "saying", "say", "message", "text", "reply", "replying", "people", "somebody", "anyone", "everybody",
               # "message every contact i have hi": everyone, not a person called Every
               "every", "each", "all", "everyone"}
_DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
                "six": "6", "seven": "7", "eight": "8", "nine": "9"}


def _number_said(answer: str) -> str | None:
    """A phone number from a spoken answer ('4 1 5 5 5 5 0 1 9 9', 'four one five ...', '+1 (415) 555-0199')."""
    words = re.findall(r"\+|\d|[a-z]+", answer.lower())
    digits = "".join(w if w.isdigit() or w == "+" else _DIGIT_WORDS.get(w, "") for w in words)
    return digits if 7 <= len(digits.lstrip("+")) <= 15 else None


_NOT_NAMES = {"him", "her", "them", "it", "me", "myself", "everyone", "everybody", "someone", "the", "my", "a", "an",
              "back", "this", "that", "us", "all"}
# what follows a correction word and only takes the request back: "no, don't", "sorry, wait", "no, not that"
_TAKE_BACK = re.compile(r"^(?:(?:no|nah|nope|wait|oh|um|uh|sorry)[\s,]+)*(?:don'?t|do\s+not|wait|hold\s+on|"
                        r"not\s+(?:that|it|this|now|yet)|leave\s+it|let'?s\s+not|skip\s+it|no+|nope|nah|"
                        r"don'?t\s+(?:do|bother|worry)(?:\s+(?:it|that|about\s+it))?)(?:[\s,]+(?:please|then|now|"
                        r"thanks|thank\s+you))*[.!]*$", re.I)
# "don't delete the groceries note", "please never empty the trash": a request said not to be done
_DONT_DO = re.compile(r"^(?:(?:please|ok(?:ay)?|and|but|so)[\s,]+)*(?:don'?t|dont|do\s+not|never)\s+"
                      r"(?!forget\b|let\s+me\s+forget\b|mind\b|disturb\b)(?P<rest>\S.*)$", re.I)
# "don't leave bluetooth on", "do not keep spotify running": what is wanted is the opposite state, now
_DONT_LEAVE = re.compile(r"^(?:(?:please|ok(?:ay)?|and|but|so)[\s,]+)*(?:don'?t|dont|do\s+not|never)\s+(?:leave|keep)\s+"
                         r"(?:the\s+|my\s+)?(?P<x>[\w' -]{2,30}?)\s+(?P<s>on|off|running|open|going)"
                         r"(?:\s+(?:anymore|any\s+more|please|tonight|all\s+night))?[\s.!]*$", re.I)


def dont_leave(text: str) -> str:
    m = _DONT_LEAVE.match((text or "").strip())
    if not m:
        return text
    x, st = m.group("x").strip(), m.group("s").lower()
    if st == "off":
        return f"turn {x} on"
    if st == "on" and (x.lower() in _THINGS or x.lower() in ("the light", "night light", "caps lock")):
        return f"turn {x} off"
    return f"quit {x}" if _is_app(x) else text


# "i don't need bluetooth anymore, flip it off", "wifi is useless here so turn it off": "it" is the setting named
_THING_IT = re.compile(r"^(?P<pre>[^,;.]*?\b(?P<x>THINGS)\b[^,;.]*?)[,;.]?\s+(?:so\s+|just\s+|please\s+|and\s+)*"
                       r"(?P<v>flip|turn|switch|shut|kill|put|toggle)\s+(?:it|that)\s+(?P<s>off|on|back\s+on)"
                       r"(?:\s+(?:please|now|for\s+me))?[\s.!]*$", re.I)


def thing_it(text: str) -> str:
    if re.match(r"^\W*(?:if|when|in\s+case)\b", text or "", re.I):
        return text             # "if dark mode is on turn it off": a condition (agent/conditional.py), not a remark
    rx = re.compile(_THING_IT.pattern.replace("THINGS", "|".join(re.escape(t) for t in sorted(_THINGS, key=len,
                                                                                              reverse=True))), re.I)
    things = "|".join(re.escape(t) for t in sorted(_THINGS, key=len, reverse=True))
    put = re.fullmatch(rf"(?:(?:please|can\s+you|could\s+you)\s+)?(?:put|get|stick|throw|have)\s+(?:the\s+|my\s+)?(?P<x>{things})"
                       rf"\s+(?P<s>on|off)(?:\s+(?:please|now|for\s+me))?[\s.!]*", (text or "").strip(), re.I)
    if put:
        return f"turn {put.group('x')} {put.group('s').lower()}"    # "put dark mode on": switched, not typed
    m = rx.match((text or "").strip())
    if not m or looks_like_request(m.group("pre")):
        return text
    return f"turn {m.group('x')} {m.group('s').split()[-1].lower()}"


_DONT_THEN = re.compile(r"^[^,]+?\s*,\s*(?:(?:but|just|instead|only)\s+)*(?P<do>\w.*)$", re.I)
def _your(words: str) -> str:
    """'delete my notes' said back: 'delete your notes'."""
    swap = {"my": "your", "me": "you", "mine": "yours", "i": "you", "myself": "yourself"}
    return re.sub(r"\b(my|me|mine|i|myself)\b", lambda m: swap[m.group(1).lower()], words, flags=re.I)


_NOT_THIS = re.compile(r"^(?:not|don'?t|do\s+not|never)\s+(?P<x>\S.*)$", re.I)
_ALL_OF = re.compile(r"\b(?:all|every|everything|each)\b", re.I)
_NOT_A_FIX = {"is", "was", "it", "that", "this", "to", "by", "and", "but", "so", "i", "you", "we", "they", "he", "she",
              "like", "well"}


# "set volume to 33 and brightness... skip the brightness, just play the next track": a part said earlier is taken
# out ("skip / forget / drop / leave out the X", "not the X") and what follows is said instead
_DROP_PART = re.compile(r"(?:\s*\.{2,}\s*|\s*[,;.]\s*|\s+)(?:(?:no|nah|wait|actually|oh)[\s,]+)*(?:skip|forget(?:\s+about)?|drop|"
                        r"leave\s+out|scratch|never\s*mind|not)\s+(?:the|that)\s+(?P<x>[\w-]+(?:\s+[\w-]+)?)"
                        r"(?:\s+(?:part|bit|one))?\s*(?:,|\.{2,}|;)?\s*(?:(?:just|only|and|but|instead)\s+)*(?P<rest>.*)$", re.I)
# "... open keynote... actually just open the slides folder": "just" says this replaces the whole request
_JUST_THIS = re.compile(r"(?:\s*\.{2,}\s*|\s*[,;.]\s*|\s+)actually[\s,]+just\s+(?P<rest>\S.*)$", re.I)


def drop_part(text: str) -> str:
    """The request with a part taken back mid-sentence: 'set the volume to 33 and the brightness... skip the
    brightness, just play the next track' -> 'set the volume to 33 and play the next track'; '..., actually just open
    the slides folder' -> 'open the slides folder'. Unchanged when the words taken back weren't said before."""
    t = text or ""
    j = _JUST_THIS.search(t)
    if j and t[:j.start()].strip() and looks_like_request(j.group("rest")):
        return j.group("rest").strip()
    m = _DROP_PART.search(t)
    if not m or not t[:m.start()].strip():
        return text
    before, x, rest = t[:m.start()].strip(" ,.;"), m.group("x").lower(), m.group("rest").strip(" ,.;")
    parts = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+", before)
    keep = [p for p in parts if not re.search(rf"\b{re.escape(x)}\b", p, re.I)]
    if len(keep) == len(parts) or not keep or (rest and not looks_like_request(rest)):
        return text
    return " and ".join(keep + ([rest] if rest else []))


# the verb a part starts with, for a next part said without one ("go to wikipedia, then the github homepage")
_LEAD_VERB = re.compile(r"^(?:(?:and|then|also|please)\s+)*(?P<v>turn\s+(?:on|off)|switch\s+(?:on|off)|disable|enable|go\s+to|open\s+up|open|launch|start|quit|close|run|"
                        r"search\s+for|look\s+up|google|play|visit|pull\s+up|bring\s+up|switch\s+to|delete|find|"
                        r"text|email|call|take\s+me\s+to|navigate\s+to|head\s+to)\b", re.I)
_SLOTLESS = frozenset({"volume_up", "volume_down", "mute", "media_play", "media_pause", "media_next", "media_previous",
                       "new_tab", "close_window", "screenshot"})


_PUT_ON = re.compile(r"(?P<pre>^|\band\s+|,\s*|\bthen\s+|(?<=\w)\s+)(?:put\s+on|throw\s+on|play|pull\s+up)\s+(?:some\s+)?"
                     r"(?P<x>[a-z][\w ]{1,24}?)(?=\s*(?:$|,|\.|\band\b|\bthen\b))", re.I)


_THEN_SEP = re.compile(r"\s*,\s*(?:and\s+)?then\s+|\s+and\s+then\s+|\s*,\s*then\s+|\s+then\s+", re.I)


_BUT_FIRST = re.compile(r"^(?P<x>.+?)\s*,?\s+(?:but\s+first|(?:but\s+)?before\s+(?:that|you\s+do\s+that|doing\s+that)|"
                        r"but\s+beforehand)"
                        r"\s*,?\s+(?P<y>\S.*?)(?:\s+first)?[.!]*$", re.I)


def first_said_last(text: str) -> str:
    """'open slack but first mute', 'quit spotify, before that turn the volume down': the part said to come first,
    first ("first" had been typed as text)."""
    m = _BUT_FIRST.match((text or "").strip())
    if not m or not looks_like_request(m.group("x")) or not looks_like_request(m.group("y")) or \
            re.match(r"^(?:first|at\s+first)\b", text.strip(), re.I) or \
            re.match(r"^(?:text|txt|tell|ask|e-?mail|message|remind|send|let|reply|write|type|dictate|note|make\s+a\s+note)\b",
                     m.group("x").strip(), re.I):
        return text             # in a message's own words ("tell mom to call me but first check the mail")
    return f"{m.group('y').strip()}, then {m.group('x').strip()}"


# a part that starts with a verb of its own ("..., then sort by date") gets no verb from the first part
_OWN_VERB = re.compile(r"^(?:sort|switch|show|click|press|hit|close|quit|search|find|turn|set|make|mute|unmute|play|"
                       r"pause|skip|scroll|zoom|reload|refresh|move|copy|paste|select|delete|rename|save|print|type|"
                       r"read|list|change|view|arrange|group|minimize|maximize|hide|empty|lock|take|bookmark|pin|"
                       r"download|send|reply|add|remove|clear|undo|redo|enter|fill|submit)\b", re.I)


def verb_for_each(text: str) -> str:
    """'go to reddit, then hacker news, then wikipedia', 'quit slack and then spotify': the verb said once, before
    each thing after "then" that has no verb of its own (the router cut "hacker news" into two clauses and the second
    page was never opened). Only short parts (four words at most) after a verb with its object."""
    parts = _THEN_SEP.split(text or "")
    if len(parts) < 2:
        return text
    v = _LEAD_VERB.match(parts[0].strip())
    if not v or len(parts[0][v.end():].split()) > 4 or not parts[0][v.end():].strip() or \
            v.group("v").lower() in ("text", "email", "call", "run"):
        return text
    out, changed = [parts[0].strip()], False
    for p in parts[1:]:
        p = p.strip(" ,.")
        if not p:
            return text
        if not looks_like_request(p) and len(p.split()) <= 4 and not _OWN_VERB.match(p) and \
                not re.search(r"\b(?:it|that|this|them|him|her|me|you)\b", p, re.I):
            out.append(f"{v.group('v')} {p}")
            changed = True
        else:
            out.append(p)
    return ", then ".join(out) if changed else text


_APP_ER_APP = re.compile(r"^(?P<v>(?:(?:please|can\s+you|could\s+you)\s+)?(?:open|launch|start|quit|close|kill|switch\s+to|"
                         r"bring\s+up|pull\s+up)\s+)(?P<a>(?:the\s+)?[\w.]+(?:\s+[\w.]+)?)\s*,?\s+(?:e+r+m*|u+h+|u+m+|uhm+)\s*,?\s+"
                         r"(?P<b>(?:the\s+)?[\w.]+(?:\s+[\w.]+)?)\s*[.!]*$", re.I)


def app_after_er(text: str) -> str:
    """'open safari er chrome', 'quit music, uh, spotify': one app, then after a hesitation another: the second is
    what was meant (the hesitation went and "Safari Chrome" was opened). Only when both are apps VoxOS knows."""
    m = _APP_ER_APP.match((text or "").strip())
    if not m or not _is_app(m.group("a")) or not _is_app(m.group("b")):
        return text
    return m.group("v") + m.group("b")


_APP_VERB = r"(?:open|launch|start|quit|close|kill|exit)"
_APP_THEN_IT = re.compile(r"^(?P<a>(?:the\s+|my\s+)?[\w.]+(?:\s+[\w.]+){0,2}?)(?:\s+app)?\s*,\s*(?:(?:could|can|would|will)\s+"
                          r"you\s+(?:please\s+)?|please\s+|just\s+)?(?P<v>open|launch|start|quit|close)\s+(?:it|that)"
                          r"(?:\s+(?:up|for\s+me|please|now))*[\s.!?]*$", re.I)


def app_named_first(text: str) -> str:
    """'terminal, could you launch it', 'slack, close it please': the app named first is the 'it' (it asked what to
    open). Only when the words before the comma are an app VoxOS knows."""
    m = _APP_THEN_IT.match((text or "").strip())
    if not m or not _is_app(m.group("a")):
        return text
    return f"{m.group('v').lower()} {m.group('a')}"
_APP_RUN_ON = re.compile(rf"(?:^|\s+)(?={_APP_VERB}\s)", re.I)


def apps_one_by_one(text: str) -> str:
    """'close safari close slack', 'open notes quit music': apps opened or quit one after another with no "and"
    between them (it quit only Slack: the router kept one app). Only when every part is a verb and an app VoxOS
    knows, nothing else."""
    t = (text or "").strip().rstrip(".!")
    parts = [p.strip(" ,") for p in _APP_RUN_ON.split(t) if p.strip(" ,")]
    if len(parts) < 2 or len(parts) > 4:
        return text
    for p in parts:
        m = re.fullmatch(rf"(?P<v>{_APP_VERB})\s+(?P<a>(?:the\s+|my\s+)?[\w.]+(?:\s+[\w.]+){{0,2}}?)(?:\s+app)?", p, re.I)
        if not m or not _is_app(m.group("a")):
            return text
    return ", and ".join(parts)


# "read my todo note and add milk to it", "open the packing note and put socks in there": the note read, then the
# words added to that note (it made a new note called todo with "milk to it")
_READ_NOTE_ADD = re.compile(r"^(?P<r>(?:read|open|check|show|pull\s+up)(?:\s+me)?\s+(?:my|the)\s+(?P<n>[\w' -]{1,30}?)\s+note)\s*,?\s+"
                            r"(?:and\s+then|and|then)\s+(?P<v>add|put|write|stick|jot(?:\s+down)?)\s+(?P<x>\S.*?)\s+(?:to|in|into|on|"
                            r"onto)\s+(?:it|that|there|the\s+note|that\s+note|the\s+end)\s*[.!]*$", re.I)


def read_note_then_add(text: str) -> str:
    """'read my todo note and add milk to it' -> 'read my todo note, then add milk to my todo note'."""
    m = _READ_NOTE_ADD.match((text or "").strip())
    if not m:
        return text
    return f"{m.group('r')}, then {m.group('v').lower()} {m.group('x').strip()} to my {m.group('n').strip()} note"


_READ_AND_ACT = re.compile(r"^(?P<a>.+?)\s+and\s+(?P<b>(?:turn|set|mute|unmute|play|pause)\b.+)$", re.I)


# "read alex's last message and reply on my way", "check sam's latest text and write back sounds good": a person's
# Messages chat read, then a reply with the user's own words (D59); the reply goes to that chat (D41), and what the
# read showed stays screen text for it
_READ_CHAT_REPLY = re.compile(
    r"^(?P<a>(?:read(?:\s+me)?|check|show\s+me)\s+(?!(?:my|the|this|that|his|her|their|our|your)\b)[a-z][\w-]*'s\s+"
    r"(?:(?:last|latest|newest|new|most\s+recent)\s+)?(?:message|text|imessage)s?)\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)"
    r"(?P<b>(?:reply|respond|write\s+back|text\s+(?:him|her|them)\s+back)(?:\s+(?:saying|with|that))?\s+"
    r"(?!(?:to\s+(?:it|that|them|him|her)|what\b|the\s+same|whatever|something|accordingly|appropriately)\b)\S.*)$", re.I)


def read_then_act(text: str) -> str:
    """'read alex's last message and reply on my way', 'check my email and tell sam I'm on it': a read said first,
    then something to do, joined by a bare "and": two parts, the read first ("and reply" had been the router's
    second clause, and the parts were never run). Only when the first part is read-only on its own."""
    from voxos.learn.guard import is_read_only_request
    chat = _READ_CHAT_REPLY.match((text or "").strip())
    if chat and is_read_only_request(chat.group("a")):
        return f"{chat.group('a').strip()}, then {chat.group('b').strip()}"
    m = _READ_AND_ACT.match((text or "").strip())
    if _READ_PAGE_NOTE.match((text or "").strip().rstrip(".!")):
        return text     # "read the recipe on this page and make a note with the ingredients": one step (_note_from_page)
    if not m or not is_read_only_request(m.group("a")) or is_read_only_request(text) or re.search(r"\b(?:then|and\s+then)\b", m.group("a"), re.I):
        return text
    return f"{m.group('a').strip()}, then {m.group('b').strip()}"


def _site_put_on(text: str) -> str:
    """'open chrome put on youtube music', 'play netflix': a website said by name after put on / play is that site,
    opened (it was a tab switch, or a song search). Anything else after play stays as said."""
    from voxos.agent.rules import APP_ALIASES, SITES

    def one(m: re.Match) -> str:
        x = m.group("x").strip().lower()
        if x not in SITES or x in APP_ALIASES or x in ("x", "apple", "google"):
            return m.group(0)
        pre = m.group("pre")
        return f"{pre}open {m.group('x').strip()}" if pre.strip() or not pre else f" and open {m.group('x').strip()}"
    return _PUT_ON.sub(one, text or "")


_SITE_PLAY = re.compile(r"^(?P<lead>(?:(?:ok(?:ay)?|now|so|please|um+|uh+)[\s,]+)*)(?:open|go\s+to|pull\s+up|launch|"
                        r"bring\s+up|head\s+to|get\s+on|hop\s+on)\s+(?:up\s+)?(?P<site>[\w.]+(?:\s[\w.]+)??)\s*,?\s+(?:and\s+)?(?:then\s+)?"
                        r"(?:play|watch|put\s+on|throw\s+on|find(?:\s+me)?|look\s+up|pull\s+up)\s+(?:me\s+)?(?:some\s+|a\s+(?:few\s+)?)?"
                        r"(?P<x>[\w' &-]+?)(?:\s+(?:on\s+there|there|on\s+it))?[.!]*$", re.I)
_PLAY_SITES = ("youtube", "youtube.com", "soundcloud", "vimeo", "twitch", "youtube music")


def site_then_play(text: str) -> str:
    """'open youtube and play some lofi': the words searched on that site ("play lofi on youtube"), not a song looked
    for in the Music app. Only sites to watch / listen on; "play it" / "play the first one" stay as said."""
    m = _SITE_PLAY.match((text or "").strip())
    if not m or m.group("site").lower() not in _PLAY_SITES:
        return text
    x = m.group("x").strip()
    if re.fullmatch(r"(?:it|that|this|them|something|anything|(?:the\s+)?(?:first|second|third|top|last|next)(?:\s+(?:one|video|"
                    r"result|song))?|(?:a\s+)?video|music)", x, re.I):
        return text
    return f"{m.group('lead')}play {x} on {m.group('site')}"


_NUM_SAID = (r"(?:\d+(?:\.\d+)?(?:\s*%|\s+percent)?|(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
             r"(?:[\s-](?:one|two|three|four|five|six|seven|eight|nine))?|one|two|three|four|five|six|seven|eight|nine|"
             r"ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|a\s+hundred|hundred)"
             r"(?:\s+percent)?)")
# "brightness to fifty no eighty", "volume to ten, actually, thirty": a number fixed by a number right after it, with
# or without commas, is the same correction as "fifty, no, eighty" (the new number replaces the old one in place)
_NUM_FIX = re.compile(rf"\b(?P<a>{_NUM_SAID})(?:[\s,]+|\.\s+)(?:(?:oh|wait|um|uh)[\s,.]+)*"
                      r"(?:no|nah|nope|sorry|actually|oops|wait|i\s+mean|i\s+meant)"
                      r"(?:[\s,]+(?:no|wait|actually|sorry|sorry|make\s+(?:it|that)|i\s+mean))*[\s,]+"
                      rf"(?P<b>{_NUM_SAID})(?:[\s,]+(?:actually|instead))?(?=[\s,.!?]|$)", re.I)


# "turn wifi off, actually on", "dark mode on, no, off": the switch's way said again after a correction word
_PARTICLE_FIX = re.compile(r"^(?P<head>.*?\b)(?P<a>on|off)(?:\s*(?:,|\.\.\.|\u2026)\s*|\s+)(?:(?:um+|uh+|oh)[\s,]+)*"
                           r"(?:no|nah|actually|sorry|wait|i\s+mean|i\s+meant|or\s+rather)(?:\s*,?\s*(?:no|wait|actually|"
                           r"sorry|i\s+mean))*\s*,?\s*(?:turn\s+it\s+|switch\s+it\s+|make\s+(?:it|that)\s+)?(?P<b>on|off)"
                           r"\s*[.!]*$", re.I)


def particle_fixed(text: str) -> str:
    """'turn the wifi off, actually on' -> 'turn the wifi on': on / off fixed by the other one said right after a
    correction word (it was turned off, or nothing was done). Only at the end, and only on for off or off for on."""
    m = _PARTICLE_FIX.match((text or "").strip())
    if not m or m.group("a").lower() == m.group("b").lower() or not m.group("head").strip():
        return text
    return f"{m.group('head')}{m.group('b')}"


_ACTUALLY_AGAIN = re.compile(r"^(?P<a>.+?)\s*,\s*(?:(?:no|oh|um+|uh+)[\s,]+)?actually\s*,?\s+(?P<w>[a-z][a-z']{2,})\b(?P<rest>[^,]*)$",
                             re.I)
_NOT_ANCHOR = {"the", "and", "you", "for", "but", "not", "can", "will", "that", "this", "its", "it's", "i'm", "was", "are"}


def actually_again(text: str) -> str:
    """'text leo bring chips, actually bring salsa' -> 'text leo bring salsa': after "actually", words that start
    with a word said before replace what was said from there (Leo got "actually bring salsa" or it failed). Only
    when that word was said earlier; anything else stays as said."""
    m = _ACTUALLY_AGAIN.match((text or "").strip())
    if not m or m.group("w").lower() in _NOT_ANCHOR:
        return text
    head = m.group("a")
    at = [x for x in re.finditer(rf"\b{re.escape(m.group('w'))}\b", head, re.I)]
    if not at or at[-1].start() == 0 and len(head.split()) < 2:
        return text
    return head[:at[-1].start()] + m.group("w") + m.group("rest")


def number_fixed(text: str) -> str:
    """'brightness to thirty, um, no, seventy' -> 'brightness to seventy': a number fixed by the number said right
    after it ("no" / "sorry" / "actually" / "I mean" between them). "two no one ..." stays ("no one" is words)."""
    def fix(m: re.Match) -> str:
        if m.group("b").lower() == "one" and re.search(r"\bno[\s,]+$", m.string[:m.start("b")], re.I):
            return m.group(0)
        return m.group("b")
    return _NUM_FIX.sub(fix, text or "")


# "email jonas, no, nadia, that the report is done", "text kai i mean leo saying hi": the person said again after a
# correction word, before the message
_WHO_AGAIN = re.compile(
    r"^(?P<lead>(?:(?:please|can\s+you|could\s+you)\s+)?(?P<v>text|txt|tell|message|e-?mail|mail|ask|write\s+to|"
    r"send\s+(?:a\s+)?(?:text|message|e-?mail)\s+to)\s+)(?P<a>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)"
    r"(?P<fix>\s*,\s*(?:no|nah|sorry|actually|oops|wait)(?:\s*,?\s*(?:no|wait|sorry|actually|i\s+mean))*\s*,\s*|"
    r"\s*,?\s+(?:i\s+mean|i\s+meant|or\s+rather|no\s+wait|wait\s+no|actually\s+no|no\s+actually|no\s+sorry|sorry\s+no)"
    r"\s*,?\s+)(?P<again>(?P=v)\s+|to\s+)?(?P<b>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)(?P<rest>(?:\s*[,:]\s*|\s+)\S.*)$", re.I)
_STRONG_FIX = re.compile(r"(?:i\s+mean|i\s+meant|or\s+rather|wait|actually\s+no|no\s+actually)", re.I)
_MSG_START = re.compile(r"^\s*(?:[,:]|(?:that|saying|to\s+say|asking|about|telling)\b)", re.I)


def who_said_again(text: str, contacts: list[str]) -> str:
    """'email jonas, no, nadia, that the report is done' -> 'email nadia, that the report is done': a person fixed by
    the person said right after the correction word. Only when both are contacts (one each) and the fix can't be the
    message's own words: a strong word ("I mean", "wait"), the verb said again, or the message starting after it
    ("that", "saying", a comma). "tell leo no sofia can't come" stays (that may be the message)."""
    m = _WHO_AGAIN.match((text or "").strip())
    if not m or not contacts:
        return text
    from voxos.executors.mac import closest_names

    def one(name: str) -> bool:
        return len(name) >= 2 and len(closest_names(name, contacts)) == 1
    a = m.group("a")
    if not one(a):
        a = a.split()[0]
        if not one(a) or len(m.group("a").split()) > 1:
            return text         # "tell leo grant, no ...": the whole name before the fix
    words = (m.group("b") + m.group("rest")).split()
    for n in (2, 1):
        b = " ".join(words[:n]).strip(",:")
        if n > len(words) - 1 or any(w[-1] in ",:" for w in words[:n - 1]) or not one(b) or closest_names(b, contacts) == closest_names(a, contacts):
            continue
        rest = (m.group("b") + m.group("rest"))
        rest = rest[rest.lower().find(b.lower()) + len(b):]
        if not (_STRONG_FIX.search(m.group("fix")) or m.group("again") or _MSG_START.match(rest)):
            return text
        rest = re.sub(r"^\s*,\s*", " ", rest)
        return f"{m.group('lead')}{b}{rest}" if rest.strip() else text
    return text


_APP_NO_APP = re.compile(r"^(?P<v>(?:open|launch|start|quit|close|switch\s+to|go\s+to|bring\s+up|pull\s+up)\s+)"
                         r"(?P<apps>[\w .]+?(?:\s*,?\s+no(?:\s*,?\s*wait)?\s*,?\s+[\w .]+?)+)\s*[.!]*$", re.I)
_OR_ACTUALLY = re.compile(r"\s*,?\s+or\s*,?\s*(?:(?:hmm+|um+|uh+|er+m?|well)\s*,?\s*)*(?:actually|no(?:\s+wait)?|wait|"
                          r"better(?:\s+yet)?|rather|make\s+(?:it|that))\b\s*,?\s*", re.I)


_TLDS = {"com", "org", "net", "io", "ai", "dev", "app", "co", "edu", "gov", "tv", "me", "uk", "us", "ca", "de", "fr",
         "info", "news", "es", "it", "nl", "au", "in", "jp"}
_SAID_ADDRESS = re.compile(r"\b[a-z0-9-]+(?:\s+dot\s+[a-z0-9-]+)*\s+dot\s+(?P<tld>[a-z]{2,4})\b", re.I)


def apply_correction(text: str) -> str:
    """What was meant after a spoken correction, said literally: "quit slack I mean spotify" -> "quit spotify" (the
    correction replaces as many words at the end as it has), "open safari, never mind, open notes" -> "open notes"
    (a new request replaces the old one), "never mind, close it" -> "close it". Unchanged without a correction, or
    when nothing follows it (that's a cancel)."""
    fixed = number_fixed(text or "")
    if fixed != text:
        return apply_correction(fixed)      # the new number in place of the old; anything else said stays
    chain = _APP_NO_APP.match(text or "")
    if chain:
        names = re.split(r"\s*,?\s+no(?:\s*,?\s*wait)?\s*,?\s+", chain.group("apps"))
        if len(names) > 1 and all(_is_app(n) for n in names):
            return chain.group("v") + names[-1]     # "open chrome no firefox no safari": the last one said
    fixed = _OR_ACTUALLY.sub(" I mean ", text or "")
    if fixed != text and _CORRECTION.search(fixed):
        return apply_correction(fixed)      # "open terminal or, hmm, actually vs code": the second one, not both
    dropped = drop_part(text)
    if dropped != text:
        return dropped
    ms = list(_CORRECTION.finditer(text or ""))
    if not ms:
        return text
    if re.search(r"\bdot\s+\w", text[ms[-1].end():], re.I):
        # "go to espn dot com, i mean bbc dot co dot uk": an address said with "dot" is one word here (five words
        # were read as talk, not a fix, and both sites were opened)
        joined = _SAID_ADDRESS.sub(lambda a: a.group(0) if a.group("tld").lower() not in _TLDS else
                                   re.sub(r"\s+dot\s+", ".", a.group(0), flags=re.I).lower(), text)
        if joined != text and _CORRECTION.search(joined):
            return apply_correction(joined)
    m = ms[-1]
    before, after = text[:m.start()].strip(" ,.;"), text[m.end():].strip(" ,.;")
    if not after:
        if before and re.search(r"(?:never ?mind|scratch\s+that)[\s,.;]*$", m.group(0), re.I) and \
                not _DICTATED.search(before):
            return "never mind"     # "open notes, actually never mind": taken back, nothing done
        return text
    if len(ms) > 1 and before and not (is_cancel_phrase(after) or _TAKE_BACK.match(after)):
        # "open safari, I mean, chrome, I mean, firefox": the fixes in order, so the last one counts (Safari was
        # opened as well)
        inner = apply_correction(before)
        if inner != before and inner and inner != "never mind":
            before = inner.strip(" ,.;")
    if before:
        # "..., wait, open notes instead": "instead" only says it replaces what came before
        after = re.sub(r"[\s,]+instead$", "", after, flags=re.I) or after
    if before and (is_cancel_phrase(after) or _TAKE_BACK.match(after)):
        # "delete the logs folder, no, don't", "empty the trash, no, never mind", "..., sorry, wait": the request is
        # taken back, not fixed (it was "delete the logs don't", "empty never mind")
        return "never mind"
    neg = _NOT_THIS.match(after)
    if before and neg:
        # "quit all my apps, no, not chrome": everything but that; any other "no, not X" takes the request back
        # (it quit Chrome: the one thing said not to)
        x = neg.group("x")
        if _ALL_OF.search(before) and len(x.split()) <= 4 and "," not in x and not _NOT_THIS.match(x):
            return f"{before} except {x}"
        then = re.match(r"^[^,.;]+?\s*[,.;]\s*(?:but\s+|rather\s+|instead\s+)?(?P<y>\w.*)$", x)
        if then and not _NOT_THIS.match(then.group("y")) and not _TAKE_BACK.match(then.group("y")):
            # "quit slack, no, not slack, spotify": the fix is what follows
            return apply_correction(f"{before} I mean {then.group('y')}")
        return "never mind"
    first = after.split()[0].strip(",.;") if after.split() else ""
    olds = _EMAIL_WORD.findall(before)
    if _EMAIL_WORD.fullmatch(first) and olds:
        # "as rae kim, rae@kim.io, no wait rae@kim.org, saying thanks": the address replaces the address
        at = before.rfind(olds[-1])
        rest = after[after.find(first) + len(first):]
        return (before[:at] + first + before[at + len(olds[-1]):] + rest).strip()
    named = re.match(r"^(?:no[\s,]+)?(?:call|name|title)\s+it\s+(?P<y>\S.*?)(?:\s+instead)?$", after, re.I)
    called = re.search(r"\b(?:called|named|titled)\s+(?P<x>[^,]+?)(?P<rest>\s+(?:that\s+says|saying|with)\b.*)?$", before,
                       re.I) if named else None
    if named and called:
        # "make a note called recipes, wait no, call it dinners": the new name in place of the old one
        return before[:called.start("x")] + named.group("y") + (called.group("rest") or "")
    lead = _FIX_LEAD.match(after)
    if lead and before:
        after = lead.group("x").strip(" ,.;")
        va = _VERB_APP.match(before)
        if va and _is_app(va.group("obj")) and _is_app(after):
            return va.group("v") + after        # "launch vs code actually no make it terminal" -> "launch terminal"
    if not before or looks_like_request(after):
        return after
    tail = ""
    cut = _FIX_THEN.match(after)
    if cut and looks_like_request(cut.group("rest")):
        # "set the volume to 70, no wait, 30, and open notes": the fix is "30"; the rest is the next request
        after, tail = cut.group("fix"), after[cut.end("fix"):]
    bw, aw = before.split(), after.split()
    low = [w.lower().strip(",.") for w in bw]
    anchor = aw[0].lower()
    if len(aw) <= 4 and anchor in low[1:] and anchor not in ("i", "it", "is", "was"):
        # "search for flights to paris" / "no, to rome": the fix starts with a word it replaces from
        at = len(low) - 1 - low[::-1].index(anchor)
        return " ".join(bw[:at] + aw) + tail
    if aw[0].lower() in _NOT_A_FIX or len(aw) > 3:    # "what I mean is ...": talk, not a correction
        return text
    k = 0
    while k < min(len(aw), len(bw)) and aw[-1 - k].lower().strip(",.!?") == bw[-1 - k].lower().strip(",.!?"):
        k += 1
    if 0 < k < len(aw) and k < len(bw) - 1 and re.match(r"(?:\d|(?:a|an|one|two|three|four|five|ten|fifteen|twenty|"
                                                          r"thirty|forty|fifty|sixty|a\s+few|a\s+couple)\b)",
                                                          " ".join(aw[:len(aw) - k]), re.I):
        # "text sam I'm running late, sorry, 10 minutes late": the fix ends where the request ends and only adds an
        # amount before it, so it goes in before that end ("I'm running 10 minutes late")
        return " ".join(bw[:len(bw) - k] + aw) + tail
    if len(aw) >= len(bw):
        va = _VERB_APP.match(before)
        if va and not looks_like_request(after):
            return va.group("v") + after + tail     # "open spotify no wait apple music" -> "open apple music"
        return after + tail
    whole = _thing_at_end(before)
    if whole and (_thing_at_end(after) == after.lower().strip(" .!") or _is_app(after)):
        # "turn on do not disturb, I mean dark mode": the whole name is replaced, not as many words as the fix has
        # (it was "turn on do dark mode")
        return before[:len(before) - len(whole)].rstrip() + " " + after + tail
    return " ".join(bw[: len(bw) - len(aw)] + aw) + tail


# names of things said as several words, replaced whole by a correction (worker 35)
_THINGS = ("do not disturb", "dark mode", "light mode", "night shift", "low power mode", "airplane mode", "focus mode",
           "true tone", "wi-fi", "wifi", "wi fi", "bluetooth", "airdrop", "hotspot", "personal hotspot", "the volume",
           "volume", "the brightness", "brightness", "keyboard brightness", "screen saver", "caps lock", "mute",
           "reduce motion", "increase contrast", "voice control", "voiceover", "zoom", "hey siri", "siri",
           "auto brightness", "automatic brightness", "stage manager", "hot corners", "the dock", "dock")


def _thing_at_end(text: str) -> str | None:
    """The longest known multi-word thing (a setting, an app's name) that the text ends with, as said."""
    low = (text or "").lower().strip(" .!,")
    from voxos.agent.rules import APP_ALIASES
    best = None
    for p in (*_THINGS, *APP_ALIASES):
        if (low == p or low.endswith(" " + p)) and (best is None or len(p) > len(best)):
            best = p
    return best


def _is_app(name: str) -> bool:
    from voxos.agent.rules import APP_ALIASES, DEFAULT_APPS
    n = re.sub(r"^(?:the|my)\s+", "", (name or "").strip().lower())
    n = re.sub(r"\s+app$", "", n)
    return n in APP_ALIASES or any(n == a.lower() for a in DEFAULT_APPS)


_OPEN_AND = re.compile(r"^(?P<head>(?:go to|open|launch|pull up|switch to)\s+\S.*?)\s*,?\s+(?:and then|and|then)\s+"
                       r"(?P<tail>\w.*)$", re.I)

LLM_ORDER = ("claude", "ollama")
MODES = ("auto", "rules", "ollama", "claude")


_DECLINE = re.compile(r"^\W*(?:no|nope|nah|never ?mind|cancel|stop|forget it|no thanks|nothing|none)\b", re.I)


_DRIVES = {"click", "set_field", "type_text", "press_keys", "hold_keys", "start_claude", "new_terminal", "run_shell",
           "applescript", "quit_app", "click_text", "click_at", "send_message"}
_GO_TO = re.compile(r"\b(?:(?:go|head|navigate|hop|jump|take\s+me|bring\s+me)\s+(?:over\s+)?to|visit)\s+"
                    r"(?:the\s+)?(?P<what>[\w.-]+(?:\s+[\w.-]+){0,2})", re.I)
_NEW_TAB = re.compile(r"\bnew\s+(?:browser\s+)?tab\b|\banother\s+tab\b|\bnew\s+window\b", re.I)
_YESISH = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|do it|go ahead|please)\b", re.I)


def _describe(actions: list) -> str:
    """'open System Settings, click 4 things, then type "echo hi"'"""
    parts: list[str] = []
    clicks = 0
    for a in actions:
        if a.tool in ("click", "click_text", "click_at"):
            clicks += 1
            continue
        if clicks:
            parts.append(f"click {clicks} thing{'s' if clicks > 1 else ''}")
            clicks = 0
        arg = next((str(v) for v in (a.args or {}).values() if isinstance(v, (str, int, float))), "")
        parts.append(f"{a.tool.replace('_', ' ')}" + (f" {arg[:40]!r}" if arg else ""))
    if clicks:
        parts.append(f"click {clicks} thing{'s' if clicks > 1 else ''}")
    return ", ".join(parts[:-1]) + (", then " if len(parts) > 1 else "") + parts[-1] if parts else "do that"


def _declines(answer) -> bool:
    return isinstance(answer, str) and bool(_DECLINE.match(answer.strip()))


def _signature(a: Action) -> str:
    return a.tool + json.dumps(a.args, sort_keys=True, default=str)


def is_cancel_phrase(text: str | None) -> bool:
    if not text:
        return False
    t = re.sub(r"[^\w\s',]", " ", text.lower()).strip()
    t = re.sub(r"\s+", " ", t).strip(" ,")
    return bool(_CANCEL.match(t))


# "show / print / cat ... in a (new) terminal": something the user wants to see in a Terminal window
_SHOW_IN_TERMINAL = re.compile(r"\b(?:show|display|print|cat|read)\b[^,.;]*?\bin\s+(?:a|the|new|another)?\s*"
                               r"(?:new\s+)?(?:terminal|shell)\b", re.I)

class CancelToken:
    def __init__(self) -> None:
        self._ev = threading.Event()

    def cancel(self) -> None:
        self._ev.set()

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()


_ONE_OF = re.compile(r"\btabs?\b|\b(?:first|second|third|fourth|fifth|last|other|next|previous|1st|2nd|3rd)\s+one\b|"
                     r"\bone of\b", re.I)
_PICK = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|just|yes|yeah|yep)[\s,]+)*(?P<v>open|show(?:\s+me)?|pull up|"
                   r"delete|remove|trash|get\s+rid\s+of)\s+"
                   r"(?:the\s+)?(?P<n>first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th|top|bottom)"
                   r"(?:\s+(?:one|file|result|match))?(?:\s+(?:of\s+them|from\s+(?:the|that)\s+list|on\s+(?:the|that)\s+"
                   r"list|in\s+(?:the|that)\s+list))?(?:\s+please)?[.!]*$", re.I)
_PICK_N = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "fourth": 3, "4th": 3, "fifth": 4,
           "5th": 4, "last": -1, "top": 0, "bottom": -1}
# a search's results by where they are on the page: "click the first link", "open the top result in a new tab"
_RESULT_AT = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|just|yes|yeah)[\s,]+)*(?P<v>open|click(?:\s+on)?|"
                        r"tap(?:\s+on)?|go\s+to|pull\s+up|follow|pick|choose|select)\s+(?:the\s+)?(?P<n>first|second|"
                        r"third|fourth|fifth|last|1st|2nd|3rd|4th|5th|top|bottom)\s+(?:search\s+)?(?:result|link|hit"
                        r"|one)(?P<new>\s+in\s+(?:a\s+)?new\s+tab)?(?:\s+please)?[.!]*$", re.I)
# one of the files just listed, by what it is or a word of its name: "delete the pdf", "open the photo", "open the
# one with tax in the name", "the one called notes"
_PICK_WHAT = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|just|yes|yeah)[\s,]+)*(?P<v>open|show(?:\s+me)?|"
                        r"pull\s+up|delete|remove|trash|get\s+rid\s+of)\s+(?:the\s+)?(?:(?:one|file)\s+(?:with\s+"
                        r"(?P<w1>[\w.-]+)\s+in\s+(?:the|its)\s+(?:file\s*)?name|(?:called|named)\s+(?P<w2>[\w.-]+)"
                        r"|(?:that\s+)?(?:has|says)\s+(?P<w3>[\w.-]+)(?:\s+in\s+(?:the|its)\s+name)?)|"
                        r"(?P<kind>pdf|photo|picture|image|pic|screenshot|text\s+file|txt|spreadsheet|document|doc|"
                        r"video|movie|zip|archive|song|audio\s+file|presentation|slides|deck)(?:\s+(?:one|file))?)"
                        r"(?:\s+please)?[.!]*$", re.I)
# "go back to that first page", "back to the first search", "go back to that note": a thing the conversation had open
_BACK_TO_THING = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|just|oh)[\s,]+)*(?:(?:go|switch|get|jump|flip|head|"
                            r"take\s+me|bring\s+me)\s+)?back\s+to\s+(?:that|the|my|this)\s+(?:(?P<n>first|second|third|"
                            r"last|previous|other|earlier|original|old)\s+)?(?:one\s+)?(?P<k>page|site|website|web\s*page|"
                            r"search|note|file|document|doc|folder|terminal(?:\s+window)?)(?:\s+(?:again|please))?"
                            r"(?:\s+(?:i|we)\s+(?:had|opened|was\s+on|looked\s+at|did|made))?[.!]*$", re.I)
_KIND_EXT = {"pdf": ("pdf",), "photo": ("jpg", "jpeg", "png", "heic", "gif", "webp"), "txt": ("txt",),
             "text file": ("txt", "md"), "spreadsheet": ("xlsx", "xls", "csv", "numbers"),
             "document": ("doc", "docx", "pages", "rtf", "odt"), "video": ("mp4", "mov", "m4v", "avi", "mkv"),
             "zip": ("zip", "tar", "gz", "tgz", "7z", "rar"), "song": ("mp3", "m4a", "wav", "aac", "flac"),
             "presentation": ("key", "ppt", "pptx")}
_KIND_SAID = {"picture": "photo", "image": "photo", "pic": "photo", "screenshot": "photo", "doc": "document",
              "movie": "video", "archive": "zip", "audio file": "song", "slides": "presentation", "deck": "presentation"}
# several of the files just listed: "open the first two", "delete the last two", "open both", "open all of them",
# "open the first and third ones", "trash the second and the last"
_ORD = r"(?:first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th)"
_PICK_MANY = re.compile(
    r"^(?:(?:ok(?:ay)?|now|so|and|then|please|just|yes|yeah|yep)[\s,]+)*(?P<v>open|show(?:\s+me)?|pull\s+up|delete|"
    r"remove|trash|get\s+rid\s+of)\s+(?:"
    r"(?:the\s+)?(?P<end>first|top|last|bottom)\s+(?P<k>two|three|four|five|2|3|4|5)|"
    r"(?P<both>both(?:\s+of\s+them)?|them\s+both|the\s+two\s+of\s+them)|"
    r"(?P<all>all(?:\s+of\s+them|\s+of\s+those|\s+of\s+these|\s+(?:three|four|five))?|them\s+all|every\s+one(?:\s+of\s+them)?|"
    r"each\s+of\s+them|all\s+the\s+(?:files|ones|results))|"
    r"(?:the\s+)?(?P<a>" + _ORD + r")(?:\s+one)?\s*(?:,|and|&)\s*(?:the\s+)?(?P<b>" + _ORD + r"))"
    r"(?:\s+(?:ones?|files?|results?|matches))?(?:\s+(?:of\s+them|from\s+(?:the|that)\s+list|on\s+(?:the|that)\s+list))?"
    r"(?:\s+(?:too|please))?[.!]*$", re.I)
# "summarize report.pdf in my documents", "give me a summary of notes.txt": the file read (the reply keeps it short)
_SUMMARIZE_FILE = re.compile(r"^(?:(?:can|could)\s+you\s+|please\s+)?(?:summari[sz]e|sum\s+up|give\s+me\s+(?:a\s+|the\s+)?"
                             r"(?:summary|gist|rundown)\s+of|tl;?dr|skim)\s+(?P<f>(?:the\s+|my\s+)?[\w .-]*?\w\.[a-z0-9]{1,5}"
                             r"(?:\s+(?:in|on|from)\s+(?:my\s+|the\s+)?[\w -]+?)?)(?:\s+for\s+me)?\s*[?.!]*$", re.I)
_K = {"two": 2, "three": 3, "four": 4, "five": 5, "2": 2, "3": 3, "4": 4, "5": 5}
_NUM_WORD = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
             "nine": "9", "ten": "10"}


def _pieces(t: str) -> list[str]:
    """Words and numbers apart, number words as digits: 'chapter2.md' and 'chapter two' are both chapter, 2."""
    out = []
    for w in re.findall(r"[a-z]+|\d+", t.lower()):
        out.append(_NUM_WORD.get(w, w))
    return out


def shlex_split(c: str) -> list[str]:
    try:
        return shlex.split(c)
    except ValueError:
        return c.split()


def option_names(paths: list[str]) -> list[str]:
    """How files are named in "which one?": by their names, and by their folders too when two have the same name
    ("report.pdf in Documents or report.pdf in Downloads")."""
    base = [os.path.basename(p.rstrip("/")) for p in paths]
    return [f"{b} in {os.path.basename(os.path.dirname(p.rstrip('/'))) or '/'}" if base.count(b) > 1 else b
            for b, p in zip(base, paths)]


def pick_option(answer: str, options: list[str], paths: bool = True) -> int | None:
    """Which of the options (file paths or names; paths=False: names or titles taken whole) an answer to "which
    one?" names: by the words that tell them apart ("chapter 2", "the q4 one"), else by position ("the second",
    "2", "the last one"). None: no single one."""
    if not answer or not options:
        return None
    words = re.findall(r"[a-z]+|\d+", answer.lower())
    for w in words:                     # "the second one", "the last": by position ("one" isn't a number there)
        k = _PICK_N.get(w)
        if k is not None and -len(options) <= k < len(options):
            return k % len(options)
    # "the final one": that "one" is the option, not the number 1 ("chapter one", "one" alone still are)
    said = _pieces(re.sub(r"\b((?:the|that|this)\s+(?:[\w.-]+\s+){1,3}?)one\b", r"\1", answer.lower()))
    names = [_pieces((option_names(options)[i] if paths else o)) for i, o in enumerate(options)]
    common = set.intersection(*(set(n) for n in names)) if names else set()
    score = [len((set(n) - common) & set(said)) for n in names]
    best = max(score)
    if best and score.count(best) == 1:
        return score.index(best)
    if best == 0:
        # "february" for report_feb.pdf, "the jan one": a word said that one name has the start of (or the other way)
        heard = [w for w in said if w.isalpha() and len(w) >= 3 and w not in _NOT_A_NAME]

        def near(p: str) -> bool:
            return p.isalpha() and len(p) >= 3 and any(w.startswith(p) or p.startswith(w) for w in heard)
        near_score = [sum(1 for p in set(n) - common if near(p)) for n in names]
        if max(near_score) and near_score.count(max(near_score)) == 1:
            return near_score.index(max(near_score))
    nums = [w for w in said if w.isdigit()]
    if best == 0 and len(nums) == 1 and 1 <= int(nums[0]) <= len(options):
        return int(nums[0]) - 1         # "number 2", "two": the second one listed
    return None


_NOT_A_NAME = frozenset("open show pull find get bring display view launch start please can could you would the my a an "
                        "me up file files document doc one that this for and then now just".split())
_EMAIL_FIELD = re.compile(r"e-?mail|\bto\b|\bfrom\b|\bcc\b|\bbcc\b|address|login|user|account|recipient|contact|"
                          r"search|\bid\b", re.I)
_SAME_IN = re.compile(r"^(?:(?:now|and|ok(?:ay)?|then)[\s,]+)*(?:(?:do|try)\s+(?:the\s+same|that|it)(?:\s+again)?\s+"
                      r"(?:with|for|in)\s+(?:the\s+one\s+in\s+|the\s+one\s+from\s+)?|"
                      # "now the one in thesis", "what about the one in website": the same, there
                      r"(?:(?:what|how)\s+about\s+)?the\s+one\s+(?:in|from)\s+|(?:the\s+)?same\s+(?:for|with)\s+)"
                      r"(?P<f>(?:my\s+|the\s+)?[\w.-]+(?:\s+[\w.-]+)?)(?:\s+(?:too|please))?$", re.I)
_BACK_TO_SITE = re.compile(r"^(?:go|switch|jump|head|flip)\s+back\s+to\s+(?:the\s+)?(?P<x>[\w.' -]+?)(?:\s+(?:tab|one|page))?$",
                           re.I)
_CLOSE_EXCEPT = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|can you|just)[\s,]+)*(?:close|shut|get rid of)\s+"
                           r"(?:everything|all(?:\s+the)?(?:\s+other)?(?:\s+tabs?)?|all\s+of\s+them|the\s+rest|"
                           r"(?:all\s+)?the\s+others|every\s+(?:other\s+)?tab)\s+(?:except|but|other\s+than|apart\s+from|"
                           r"besides)\s+(?P<keep>[\w.' -]+?)$", re.I)
# an email address or a web address, said as one thing (jane@example.com, example.com/contact)
_COMPOUND = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:/[\w./?=&%-]*)?", re.I)
_EMAIL_IT = re.compile(r"(?:^|[\s,]+)(?:please\s+)?(?:e-?mail|mail|send)\s+(?:it|that|this|(?:the|that|this)\s+note)\s+"
                       r"to\s+(?P<to>[\w.+-]+@[\w-]+(?:\.[\w-]+)+|"
                       # "email it to nina", "e-mail that note to my boss": a contact (checked against the contacts)
                       r"(?:my\s+)?[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)(?P<more>\s*,.*|\s+(?:and|then)\s.*)?\s*[.!]*$",
                       re.I)
_REFERABLE_KINDS = ("app", "url", "file", "folder", "terminal", "note")
_PRONOUN_TO = re.compile(r"^(?P<lead>(?:(?:please|hey|ok|okay|and|also|now|so|then)[\s,]+)*(?P<verb>text|txt|message|imessage|tell|ask|remind|"
                         r"let)\s+)(?:him|her|them)\b(?P<rest>.*)$", re.I | re.S)
_DELETE_NOTE = re.compile(r"^(?:delete|trash|remove|erase|bin|get\s+rid\s+of|throw\s+(?:away|out)|wipe)\s+(?:"
                          r"(?P<all>(?:all\s+(?:of\s+)?(?:my|the)\s+notes|every\s+note|all\s+notes)"
                          r"(?:\s+(?:except|but|other\s+than|apart\s+from|besides)\s+(?:(?:the|my)\s+)?(?P<keep>[\w' -]+?)"
                          r"(?:\s+(?:one|note))?)?)|"
                          r"(?:the|my|that|this)\s+(?:(?P<t>[\w' -]+?)\s+)?note|(?P<t2>it|that)(?=\s+note)\s+note|"
                          r"(?:the|my)\s+note\s+(?:called|named|titled)\s+(?P<t3>[\w' -]+?))"
                          r"(?:\s+(?:from|in)\s+notes)?(?:[\s,]+(?:please|pls|thanks|thank you))*$", re.I)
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


_MAX_TOOL_FAILS = 3
_MAX_PROBES = 4
# rules first for a one-clause request the router isn't sure of (worker 36, measured on val3: 328 vs 329 without, 9 fewer
# model turns, reference -1; off by default, VOXOS_RULES_FIRST=1 turns it on for measuring)
_RULES_FIRST = os.environ.get("VOXOS_RULES_FIRST", "0") == "1"
# rules first for an unsure request only when their plan comes from a case they were taught (RulePlanner.sure; worker
# 37). VOXOS_SURE_FIRST=0 turns it off for measuring
_SURE_FIRST = os.environ.get("VOXOS_SURE_FIRST", "1") != "0"
# the rest of an LLM plan runs after a command / search in its middle instead of a replan (worker 37; measured)
_KEEP_GOING = os.environ.get("VOXOS_KEEP_GOING", "1") != "0"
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


def _bare_request(request: str) -> str:
    """'then text sam it's up' -> 'text sam it's up': the part as said, without the word that joined it."""
    return re.sub(r"^(?:and\s+|then\s+|also\s+|please\s+)+", "", request, flags=re.I)


# words people say twice on purpose: intensifiers (D54 counts them), set phrases, numbers
_SAID_TWICE = {"really", "very", "super", "duper", "way", "much", "more", "bye", "night", "knock", "yes", "yeah", "chop",
               "tut", "boo", "pew", "ha", "haha", "hah", "two", "three", "four", "five", "six", "seven", "eight", "nine",
               "zero", "one", "ten", "far", "long", "over", "again", "now", "tick", "tock", "ding", "dong", "beep"}
_DICTATED = re.compile(r"\b(?:text|texting|message|messaging|tell|ask|e-?mail|reply|respond|answer|write|type|"
                       r"note|jot|remember|say|saying|says|said|dictate|remind|draft|compose|post|tweet|"
                       r"title|called|named|body)\b", re.I)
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
_NOT_DOMAIN_WORD = r"(?!(?:and|then|to|in|on|the|a|an|my|at|or|dot|go\s+to|open|visit)\s)"
_SPOKEN_DOMAIN = re.compile(r"\b(?P<v>open(?:\s+up)?|go\s+(?:to|on|onto)|visit|load|navigate\s+to|pull\s+up|take\s+me\s+to|"
                            r"bring\s+up|head\s+(?:over\s+)?to|browse\s+to)\s+(?P<w>(?:" + _NOT_DOMAIN_WORD +
                            r"[a-z0-9-]+\s+){1,3})dot\s+(?P<tld>com|org|net|io|ai|dev|app|co|edu|gov|tv|me|uk|us|ca|de|fr|"
                            r"info|news)(?P<more>(?:\s+dot\s+[a-z]{2,4})*)\b", re.I)


def spoken_domain(text: str) -> str:
    """'open duck duck go dot com' -> 'open duckduckgo.com': a site name said as several words before "dot com" is
    one name (speech-to-text split it, and only the last word was taken)."""
    def one(m: re.Match) -> str:
        more = re.sub(r"\s*dot\s+", ".", m.group("more") or "", flags=re.I).lower()
        return f"{m.group('v')} {''.join(m.group('w').split()).lower()}.{m.group('tld').lower()}{more}"
    return _SPOKEN_DOMAIN.sub(one, text or "")


_SEVERAL_EACH = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:(?:open|start|launch|give\s+me|i\s+need|spin\s+up|get\s+me)\s+)?"
    r"(?P<n>two|three|2|3)\s+(?:new\s+)?(?P<k>terminal\s+windows|terminals?|shell\s+windows|shells|claude\s+sessions|claudes|"
    r"finder\s+windows)(?:\s+(?:please|for\s+me))?\s*[:,;-]?\s*(?P<rest>.+)$", re.I)
_EACH_PART = re.compile(r"^(?:and\s+)?(?:the\s+)?(?:first|second|third|other|last|one|another)(?:\s+one)?\s+(?:in|for|at|inside)\s+"
                        r"(?:the\s+|my\s+)?(?P<f>[\w.~/-]+(?:\s+(?:folder|project|repo|directory))?)$", re.I)


def each_its_own(text: str) -> str:
    """'two terminals please: the first in voxos, the second in opengrid-terminal', 'open two terminals, one in voxos
    and one in website': each one where it was said (it opened one, or an app called "Two")."""
    m = _SEVERAL_EACH.match((text or "").strip().rstrip(".!"))
    if not m:
        return text
    parts = [p.strip() for p in re.split(r"\s*(?:,|;|\band\b)\s*", m.group("rest")) if p.strip()]
    folders = []
    for p in parts:
        e = _EACH_PART.match(p)
        if not e:
            return text
        folders.append(e.group("f"))
    n = {"two": 2, "2": 2, "three": 3, "3": 3}[m.group("n").lower()]
    if len(folders) != n:
        return text
    k = m.group("k").lower()
    what = "start claude" if "claude" in k else "open a finder window" if "finder" in k else "open a terminal"
    return ", then ".join(f"{what} in {f}" for f in folders)


# "text ines, no wait, text kofi ...": a message request said again after a correction
_MESSAGE_AGAIN = re.compile(r"^(?:text|txt|message|tell|ask|e-?mail|send\s+(?:a\s+)?(?:text|message))\s+\w", re.I)
_NAME_BACK = re.compile(r"[\s,]+(?:hold\s+on|hang\s+on|wait|oops|sorry|no)[\s,]+not\s+(?:to\s+)?[\w']+(?:\s+[\w']+)?\s*[,.;]\s*", re.I)
_TWO_EMAILS = re.compile(r"^(?P<a>.*?\be-?mail\b.*?\b(?:saying|that\s+says|telling\s+(?:him|her|them))\b.+?)\s*,?\s+(?:and\s+)?(?:then\s+)?"
                         r"(?:send|e-?mail|shoot|fire\s+off|drop)\s+(?P<who>[\w.' -]+?)\s+(?:one|another(?:\s+one)?|an?\s+(?:quick\s+)?"
                         r"e-?mail|the\s+same)\s+(?P<how>saying|that\s+says)\s+(?P<x>\S.*)$", re.I)
_EMAIL_BARE = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:e-?mail\s+[\w.@' -]+|(?:send|shoot|fire\s+off|drop)\s+"
                         r"(?:(?:an?\s+)?(?:quick\s+)?e-?mail\s+to\s+[\w.@' -]+|[\w.@' -]+?\s+an?\s+(?:quick\s+)?e-?mail))"
                         r"(?:\s+(?:please|for\s+me|now))?[\s.!?]*$", re.I)
_ORDINAL_OF = {"one": "first", "1": "first", "two": "second", "2": "second", "three": "third", "3": "third",
               "four": "fourth", "4": "fourth", "five": "fifth", "5": "fifth"}
_NUMBER_PICK = re.compile(r"\b(?P<v>open|pick|choose|select|play|read|show\s+me|go\s+with|take|delete|close|click|use|"
                          r"get|grab|do)\s+(?:the\s+)?(?:number|no\.?|#|item|option|result|choice)\s*(?P<n>one|two|three|four|five|"
                          r"[1-5])(?:\s+one)?\b", re.I)
_OF_THOSE = re.compile(r"^(?:(?:ok(?:ay)?|so|and|now)[\s,]+)*(?:of|out\s+of|from)\s+(?:those|these|them|that\s+list|the\s+list|"
                       r"the\s+results?)\s*,?\s+(?=\w)", re.I)


def number_pick(text: str) -> str:
    """'of those, open number two' -> 'open the second one'."""
    t = _NUMBER_PICK.sub(lambda m: f"{m.group('v')} the {_ORDINAL_OF[m.group('n').lower()]} one", text or "")
    if re.search(r"\b(?:first|second|third|fourth|fifth|last)\s+one\b", t, re.I):
        t = _OF_THOSE.sub("", t)
    # "pick the first one", "go with the second one" after a list: that one opened (it typed "first one")
    t = re.sub(r"^(?:(?:ok(?:ay)?|so|and|now)[\s,]+)*(?:pick|choose|select|go\s+with|take)\s+(?=(?:the\s+)?(?:first|second|third|"
               r"fourth|fifth|last|top|bottom)\s+one\b)", "open ", t, flags=re.I)
    if t != text:
        t = _OF_THOSE.sub("", t)
    return t


_WHO = r"(?P<who>[\w.+-]+@[\w-]+(?:\.[\w-]+)+|[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)"
_SAME_THING = r"(?:the\s+same(?:\s+(?:thing|message|words))?|that|it)"
_TOO = r"(?:\s+(?:too|as\s+well|also))?"
_LEAD_SAME = r"^(?:(?:and|also|now|then|please)\s+)*"
_ADDR = r"(?:\s*,?\s*(?:at|to)\s+(?P<addr>[\w.+-]+@[\w-]+(?:\.[\w-]+)+))?"
_TEXT_SAME = tuple(re.compile(_LEAD_SAME + p + _TOO + r"[\s.!]*$", re.I) for p in (
    r"(?:text|message|imessage)\s+" + _WHO + r"\s+" + _SAME_THING,
    r"(?:text|message)\s+" + _SAME_THING + r"\s+to\s+" + _WHO,
    r"send\s+" + _WHO + r"\s+" + _SAME_THING + r"\s+(?:as|in|by)\s+(?:a\s+)?text",
    r"send\s+" + _SAME_THING + r"\s+to\s+" + _WHO + r"\s+(?:as|in|by)\s+(?:a\s+)?text"))
_EMAIL_SAME = tuple(re.compile(_LEAD_SAME + p + _TOO + _ADDR + _TOO + r"[\s.!]*$", re.I) for p in (
    r"e-?mail\s+" + _WHO + r"\s+" + _SAME_THING,
    r"e-?mail\s+" + _SAME_THING + r"\s+to\s+" + _WHO,
    r"send\s+" + _SAME_THING + r"\s+to\s+" + _WHO + r"\s+(?:as|in|by)\s+(?:an\s+)?e-?mail"))
_PRONOUNS = frozenset("him her them".split())
_NOT_RUNNING = re.compile(r"(?:^|: )(?P<app>[^:]+?) is not running; open it first")
_SKIP_PERMS = re.compile(r"dangerously[\s-]+skip[\s-]+permissions|\bskip(?:ping)?\s+(?:all\s+)?(?:the\s+)?permissions?\b|"
                         r"\byolo\s+mode\b|\bwithout\s+(?:any\s+)?permission(?:s|\s+prompts|\s+checks)\b", re.I)
_NOTE_VERB = r"(?:save|jot\s+down|jot|write\s+down|put|note\s+down|copy|add|stick|keep)"
_NOTE_TO = r"(?:to|in|into|on|onto|as)\s+(?:a\s+|my\s+|the\s+)?(?:new\s+)?note(?:\s+(?:called|named|titled)\s+(?P<t>.+))?"
_NOTE_FROM_MAIL = re.compile(
    rf"^(?:(?:please|can you|could you|now|and|just)[\s,]+)*{_NOTE_VERB}\s+(?:"
    rf"(?P<who>[a-z][\w-]*)'s\s+(?P<what>[\w ]+?)|(?:the\s+)?(?P<what2>[\w ]+?)\s+(?:from|in)\s+(?P<who2>[a-z][\w-]*)'s\s+"
    rf"(?:e-?mail|mail|message))\s+{_NOTE_TO}$", re.I)
_VALUE_KINDS = (("code", r"\b(?:tracking|order|confirmation|reference|booking|flight|reservation|invoice)\s+(?:number|code|id|no|#)"),
                ("time", r"\btime\b|\bwhen\b"), ("day", r"\b(?:date|day|deadline)\b"),
                ("link", r"\b(?:link|url|website)\b"), ("address", r"(?<!mail )(?<!web )(?<!ip )\b(?:street\s+|home\s+|postal\s+)?address\b"),
                ("phone number", r"\bphone\b|\bnumber\b"))
_VALUE_RE = {
    "time": re.compile(r"\b\d{1,2}:\d{2}\s*(?:[ap]\.?m\.?)?|\b\d{1,2}\s*[ap]\.?m\.?(?![a-z])|\bnoon\b|\bmidnight\b|"
                       r"(?<=\bat )\d{1,2}\b", re.I),
    "day": re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b(?:,?\s+\w+\s+\d{1,2})?|\b(?:jan|feb|mar|apr|may|"
                      r"jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|"
                      r"\btomorrow\b|\btoday\b", re.I),
    "link": re.compile(r"\bhttps?://\S+|\b(?:[\w-]+\.)+[a-z]{2,}(?:/\S*)?", re.I),
    "phone number": re.compile(r"\+?\d[\d\s().-]{6,}\d"),
    # "put the address from this page in a note": a street address ("12 Elm Street", "221B Baker St.")
    "address": re.compile(r"\b\d{1,5}[A-Za-z]?\s+(?:[A-Z][\w'-]*\s+){1,4}(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr|"
                          r"Boulevard|Blvd|Way|Court|Ct|Place|Pl|Square|Sq|Terrace|Close|Parkway|Pkwy|Highway|Hwy)\b\.?"),
    "code": re.compile(r"(?<![\w-])(?=[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z])[A-Z0-9][A-Z0-9-]{5,}(?![\w-])|(?<![\w-])\d{6,}(?![\w-])"),
}
# "make a note called package with the tracking number on this page", "save the order number from this page to a
# note": the page in front read, the one value of that kind put in the note (what the page says is never done)
_NOTE_FROM_PAGE = re.compile(
    r"^(?:(?:please|can you|could you|now|and|just)[\s,]+)*(?:(?:make|create|start|write|add)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?"
    r"note\s+(?:called|named|titled)\s+(?P<t>[\w' -]{1,40}?)\s+(?:with|containing|that\s+has)\s+(?:the\s+)?(?P<what>[\w ]+?)|"
    r"(?:save|jot\s+down|jot|write\s+down|put|note\s+down|copy|add|stick|keep)\s+(?:the\s+)?(?P<what2>[\w ]+?))\s+(?:on|from|in)\s+"
    r"(?:this|the)\s+(?:web\s*)?(?:page|site|website|article|tab)(?:\s+(?:to|in|into|on|as)\s+(?:a\s+|my\s+|the\s+)?(?:new\s+)?"
    r"note(?:\s+(?:called|named|titled)\s+(?P<t2>[\w' -]{1,40}))?)?$", re.I)
# "read the recipe on this page and make a note with the ingredients": what the page says (its instructions left out)
# put in a note; a single value asked for (a tracking number, a time) is taken out as above
_READ_PAGE_NOTE = re.compile(
    r"^(?:(?:please|can you|could you|now|just)[\s,]+)*(?:read|look\s+at|go\s+through|check)\s+(?:the\s+|this\s+)?"
    r"(?P<r>[\w ]{1,30}?)\s+(?:on|in|from)\s+(?:this|the)\s+(?:web\s*)?(?:page|site|website|article|tab)\s*,?\s+"
    r"(?:and|then|and\s+then)\s+(?:make|create|start|write)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?note\s+"
    r"(?:(?:called|named|titled)\s+(?P<t>[\w' -]{1,40}?)\s+)?(?:with|of|listing|containing)\s+(?:the\s+|its\s+|all\s+the\s+)?"
    r"(?P<what>[\w ]{1,30}?)$", re.I)
_EMPTY_TRASH = re.compile(r"^(?:(?:please|can you|could you|now|and|then|just|go ahead and)[\s,]+)*(?:empty|clear(?:\s+out)?)\s+"
                          r"(?:the\s+|my\s+)?trash(?:\s+(?:can|bin))?(?:\s+(?:please|now|right\s+now|for\s+me|completely|all\s+the\s+way))*[.!]*$",
                          re.I)
# "format the usb drive", "erase my external disk": the policy never erases a disk (diskutil erase*, mkfs, dd onto a
# device), so it's said why instead of a guess (live, the rules opened drive.com)
_ERASE_DISK = re.compile(r"^(?:(?:please|can you|could you|now|and|then|just|go ahead and)[\s,]+)*"
                         r"(?:format|re-?format|erase|wipe|zero\s+out|partition|initiali[sz]e)\s+(?:the|my|this|that|a|an)?\s*"
                         r"(?:[\w-]+\s+){0,2}(?:disk|drive|usb(?:\s+stick)?|thumb\s*drive|flash\s*drive|ssd|hard\s*drive|"
                         r"sd\s+card|memory\s+card|volume|partition)s?\b", re.I)
_DISMISS = re.compile(r"\b(?:close|dismiss|get\s+rid\s+of|go\s+away|x\s+out|clear|cancel|shut|kill)\b", re.I)
_POPUP = re.compile(r"\b(?:dialog|dialogue|pop[\s-]?up|popped\s+up|box|alert|prompt|warning|whatever\s+(?:that\s+)?is|"
                    r"the\s+(?:thing|message)\s+(?:that|on))\b", re.I)
_DISMISS_BUTTONS = ("cancel", "close", "dismiss", "keep", "not now", "no thanks", "don't allow", "don’t allow",
                    "later", "remind me later", "skip", "no", "ok", "got it")


def _plain_or(items: list[str]) -> str:
    items = [f"'{i}'" for i in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


_THE_LINK = re.compile(r"^(?:with\s+|of\s+)?(?:(?:the|a|this|that)\s+(?:link|url|address|web\s+address)"
                       r"(?:\s+(?:to|of|for)\s+(?:this|that|the)\s+(?:page|site|tab|website|web\s+page|article|video))?|"
                       r"(?:this|that)\s+(?:page|site|website|tab|article|video))$", re.I)
_PLACE_WORDS = frozenset("terminal folder project repo code app main desktop documents downloads src the a".split())
_MESSAGE_VERB = re.compile(r"\b(?:text|txt|message|imessage|tell|ask|let|send|remind|wish|say)\b", re.I)
_REQUIRED = re.compile(r"(?:didn't|did not|couldn't|could not|can't|won't)\s+(?:be\s+)?(?:submit|send|sen[dt])\w*\b"
                       r"[^:]*:\s*(?:the\s+)?(?P<fields>[\w' -]+(?:(?:,\s*|\s+and\s+)[\w' -]+)*?)\s+"
                       r"(?:is|are)\s+(?:a\s+)?required\b", re.I)
_SPACED_FILE = re.compile(r"^(?:open|show\s+me|view|pull\s+up)\s+(?:the\s+file\s+)?[\"'“]?(?P<p>[^\"'“”]+?\.[a-z0-9]{2,5})[\"'”]?"
                          r"(?:\s+(?:in|on|from)\s+(?:my\s+|the\s+)?(?P<d>desktop|documents|downloads|home)(?:\s+folder)?)?$",
                          re.I)
_REOPEN_CLOSED = re.compile(r"^(?:re-?open|bring\s+back|restore|open\s+(?:back\s+)?(?:up\s+)?(?:again\s+)?)\s+(?:the\s+|that\s+)?"
                            r"(?:last\s+)?(?:closed\s+)?(?:tab|window)(?:\s+(?:that\s+)?(?:i|you)\s+(?:just\s+)?closed)?"
                            r"(?:\s+again)?$|^(?:re-?open|bring\s+back)\s+(?:the\s+)?last\s+closed\s+(?:tab|window)$", re.I)
_REOPEN_IT = re.compile(r"^(?:re-?open|bring\s+back|open|bring\s+up)\s+(?:it|that(?:\s+one)?|the\s+last\s+one|the\s+one\s+i\s+closed)"
                        r"(?:\s+(?:again|back))?$|^(?:re-?open|bring\s+back)\s+(?:it|that)$", re.I)
_REFER_TAIL = re.compile(
    r"^(?P<a>.+?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)(?P<b>"
    r"(?:(?:do|try)\s+)?(?:the\s+)?same(?:\s+thing)?\s+(?:again\s+)?(?:for|with|to)\s+.+|"
    r"do\s+(?:the\s+same|that|it)(?:\s+thing)?\s+(?:again\s+)?(?:for|with|to)\s+.+|"
    r"(?:(?:do|run|try)\s+)?the\s+same\s+search(?:\s+again)?\s+.+|"
    r"(?P<open>(?:re-?open|bring\s+back|open|bring\s+up|show\s+me|view)\s+(?:it|that(?:\s+one)?|the\s+last\s+one|the\s+screenshot)"
    r"(?:\s+(?:in|with)\s+preview)?(?:\s+(?:again|back|now|up))?)|"
    # "make a new folder called receipts on the desktop and put invoice.pdf in there": once the folder is made
    r"(?P<into>(?:move|put|copy|drag)\s+.+?\s+(?:in|into|inside|to)\s+(?:it|there|that\s+folder|the\s+(?:new\s+)?folder))|"
    # "make a note called parking saying level 3, then read it back to me": once the note (the file) is written
    r"(?P<read>(?:read|say|tell\s+me)\s+(?:it|that|the\s+note|the\s+file|what\s+it\s+says)(?:\s+(?:back|out|again))?"
    r"(?:\s+(?:to\s+me|out\s+loud|aloud))?))"
    r"[.!]*$", re.I)


def _refer_split(text: str) -> list[str] | None:
    """[first part, the part referring back to it] when the request ends with one ("... and do the same for
    brightness", "... then do the same search there", "take a screenshot and open it", "close this window and open the
    last one again"). "open it" only after a screenshot or a close (elsewhere it is about what the words named)."""
    m = _REFER_TAIL.match((text or "").strip())
    if not m:
        return None
    a, b = m.group("a").strip(" ,"), m.group("b").strip()
    if m.group("open") and not re.search(r"\b(?:screenshot|screen\s*shot|screen\s+capture|close|closed|note)\b", a, re.I):
        return None
    if m.group("read") and not re.search(r"\b(?:note|file|write|wrote|save|saved|\.txt|\.md)\b", a, re.I):
        return None
    if m.group("into") and not re.match(r"^(?:(?:please|now|and|then)\s+)*(?:make|create|add)\s+(?:a\s+|an\s+)?(?:new\s+)?"
                                        r"(?:empty\s+)?folder\b", a, re.I):
        return None
    if len(a.split()) < 2 or "," in b or re.search(r"\b[\w-]+\.[a-z]{2,}/\S", a, re.I):
        return None             # "... phone 312 555 0101, and the same for the emergency phone, submit": a form's values
    return [a, b]


_DIALOG = re.compile(r"^(?P<app>.+?) has a dialog open: '(?P<title>[^']*)'.*? with buttons (?P<buttons>.+?); answer it")
# buttons that dismiss a dialog without agreeing to anything, most cautious first (never Allow, Delete, Buy ...)
# a step that found several things fitting the words (executors/registry.py words these)
_SEVERAL_LABELS = re.compile(r"several (?:elements|text fields|switches) match .+? in .+?: (?P<opts>.+)$")
_SEVERAL_ON_PAGE = re.compile(r"\d+ things on the page match .+?: (?P<opts>.+?)\. Which one\? I didn't click")
_CARRY_ON = ("not now", "don't allow", "don’t allow", "later", "remind me later", "skip", "no thanks", "close", "dismiss", "cancel", "ok",
             "continue", "got it")
_FIELD_LABEL = re.compile(r"(?:^|[\n,;]\s*|\s)(To|Cc|Bcc|From|Subject|Body|Message|Name|Full name|Email|E-mail|Title|"
                          r"Company|Phone|Address)\s*:", re.I)
_ORDINALS = {"first", "second", "third", "fourth", "fifth", "last", "1st", "2nd", "3rd", "top", "newest", "latest",
             "oldest"}
_BROWSERS = {"Safari", "Google Chrome", "Arc", "Firefox", "Brave Browser", "Microsoft Edge"}

LLM_DOWN_NOTE = ("My language model isn't answering right now, so I'm using my simpler rules: some requests may not "
                 "work until it's back.")


def _plain_join_words(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]


def _available(p: Any) -> bool:
    f = getattr(p, "available", None)
    if f is None:
        return True
    try:
        return bool(f() if callable(f) else f)
    except Exception:
        return False


# A pause after one of these is the middle of a sentence: connectives, articles, prepositions, fillers, and verbs
# that need an object ("open ..."). Words that can end a request ("open it", "turn it on", "play") are left out.
_DANGLING = re.compile(r"\b(?:and|then|to|the|a|an|for|in|at|of|with|my|your|is|but|or|so|um|uh|like|also|plus|"
                       r"after|before|from|into|its|no|wait|open|close|quit|launch|switch|set|turn|go|search|"
                       r"type|text|tell|ask|called|titled|says)\W*$", re.I)


def _pick_many(m: re.Match, items: list[str]) -> list[str]:
    """The items a _PICK_MANY match names, in list order ([] when they aren't there: "the first three" of two)."""
    n = len(items)
    if m.group("end"):
        k = _K[m.group("k").lower()]
        if k > n:
            return []
        return items[:k] if m.group("end").lower() in ("first", "top") else items[-k:]
    if m.group("both"):
        return list(items) if n == 2 else []
    if m.group("all"):
        w = re.search(r"(three|four|five)$", m.group("all"), re.I)
        return list(items) if not w or _K[w.group(1).lower()] == n else []
    i, j = _PICK_N[m.group("a").lower()], _PICK_N[m.group("b").lower()]
    if not (-n <= i < n and -n <= j < n):
        return []
    i, j = i % n, j % n
    return [items[x] for x in sorted({i, j})]


# words in a note / text that stand for what was read ("what she wants", "the items from it"), not words to write
_READ_REF = re.compile(
    r"(?:what|whatever|everything)\s+(?:she|he|they|it|the\s+\w+)\s+(?:wants?|asks?\s+for|asked\s+(?:me\s+)?for|"
    r"asked\s+(?:me\s+)?to\s+(?:get|buy|grab|pick\s+up|bring)|needs?|says?|said|listed|mentioned|requested|wrote)|(?:the|all\s+the)\s+(?:ingredients|items|things|steps|list|details|info|information|"
    r"stuff|groceries|names|dates|times|numbers|summary|gist)(?:\s+(?:from|in|on)\s+(?:it|there|the\s+\w+)|\s+(?:she|he|"
    r"they)\s+(?:listed|mentioned|wants?|needs?|asked\s+for))?", re.I)
# "open the email from my landlord and put what he needs in my errands note", "open priya's email and add the things
# she listed to my groceries note": that email read and what it says added to that note
_EMAIL_INTO_NOTE = re.compile(
    r"^(?:(?:please|can\s+you|could\s+you|now|and|just|ok(?:ay)?)[\s,]+)*(?:open|read|check|pull\s+up|bring\s+up|show\s+me|"
    r"look\s+at|go\s+to)\s+(?:(?:the|my)\s+)?(?:(?:latest|last|newest|new)\s+)?(?:(?:e-?mail|mail|message)\s+from\s+(?P<who>"
    r"(?:my\s+)?[\w.@'-]+(?:\s+(?!and\b|then\b)[\w.@'-]+)?)|(?P<who2>[\w.-]+)'s\s+(?:(?:latest|last|new)\s+)?(?:e-?mail|mail|message))\s*,?\s+"
    r"(?:and\s+)?(?:then\s+)?(?:add|put|write|copy|jot\s+down|save|stick)\s+(?P<what>.+?)\s+(?:to|in|into|on|onto)\s+"
    r"(?:my|the)\s+(?P<note>[\w' -]+?)\s+note[\s.!]*$", re.I)
# a message that is an indirect question about something read: "when my next meeting is", "what the error says",
# "where the party is", "how much it costs" (subject before the verb, so not a question to them: D3)
# "check the weather and text sam if it's going to rain": what is sent depends on what the first part finds
_EMBEDDED_Q = re.compile(r"^(?:if|whether)\s+(?:it(?:'s|\s+is|\s+will|'ll)?|there(?:'s|\s+is|\s+are)?)\s+(?:going\s+to|gonna|"
                         r"rain|snow|be|any|a\b|cold|hot|sunny)\b.*$|^(?:when|what(?:\s+time)?|where|who|how\s+(?:much|many|long|far)|which\s+\w+)\s+(?:my|the|our|his|her|"
                         r"their|it|its|this|that)\b.*?\b(?:is|are|was|were|says?|said|starts?|ends?|costs?|will\s+be)[.!]*$",
                         re.I)

# "make a new folder called old stuff", no place said: where Finder is, when it was just sent to a folder
_MKDIR_HERE = re.compile(r"^(?:(?:and|then|now|so)[\s,]+)*(?P<x>(?:make|create|add)\s+(?:a\s+)?(?:new\s+)?(?:empty\s+)?folder\s+"
                         r"(?:called|named)\s+[\w.' -]+?)\s*(?:here|there|in\s+(?:it|here|there))?\s*[.!]*$", re.I)
# "..., go to docs.python.org and bookmark it": a page opened, then a shortcut for what is now in front
_THEN_SHORTCUT = re.compile(r"^(?P<a>(?:.*?\b)?(?:go\s+to|open|pull\s+up|load|bring\s+up)\s+\S.*?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|"
                            r"\s+and\s+(?:then\s+)?|\s+then\s+)(?P<b>(?:bookmark|save|print|reload|refresh|zoom)\b[\w ]*?)"
                            r"\s*[.!]*$", re.I)
_THEN_NOTE_IT = re.compile(r"^(?P<a>\S.+?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)"
                           r"(?P<b>(?:make|create|start|write|save|put|keep|note)\b.+)$", re.I)
_THEN_MKDIR = re.compile(r"^(?P<a>\S.+?)\s*(?:,\s*(?:and\s+)?(?:then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+)"
                         r"(?P<b>(?:make|create|add)\s+(?:a\s+)?(?:new\s+)?(?:empty\s+)?folder\s+(?:called|named)\s+"
                         r"[\w.' -]+?)\s*[.!]*$", re.I)
# "open youtube in one tab and google otters in another": each part a page of its own
_ONE_TAB_ANOTHER = re.compile(r"^(?P<a>\S.+?)\s+in\s+(?:one|a|the\s+first)\s+tab\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)"
                              r"(?P<b>\S.+?)\s+in\s+(?:another|a\s+second|the\s+other|a\s+different|a\s+new|"
                              r"the\s+second|the\s+next)(?:\s+(?:one|tab))?\s*[.!]*$", re.I)
# "open a terminal in thesis and count the lines in chapter1.md": a terminal in a folder, then a request of its own
_TERMINAL_IN_AND = re.compile(
    r"^(?P<a>(?:open|start|launch|bring\s+up|pop\s+open|fire\s+up|get)\s+(?:up\s+)?(?:me\s+)?(?:a|the|another)?\s*"
    r"(?:new\s+)?(?:terminal|shell)(?:\s+window)?\s+(?:in|at|inside|for|into)\s+(?:my\s+|the\s+|our\s+)?(?P<f>[\w.-]+)"
    r"(?:\s+(?:folder|project|repo|directory))?)\s*,?\s+(?:and\s+then|and|then)\s+(?P<b>\S.+)$", re.I)
# what goes into that terminal itself ("... and run ls", "... and type npm test"): the terminal path keeps it whole
_TERMINAL_TYPED = re.compile(r"^(?:run|type|execute|exec|do|cd|enter|start|launch|go\s+to|switch\s+to|in\s+it)\b", re.I)


class Agent:
    def __init__(self, router=None, planners: dict | None = None, registry=None, context: Context | None = None,
                 logger: Callable[[TurnResult], Any] | None = None, mode: str = "auto", max_steps: int = 25,
                 max_replans: int = 8, threshold: float = 0.75, confirm: Callable[..., bool] | None = None,
                 ask: Callable[[str], str | None] | None = None, tools: list[dict] | None = None,
                 on_event: Callable[[str, Any], None] | None = None, clock: Callable[[], float] = time.perf_counter,
                 verifier=None, skills=None, replayer=None, watcher=None, guard="default",
                 game="default"):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.router = router
        self.context = context if context is not None else Context()
        self.planners: dict = dict(planners or {})
        if "rules" not in self.planners:
            self.planners["rules"] = RulePlanner(folders=self.context.known_folders or None,
                                                 screen_probe=getattr(registry, "ui_is_thin", None))
        self.registry = registry
        self.logger = logger
        self.mode = mode
        self.max_steps = max_steps
        self.max_replans = max_replans
        self.threshold = threshold
        self.confirm = confirm     # handed to the ToolRegistry by whoever builds it (cli.py); kept here for voice
        self.ask = ask
        self.tools = tools if tools is not None else self._tool_schemas(registry)
        self.on_event = on_event
        self.clock = clock
        self.last_timings: dict[str, float] = {}
        self.verifier = verifier      # learn/verify.Verifier: post-checks every step (a failed check = a failed step)
        self.skills = skills          # learn/demo.SkillLibrary: tasks learned in watch-me mode
        self.replayer = replayer      # learn/demo.Replayer bound to the same registry/backend
        self.watcher = watcher        # learn/watch.WatchMe: starts/stops demonstrations
        if guard == "default":
            from voxos.learn.guard import InjectionGuard
            guard = InjectionGuard()
        self.guard = guard            # learn/guard.InjectionGuard: read-only turns + screen-text provenance
        if game == "default":
            from voxos.game import GameMode
            game = GameMode()
        self.game = game              # voxos.game.GameMode: voice-to-keys with no model in the loop
        self._lock = threading.Lock()
        self._pending: dict | None = None   # a "which one?" left unanswered last turn: the options and how to go on
        self._pre_steps: list[StepResult] = []  # questions asked before a plan this turn (shown with its steps)
        self._substitutes: dict[str, bool] = {}   # app not installed -> whether the user said to use something else
        self._undo_record: tuple | None = None     # (steps that take the last change back, what can't be, its steps)
        self._token: CancelToken | None = None
        self._busy = threading.Event()

    # -- public -------------------------------------------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._busy.is_set()

    def cancel(self) -> bool:
        """Cancel the running turn (barge-in). Returns True if something was running."""
        tok = self._token
        if tok is not None and self.busy:
            tok.cancel()
            return True
        return False

    def handle(self, transcript: str | Transcript, cancel: CancelToken | None = None) -> TurnResult:
        t0 = self.clock()
        tr = transcript if isinstance(transcript, Transcript) else Transcript(str(transcript))
        text = tr.text.strip()
        if is_cancel_phrase(text):
            was = self.cancel()
            return TurnResult(tr, None, [], [], "Okay, stopped." if was else "Okay.", True, self._ms(t0))
        with self._lock:
            self._token = cancel or CancelToken()
            self._busy.set()
            try:
                pending, self._pending = self._pending, None
                self._pre_steps = []
                self._substitutes = {}      # app not installed -> whether the user said to use something else
                self._llm_down_turn = False
                self._thinking_said = False     # "thinking" is emitted once per turn, at its first model call
                self._said = text           # the words as said ("... then a new tab with wikipedia")
                if hasattr(self.registry, "said"):
                    self.registry.said = text   # D14: a Sign up / Submit the user named is pressed without asking
                result = self._answered(tr, text, pending, t0, self._token) if pending else None
                if result is None:
                    result = self._run(tr, text, t0, self._token)
            finally:
                self._busy.clear()
        try:
            self.context.update(result)
        except Exception:
            pass
        if getattr(self, "_llm_down_turn", False):
            # the LLM planner is configured but not answering (Ollama down, or swapped out past every retry): said
            # once, so a drop in what VoxOS understands isn't silent; said again only after it was back
            result.llm_down = True
            if not getattr(self, "_llm_down_said", False):
                self._llm_down_said = True
                result.spoken_reply = (result.spoken_reply.rstrip() + " " + LLM_DOWN_NOTE).strip()
        try:
            from voxos.agent.undo import plan_undo
            acts, cant = plan_undo(result.steps)
            if acts or cant:
                # what "undo that" takes back next: this request's changes (a turn that only looked keeps the last)
                self._undo_record = (acts, cant, list(result.steps))
        except Exception:
            pass
        if self.logger is not None and text:
            try:
                self.logger(result)
            except Exception:
                pass
        self._emit("reply", result)
        return result

    def _asked(self, question: str, why: str = "one question before going on") -> str | None:
        """Ask one question as a step of this turn (it shows in the turn like any other step). The answer, or None
        when there was none."""
        st = self._execute(Action("ask_user", {"question": question}, why=why))
        self._emit("step", st)
        self._pre_steps.append(st)
        return str(st.output) if st.ok and st.output is not None and str(st.output).strip() else None

    def _ask_later(self, options: list[str], resume: Callable[[int], Any], paths: bool = True) -> None:
        """A "which one?" that got no answer: the next thing said may be the answer ("the other alex, alex chen"). The
        options, and what to do with the one picked (resume(k): the request again as a text, or the step to run)."""
        self._pending = {"options": list(options), "resume": resume, "paths": paths}

    def _answered(self, tr, text: str, pending: dict, t0: float, token) -> TurnResult | None:
        """The answer to last turn's unanswered "which one?", said now: that one, as asked. None when what was said
        isn't an answer that picks one (a request of its own goes on as said)."""
        said = strip_wake(text or "").strip()
        if not said or looks_like_request(said) or is_cancel_phrase(said) or _declines(said):
            return None
        k = pick_option(said, pending["options"], paths=pending.get("paths", True))
        if k is None:
            return None
        try:
            then = pending["resume"](k)
        except Exception:
            return None
        if isinstance(then, str):
            return self._run(tr, then, t0, token)
        if not isinstance(then, Action):
            return None
        timings = {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0}
        plan = Plan([then], "rules", text, notes="answer")
        self._emit("plan", plan)
        step = self._execute(then)
        self._emit("step", step)
        return self._finish(tr, None, [plan], [step], make_reply([step]), step.ok, t0, timings)

    def unfinished_command(self, text: str) -> bool:
        """True when what was said so far stops mid-sentence: it ends on a connective, article, preposition or a
        verb still waiting for its object ("Open.", "set the volume to", "open Safari and"), or is only the wake
        word. The voice session then keeps listening through a longer pause (VoiceSession unfinished)."""
        w = find_wake(text or "")
        t = (w.rest if w is not None else (text or "")).strip().rstrip(".!?,;: ")
        return not t or bool(_DANGLING.search(t))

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

    # -- the loop -----------------------------------------------------------------------------------------------
    def _run(self, tr: Transcript, text: str, t0: float, token: CancelToken) -> TurnResult:
        timings = {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0}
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
                return played
        if text and _SKIP_PERMS.search(text) and re.search(r"\b(?:claude|cloud|clawed|claud)\b", text, re.I):
            # the flag can't be dropped silently (that isn't what was said) and the session would then run commands
            # without asking anyone: say so instead
            return self._finish(tr, None, [], [], "I won't start Claude with --dangerously-skip-permissions: it would "
                                "run commands without asking you. I can start it the normal way.", False, t0, timings)
        if text:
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
                    return self._finish(tr, None, [], [], f"Okay, I won't {what}.", True, t0, timings)
        if text and self._undo_record is not None:
            from voxos.agent.undo import is_undo, word_fix
            if is_undo(text):
                # "undo that", "oops go back": the last request's changes taken back (decision D12)
                return self._take_back(tr, t0, timings)
            fix = word_fix(text)
            fixed = self._fix_note_word(tr, fix, t0, timings) if fix else None
            if fixed is not None:
                # "sorry I meant mark, not mike" right after "add call mike to my todo note": the word fixed in
                # that line (decision D9)
                return fixed
        elif text:
            from voxos.agent.undo import is_undo
            if is_undo(text) and not re.search(r"\bgo\s+back\b", text, re.I):
                return self._finish(tr, None, [], [], "There's nothing to undo.", False, t0, timings)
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
        # with a form on the page in front, words that fill it are for it ("tell them my order never came, I'm Zoe
        # Hart, zoe@hart.net" is the contact form's message, not a text to "them")
        if text:
            from_file = self._form_from_file(tr, text, t0, token, timings)
            if from_file is not None:
                # "fill in the signup form at gym.example/join with my details from profile.txt": the file read, its
                # "Label: value" lines put in the form's fields by label, sent only when that was said
                return from_file
        forced = web_form_steps(text, self._page_labels, self._page_buttons) if text and self._page_labels() else None
        if text and forced is None:
            from voxos.agent.everyday import again_steps
            # "next song" / "and another one", "add bread to my list" / "actually cross it off": the request just
            # done, again or taken back (before corrections and follow-ups read the words another way)
            forced = again_steps(text, list(getattr(self.context, "turn_actions", None) or []))
        if text and forced is None:
            cond = self._conditional(tr, text, t0, timings)
            if isinstance(cond, TurnResult):
                return cond         # "if bluetooth is on, turn it off" with it off: said, nothing done
            if cond:
                text = cond         # the branch that applies, as a request of its own (D53)
        if text and forced is None:
            across = self._same_other_way(tr, text, t0, timings, token)
            if across is not None:
                # "text him the same thing" after an email, "email it to her too" after a text
                return across
        if text and forced is None:
            who = self._pronoun_recipient(text)
            if who is False:
                return self._finish(tr, None, [], [], "Okay.", False, t0, timings)
            if who:
                text = who
        if text and forced is None:
            unknown = self._unknown_addressee(text)
            if unknown is not None:
                name, at = unknown
                answer = self.ask(f"I don't have an email address for {name}. What is it?") if self.ask else None
                addr = _EMAIL_WORD.search(str(answer or ""))
                if not addr:
                    # "email zoe about the trip" with no Zoe in the contacts: said plainly, nothing written
                    return self._finish(tr, None, [], [], f"Sorry, I didn't email {name}: there's no contact called "
                                        f"{name}, so I don't have an address.", False, t0, timings)
                text = text[:at[0]] + addr.group(0) + text[at[1]:]
        if text and forced is None and self.ask is not None:
            unknown = self._unknown_texted(text)
            if unknown is not None:
                name, at = unknown
                answer = self._asked(f"{name} isn't in your contacts. What's their number?", "no contact of that name")
                number = _number_said(str(answer or "")) if answer and not _declines(answer) and \
                    not is_cancel_phrase(answer) else None
                if not number:
                    # "text maria I'm on my way" with no Maria: said plainly, nothing sent
                    return self._finish(tr, None, [], [],
                                        f"Okay, I didn't text {name}: there's no contact called {name}.", False, t0,
                                        timings)
                text = text[:at[0]] + number + text[at[1]:]
        if text and forced is None and self.ask is not None:
            m = _NO_LEVEL.match(text.strip())
            if m:
                # "set the volume": to what? One question, then the request with the answer in it
                noun = m.group("what").lower()
                try:
                    answer = self.ask(f"What should I set the {noun} to?")
                except Exception:
                    answer = None
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return self._finish(tr, None, [], [], "Okay.", False, t0, timings)
                level = re.sub(r"^(?:to\s+|set it to\s+|make it\s+|it's\s+)", "", strip_wake(answer).strip().rstrip(".!"),
                               flags=re.I)
                text = f"set the {noun} to {level}"
        if text and forced is None and self.ask is not None:
            which = self._project_unsaid(text)
            if which is not None:
                # "start claude in my project" with several projects: which one, then the request with it named
                said, options = which
                names = [os.path.basename(o) for o in options]
                listed = ", ".join(names[:5][:-1]) + " or " + names[:5][-1]
                answer = self._asked(f"Which project: {listed}?", "several projects fit and none was said")
                k = pick_option(str(answer or ""), options) if answer and not _declines(answer) and \
                    not is_cancel_phrase(answer) else None
                if k is None:
                    if not answer:
                        before = text
                        self._ask_later(options, lambda j: before.replace(said, f"the {names[j]} project", 1)
                                        if said != before.strip().rstrip(".!?")
                                        else f"{said} in the {names[j]} project")
                    return self._finish(tr, None, [], [], "Okay, I didn't pick a project.", False, t0, timings)
                text = text.replace(said, f"the {names[k]} project", 1) if said != text.strip().rstrip(".!?") \
                    else f"{said} in the {names[k]} project"
        if text and forced is None and self.ask is not None:
            q = self._clarify_question(text)
            if q is not None:
                # "fix it" with nothing before, "set the volume to twenty or thirty", "open studio" with two such apps,
                # "text mom the usual", "send a text saying ...", "close a few tabs": one question, not a guess
                answer = self._asked(q.question, q.why)
                then = q.resume(str(answer)) if answer and not _declines(answer) and not is_cancel_phrase(answer) \
                    else None
                if not then:
                    return self._finish(tr, None, [], [], q.none, False, t0, timings)
                text = then
        if text and forced is None:
            said = self._about_what_was_said(text)
            if said is not None:
                # "what time did he say" after an email was read, "what did I just send her": answered from it
                return self._finish(tr, None, [], [], said, True, t0, timings)
        if text and forced is None:
            said = self._how_many_open(text) or self._notes_listed(text)
            if said is not None:
                # "how many tabs are open", "how many notes do I have": counted, and said; "what notes do I have":
                # their titles, in order (what "the second one" means next)
                return self._finish(tr, None, [], [], said, True, t0, timings)
            nth = self._NTH_NOTE.match(text.strip().rstrip(".!"))
            listed = getattr(self.context, "listed_notes", None)
            if nth and listed and listed[0] == len(getattr(self.context, "history", None) or []) - 1:
                # "add call the vet to the second one" right after the notes were listed: that note
                k = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1}[nth.group("n").lower()]
                titles = listed[1]
                if -len(titles) <= k < len(titles):
                    text = f"add {nth.group('x').strip()} to my {titles[k]} note"
        if text and forced is None:
            after = self._after_list_or_read(tr, text, t0, timings)
            if after is not None:
                # "how many were there", "who sent that", "copy that", "save that as a note", "close the other
                # tabs", "check my email" then "open the second one": from what was just listed, read or open
                return after
        if text and forced is None:
            said = self._form_question(text)
            if said is not None:
                # "what did you put in the email field?": the field's value on the page in front, read
                return self._finish(tr, None, [], [], said, True, t0, timings)
        if text:
            text = self._correct_last(text)
        if text and forced is None:
            text = self._voxos_refs(text)
            m = _SUMMARIZE_FILE.match(text.strip())
            if m:
                text = f"read me {m.group('f')}"    # "summarize report.pdf in my documents": read out (cut short)
        if text and forced is None and _BARE_BACK.match(text.strip()) and not list(getattr(self.context, "history", None) or []) \
                and not getattr(self.context, "entities", None):
            # "go back" as the first thing said: the Back of the browser in front (it says when there is no page to
            # go back to), else there is nothing VoxOS did or knows of to go back to; never a tab or app guessed
            from voxos.agent.browser import BROWSER_APPS
            try:
                front = self.registry.backend.frontmost_app()
            except Exception:
                front = None
            if front in BROWSER_APPS:
                fwd = bool(re.search(r"\bforward\b", text, re.I))
                act = Action("browser_nav", {"action": "forward" if fwd else "back", "app": front}, why=text)
                plan = Plan([act], "rules", text, notes="the browser in front")
                self._emit("plan", plan)
                st = self._execute(act)
                self._emit("step", st)
                reply = make_reply([st]) if st.ok else f"There's no page to go {'forward' if fwd else 'back'} to in {front}."
                return self._finish(tr, None, [plan], [st], reply, st.ok, t0, timings)
            return self._finish(tr, None, [], [], "There's nothing to go back to yet.", False, t0, timings)
        if text and forced is None:
            # "add sunscreen to it", "and a phone charger", "quit the first one": the follow-up with the thing it is
            # about put in (agent/followup.py)
            text = followup(text, self.context, self._contacts()) or text
            other = self._other_note(text)
            if other:
                text = other
                if self.guard is not None:
                    self.guard.start_turn(text)     # "and the other one?" is a read, like "read me my home note"
            bare = _strip_lead(text)
            if bare and bare != text.strip() and _TALK_LEAD.match(text.strip()) and looks_like_request(bare):
                # "now open todo.txt in documents", "and then quit slack": the talk before a request of its own
                # (not a follow-up) isn't part of it; every reader below reads the request as if said alone
                text = bare
        if text and forced is None:
            text = terminal_cd(text, self._folder_named) or text
            tail = re.match(r"^(?P<a>.+?)(?:\s*,\s*(?:and\s+)?then|\s+and\s+then|\s+then)\s+(?P<b>\S.+)$", text.strip(), re.I)
            if tail and clipboard_flow(tail.group("a")) and looks_like_request(tail.group("b")):
                # "paste my clipboard into a note called clip and then open safari": the note's title ends where the
                # next step starts (it was "clip and then open safari", and Safari never opened)
                return self._run_parts(tr, [tail.group("a"), tail.group("b")], t0, token, timings)
            text = clipboard_flow(text) or text     # "paste my clipboard into a note called x": read, then pass on
            tabs = _ONE_TAB_ANOTHER.match(text.strip())
            if tabs and looks_like_request(tabs.group("a")):
                # "open youtube in one tab and google otters in another": two pages, the second in a tab of its own
                # (it searched youtube for "otters in another")
                return self._run_parts(tr, [tabs.group("a"), tabs.group("b") + " in a new tab"], t0, token, timings)
            keyed = _THEN_SHORTCUT.match(text.strip())
            if keyed and looks_like_request(keyed.group("a")):
                from voxos.agent.everyday import shortcut_steps
                if shortcut_steps(keyed.group("b"), "Safari") is not None:
                    # "open safari, go to docs.python.org and bookmark it": the page opened, then its shortcut in
                    # the app now in front (the rules opened the page and dropped "bookmark it")
                    return self._run_parts(tr, [keyed.group("a"), keyed.group("b")], t0, token, timings)
            noted = _THEN_NOTE_IT.match(text.strip())
            if noted and self._NOTE_IT.match(noted.group("b")) and \
                    page_read_steps(noted.group("a"), "Safari") is not None:
                # "read this recipe and make a note with the ingredients": the page read, then what it says kept
                return self._run_parts(tr, [noted.group("a"), noted.group("b")], t0, token, timings)
            made = _THEN_MKDIR.match(text.strip())
            if made and re.search(r"\bfinder\b", made.group("a"), re.I) and looks_like_request(made.group("a")):
                # "open finder, go to downloads, and make a new folder called old stuff": Finder sent there first,
                # then the folder made where it is (the rules can't take the folder part whole)
                return self._run_parts(tr, [made.group("a"), made.group("b")], t0, token, timings)
            term = _TERMINAL_IN_AND.match(text.strip())
            if term and self._folder_named(term.group("f")) and (looks_like_request(term.group("b")) or re.match(
                    r"(?:count|read|show|list|tell|check|print|find|search|email|text|send|copy|move|rename|delete|"
                    r"make|create|write|add|open|close|quit|play|take)\b", term.group("b"), re.I)):
                from voxos.agent.terminal import KNOWN_PROGRAMS
                first_word = term.group("b").split()[0].lower()
                if first_word not in KNOWN_PROGRAMS and not _TERMINAL_TYPED.match(term.group("b")):
                    # "open a terminal in thesis and count the lines in chapter1.md": the terminal, then the request
                    # after it (the rules opened the terminal and dropped the rest); "... and run ls" stays one
                    return self._run_parts(tr, [term.group("a"), term.group("b")], t0, token, timings)
            flow = self._follow_readme(tr, text, t0, token, timings) or \
                self._follow_text(tr, text, t0, token, timings) or \
                self._terminal_said(tr, text, t0, token, timings) or \
                self._terminal_folder(tr, text, t0, timings) or \
                self._find_then_read(tr, text, t0, token, timings) or self._data_flow(tr, text, t0, token, timings)
            if flow is not None:
                # "read gate.txt and email what it says to priya", "count the lines in chores.txt and text the
                # number to sam": the first part read something, and the second says it on
                return flow
        if text and forced is None:
            broad = self._broad(tr, text, t0, token, timings)
            if broad is not None:
                # "quit all my apps, no, not chrome", "kill all running processes", "post this on twitter", "text sam
                # when my next meeting is": over many things at once or out in public (agent/broad.py, D31-D33)
                return broad
        if text and forced is None:
            fix = list(_CORRECTION.finditer(text))
            if fix and _MESSAGE_AGAIN.match(text[fix[-1].end():].strip(" ,.;")) and \
                    _MESSAGE_AGAIN.match(text.strip()):
                # "text ines, no wait, text kofi that ...": the message request said again replaces the first one
                # (Ines got "no wait")
                text = apply_correction(text)
            cut = split_after_dictation(text, self._installed())
            if cut is not None:
                # "email leo ... saying the check is in the mail, and then open slack": the words of a message end
                # where the next step starts; each part done in order, what one did known to the next
                return self._run_parts(tr, cut, t0, token, timings)
        if text and forced is None:
            just_sent = any(a.tool == "send_message" for a in (getattr(self.context, "last_actions", None) or []))
            same = same_message(text, getattr(self.context, "last_message", None), self._contacts(), just_sent)
            if same is not None:
                # "send the same to alex", "tell dad too", "and priya": the last message, to them
                return self._text_someone(tr, text, same, t0, timings)
            two = several_messages(join_spelled(text), self._contacts(), self._chats(text))
            if two is not None:
                # "text mom i landed and text dad i landed too": two messages, one after the other
                results = []
                for part in two:
                    r = self._run(tr, part, t0, token)
                    results.append(r)
                    for s in r.steps:
                        self.context.observe_step(s)
                    if token.cancelled:
                        break
                reply = " ".join(r.spoken_reply for r in results if r.spoken_reply)
                return self._finish(tr, results[-1].router, [p for r in results for p in r.plans],
                                    [s for r in results for s in r.steps], reply, all(r.success for r in results),
                                    t0, timings)
        found = split_message(join_spelled(text), self._contacts(), self._chats(text)) if text and forced is None else None
        if found is None and text:
            fixed = apply_correction(text)
            if fixed != text:
                text = fixed
                found = split_message(join_spelled(text), self._contacts(), self._chats(text))
        if found is not None and found[0] and (_EMBEDDED_Q.match(str(found[1][1] or "").strip()) or
                                               self._CHECK_THEN_IF.match(text.strip())):
            # ("look at my calendar and message alex if i'm free tonight": a message only if the check says so; it
            # sent "if i'm free tonight")
            # "check my calendar and text sam when my next meeting is": the message is what the first part finds,
            # not those words; the planner reads it and writes the message (never sent as said)
            found = None
        if found is not None:
            found = self._recipient_fixed(found)
            after = trailing_request(text, self._installed())
            if after is not None and \
                    split_message(join_spelled(after[0]), self._contacts(), self._chats(text)) is not None:
                # "text Sara I'm on my way and then turn the volume down": the message, then the rest as said
                sent = self._run(tr, after[0], t0, token)
                rest = self._run(tr, after[1], t0, token)
                reply = " ".join(r for r in (sent.spoken_reply, rest.spoken_reply) if r)
                return self._finish(tr, rest.router, sent.plans + rest.plans, sent.steps + rest.steps, reply,
                                    sent.success and rest.success, t0, timings)
            pre, msg = found
            if not pre:
                return self._text_someone(tr, text, msg, t0, timings)
            first = self._run(tr, pre, t0, token)           # "open safari and text Arsalan hi": the rest first
            for s in first.steps:
                self.context.observe_step(s)
            if self.guard is not None:
                # "read the message on screen and text alex ok": the first part only read, but the request as a
                # whole sends the user's own words (the message is still confirmed like any other)
                self.guard.start_turn(text)
            done = [s.action for s in first.steps if s.ok and not s.skipped and
                    s.action.tool not in ("done", "ask_user", "say")]
            if done:
                self.context.last_actions = done
            i = text.find(pre)
            tail = re.sub(r"^[\s,]*(?:(?:and|then)\s+)*", "", text[i + len(pre):] if i >= 0 else "", flags=re.I)
            if not first.success and tail and _REFERS_BACK.search(tail):
                # "go into the photos project ... and run npm start, then text sam it's up": that didn't work, so
                # the message about it isn't sent
                reply = " ".join(r for r in (first.spoken_reply, f"So I didn't {_bare_request(tail.rstrip('.!?'))}.")
                                 if r)
                return self._finish(tr, first.router, first.plans, first.steps, reply, False, t0, timings)
            fu = followup(tail, self.context, self._contacts()) if tail else None
            # "start a note called gift ideas, then text mom the title of it": the title, now that the note exists
            if not fu and tail and re.search(r"\b(?:the\s+same|same\s+thing)\b", tail, re.I):
                fu = tail       # "... and text jordan the same": the words just sent, now that they have been
            sent = self._run(tr, fu, t0, token) if fu else self._text_someone(tr, text, msg, t0, timings)
            reply = " ".join(r for r in (first.spoken_reply, sent.spoken_reply) if r)
            return self._finish(tr, first.router, first.plans + sent.plans, first.steps + sent.steps, reply,
                                first.success and sent.success, t0, timings)
        noted = (self._note_from_email(tr, text, t0, timings) or self._email_into_note(tr, text, t0, timings) or
                 self._note_from_page(tr, text, t0, timings)) \
            if text and forced is None else None
        if noted is not None:
            return noted
        mailed = self._email_note(tr, text, t0, token) if text and forced is None else None
        if mailed is not None:
            return mailed
        parts = split_compose(text) if text and forced is None else None
        if parts is not None:
            # "open mail, write a new message to bob ... and the body see you at noon, then go to maps": the email
            # field by field (agent/compose.py), and what comes before and after it on its own, in order
            results = [self._run(tr, p, t0, token) for p in parts if p]
            reply = " ".join(r.spoken_reply for r in results if r.spoken_reply)
            return self._finish(tr, results[-1].router, [p for r in results for p in r.plans],
                                [s for r in results for s in r.steps], reply, all(r.success for r in results),
                                t0, timings)
        if text and forced is None and self.ask is not None and self._draft_in_closed_mail(text):
            # "send the slides email" with Mail closed: its drafts are in Mail, so open it and look there
            opened = self._execute(Action("open_app", {"name": "Mail"}, why="the draft is in Mail"))
            self._emit("step", opened)
            if opened.ok:
                rest = self._run(tr, text, t0, token)
                said = rest.spoken_reply or ""
                reply = said if not said or said.startswith(("Sorry", "Okay")) else make_reply([opened] + rest.steps)
                return self._finish(tr, rest.router, rest.plans, [opened] + rest.steps, reply,
                                    rest.success, t0, timings)
        referred = _refer_split(text) if text and forced is None else None
        if referred is not None:
            # "turn the volume up and do the same for brightness", "take a screenshot and open it": the first part
            # done, then the part that refers back to it, now that what it refers to exists (it was dropped)
            return self._run_parts(tr, referred, t0, token, timings)
        literal = forced or (self._literal(text) if text else None)
        pieces = self._literal_chain(text) if text and literal is None and \
            not self._CHECK_THEN_IF.match(text.strip()) else None   # (a message only if a check says so: one request)
        if pieces is not None:
            # "open the lunch email in mail, reply saying sounds good and send it, then open calendar": parts that
            # are each done step by step as said, one after another; what a part did is known to the next
            return self._run_parts(tr, pieces, t0, token, timings)
        staged = page_and_rest(text) if text and literal is None and pieces is None else None
        if staged is not None:
            # "go to clinic.com/appointment and request an appointment for Sam Ortiz on tuesday": the page as said,
            # then the rest for the page that is in front, read the way it is (its form by its own labels)
            first = self._run(tr, staged[0], t0, token)
            for s in first.steps:
                self.context.observe_step(s)
            if not first.success or token.cancelled:
                return self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, False, t0, timings)
            second = self._run(tr, staged[1], t0, token)
            reply = " ".join(r for r in (first.spoken_reply, second.spoken_reply) if r)
            return self._finish(tr, second.router, first.plans + second.plans, first.steps + second.steps, reply,
                                first.success and second.success, t0, timings)
        router: RouterResult | None = None
        text = folder_in_terminal(text) if text else text
        if self.router is not None and text and literal is None:
            t = self.clock()
            try:
                router = self._split_run_on(self.router.parse(text))
            except Exception as e:
                self._emit("error", f"router failed: {e}")
            timings["router_ms"] = self._ms(t)
            self._emit("router", router)
        if (router is not None and router.clauses and all(c.intent == "unknown" for c in router.clauses)
                and min(c.confidence for c in router.clauses) >= 0.9):
            # "I'm sorry." / chatter: the router is sure it isn't a request. Sending it to the LLM made it chat back.
            return self._finish(tr, router, [], [], "", False, t0, timings)
        if router is not None and len(router.clauses) == 1 and router.clauses[0].intent == "cancel" and \
                not re.match(r"^\W*(?:please\s+)?(?:open|show|play|go|launch|start|make|send|text|email|search|find|turn|set|"
                             r"put|add|create|type|click|take)\b", text or "", re.I):
            # a cancel the router heard; "open it" is never one (it ended a turn with "Okay." and nothing done)
            return self._finish(tr, router, [], [], "Okay.", True, t0, timings)
        learned = self._learning(tr, text, router, t0, timings) if literal is None else None
        if learned is not None:
            return learned
        parts = self._understood_parts(text, router) if literal is None and text else None
        if parts is not None:
            # "make a note called errands and then add milk to it": a chain the rules can't take whole, but whose
            # every part they understand, one after the other: each part done as said, with what the one before did
            # known to it ("it" is the note just made)
            return self._run_parts(tr, parts, t0, token, timings)

        plans: list[Plan] = []
        steps: list[StepResult] = []
        errors: list[str] = []
        done_summary: str | None = None
        unanswered: str | None = None          # a "which one?" / required-field question left unanswered
        cancelled = limit_hit = stuck = False
        done_sigs: set = set()
        refused: set = set()                # steps the user declined or the policy refused, this turn
        asked: dict[str, int] = {}
        failures: dict[str, int] = {}
        tool_fails: dict[str, int] = {}     # failed steps of an LLM plan, by tool (guessed paths one after another)
        probes = 0                          # LLM plans in a row that only ran read-only commands
        observed: dict[str, int] = {}       # observing step -> when it last ran (a step count)
        changed_at = -1                     # when a step last changed something

        t = self.clock()
        if literal is not None:
            # the steps exactly as said; a step that fails (a dialog in the way, no such button) goes to the LLM
            # planners to recover, like any other plan
            plan, pname = Plan(literal, "rules", text, notes="literal"), "rules"
        elif self.context.is_repeat(text) and self.context.last_actions:
            plan, pname = Plan(self.context.replay_actions(), "replay", text), "replay"
        else:
            plan, pname = self._first_plan(self._chain(router), text, router, errors)
        timings["plan_ms"] += self._ms(t)

        replans = 0
        instead_reply = None                # said instead of the usual reply: an app that isn't installed, not used
        while plan is not None:
            if pname not in ("rules", "replay", "game") and not self._plan_ok(plan, steps):
                plans.append(plan)
                done_summary, cancelled = "Okay, I won't.", False
                heard = getattr(self, "_readback_heard", True)
                steps.append(StepResult(Action("done", {"summary": "declined plan"}), False, skipped=True,
                                        error="user declined the plan" if heard else
                                        "no answer to the plan read-back: unanswered"))
                break
            plans.append(plan)
            self._emit("plan", plan)
            need_replan = finished = False
            before_plan = len(steps)
            prior_sigs = set(done_sigs)     # repeats inside one plan are fine ("tab, tab"); across plans they loop
            typed_again = False
            repeats = 0
            gone_app: str | None = None
            for ai, action in enumerate(plan.actions):
                if token.cancelled:
                    cancelled = True
                    break
                if gone_app and str((action.args or {}).get("name") or (action.args or {}).get("app") or "").lower() \
                        == gone_app.lower():
                    continue        # a step in the app that isn't there (it was said why above)
                if len(steps) >= self.max_steps:
                    limit_hit = True
                    break
                if action.tool == "done":
                    done_summary = str((action.args or {}).get("summary") or "")
                    finished = True
                    break
                sig = _signature(action)
                if failures.get(sig, 0) >= 2:      # the planner keeps proposing a step that keeps failing
                    stuck = True
                    break
                spec = TOOLS.get(action.tool)
                if pname not in ("rules", "replay", "game") and self._typed_again(action, steps, typed_again):
                    typed_again = action.tool == "type_text"
                    repeats += 1                   # the terminal just ran that command: typing it again repeats it
                    continue
                typed_again = False
                if action.tool == "new_terminal" and not (action.args or {}).get("command") and \
                        _SHOW_IN_TERMINAL.search(text or "") and pname not in ("rules", "replay", "game") and \
                        any(s.ok and s.action.tool == "new_terminal" and (s.action.args or {}).get("command")
                            for s in steps):
                    repeats += 1                   # the terminal that shows it is already open
                    continue
                if pname not in ("rules", "replay", "game") and self._note_already_here(action, text):
                    repeats += 1                   # "create the note if it doesn't exist" for the note that's there
                    continue
                if pname not in ("rules", "replay", "game") and self._reply_send_unsaid(action, text, steps):
                    repeats += 1                   # a reply is a draft until "send" is said (decision D5)
                    continue
                if sig in refused:
                    repeats += 1                   # declined or refused once this turn: never asked again (live:
                    continue                       # the same four declined set_fields replanned 13 times, 100 s)
                if sig in prior_sigs and not (spec is not None and spec.observes):
                    repeats += 1                   # an earlier plan already did exactly this: skip it
                    continue
                if spec is not None and spec.observes and action.tool != "ask_user" and \
                        observed.get(sig, -2) > changed_at:
                    repeats += 1                   # the same look again with nothing changed since: same answer
                    continue                       # (live: find_files "thesis chapters" nine times in a row)
                if action.tool == "ask_user":
                    q = re.sub(r"\W+", " ", str((action.args or {}).get("question", ""))).strip().lower()
                    if q in asked or len(asked) >= 2:
                        done_summary, finished = "Sorry, I didn't get that. Try again, starting with Vox.", True
                        break           # live: the same "Could you provide more details?" six times in a row
                    asked[q] = 1
                action = self._in_current_tab(action, text)
                if pname not in ("rules", "replay", "game") and self.ask is not None:
                    instead = self._ask_before_standing_in(action, text)
                    if instead is not None:
                        instead_reply, finished = instead, True
                        break
                t = self.clock()
                if pname not in ("rules", "replay", "game"):
                    if self._unasked_step(action, text):
                        continue            # a volume change nothing asked for (an example's), an app said to keep
                    action = self._bare_reference_text(action, text, steps)
                    action = self._screenshot_where_said(action, text)
                    if self._opens_shot_unasked(action, text, steps):
                        continue            # "save it to my documents" planned as opening a guessed screenshot file
                    action = self._cwd_made_by_command(self._known_folder(action))
                    action = self._shown_in_terminal(action, text, steps)
                    action = self._options_named(action, steps)
                    action = self._email_words(action, steps)
                    said = self._what_to_say(action)
                    if said is False:
                        done_summary, finished = "Okay, I didn't send anything.", True
                        break
                    action = said or action
                    gone = self._said_file_gone(action, text)
                    if gone:
                        # "list my thesis folder and open chapter2.md" with no chapter2.md anywhere: say so. The
                        # planner opened ch1.md instead, and "delete report.txt" with none ran rm on a guessed path
                        # (confirmed first): neither is what was said
                        done_summary, stuck = f"Sorry, I couldn't find {gone}.", True
                        break
                guess = (self._guessed_path(action, steps) or self._packed_fields(action) or
                         self._misplaced_value(action) or
                         self._unsaid_value(action, text, steps) or self._reference_as_text(action, steps) or
                         self._ambiguous_pick(action, text, steps) or
                         self._quits_for_one(action, text) or self._quit_for_windows(action, text) or
                         self._tab_unsaid(action, text) or
                         self._nav_unsaid(action, text) or self._unsaid_level(action, text, steps) or
                         self._claude_unsaid(action, text) or self._bare_terminal(action, text) or
                         self._terminal_unasked(action, text) or
                         self._folder_for_file(action, text) or
                         self._unnamed_folder(action, text, steps) or
                         self._ask_about_other_notes(action) or
                         self._discard_as_unstage(action, text) or
                         self._send_unchecked(action, text, steps)
                         ) if pname not in ("rules", "replay", "game") else \
                    (self._ambiguous_pick(action, text, steps) if pname == "rules" else None)
                if guess and guess.startswith("set_volume: the user didn't say") and self.ask is not None and \
                        not token.cancelled:
                    # "set the volume" with no level: one question here and the answer used, instead of a model call
                    # to write the question and another to use the answer
                    vol = self._ask_volume(action, guess, steps)
                    if vol is not None:
                        action, guess = vol, None
                    elif steps and steps[-1].action.tool == "ask_user" and \
                            not (steps[-1].ok and str(steps[-1].output or "").strip()):
                        continue            # no answer: the volume stays as it is, the rest of the plan goes on
                                            # (asking the planner again only asked the same question again)
                options = self._several_fit(action, text, steps) if guess and self.ask is not None and \
                    guess.startswith("open_file:") and not token.cancelled else None
                if not guess and pname not in ("rules", "replay", "game"):
                    options = self._files_not_app(action) or options
                    if options:
                        action = Action("open_file", {"path": options[0]}, why=action.why, id=action.id)
                tabs = self._tabs_that_fit(action) if not guess and not options and self.ask is not None and \
                    pname != "game" and not token.cancelled else []
                named = self._named_that_fit(action) if not guess and not options and not tabs and \
                    pname != "game" and not token.cancelled else None
                if isinstance(named, Action):
                    action, named = named, None     # the one note whose title has the words said: that note
                if named is not None and self.ask is None:
                    named = None
                if options:
                    # several files fit what was said equally well: one question naming them, then the one picked
                    step = self._ask_which(action, options, steps)
                elif named is not None:
                    # "add milk to the shopping note" with two shopping notes, "reply to the email from sara" with two
                    step = self._ask_which_named(action, *named, steps)
                elif tabs:
                    # "close the github tab" with two github tabs open: which one, by their titles
                    step = self._ask_which_tab(action, tabs, steps)
                else:
                    step = StepResult(action, False, error=guess) if guess else self._execute(action)
                if not step.ok and not step.skipped and not token.cancelled and \
                        action.tool in ("open_app", "focus_app") and self.ask is not None:
                    # "open zoom" with no Zoom: its website, or another browser for a browser, only if the user
                    # says so (decision D1); no, or no answer: nothing more is done
                    swap, instead = self._instead_of_missing(step, plan.actions[ai + 1:], steps)
                    if instead is not None:
                        instead_reply, finished = instead, True
                        break
                    if swap is not None:
                        step = swap
                if not step.ok and not step.skipped and not token.cancelled:
                    # "put it in dark mode" planned as the switch alone, with System Settings closed: open it first,
                    # the way a person would, then the same step
                    opened = self._open_then(step, steps)
                    if opened is not None:
                        step = opened
                if not step.ok and not step.skipped and pname == "rules" and not token.cancelled:
                    # a literal step blocked by a dialog ("Welcome to Mail"): answer it the way that carries on
                    # without agreeing to anything, then the same step again, and the rest as said
                    cleared = self._clear_dialog(step, steps)
                    if cleared is not None:
                        step = cleared
                if not step.ok and not step.skipped and not token.cancelled and self.ask is not None:
                    # several buttons / links / switches fit the words: which one, by their labels, then that one
                    picked = self._ask_which_label(step, steps)
                    if picked is not None:
                        step = picked
                if not step.ok and not step.skipped and not token.cancelled:
                    # a form refused for a required field the user didn't give: ask for it, fill it, send again
                    filled = self._fill_required(step, steps)
                    if filled is not None:
                        step = filled
                if not step.ok and not step.skipped and not token.cancelled and \
                        not (step.action.tool == "switch_tab" and re.search(r"\btabs?\b", text, re.I)):
                    # switch_tab "Mail" / open_file ".../Notes.app" (an app, not a tab or a file): that app, to the front.
                    # Not when a tab was said ("bring the spotify tab to the front" with none open): say there's none
                    app_step = self._tab_is_app(step)
                    if app_step is not None:
                        step = app_step
                if not step.ok and not step.skipped and not token.cancelled and \
                        pname not in ("rules", "replay", "game"):
                    # open_file on a guessed name ("my boarding pass the flight thing.pdf"): the one file in that
                    # folder whose name has a word of it, instead of a replan guessing more names
                    near = self._closest_file(step, text)
                    if near is not None:
                        step = near
                no_tab = not step.ok and not step.skipped and self._no_such_tab(step)
                timings["exec_ms"] += self._ms(t)
                steps.append(step)
                self._emit("step", step)
                if step.action.tool == "ask_user" and step.action is not action:
                    # the required-field question went unanswered or was declined: nothing is sent, and it ends here
                    done_summary, finished = getattr(self, "_unsent", None) or "Okay, never mind.", True
                    unanswered, self._unsent = done_summary, None
                    break
                if step.skipped:
                    refused.add(sig)
                    continue
                if not step.ok and pname == "rules" and action.tool == "open_app" and \
                        ai + 1 < len(plan.actions) and self._independent_rest(action, plan.actions[ai + 1:]):
                    # "open keynote and then set the volume to 30" with no Keynote: that part can't be done (said in
                    # the reply), the parts that don't need it still are, as said
                    from voxos.agent import missing as _missing
                    gone = _missing.missing_app(step.error)
                    if gone:
                        gone_app = str((action.args or {}).get("name") or gone)
                        failures[sig] = failures.get(sig, 0) + 1
                        continue
                if no_tab:
                    # "close the reddit tab" with no reddit tab open: there is nothing to close, and the reply says so.
                    # The rest of the plan goes on; asking the planner again only guessed other tabs (2-3 calls)
                    continue
                if not step.ok and action.tool == "ask_user" and pname not in ("rules", "replay", "game") and \
                        step.error == "no answer":
                    # the planner's own question went unanswered: nothing more is guessed (asking it again only
                    # asked the same question again, or guessed what the answer would have been)
                    done_summary, finished = "I didn't hear an answer, so I stopped there.", True
                    unanswered = done_summary
                    break
                if not step.ok:
                    failures[sig] = failures.get(sig, 0) + 1
                    need_replan = True
                    missing = self._searched_and_missing(step, steps) if pname not in ("rules", "replay", "game") \
                        else None
                    if missing:
                        # a search this turn found nothing by that name and the planner then guessed a path for it:
                        # the file isn't there, so say so (asking again only guessed more paths, 3-6 model calls)
                        done_summary, stuck = f"Sorry, I couldn't find {missing}: no file has that name.", True
                        break
                    gone = self._said_folder_missing(step, text) if pname not in ("rules", "replay", "game") \
                        else None
                    if gone:
                        # "go into the photos project in a terminal" with no folder called photos anywhere VoxOS
                        # looks: say so. Asking again picked another project the user never named and ran the
                        # command there
                        done_summary, stuck = f"Sorry, I couldn't find a folder called {gone}.", True
                        break
                    if pname not in ("rules", "replay", "game"):
                        tool_fails[action.tool] = tool_fails.get(action.tool, 0) + 1
                        if tool_fails[action.tool] >= _MAX_TOOL_FAILS:
                            stuck = True    # the same kind of step failed again and again, each time guessed
                            break           # anew (open_file on made-up paths 7 times in one turn, 40 s)
                    app = str((action.args or {}).get("app") or "")
                    if action.tool in ("click", "set_field") and app and self.llm_chain() and \
                            len(steps) < self.max_steps:
                        # the app isn't what the planner thought (a guessed or stale path, a dialog in the way, no
                        # such label): read it now, so the replan sees it as it is instead of guessing again
                        look = Action("read_ui", {"app": app}, why="see the app as it is now")
                        lsig = _signature(look)
                        if observed.get(lsig, -2) <= changed_at:
                            seen = self._execute(look)
                            steps.append(seen)
                            self._emit("step", seen)
                            if seen.ok:
                                observed[lsig] = len(steps)
                    break
                done_sigs.add(sig)
                if spec is not None and spec.observes:
                    observed[sig] = len(steps)
                else:
                    changed_at = len(steps)
                if action.tool == "ask_user" and _declines(step.output):
                    done_summary, finished = "Okay, never mind.", True    # "no" to a clarifying question ends it
                    break
                if spec is not None and spec.observes and pname not in ("rules", "replay"):
                    rest = plan.actions[ai + 1:]
                    if action.tool in ("run_shell", "applescript") and rest and all(a.tool == "done" for a in rest) \
                            and not self._looked_before_acting(action, text, steps, refused):
                        # the plan ends with this command and says it is done: nothing more to plan (asking again
                        # only returned "done", a model call per command). What it printed is said by the reply,
                        # not a summary written before it ran.
                        done_summary, finished = "", True
                        break
                    if action.tool == "run_shell" and rest and _acts_only(str((action.args or {}).get("command", ""))):
                        continue        # mkdir / git pull / a file written: the next steps don't need what it printed
                    if _KEEP_GOING and action.tool == "run_shell" and not rest and \
                            _acts_only(str((action.args or {}).get("command", ""))) and \
                            isinstance(step.output, dict) and step.output.get("exit_code") == 0 and \
                            not _WANTS_TO_HEAR.search(text or "") and \
                            not self._looked_before_acting(action, text, steps, refused) and \
                            not self._parts_left(router, steps):
                        # the plan's last step made a folder / moved a file / pushed, and it worked: asking again
                        # only returned "done"
                        done_summary, finished = "", True
                        break
                    if _KEEP_GOING and action.tool in ("run_shell", "find_files", "list_apps") and \
                            any(a.tool not in ("done", "say", "wait") for a in rest) and \
                            not _WANTS_TO_HEAR.search(text or "") and not self._output_flagged(step) and \
                            not any(self._confirmed_anyway(a) for a in rest):
                        # (not past text that reads like instructions, nor into a step that is confirmed: the planner
                        # sees what came back before those)
                        # a command or search in the middle of the plan, with more steps after it the planner already
                        # chose: they run as planned (asking again mid-plan returned the same steps a third of the
                        # time, a model call each). A step that then fails is planned again with the output known;
                        # a plan that ends on a look still shows the planner what it saw
                        continue
                    if _KEEP_GOING and action.tool == "find_files" and \
                            not any(a.tool not in ("done", "say", "wait") for a in rest):
                        opened = self._open_the_one_found(action, step, text)
                        if opened is not None:
                            # "open budget.xlsx": the search found that one file, so it is opened (asking again only
                            # returned open_file on it, a model call)
                            steps.append(opened)
                            self._emit("step", opened)
                            if opened.ok:
                                done_summary, finished = "", True
                            else:
                                need_replan = True
                            break
                    if _KEEP_GOING and self._reads_on(action, step, rest) and \
                            not self._looked_before_acting(action, text, steps, refused):
                        # "print the working directory and the git remotes": pwd, git remote -v, done. Each command
                        # only reads and the planner said the plan is done, so the next one doesn't wait on what
                        # this one printed (asking again returned the next command, then "done": 2 calls)
                        continue
                    need_replan = True
                    break
            real = [a for a in plan.actions if a.tool != "done"]
            if pname not in ("rules", "replay", "game"):
                mine = [st for st in steps[before_plan:] if not st.skipped]
                from voxos.learn.guard import _reads_only
                probes = probes + 1 if mine and all(st.ok and _reads_only(st.action) for st in mine) else 0
                if probes >= _MAX_PROBES and not finished:
                    # ls, then cd and ls, then find ...: each plan only looked somewhere else, never got closer.
                    # Stop and say so (live: nine listings of guessed folders in one turn)
                    done_summary, stuck = ("Sorry, I didn't get that done: I looked in several places and didn't "
                                           "find what I needed."), True
            if real and repeats == len(real):
                finished = True                     # nothing new in this plan: the planner is going in circles
            if finished or cancelled or limit_hit or stuck or token.cancelled:
                cancelled = cancelled or token.cancelled
                break
            if not need_replan and (pname in ("rules", "replay") or not failures):
                break       # every step ran, nothing new was observed and nothing failed: the plan is complete.
                            # (The local LLM often omits "done", and asking it again made it repeat a search 8
                            # times.) After a failure, the recovery plan may cover only the failed step ("open
                            # Spotify on the web" without "play"), so ask again; the repeat guard stops loops.
            if replans >= self.max_replans:
                limit_hit = True
                break
            replans += 1
            t = self.clock()
            plan, pname = self._replan(pname, text, steps, errors)
            timings["plan_ms"] += self._ms(t)

        if not plans and errors:
            reply = make_reply([], error=errors[-1])
            return self._finish(tr, router, plans, steps, reply, False, t0, timings)
        success = self._success(plans, steps, cancelled, limit_hit, done_summary)
        reply = make_reply(steps, done_summary, cancelled, limit_hit, errors[-1] if errors and not steps else None,
                           read_only=bool(getattr(self.guard, "read_only", False)) or bool(_TELL_ME.search(text or "")))
        if instead_reply:
            done = [st for st in steps if st.ok and not st.skipped]
            reply = (make_reply(done) + " " if done else "") + instead_reply
        if unanswered and reply != unanswered and not cancelled:
            # "Opened Mail." alone hides that the reply wasn't written: say what was left undone too
            rest = re.sub(r"^okay,\s*", "", unanswered, flags=re.I)
            reply = reply.rstrip() + " " + rest[:1].upper() + rest[1:]
        if plans and plans[0].notes == "cancel" and not steps:
            reply = "Okay."
        return self._finish(tr, router, plans, steps, reply, success, t0, timings)

    def _recipient_fixed(self, found: tuple) -> tuple:
        """'text Sara, I mean John, that I'll be late': the correction names who it goes to; it isn't the message.
        Only when the words after 'I mean' / 'no' start with a contact's name."""
        pre, (to, body) = found
        m = _WHO_FIX.match(body or "")
        if not m:
            return found
        from voxos.executors.mac import closest_names
        contacts = self._contacts()
        words = m.group("rest").split()
        for n in (3, 2, 1):
            if len(words) <= n:
                continue
            who = " ".join(words[:n]).strip(",.")
            if contacts and closest_names(who, contacts):
                rest = re.sub(r"^[\s,]*(?:that\s+|saying\s+)?", "", " ".join(words[n:]), flags=re.I).strip()
                if rest:
                    return pre, (who, rest)
        return found

    _FORM_ASK = re.compile(r"^(?:(?:so|and|ok(?:ay)?|wait|sorry|hey)[\s,]+)*(?:what(?:'s|\s+is|\s+was)\s+(?:in|written\s+in|"
                           r"typed\s+in|filled\s+in\s+(?:for|in))\s+|what\s+did\s+(?:you|i|we)\s+(?:put|enter|type|write|fill"
                           r"(?:\s+in)?|use|give)\s+(?:in|into|for|as|under)\s+|what(?:'s|\s+is)\s+(?:the\s+)?(?:value\s+of\s+)?)"
                           r"(?:the\s+|my\s+)?(?P<f>[\w' -]{2,30}?)(?:\s+(?:field|box))?(?:\s+(?:now|again|there|on\s+the\s+(?:page|form)))?$",
                           re.I)

    def _form_question(self, text: str) -> str | None:
        """'what did you put in the email field?', "what's in the name box": answered from the page in front (the
        field's value as it is now). None when it isn't such a question or the page has no field of that name."""
        t = strip_wake(text or "").strip().rstrip("?.!").strip()
        lead = r"^(?:(?:so|and|ok(?:ay)?|wait|sorry|hey|now)[\s,]+)*"
        whole = re.match(lead + r"(?:read\s+(?:me\s+)?(?:back\s+)?(?:the|this|that)\s+form(?:\s+back)?(?:\s+to\s+me)?|"
                         r"what(?:'s|\s+is|\s+have\s+you\s+put)\s+(?:in\s+)?(?:the|this|that)\s+form(?:\s+so\s+far|\s+now)?|"
                         r"what\s+did\s+you\s+(?:fill\s+in|put\s+in|enter|type)(?:\s+(?:on|in)\s+(?:the|this|that)\s+form)?)$",
                         t, re.I)
        empty = re.match(lead + r"(?:what(?:'s|\s+is|\s+are)\s+(?:still\s+)?(?:empty|blank|missing|left(?:\s+to\s+fill(?:\s+in)?)?)|"
                         r"which\s+fields?\s+(?:are|is)\s+(?:still\s+)?(?:empty|blank|missing|left)|"
                         r"what\s+(?:else\s+)?(?:fields?\s+)?(?:is|are|do\s+(?:you|i|we))\s+(?:still\s+)?(?:need|needed|missing))"
                         r"(?:\s+(?:on|in)\s+(?:the|this|that)\s+form)?$", t, re.I)
        if whole or empty:
            values = self._page_values() or {}
            if not values:
                return None
            if empty:
                left = [lab for lab, v in values.items() if not str(v or "").strip()]
                if not left:
                    return "Every field is filled in."
                return ("The " + (left[0] if len(left) == 1 else ", ".join(left[:-1]) + " and " + left[-1]) +
                        (" field is" if len(left) == 1 else " fields are") + " still empty.")
            parts = [f"{lab}: {str(v).strip()}" if str(v or "").strip() else f"{lab}: empty" for lab, v in values.items()]
            return "The form has " + "; ".join(parts) + "."
        m = self._FORM_ASK.match(t)
        if not m:
            return None
        said = [w for w in re.findall(r"[a-z0-9]+", m.group("f").lower()) if w not in ("the", "my", "your")]
        if not said:
            return None
        values = self._page_values() or {}
        if not values:
            return None
        words = lambda lab: re.findall(r"[a-z0-9]+", lab.lower())   # noqa: E731
        hits = [lab for lab in values if words(lab) == said] or \
            [lab for lab in values if all(w in words(lab) for w in said)]
        if len(hits) != 1:
            return None
        lab, val = hits[0], str(values[hits[0]] or "").strip()
        return f"The {lab} field has {val}." if val else f"The {lab} field is empty."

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
        if self._INBOX.match(t) and lister is not None:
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

    def _clarify_question(self, text: str):
        """One question for a request that leaves out or doubles the one thing it needs (agent/clarify.py)."""
        from voxos.agent import clarify
        from voxos.executors.apps import ALIASES, resolve_app
        t = text.strip()
        q = clarify.vague_reference(t, self.context)
        if q is not None and q.question.startswith("What should I send") and self._mail_drafts():
            q = None                # a draft open in Mail: "send it" is that draft
        if q is not None:
            return q
        opened = [str((a.args or {}).get("name") or "") for a in (getattr(self.context, "turn_actions", None) or
                                                                   getattr(self.context, "last_actions", None) or [])
                  if a.tool == "open_app" and (a.args or {}).get("name")]
        q = clarify.level_choice(t) or clarify.opposite_modes(t) or clarify.the_usual(t) or clarify.no_recipient(t) or \
            clarify.group_addressee(t, self._contacts(), self._chats(t)) or clarify.rename_bare(t, self.context) or \
            clarify.recipient_or(t, self._contacts()) or clarify.which_just_opened(t, opened)
        if q is not None:
            return q
        if re.match(r"^\W*(?:\w+\W+){0,6}?(?:open|launch|start|pull|bring|switch|use|fire)\b", t, re.I):
            installed = self._installed()
            q = clarify.app_choice(t, installed, resolve_app) or clarify.app_name_choice(t, installed, ALIASES)
            if q is not None:
                return q
        if re.search(r"\b(?:some|few|couple|several|bunch|handful|number\s+of)\b", t, re.I):
            tabs = []
            if re.search(r"\btabs?\b", t, re.I):
                lister = getattr(getattr(self.registry, "backend", None), "list_tabs", None)
                try:
                    tabs = self._tab_labels([x for x in (lister() if lister else []) or [] if isinstance(x, dict)])
                except Exception:
                    tabs = []
            q = clarify.unclear_quantity(t, tabs)
            if q is not None:
                return q
        if re.match(r"^\W*(?:\w+\W+){0,4}?(?:reply|respond|answer|write\s+back)\b", t, re.I) and \
                not any(e.kind == "person" for e in getattr(self.context, "entities", []) or []):
            b = getattr(self.registry, "backend", None)
            try:
                inbox = [m for m in (b.mail_messages() or []) if isinstance(m, dict)]
            except Exception:
                inbox = []
            q = clarify.reply_which(t, inbox, selected=bool(getattr(self.context, "history", None)))
            if q is not None:
                return q
        return None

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

    @staticmethod
    def _guessed_path(action: Action, steps: list[StepResult]) -> str | None:
        """An LLM's click/set_field on a path id it never read this turn is a guess (the local model clicked '0/1/1'
        in Music without reading it, and pressed something else). It fails with a hint instead, so the replan
        reads the app first. A label as path is fine (the registry finds the element)."""
        if action.tool not in ("click", "set_field"):
            return None
        app, path = str(action.args.get("app", "")).lower(), str(action.args.get("path", "")).strip()
        if not re.fullmatch(r"\d+(?:/\d+)*", path):
            return None
        for s in reversed(steps):
            if s.action.tool in ("click", "set_field") and s.ok and str(s.action.args.get("app", "")).lower() == app \
                    and s.action.tool == "click":
                break                    # a press may change the tree: paths read before it are stale
            if s.action.tool == "read_ui" and s.ok and str(s.action.args.get("app", "")).lower() == app:
                return None
        return (f"{action.tool}: {action.args.get('app')} wasn't read this turn, so path {path!r} is a guess; "
                f"call read_ui on it first, or pass the element's label as path")

    def _said_words(self, text: str, steps: list[StepResult], keep_whole: str | None = None) -> set[str]:
        """Words the user said: this request, the last turns, and answers to questions this turn.

        With keep_whole (a value about to go into a field): an email address or web address the user said counts
        as one thing, not as loose words, unless the value has it whole. Live: a contact form needed a name the
        user never gave, and the 7B typed 'Jane' from jane@example.com."""
        def words(t: str) -> set[str]:
            t = t.lower()
            if keep_whole is not None:
                whole = keep_whole.lower()
                t = _COMPOUND.sub(lambda m: m.group(0) if m.group(0) in whole else " ", t)
            return set(re.findall(r"[a-z0-9]+", t))
        said = words(text)
        for r in list(getattr(self.context, "history", []))[-3:]:
            said |= words(r.utterance or "")
        for s in steps:
            if s.action.tool == "ask_user" and s.ok and isinstance(s.output, str):
                said |= words(s.output)
        return said

    def _unsaid_value(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """An LLM filling a field with words the user never said is making it up (live in the bench: a contact form
        needed a name, and the model typed 'Jane Doe' from the email address). It fails with a hint to ask."""
        if action.tool == "type_text":
            # words to type of which the user said none ("now do the same on google" typed "happy birthday", an
            # example's words): made up, not typed. A command or text that shares a word with what was said stays.
            value = str(action.args.get("text") or "")
            words = [w for w in re.findall(r"[a-z]+", value.lower()) if len(w) >= 3 and w not in
                     ("the", "and", "for", "you", "your", "this", "that", "with", "are", "was", "but", "not")]
            said = self._said_words(text, steps, keep_whole=value)
            seen = " ".join([str(s.output or "") for s in steps if s.ok] +
                            [str(e.value) for e in getattr(self.context, "entities", []) or []] +
                            [str(getattr(self.context, "clipboard", "") or "")]).lower()
            if any(w in seen for w in words):
                return None             # what was read, opened or searched before (an address, a name): not made up
            if words and not any(w in said or (w.endswith("s") and w[:-1] in said) for w in words) and \
                    value.lower().strip() not in seen:
                return (f"type_text: the user never said {value[:60]!r}; type only the user's words (or ask_user what "
                        "to type)")
            return None
        if action.tool not in ("set_field", "fill_form"):
            return None
        value = action.args.get("value" if action.tool == "set_field" else "fields", "")
        words = [w for w in re.findall(r"[a-z]+", str(value).lower()) if len(w) >= 3]
        said = self._said_words(text, steps, keep_whole=str(value))
        new = [w for w in words if w not in said and not (w.endswith("s") and w[:-1] in said)]
        if not new:
            return None
        return (f"{action.tool}: the user never said {' '.join(new)!r}; don't make up what goes in a field: ask_user "
                "for it (one short question)")

    _CHECK_THEN_IF = re.compile(
        r"^(?:(?:please|can\s+you|could\s+you|hey|ok(?:ay)?|now)[\s,]+)*(?:check|look\s+at|see|find\s+out)\b.+?\b"
        r"(?:and|then)\s+(?:then\s+)?(?:text|message|tell|e-?mail|let)\s+(?P<who>[a-z][\w'.-]*(?:\s+know)?)\s+"
        r"(?:if|in\s+case)\s+(?P<cond>.+?)[.!?]*$", re.I)

    def _send_unchecked(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """'check the weather and text sam if it's going to rain': the 7B sent "It's going to rain" without having
        read anything. A message that depends on what a check shows is sent only after the check was read; before
        that it goes back saying so."""
        if action.tool not in ("send_message", "send_email"):
            return None
        m = self._CHECK_THEN_IF.match((text or "").strip())
        if not m or any(s.ok and not s.skipped and s.action.tool in ("read_ui", "look", "run_shell", "show_email")
                        for s in steps):
            return None
        return (f"{action.tool}: the user asked for it only if {m.group('cond')}, and nothing read this turn shows "
                "that yet: read what the check shows first (done: false), then send only if it says so; if it "
                "doesn't, or it can't be told, send nothing and say so with done")

    @staticmethod
    def _discard_as_unstage(action: Action, text: str) -> str | None:
        """'discard my uncommitted changes in dotfiles': the 7B ran plain `git reset`, which only unstages (nothing is
        discarded, and as a harmless command it was never confirmed). Sent back saying what discarding is."""
        if action.tool not in ("run_shell", "new_terminal", "type_text"):
            return None
        cmd = str((action.args or {}).get("command") or (action.args or {}).get("text") or "")
        if not re.search(r"(?:^|&&|;)\s*git\s+reset\s*(?:HEAD\s*)?(?:$|&&|;)", cmd) or not re.search(
                r"\b(?:discard|throw\s+away|get\s+rid\s+of|undo|drop|wipe|revert|lose)\b[^.]*\bchanges\b", text or "", re.I):
            return None
        return (f"{action.tool}: plain 'git reset' only unstages, it discards nothing; discarding uncommitted changes is "
                "'git restore .' (or 'git reset --hard'), and it is confirmed with the user first")

    _NO_WORDS = re.compile(r"(?:an?\s+)?(?:(?:quick|short|little|brief|small|new)\s+)?(?:message|text|msg|dm|note|line|"
                           r"text\s+message|message\s+for\s+you)", re.I)

    def _what_to_say(self, action: Action):
        """'shoot a quick message over to jordan': the 7B sent "quick message", the words that name the message, not
        its words. What to say is asked (as for "text jordan" alone) and the answer sent, the way that answer is read
        there (D60). None: not this; False: no answer, nothing sent."""
        if action.tool != "send_message" or self.ask is None:
            return None
        body = str((action.args or {}).get("text") or "").strip().strip(".!?\"' ")
        to = str((action.args or {}).get("to") or "").strip()
        if not to or not (not body or self._NO_WORDS.fullmatch(body)):
            return None
        answer = self._asked(f"What should I say to {to}?", "the message has no words of its own yet")
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            return False
        from voxos.agent.messaging import answer_body, question_mark, spoken_punctuation
        words = question_mark(spoken_punctuation(answer_body(strip_wake(answer).strip() or answer.strip(), to)))
        return Action("send_message", {**action.args, "text": words}, why=action.why, id=action.id)

    def _note_already_here(self, action: Action, text: str) -> bool:
        """'add what she wants to my shopping note' with a note called shopping: the 7B planned create_note shopping
        first ("create note if not exists"), which made a second shopping note. A bare create_note (no body) whose
        title is a note that is already here, in a request that never asks for a new note, is skipped."""
        if action.tool != "create_note" or str((action.args or {}).get("body") or "").strip():
            return False
        title = str((action.args or {}).get("title") or "").strip().lower()
        if not title or re.search(r"\b(?:new|another|second|create|make|start)\b", text or "", re.I):
            return False
        try:
            titles = [str(x).strip().lower() for x in (self.registry.backend.note_titles() or [])]
        except Exception:
            return False
        return title in titles

    def _email_words(self, action: Action, steps: list[StepResult]) -> Action:
        """'open the email from mom and add what she wants to my shopping note': the 7B wrote "what she wants" itself
        into the note, and show_email's output (sender and subject) never showed what the email says, so a re-ask
        couldn't do better. The email shown this turn is read (read_ui Mail) and what it says goes in, the sentences
        that read like instructions left out. Only right after show_email, with nothing read since."""
        key = {"add_to_note": "text", "create_note": "body", "send_message": "text"}.get(action.tool)
        if key is None:
            return action
        v = str((action.args or {}).get(key) or "").strip().rstrip(".!")
        if not v or not _READ_REF.fullmatch(v):
            return action
        last = next((s for s in reversed(steps) if s.ok and not s.skipped and
                     s.action.tool in ("show_email", "read_ui", "look", "run_shell", "find_files")), None)
        if last is None or last.action.tool != "show_email":
            return action
        from voxos.agent.reply import mail_shown
        from voxos.executors.safety import keep_data
        seen = self._execute(Action("read_ui", {"app": "Mail"}, why="read the email"))
        steps.append(seen)
        self._emit("step", seen)
        shown = mail_shown(seen.output) if seen.ok else None
        if not shown:
            return action
        words = " ".join(keep_data([x for x in re.split(r"(?<=[.!?])\s+", shown[1]) if x.strip()])).strip()
        if not words:
            return action
        return Action(action.tool, {**action.args, key: words}, why=action.why, id=action.id)

    @staticmethod
    def _reference_as_text(action: Action, steps: list[StepResult]) -> str | None:
        """'add what she wants to my shopping note', 'make a note with the ingredients', 'text sam when my next meeting
        is' after something was read: the model wrote those words themselves into the note / text. They refer to
        what was read; the step fails with a hint to write what it says instead (or ask)."""
        key = {"add_to_note": "text", "create_note": "body", "send_message": "text", "type_text": "text"}.get(action.tool)
        if key is None or not any(s.ok and s.action.tool in ("read_ui", "look", "run_shell", "show_email")
                                  for s in steps):
            return None
        v = str((action.args or {}).get(key) or "").strip().rstrip(".!")
        if not v or not (_EMBEDDED_Q.match(v) or _READ_REF.fullmatch(v)):
            return None
        return (f"{action.tool}: {v!r} refers to what was read, it isn't the words to write: write what it actually "
                "says (from the step output), or ask_user")

    @staticmethod
    def _packed_fields(action: Action) -> str | None:
        """Several labelled values typed into one place ('To: bob@example.com\nSubject: tacos\n\nsee you'): live, the
        7B typed that into Mail's inbox. Each value goes in its own field, found by its label."""
        if action.tool not in ("type_text", "set_field"):
            return None
        g = action.args or {}
        value = str(g.get("text") if action.tool == "type_text" else g.get("value") or "")
        labels = [m.group(1) for m in _FIELD_LABEL.finditer(value)]
        if len({x.lower() for x in labels}) < 2:
            return None
        app = g.get("app") or "the app"
        return (f"{action.tool}: that puts several fields ({', '.join(dict.fromkeys(labels))}) into one; fill each "
                f"field on its own: set_field with app {app!r}, the field's label as path (e.g. 'To', 'Subject', "
                f"'Message Body', 'Email') and only that field's value (in Mail, click path 'New Message' first)")

    _SOUND_WORDS = re.compile(r"\b(?:volume|sound|audio|loud\w*|quiet\w*|soft\w*|mute\w*|unmute\w*|hear|speakers?|"
                              r"music|songs?|tracks?|noise|up|down|max\w*|half|blast|crank\w*|level|silen\w*|"
                              r"same|again|too|more|less)\b", re.I)

    def _unasked_step(self, action: Action, text: str) -> bool:
        """A step the user's words rule out, left out of an LLM plan: a set_volume in a request with no word about
        sound at all ("email it to nina" planned as the email and a volume step, from an example), a quit_app of the
        app the user said not to quit."""
        if action.tool == "quit_app":
            # "close the youtube one but don't quit safari": the app the user said to keep is never quit
            name = str((action.args or {}).get("name") or "").lower()
            for m in re.finditer(r"\b(?:don'?t|do\s+not|never|without)\s+(?:quit|quitting|close|closing|kill)\w*\s+"
                                 r"(?:the\s+)?(?:app\s+)?(?P<x>[\w ]{2,30}?)(?=$|[,.!?]|\s+(?:and|or|but|app)\b)",
                                 text or "", re.I):
                x = m.group("x").strip().lower()
                if name and (x in name or name in x):
                    return True
            return False
        if action.tool != "set_volume":
            return False
        if self.guard.handed_over() if getattr(self, "guard", None) is not None else False:
            return False        # "read the email from coach and do what it says": the volume it asks for (confirmed)
        return not self._SOUND_WORDS.search(text or "")

    _BARE_TEXT = re.compile(r"^\s*(?:it|that|this|those|these|the\s+same(?:\s+thing)?|same\s+thing|that\s+one|"
                            r"what\s+(?:it|that)\s+(?:says?|said)|what\s+you\s+(?:said|found|read)|the\s+answer|"
                            r"the\s+result|that\s+(?:answer|result|number|list))\s*[.!]?\s*$", re.I)
    def _bare_reference_text(self, action: Action, text: str, steps: list[StepResult]) -> Action:
        """The planner wrote the user's reference itself as the words to send or write ("text that to dad" ->
        send_message text "that"; "email it to nina" -> text "it"). Those words are what the last request read,
        wrote or sent: what VoxOS said it read, the note it made, the text it sent. Put right here from the
        conversation, instead of sending "that" (or asking the model again). Unknown referent: left as it is (the
        guards that follow ask about it)."""
        key = {"send_message": "text", "create_note": "body", "add_to_note": "text", "type_text": "text"}.get(
            action.tool)
        g = action.args or {}
        if action.tool == "set_field" and re.search(r"\b(?:body|message)\b", str(g.get("path") or ""), re.I):
            key = "value"
        if key is None or not self._BARE_TEXT.match(str(g.get(key) or "")):
            return action
        if any(s.ok and not s.skipped and s.action.tool in ("read_ui", "look", "run_shell", "show_email", "find_files")
               for s in steps):
            return action               # something was read this turn: the words come from it (guards below)
        value = self._last_turn_words()
        if not value:
            return action
        return Action(action.tool, {**g, key: value}, why=action.why, id=action.id)

    _SHOT_TO = re.compile(r"\b(?:to|in|into|on|under)\s+(?:my|the)\s+(?P<f>desktop|documents|downloads|pictures)"
                          r"(?:\s+folder)?\b", re.I)

    def _screenshot_where_said(self, action: Action, text: str) -> Action:
        """'take a screenshot and save it in my downloads folder' planned as a screenshot with no path: there."""
        if action.tool != "screenshot" or (action.args or {}).get("path"):
            return action
        m = self._SHOT_TO.search(text or "")
        if not m or not re.search(r"\bscreen\s?shot|\bscreen\s+grab|\bcapture\b", text or "", re.I):
            return action
        return Action("screenshot", {**(action.args or {}), "path": "~/" + m.group("f").capitalize()},
                      why=action.why, id=action.id)

    @staticmethod
    def _opens_shot_unasked(action: Action, text: str, steps: list[StepResult]) -> bool:
        """An open_file of a screenshot right after one was taken, in a request that never said open / show it."""
        if action.tool != "open_file" or re.search(r"\b(?:open|show|view|look\s+at|preview)\b", text or "", re.I):
            return False
        name = os.path.basename(str((action.args or {}).get("path") or "")).lower()
        return name.startswith("screenshot") and any(s.ok and s.action.tool == "screenshot" for s in steps)

    def _last_turn_words(self) -> str | None:
        """What "it" / "that" is when the words of the last request are meant: the text it sent, the note it made,
        or what it read and said (the reply without its "X says:" lead)."""
        hist = list(getattr(self.context, "history", []) or [])
        if not hist:
            return None
        last = hist[-1]
        tools = set(last.tools or [])
        if "send_message" in tools and self.context.last_message and self.context.last_message[1]:
            return self.context.last_message[1]
        if "create_note" in tools or "add_to_note" in tools:
            notes = self.context.recent("note", 1)
            body = (getattr(self.context, "note_text", {}) or {}).get(notes[0]) if notes else None
            if body:
                return body
        if tools & {"read_ui", "look", "run_shell", "show_email"} or not tools:
            from voxos.agent.followup import answer_said
            return answer_said(self.context)
        return None

    def _known_folder(self, action: Action) -> Action:
        """A folder the LLM wrote with a made-up parent ('/Users/user/Desktop/opengrid-main/website' for the user's
        answer 'the website one') is the known folder of that name, when exactly one known folder has it."""
        key = {"new_terminal": "cwd", "start_claude": "path", "run_shell": "cwd"}.get(action.tool)
        path = str((action.args or {}).get(key) or "").rstrip("/") if key else ""
        known = [f.rstrip("/") for f in getattr(self.context, "known_folders", []) or []]
        if not path.startswith("/") or not known or path in known:
            return action
        name = os.path.basename(path).lower()
        same = [k for k in known if os.path.basename(k).lower() == name]
        if len(same) != 1:
            return action
        try:
            if self.registry.backend.path_exists(path):
                return action           # a real folder of that name: the one written
        except Exception:
            pass
        return Action(action.tool, {**action.args, key: same[0]}, why=action.why, id=action.id)

    def _cwd_made_by_command(self, action: Action) -> Action:
        """'in the terminal make a folder called scratch in voxos ...' planned as new_terminal(cwd=.../voxos/scratch,
        command='mkdir -p scratch && ...'): the folder the command makes can't be where it runs. It runs in the
        folder above, which exists (the 7B repeated the same plan on each replan)."""
        if action.tool not in ("new_terminal", "run_shell"):
            return action
        g = action.args or {}
        cwd, cmd = str(g.get("cwd") or "").rstrip("/"), str(g.get("command") or "")
        if not cwd.startswith(("/", "~")) or not cmd:
            return action
        name, parent = os.path.basename(cwd), os.path.dirname(cwd)
        made = re.findall(r"\bmkdir\s+(?:-p\s+)?['\"]?([^\s'\";&|]+)", cmd)
        if not name or not parent or not any(os.path.basename(m.rstrip("/")) == name for m in made):
            return action
        try:
            bk = self.registry.backend
            if bk.path_exists(cwd) or not bk.path_exists(parent):
                return action
        except Exception:
            return action
        return Action(action.tool, {**g, "cwd": parent}, why=action.why, id=action.id)

    def _unnamed_folder(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """'open my project in a terminal' with several projects: the LLM picked one the user never named. A known
        folder is used only when something the user said names it; otherwise ask which."""
        key = {"new_terminal": "cwd", "start_claude": "path", "run_shell": "cwd"}.get(action.tool)
        if key is None:
            return None
        path = str((action.args or {}).get(key) or "").rstrip("/")
        known = [f.rstrip("/") for f in getattr(self.context, "known_folders", []) or []]
        if not path or path not in known or len(known) < 2:
            return None
        said = self._said_words(text, steps)
        # a folder is named by its own words, not ones said for something else ('in a terminal' for
        # opengrid-terminal)
        tok = lambda p: set(re.findall(r"[a-z0-9]+", os.path.basename(p).lower())) - _PLACE_WORDS  # noqa: E731
        if tok(path) & said or any(path in (s.action.args or {}).values() for s in steps if s.ok):
            return None
        # ("my projects folder": the plural too, with no folder called projects the 7B took opengrid-main)
        if not re.search(r"\b(?:my|the|our|a)\s+(?:projects?|repos?|repository|code|folder|app|codebase)\b", text, re.I):
            return None
        names = ", ".join(os.path.basename(k) for k in known[:5])
        return f"{action.tool}: several projects fit ({names}) and the user didn't say which; ask_user which one"

    def _project_unsaid(self, text: str) -> tuple[str, list[str]] | None:
        """'start claude in my project', 'open my repo in a terminal' with several known projects and none of them
        named: (the words that stand for it, the projects) for one question. A project the conversation is already
        about ('the project' right after one was used) is that one, not a question."""
        m = re.search(r"\b(?P<det>my|the|our|this|that)\s+(?:project|repo|repository|codebase)\b", text or "", re.I)
        known = [f.rstrip("/") for f in getattr(self.context, "known_folders", []) or []]
        if len(known) < 2:
            return None
        tests = re.match(r"^(?:run|do)\s+(?:the|my|all\s+the|our)\s+(?:unit\s+)?(?:tests?|test\s+suite)[.!?]*$",
                         (text or "").strip(), re.I)
        if tests and not self.context.last("folder"):
            # "run the tests" with no project said or being talked about: in which one (then "... in the X project")
            return text.strip().rstrip(".!?"), known
        if not m:
            return None
        # a folder for something to happen in, not words in a message or a note ("text sam I finished my project")
        if not re.search(r"\b(?:claude|cloud|terminal|shell|iterm|finder|vs\s?code|cursor|editor|xcode|cd)\b|"
                         r"^(?:(?:please|can you|could you|now|and|then)[\s,]+)*(?:open|run|launch)\s+" + re.escape(m.group(0)),
                         text, re.I) or _MESSAGE_VERB.search(text[:m.start()]) or \
                re.search(r"\b(?:note|email|e-mail|mail)\b", text, re.I):
            return None
        if m.group("det").lower() != "my" and self.context.last("folder"):
            return None
        said = set(re.findall(r"[a-z0-9]+", text.lower()))
        tok = lambda p: set(re.findall(r"[a-z0-9]+", os.path.basename(p).lower())) - _PLACE_WORDS  # noqa: E731
        if any(tok(k) and tok(k) <= said for k in known) or re.search(r"(?:^|\s)[~/][\w./-]+", text):
            return None
        return m.group(0), known

    def _misplaced_value(self, action: Action) -> str | None:
        """An email address set into a field that isn't for one (live: the 7B put jane@example.com into a contact
        form's Name field when the user hadn't given a name). The user's value belongs in its own field."""
        if action.tool != "set_field":
            return None
        g = action.args or {}
        value = str(g.get("value") or "").strip()
        if not re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", value):
            return None
        fn = getattr(self.registry, "field_label", None)
        try:
            label = fn(str(g.get("app") or ""), str(g.get("path") or "")) if callable(fn) else None
        except Exception:
            label = None
        if not label or _EMAIL_FIELD.search(label):
            return None
        return (f"set_field: {value} is an email address and {label!r} isn't a field for one; put it in the email "
                f"field, and if the user didn't say what goes in {label!r}, ask_user for it")

    def _fill_required(self, failed: StepResult, steps: list[StepResult]) -> StepResult | None:
        """A form that didn't go because a required field is empty ("Name is required"): the user didn't give it.
        Fill nothing from elsewhere: ask one question per missing field, put the answer in that field, then the same
        submit again. Unanswered or declined: nothing is sent (the question step is returned and the turn ends)."""
        m = _REQUIRED.search(failed.error or "")
        if not m:
            return None
        labels = [x.strip(" '\"") for x in re.split(r",\s*|\s+and\s+", m.group("fields")) if x.strip(" '\"")]
        if not labels or len(labels) > 4:
            return None
        app = str((failed.action.args or {}).get("app") or "")
        if not app:
            try:
                app = self.registry.backend.frontmost_app() or ""
            except Exception:
                app = ""
        app = app or str(getattr(self.context, "frontmost", "") or "")
        if not app:
            return None
        steps.append(failed)
        self._emit("step", failed)
        for label in labels:
            ask = self._execute(Action("ask_user", {"question": f"What should I put in the {label} field?"},
                                       why=f"the form needs {label} and the user didn't say it"))
            if not ask.ok or _declines(ask.output) or not str(ask.output or "").strip() or \
                    re.fullmatch(r"\W*(?:yes|yeah|yep|yup|sure|ok(?:ay)?|go\s+ahead|do\s+it)\W*", str(ask.output), re.I):
                # (a bare "yes" to "what should I put in the Date field" names no date: never typed as the value)
                self._unsent = f"Okay, I didn't send it: it needs the {label}."
                return ask
            steps.append(ask)
            self._emit("step", ask)
            from voxos.executors.forms import _kind, spoken_value
            said = str(ask.output).strip()
            if _kind(label) != "long":            # "it's ivy@cho.kr": the value (a message keeps its own words)
                said = re.sub(r"^\s*(?:it'?s|it\s+is|use|the\s+\w+\s+is)\s+(?=\S)", "", said, flags=re.I)
            value = spoken_value(label, said)        # "ivy at cho dot kr" for an Email field
            put = self._execute(Action("set_field", {"app": app, "path": label, "value": value},
                                       why=f"the {label} the user gave"))
            if not put.ok:
                return put
            steps.append(put)
            self._emit("step", put)
        return self._execute(failed.action)

    _VOL_WORDS = ((re.compile(r"\b(?:max\w*|full|all the way(?: up)?|as loud as)\b", re.I), {"level": 100}),
                  (re.compile(r"\bhalf(?:way)?\b", re.I), {"level": 50}),
                  (re.compile(r"\b(?:mute\w*|silen\w*|off)\b", re.I), {"muted": True}),
                  (re.compile(r"\b(?:up|louder|higher|raise|more)\b", re.I), {"delta": 10}),
                  (re.compile(r"\b(?:down|quieter|lower|softer|less)\b", re.I), {"delta": -10}))

    def _ask_volume(self, action: Action, guess: str, steps: list[StepResult]) -> Action | None:
        """The volume asked for when the request didn't say it ("What volume?" / "Up or down?"); the answer as the
        set_volume to run: a number is the level, "max" / "half" / "mute", "up" / "down" a step of 10. None when the
        answer says none of these (the question and its answer stay in the turn, for the planner to read)."""
        level_asked = "didn't say a level" in guess
        st = self._execute(Action("ask_user", {"question": "What volume?" if level_asked else "Up or down?"},
                                  why="the user didn't say how loud"))
        steps.append(st)
        self._emit("step", st)
        ans = str(st.output or "").strip() if st.ok else ""
        if not ans or _declines(ans):
            return None
        from voxos.agent.clarify import _NUM, spoken_number
        m = re.search(rf"\b{_NUM}(?!\w)", ans, re.I)
        n = spoken_number(m.group(0)) if m else None
        if n is not None and 0 <= n <= 100:
            args: dict = {"level": n}
        else:
            args = next((dict(a) for rx, a in self._VOL_WORDS if rx.search(ans)), {})
        if not args:
            return None
        return Action("set_volume", args, why=action.why, id=action.id)

    _GENERIC_NAME_WORDS = {"file", "files", "thing", "things", "stuff", "document", "documents", "doc", "docs", "the",
                           "my", "this", "that", "one", "new", "old", "copy", "final", "draft", "pdf", "png", "jpg",
                           "txt", "untitled", "folder", "desktop", "downloads"}

    def _closest_file(self, failed: StepResult, text: str) -> StepResult | None:
        """open_file of a path that doesn't exist, in a folder that does: the one file there whose name shares a word
        (4+ letters) with the name guessed and with what the user said. None when there isn't exactly one."""
        a = failed.action
        if a.tool != "open_file" or "does not exist" not in str(failed.error or ""):
            return None
        path = str((a.args or {}).get("path") or "").rstrip("/")
        folder, name = os.path.dirname(path), os.path.basename(path)
        if re.search(r"\b[\w-]+\.[a-z0-9]{2,5}\b", text or "", re.I) and not re.search(r"\b[\w-]+\.(?:com|org|net|io)\b",
                                                                              text or "", re.I):
            return None                 # a file named whole ("open report.docx"): that one or none, not a near one
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        want = {w for w in re.findall(r"[a-z0-9]+", os.path.splitext(name)[0].lower())
                if len(w) >= 4 and w not in self._GENERIC_NAME_WORDS and w in said}
        find = getattr(getattr(self.registry, "backend", None), "find_files", None)
        if not folder or not want or not callable(find):
            return None
        hits: set[str] = set()
        for w in want:
            try:
                hits |= {h for h in find(w) or [] if os.path.dirname(str(h).rstrip("/")) == folder}
            except Exception:
                return None
        if len(hits) != 1:
            return None
        step = self._execute(Action("open_file", {"path": hits.pop()}, why=a.why, id=a.id))
        return step if step.ok else None

    def _tab_is_app(self, failed: StepResult) -> StepResult | None:
        """switch_tab whose query is an app's name and fits no tab ("check my mail" planned as switch_tab "Mail"):
        that app brought to the front, which is what was meant. None for anything else."""
        a = failed.action
        if a.tool == "open_file" and "does not exist" in (failed.error or ""):
            # open_file ".../Notes.app" / ".../Notes" for "open notes": no such file, and the name is an app's
            q = re.sub(r"\.app$", "", str((a.args or {}).get("path") or "").rstrip("/").rsplit("/", 1)[-1], flags=re.I)
            q = q.strip().lower()
        elif a.tool != "switch_tab" or not re.match(r"no (?:open tab matches|browser tab is open)", failed.error or ""):
            return None
        else:
            q = str((a.args or {}).get("query") or "").strip().lower()
        app = next((x for x in self._installed() if x.lower() == q), None)
        if app is None:
            return None
        fn = getattr(getattr(self.registry, "backend", None), "running_apps", None)
        try:
            running = list(fn()) if callable(fn) else []
        except Exception:
            running = []
        tool = "focus_app" if app in running else "open_app"
        st = self._execute(Action(tool, {"name": app}, why=a.why, id=a.id))
        return st if st.ok else None

    def _no_such_tab(self, failed: StepResult) -> bool:
        """A tab asked for by name that isn't open ("close the reddit tab" with no reddit tab): nothing to do for that
        step, said in the reply; not a reason to plan again. A name that is an app is not this (see _tab_is_app)."""
        a = failed.action
        if a.tool not in ("switch_tab", "close_tab") or not (failed.error or "").startswith("no open tab matches"):
            return False
        q = str((a.args or {}).get("query") or "").strip().lower()
        return bool(q) and not any(x.lower() == q for x in self._installed())

    def _open_then(self, failed: StepResult, steps: list[StepResult]) -> StepResult | None:
        """A switch or a label in an app that isn't running ("System Settings is not running; open it first"), the app
        named in the step itself: that app opened, then the step again. When the step still fails, the app is quit
        again (it was opened only for that step), and the first failure stands. None when the error is another one."""
        m = _NOT_RUNNING.search(failed.error or "")
        app = str((failed.action.args or {}).get("app") or "")
        if not m or not app or m.group("app").strip().lower() != app.strip().lower() or \
                failed.action.tool not in ("set_toggle", "click_text"):
            return None     # a click or field by a read_ui path needs the app read first: the planner does that
        opened = self._execute(Action("open_app", {"name": app}, why=f"{app} has to be open for the next step"))
        if not opened.ok:
            return None
        again = self._execute(failed.action)
        if not again.ok:
            self._execute(Action("quit_app", {"name": app}, why=f"{app} was opened only for that step"))
            return None
        steps.append(opened)
        self._emit("step", opened)
        return again

    def _clear_dialog(self, failed: StepResult, steps: list[StepResult]) -> StepResult | None:
        m = _DIALOG.search(failed.error or "")
        if not m:
            return None
        buttons = [a or b for a, b in re.findall(r"'([^']+)'|\"([^\"]+)\"", m.group("buttons"))]
        pick = next((b for want in _CARRY_ON for b in buttons if b.lower() == want), None)
        if pick is None:
            return None
        steps.append(failed)
        self._emit("step", failed)
        answer = self._execute(Action("click", {"app": m.group("app"), "path": pick},
                                      why=f"answer {m.group('title')!r} so the request can go on"))
        steps.append(answer)
        self._emit("step", answer)
        if not answer.ok:
            return answer
        return self._execute(failed.action)

    @staticmethod
    def _shown_in_terminal(action: Action, text: str, steps: list[StepResult]) -> Action:
        """'show that file in a terminal': the command runs where the user can see it. The 7B ran 'cat <file>' with
        run_shell, out of sight, after its bare terminal was refused. Once a terminal has shown a command this turn,
        later commands are the agent's own reads and stay as written."""
        if action.tool not in ("run_shell", "open_file") or not _SHOW_IN_TERMINAL.search(text or ""):
            return action
        if any(s.ok and s.action.tool == "new_terminal" and (s.action.args or {}).get("command") for s in steps):
            return action
        if action.tool == "open_file":
            # "show that file in a terminal": in a terminal, not opened in its app as well (live: TextEdit too)
            path = str((action.args or {}).get("path") or "").strip()
            if not path or path.endswith("/") or not os.path.splitext(path)[1]:
                return action           # a folder: "open X in a terminal" is folder_in_terminal's
            return Action("new_terminal", {"command": f"cat {shlex.quote(path)}", "cwd": os.path.dirname(path)},
                          why=action.why, id=action.id)
        if not str((action.args or {}).get("command") or "").strip():
            return action
        return Action("new_terminal", dict(action.args), why=action.why, id=action.id)

    @staticmethod
    def _terminal_unasked(action: Action, text: str) -> str | None:
        """'open a private window' planned as a Terminal window running `open -na Safari --args ...`: a terminal nobody
        asked for, opening an app from the shell. Sent back (the app's own tools do it, or a question)."""
        if action.tool != "new_terminal":
            return None
        cmd = str((action.args or {}).get("command") or "").strip()
        if not re.match(r"^open\s+(?:-\w+\s+)*(?:-a\s+|-na\s+|-n\s+)", cmd):
            return None
        if re.search(r"\b(?:terminal|shell|command|console|iterm|cli|run|execute|zsh|bash)\b", text or "", re.I):
            return None
        return ("new_terminal: the user never asked for a terminal; open apps with open_app and use their own keys "
                "(press_keys), or ask_user which app")

    @staticmethod
    def _bare_terminal(action: Action, text: str) -> str | None:
        """'show it in a terminal': a terminal that shows nothing isn't what was said (live: a bare new_terminal in
        the folder, the file never shown)."""
        if action.tool != "new_terminal" or (action.args or {}).get("command"):
            return None
        if not _SHOW_IN_TERMINAL.search(text or ""):
            return None
        return "new_terminal: the user asked to show something in it; give command 'cat <full path of the file>'"

    def _files_not_app(self, action: Action) -> list[str]:
        """'open my thesis chapter' planned as open_app 'Thesis Chapter': no such app, and no app by that name
        anywhere, but the user's files have those words. They are what was meant (one opened, several asked
        about). [] for a real app that isn't installed: that is a missing app, handled as one."""
        if action.tool != "open_app" or self.ask is None:
            return []
        name = str((action.args or {}).get("name") or "").strip()
        installed = {a.lower() for a in self._installed()}
        if not name or name.lower() in installed or not installed:
            return []
        from voxos.agent.rules import APP_ALIASES
        if name.lower() in APP_ALIASES or name.lower() in {v.lower() for v in APP_ALIASES.values()}:
            return []
        stems = [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in _pieces(name) if len(w) >= 3]
        if not stems:
            return []
        try:
            pool = list(self.registry.backend.find_files(max(stems, key=len)))
        except Exception:
            return []
        hits = sorted(p for p in pool if all(s in p.lower() for s in stems) and "." in os.path.basename(p))
        return hits[:6]

    @staticmethod
    def _typed_again(action: Action, steps: list[StepResult], after_skip: bool) -> bool:
        """A command typed into the terminal that the step just before opened to run that same command (live in the
        bench: new_terminal 'cat ~/Downloads/ideas.txt', then type 'cat ideas.txt' and Return: it ran twice). The
        Return after such a skipped line goes with it."""
        if action.tool == "press_keys":
            return after_skip and str((action.args or {}).get("keys", "")).strip().lower() in ("return", "enter")
        if action.tool != "type_text" or not steps:
            return False
        last = steps[-1]
        cmd = str((last.action.args or {}).get("command") or "")
        if not (last.ok and last.action.tool == "new_terminal" and cmd):
            return False
        norm = lambda c: [os.path.basename(w.rstrip("/")) or w for w in shlex_split(c)]  # noqa: E731
        return norm(str((action.args or {}).get("text") or "").strip()) == norm(cmd.strip())

    @staticmethod
    def _options_named(action: Action, steps: list[StepResult]) -> Action:
        """'Which chapter do you want?' after a search found three: the question names them, so the user can pick
        (one question, with the options in it)."""
        if action.tool != "ask_user" or not steps:
            return action
        last = steps[-1]
        hits = next((s.output for s in reversed(steps) if s.action.tool == "find_files" and s.ok), None)
        if not isinstance(hits, list) or not 2 <= len(hits) <= 6 or \
                not any(s.action.tool == "find_files" for s in steps[-3:]) or last.action.tool == "ask_user":
            return action
        q = str((action.args or {}).get("question") or "").strip()
        names = [os.path.basename(str(h).rstrip("/")) for h in hits]
        if not q or any(n.lower() in q.lower() for n in names):
            return action
        listed = ", ".join(names[:-1]) + " or " + names[-1]
        q = re.sub(r"\s*(?:please\b.*)?$", "", q.rstrip("?. "), flags=re.I).rstrip("?. ,")
        return Action("ask_user", {**action.args, "question": f"{q}: {listed}?"}, why=action.why, id=action.id)

    def _several_fit(self, action: Action, text: str, steps: list[StepResult]) -> list[str]:
        """The files an open_file the guards held back could mean, when several fit what the user said equally well:
        the hits of this turn's search that nothing said tells apart, or the files in a folder opened for a file
        ('open my thesis chapter' -> thesis/chapter1.md, chapter2.md, chapter3.md). [] when it isn't that."""
        if self._ambiguous_pick(action, text, steps):
            hits = next((s.output for s in reversed(steps) if s.action.tool == "find_files" and s.ok
                         and isinstance(s.output, list)), None) or []
            return [h for h in hits if isinstance(h, str)][:6]
        if not self._folder_for_file(action, text):
            return []
        folder = str((action.args or {}).get("path") or "").rstrip("/")
        try:
            folder = self.registry.backend.resolve_dir(folder) or folder
        except Exception:
            return []
        folder = str(folder).rstrip("/")
        inside = set(_pieces(folder))
        words = [w for w in _pieces(text) if w not in inside and w not in _NOT_A_NAME and len(w) >= 3]
        words = list(dict.fromkeys(w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words))
        if not words:
            return []
        found: dict[str, int] = {}
        for w in words:
            try:
                hits = list(self.registry.backend.find_files(w))
            except Exception:
                continue
            for h in hits:
                if h.startswith(folder + "/") and w in os.path.basename(h).lower():
                    found[h] = found.get(h, 0) + 1
        if not found:
            return []
        best = max(found.values())
        top = sorted(h for h, n in found.items() if n == best)
        if len(top) == 1:
            return top          # one file fits: it is the one meant (asked about only if it's one of several)
        return top[:6]

    def _ask_which(self, action: Action, options: list[str], steps: list[StepResult]) -> StepResult:
        """One question naming the options; the one the user picks is opened. One option: opened without asking.
        No answer or "never mind": nothing is opened and the turn ends there."""
        if len(options) == 1:
            return self._execute(Action("open_file", {"path": options[0]}, why=action.why, id=action.id))
        names = option_names(options)
        listed = ", ".join(names[:-1]) + " or " + names[-1]
        ask = self._execute(Action("ask_user", {"question": f"Which one: {listed}?"},
                                   why="several files fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = "Okay, I didn't open any of them."
            if any(s.action.tool == "find_files" for s in steps):
                # "find my receipt and open it": what the search found is said as well
                self._unsent = f"Found {', '.join(names[:-1])} and {names[-1]}. I didn't open any of them."
            if not answer:
                self._ask_later(options, lambda j: Action("open_file", {"path": options[j]}, why="the one picked"))
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, options)
        if k is None:
            return StepResult(action, False, error=f"open_file: the user answered {answer!r} to which of "
                                                   f"{', '.join(names)}; open the one they named")
        return self._execute(Action("open_file", {"path": options[k]}, why=f"the one the user picked: {answer}"))

    def _folder_named(self, name: str) -> str | None:
        """The known folder these words name (agent/terminal.known_folder), or None."""
        from voxos.agent.terminal import known_folder
        rules = self.planners.get("rules") if isinstance(getattr(self, "planners", None), dict) else None
        try:
            folders = list(getattr(rules, "folders", None) or []) or list(getattr(self.context, "known_folders", []) or [])
        except Exception:
            folders = []
        return known_folder(name, folders)

    def _tab_named(self, name: str) -> bool:
        """An open tab the name fits ("github" for github.com/acme/api). False when the tabs can't be listed."""
        lister = getattr(getattr(self.registry, "backend", None), "list_tabs", None)
        if lister is None or not tab_words(name):
            return False
        try:
            tabs = [t for t in lister() or [] if isinstance(t, dict)]
        except Exception:
            return False
        return any(tab_matches(name, str(t.get("url") or ""), str(t.get("title") or "")) for t in tabs)

    def _tabs_that_fit(self, action: Action) -> list[dict]:
        """The open tabs a switch_tab / close_tab by name could mean, when more than one fits ("the github tab" with
        two GitHub pages open), one per address. [] when it names one, a position, or the tabs can't be listed."""
        if action.tool not in ("switch_tab", "close_tab"):
            return []
        query = str((action.args or {}).get("query") or "").strip()
        if not query or tab_position(query) is not None or not tab_words(query):
            return []
        lister = getattr(getattr(self.registry, "backend", None), "list_tabs", None)
        if lister is None:
            return []
        try:
            tabs = [t for t in lister() or [] if isinstance(t, dict)]
        except Exception:
            return []
        if any(str(t.get("url") or "").strip() == query for t in tabs):
            return []                    # the tab's own address: the one picked
        fit: dict[str, dict] = {}
        for t in tabs:
            url = str(t.get("url") or "").strip()
            if url and url not in fit and tab_matches(query, url, str(t.get("title") or "")):
                fit[url] = t
        return list(fit.values())[:6] if len(fit) >= 2 else []

    @staticmethod
    def _tab_labels(tabs: list[dict]) -> list[str]:
        """How the tabs are named in the question: their titles, or their addresses when titles don't tell them
        apart."""
        def short(t: str) -> str:
            t = re.sub(r"\s+", " ", t).strip()
            return t if len(t) <= 60 else t[:60].rsplit(" ", 1)[0] + "..."
        titles = [short(str(t.get("title") or "")) for t in tabs]
        if all(titles) and len({x.lower() for x in titles}) == len(titles):
            return titles
        return [short(re.sub(r"^https?://(?:www\.)?", "", str(t.get("url") or "")).rstrip("/")) for t in tabs]

    def _ask_which_tab(self, action: Action, tabs: list[dict], steps: list[StepResult]) -> StepResult:
        """One question naming the tabs that fit, then the same step on the one picked (by its address). No answer
        or "never mind": no tab is switched to or closed, and the turn ends there."""
        labels = self._tab_labels(tabs)
        listed = ", ".join(labels[:-1]) + " or " + labels[-1]
        ask = self._execute(Action("ask_user", {"question": f"Which one: {listed}?"},
                                   why="several tabs fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = ("Okay, I didn't close any of them." if action.tool == "close_tab"
                            else "Okay, I left the tabs as they are.")
            if not answer:
                def tab(j: int) -> Action:
                    g = {**(action.args or {}), "query": str(tabs[j].get("url") or "")}
                    if action.tool == "close_tab" and tabs[j].get("browser"):
                        g["app"] = tabs[j]["browser"]
                    return Action(action.tool, g, why="the tab picked")
                self._ask_later(labels, tab, paths=False)
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, labels, paths=False)
        if k is None:
            return StepResult(action, False, error=f"{action.tool}: the user answered {answer!r} to which of "
                                                   f"{'; '.join(labels)}; use the one they named")
        args = {**(action.args or {}), "query": str(tabs[k].get("url") or "")}
        if action.tool == "close_tab" and tabs[k].get("browser"):
            args["app"] = tabs[k]["browser"]
        return self._execute(Action(action.tool, args, why=f"the tab the user picked: {answer}", id=action.id))

    def _ask_which_label(self, failed: StepResult, steps: list[StepResult]) -> StepResult | None:
        """A click / set_field / set_toggle refused because several things on screen fit the words ("2 things on
        the page match 'h100 index': H100 SXM5 index; H100 PCIe index"): one question naming them, then the same
        step on the label picked. None when the error isn't that, or the labels don't tell them apart."""
        a = failed.action
        if a.tool not in ("click", "click_text", "set_field", "set_toggle"):
            return None
        err = failed.error or ""
        m = _SEVERAL_LABELS.search(err)
        if m:
            labels = [x or y for x, y in re.findall(r"'([^']+)'|\"([^\"]+)\"", m.group("opts"))]
        else:
            m = _SEVERAL_ON_PAGE.search(err)
            labels = [x.strip() for x in m.group("opts").split("; ")] if m else []
        labels = list(dict.fromkeys(x for x in labels if x))[:6]
        if len(labels) < 2 or len({x.lower() for x in labels}) < len(labels):
            return None
        key = {"click": "path", "set_field": "path", "click_text": "target", "set_toggle": "label"}[a.tool]
        if (a.args or {}).get(key) is None or re.fullmatch(r"\d+(?:/\d+)*", str(a.args.get(key))):
            return None
        steps.append(failed)
        self._emit("step", failed)
        listed = ", ".join(labels[:-1]) + " or " + labels[-1]
        ask = self._execute(Action("ask_user", {"question": f"Which one: {listed}?"},
                                   why="several things fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = {"set_field": "Okay, I didn't fill in any of them.",
                            "set_toggle": "Okay, I didn't change any of them."}.get(a.tool,
                                                                                    "Okay, I didn't click any of them.")
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, labels, paths=False)
        if k is None:
            return StepResult(a, False, error=f"{a.tool}: the user answered {answer!r} to which of "
                                              f"{'; '.join(labels)}; use the one they named")
        pick = labels[k].removesuffix("...").strip()
        return self._execute(Action(a.tool, {**a.args, key: pick}, why=f"the one the user picked: {answer}",
                                    id=a.id))

    def _named_that_fit(self, action: Action):
        """A note or an email said by its words. One note has them all (no title is the words exactly): the step on
        that note (an Action). Several notes or emails fit: (kind, labels, values, arg) for one question. Else None."""
        from voxos.executors.named import email_labels, emails_that_fit, notes_that_fit
        backend = getattr(self.registry, "backend", None)
        args = action.args or {}
        if action.tool in ("add_to_note", "rename_note"):
            title = str(args.get("title") or "").strip()
            lister = getattr(backend, "note_titles", None)
            if not title or lister is None:
                return None
            try:
                titles = [str(t) for t in lister() or []]
            except Exception:
                return None
            exact, fit = notes_that_fit(title, titles)
            if exact is not None:       # "the packing list": the Packing list note, by its own name
                return None if exact == title else Action(action.tool, {**args, "title": exact}, why=action.why,
                                                          id=action.id)
            if len(fit) == 1:
                return Action(action.tool, {**args, "title": fit[0]}, why=action.why, id=action.id)
            if not fit and action.tool == "add_to_note" and titles:
                # "add eggs to my shopping note" and no note has those words: which note it goes in (or a new one)
                kept = list(dict.fromkeys(t.strip() for t in titles if t.strip()))[-6:]
                return ("note-none", kept, kept, "title") if kept else None
            return ("note", fit[:6], fit[:6], "title") if len(fit) >= 2 else None
        if action.tool == "show_email":
            query = str(args.get("query") or "").strip()
            lister = getattr(backend, "mail_messages", None)
            if not query or query.lower().startswith("id:") or lister is None:
                return None
            try:
                hits = emails_that_fit(query, [m for m in lister() or [] if isinstance(m, dict)])
            except Exception:
                return None
            if len(hits) < 2:
                return None
            hits = hits[:6]
            return ("email", email_labels(hits), [f"id:{m.get('id')}" for m in hits], "query")
        return None

    def _ask_which_named(self, action: Action, kind: str, labels: list[str], values: list[str], arg: str,
                         steps: list[StepResult]) -> StepResult:
        """One question naming the notes / emails that fit, then the same step on the one picked. No answer or
        "never mind": nothing is changed, and the turn ends there."""
        def q(x: str) -> str:
            return f'"{x}"' if kind == "note" else x
        none_fit = kind == "note-none"
        kind = "note" if none_fit else kind
        said = str((action.args or {}).get(arg) or "").strip()
        if none_fit:
            listed = ", ".join(map(q, labels)) + ", or a new note"
            question = f'There\'s no note called "{said}". Which one: {listed}?'
        else:
            listed = ", ".join(map(q, labels[:-1])) + " or " + q(labels[-1])
            question = f"Which one: {listed}?"
        ask = self._execute(Action("ask_user", {"question": question},
                                   why=f"no note has the words said" if none_fit else
                                   f"several {kind}s fit and the user didn't say which"))
        answer = str(ask.output or "").strip() if ask.ok else ""
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            self._unsent = ("Okay, I left the notes as they are." if kind == "note"
                            else "Okay, I didn't pick any of the emails.")
            if not answer:
                self._ask_later(labels, lambda j: Action(action.tool, {**(action.args or {}), arg: values[j]},
                                                         why="the one picked"), paths=False)
            return ask
        steps.append(ask)
        self._emit("step", ask)
        k = pick_option(answer, labels, paths=False)
        if none_fit and re.search(r"\b(?:new|make|create|start)\b", answer, re.I):     # "a new one", "just make it"
            return self._execute(Action("create_note", {"title": said, "body": str((action.args or {}).get("text") or "")},
                                        why=f"a new note, as the user answered: {answer}", id=action.id))
        if k is None:
            return StepResult(action, False, error=f"{action.tool}: the user answered {answer!r} to which of "
                                                   f"{'; '.join(labels)}; use the one they named")
        return self._execute(Action(action.tool, {**(action.args or {}), arg: values[k]},
                                    why=f"the {kind} the user picked: {answer}", id=action.id))

    def _folder_for_file(self, action: Action, text: str) -> str | None:
        """'open my thesis chapter': the 7B opened the thesis folder. A folder is opened when the user said a folder;
        otherwise look for what they named, and ask which if several fit."""
        if action.tool != "open_file":
            return None
        path = str((action.args or {}).get("path") or "").rstrip("/")
        if not path.startswith(("/", "~")) or \
                re.search(r"\b(?:folder|directory|dir|project|repo|finder)\b", text or "", re.I):
            return None
        try:
            self.registry.backend.resolve_dir(path)     # raises unless it's a folder
        except Exception:
            return None
        return (f"open_file: {path} is a folder and the user didn't ask for a folder; find_files for what they named, "
                "and ask_user which one if several fit")

    @staticmethod
    def _claude_unsaid(action: Action, text: str) -> str | None:
        """A Claude Code session the user never asked for: live in the bench, 'commit everything and push it' went to
        start_claude with that as the prompt, so the push happened out of sight and was never confirmed."""
        if action.tool != "start_claude" or re.search(r"\b(?:claude|cloud|clawed|clod|claud)\b", text or "", re.I):
            return None
        return ("start_claude: the user didn't ask for Claude; do what they said yourself, step by step (run_shell or "
                "new_terminal with the command, e.g. git commit / git push)")

    def _unsaid_level(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """'set the volume' with no level: the 7B picked 40. A level is the user's number or a word for one
        ('max', 'half', 'quiet'); with neither, ask for it."""
        g = action.args or {}
        if action.tool != "set_volume" or ("level" not in g and "delta" not in g):
            return None
        if "delta" in g and "level" not in g:
            said = " ".join([text] + [str(s.output) for s in steps if s.action.tool == "ask_user" and s.ok])
            if re.search(r"\b(?:up|down|louder|quieter|softer|lower|raise|increase|decrease|reduce|bump|boost|crank\w*|"
                         r"turn\w*|more|less|bit|little|lot|too)\b|\d", said, re.I):
                return None
            return "set_volume: the user didn't say up or down; ask_user what volume (one short question)"
        said = " ".join([text] + [str(s.output) for s in steps if s.action.tool == "ask_user" and s.ok])
        if re.search(r"\d|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|sixty|"
                     r"seventy|eighty|ninety|hundred|max\w*|min\w*|full|half|mute\w*|silen\w*|off|quiet\w*|low\w*|"
                     r"high\w*|loud\w*|soft\w*|bit|little|lot|up|down|all the way|percent|blast|crank\w*)\b", said, re.I):
            return None
        return "set_volume: the user didn't say a level; ask_user what volume (one short question)"

    @staticmethod
    def _nav_unsaid(action: Action, text: str) -> str | None:
        """browser_nav only for what was said: live, the 7B went 'forward' for 'switch to the second tab'."""
        if action.tool != "browser_nav":
            return None
        act = str((action.args or {}).get("action", "")).lower()
        said = {"back": r"\b(?:back|previous|prior)\b", "forward": r"\bforwards?\b",
                "reload": r"\b(?:reload|refresh|again)\b"}.get(act)
        if said is None or re.search(said, text or "", re.I):
            return None
        return (f"browser_nav: the user didn't ask to go {act}; a tab by position is switch_tab with query "
                "'first' / 'second' / 'last' / 'other'")

    @staticmethod
    def _quit_for_windows(action: Action, text: str) -> str | None:
        """'close all the terminal windows': the windows, not the app (the 7B quit Terminal). Quitting is only for a
        request that says quit / exit / kill, or says the app itself."""
        if action.tool != "quit_app" or not re.search(r"\bwindows?\b", text or "", re.I) or \
                re.search(r"\b(?:quit|exit|kill|shut\s+down|force)\b", text or "", re.I):
            return None
        return ("quit_app: the user asked to close windows, not to quit the app; close them with press_keys "
                "\"cmd+w\" in that app (once per window) and leave the app running")

    @staticmethod
    def _quits_for_one(action: Action, text: str) -> str | None:
        """Closing a tab, or one of several things ('close the first one'), is never quitting the app (live in the
        bench: the 7B quit Safari for 'close the first one' after opening two tabs). Quitting an app the user named
        is fine ('quit safari and close the first tab')."""
        if action.tool != "quit_app":
            return None
        if not _ONE_OF.search(text or ""):
            return None
        if re.search(r"\b(?:quit|exit)\b", text, re.I) and not re.search(r"\btabs?\b", text, re.I):
            return None                 # "quit the other one": quitting was said
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        app = str((action.args or {}).get("name") or "")
        if set(re.findall(r"[a-z0-9]+", app.lower())) & said or (app == "Google Chrome" and "chrome" in said):
            return None
        return ("quit_app: the user asked to close one tab or one of several things, not to quit the app; use "
                "close_tab with query 'first' / 'second' / 'last' / 'other' (or the site's name)")

    def _tab_unsaid(self, action: Action, text: str) -> str | None:
        """A tab the user never said: 'close it' right after 'open safari' means Safari (live in the bench: the 7B
        closed 'the first tab' instead). A tab counts as said by 'tab', its position or the site's name, or when the
        last thing talked about is a page."""
        if action.tool not in ("close_tab", "switch_tab"):
            return None
        if _ONE_OF.search(text or "") or re.search(r"(?:tabs?|page|site|website)", text or "", re.I):
            return None
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        query = set(re.findall(r"[a-z0-9]+", str((action.args or {}).get("query") or "").lower()))
        if query & said:
            return None                 # "close youtube": the site, by name
        top = next((e for e in reversed(getattr(self.context, "entities", []) or [])
                    if e.kind in ("app", "url", "file", "folder", "terminal", "note")), None)
        if top is None or top.kind != "app":
            return None
        verb = "quit_app" if action.tool == "close_tab" else "focus_app"
        return (f"{action.tool}: the user didn't say a tab; what they said refers to {top.value} (the app): "
                f"{verb} with name {top.value!r}")

    def _ambiguous_pick(self, action: Action, text: str, steps: list[StepResult]) -> str | None:
        """Opening one of several files that a search this turn found, when nothing the user said tells them apart
        ('open the report' with report-q3.pdf and report-q4.pdf): ask which one instead of picking."""
        if action.tool != "open_file":
            return None
        hits = next((s.output for s in reversed(steps) if s.action.tool == "find_files" and s.ok
                     and isinstance(s.output, list)), None)
        path = str(action.args.get("path", ""))
        if not hits or len(hits) < 2 or path not in hits:
            return None
        said = self._said_words(text, steps)
        if said & _ORDINALS:
            return None                  # "open the second one": the user picked by position
        said = {p for w in said for p in _pieces(w)} | said      # "chapter 2" / "chapter two" name chapter2.md
        tok = lambda p: set(_pieces(os.path.basename(p.rstrip("/"))))  # noqa: E731
        common = set.intersection(*(tok(h) for h in hits))
        if (tok(path) - common) & said:
            return None
        names = ", ".join(os.path.basename(h.rstrip("/")) for h in hits[:5])
        return f"open_file: several files match ({names}) and the user didn't say which; ask_user which one"

    @staticmethod
    def _success(plans, steps, cancelled, limit_hit, done_summary) -> bool:
        if cancelled or limit_hit or not plans:
            return False
        if any(s.skipped for s in steps):
            return False
        real = [s for s in steps if s.action.tool not in ("say", "wait", "notify")]
        if not real:
            return done_summary is not None or any(p.notes in ("cancel", "confirm") for p in plans) or bool(steps)
        return real[-1].ok

    def _finish(self, tr, router, plans, steps, reply, success, t0, timings) -> TurnResult:
        if self._pre_steps:
            pre, self._pre_steps = self._pre_steps, []
            steps = [p for p in pre if all(p is not x for x in steps)] + list(steps)
        timings["total_ms"] = self._ms(t0)
        self.last_timings = dict(timings)
        res = TurnResult(transcript=tr, router=router, plans=plans, steps=steps, spoken_reply=reply,
                         success=success, total_ms=timings["total_ms"])
        res.timings = dict(timings)    # extra attribute (TurnResult is a plain dataclass)
        return res

    # -- routing ------------------------------------------------------------------------------------------------
    def llm_chain(self) -> list[str]:
        if self.mode in ("ollama", "claude"):
            return [self.mode] if self.mode in self.planners else []
        if self.mode == "rules":
            return []
        configured = [n for n in LLM_ORDER if n in self.planners]
        up = [n for n in configured if _available(self.planners[n])]
        if up:
            self._llm_down_said = False     # it is back: if it goes away again, that is said again
        self._llm_configured_down = bool(configured) and not up
        return up

    def _needed_llm(self) -> None:
        """This turn would have gone to the LLM planner, and it isn't answering: the rules did what they could."""
        if getattr(self, "_llm_configured_down", False):
            self._llm_down_turn = True

    def _chain(self, router: RouterResult | None) -> list[str]:
        if self.mode == "rules":
            return ["rules"]
        llms = self.llm_chain()
        if self.mode != "auto":
            return llms
        confident = router is not None and router.is_simple and router.confidence >= self.threshold
        self._rules_tentative = False
        self._rules_sure_only = False
        if confident:
            return ["rules"] + llms
        if not llms:
            self._needed_llm()
        elif router is not None and router.clauses and not _RULES_FIRST and _SURE_FIRST:
            # the router isn't sure, but the rules may have been taught this exact case (a remark that isn't a step,
            # the Lock Screen keys as a part, a browser's shortcut right after opening it, "go back" to the app
            # before): their plan is taken only then, and only when it does every part said; else the LLM plans it
            self._rules_sure_only = True
            return ["rules"] + llms
        elif _RULES_FIRST and router is not None and len(router.clauses) <= 1:
            # the router isn't sure, but the rules may still read it whole: their plan is taken when it does every
            # part said (else the LLM plans it, as before). A plan the rules make is a model call saved, and what
            # the rules were taught (guards, follow-ups, shortcuts) applies to every request, not only simple ones
            self._rules_tentative = True
            return ["rules"] + llms
        return llms or ["rules"]

    def _first_plan(self, chain: list[str], text: str, router, errors: list[str]) -> tuple[Plan | None, str]:
        if not chain:
            errors.append("no planner is available for that.")
        for name in chain:
            planner = self.planners.get(name)
            if planner is None:
                continue
            if name == "rules" and getattr(self, "_rules_sure_only", False) and len(chain) > 1:
                try:
                    plan = planner.plan(text, router, self.context, self.tools)
                except Exception:
                    plan = None
                if plan is not None and getattr(planner, "sure", False) and \
                        self._rules_cover(plan, router, set(getattr(planner, "sure_clauses", None) or [])):
                    plan.source = plan.source or name
                    return plan, name
                continue        # not a case the rules were taught: the LLM plans it, nothing said about the rules
            if name != "rules":
                self._thinking()
            try:
                plan = planner.plan(text, router, self.context, self.tools)
            except Escalate as e:
                errors.append(f"rules: {e}")
                self._emit("escalate", f"{name}: {e}")
                continue
            except Exception as e:
                errors.append(f"{name}: {e}")
                self._emit("error", f"{name} failed: {e}")
                continue
            if plan is None:
                continue
            if name == "rules" and getattr(self, "_rules_tentative", False) and len(chain) > 1 and \
                    not self._rules_cover(plan, router):
                errors.append("rules: the plan leaves out part of the request")
                self._emit("escalate", "rules: the plan leaves out part of the request")
                continue
            plan.source = plan.source or name
            return plan, name
        if chain == ["rules"] and errors and "rules" in self.planners:
            errors.append("That needs an LLM planner (try --planner auto, ollama or claude).")
        if not errors:
            errors.append("no planner is available for that.")
        return None, ""

    @staticmethod
    def _rules_cover(plan: Plan, router, done: set | None = None) -> bool:
        """Does a rules plan for a request the router wasn't sure of carry out every part it heard? (A plan that
        does only the first part, "put youtube up in google chrome" -> open Chrome, goes to the LLM instead.) done:
        clauses the rules carried out on their own terms (the router may have called them something else)."""
        acts = [a for a in plan.actions if a.tool not in ("done", "wait")]
        if not acts and plan.notes not in ("cancel", "confirm"):
            return False
        from voxos.agent.prompting import _uncovered, uncovered_clauses
        if done:
            rest = [c for c in (router.clauses if router is not None else []) if c.text not in done]
            return not _uncovered(rest, acts, 0.6)
        return not uncovered_clauses(router, acts, 0.6)

    def _replan(self, pname: str, text: str, steps: list[StepResult], errors: list[str]) -> tuple[Plan | None, str]:
        llms = self.llm_chain()
        if not llms and self.mode == "auto":
            self._needed_llm()
        if pname in llms:
            order = llms[llms.index(pname):]
        else:
            order = llms   # rules/replay escalate to the LLM chain
        last = next((s for s in reversed(steps) if not s.skipped), None)
        cause = (("rules plan, " if pname in ("rules", "replay") else "") +
                 (f"{'saw' if last.ok else 'failed'} {last.action.tool}" if last is not None else "no step ran"))
        for name in order:
            planner = self.planners[name]
            self._thinking()
            planner.replan_cause = cause    # why it was asked again (profiling: bench --json, score_locked --latency)
            try:
                plan = planner.replan(text, list(steps), self.context, self.tools)
            except Exception as e:
                errors.append(f"{name}: {e}")
                self._emit("error", f"{name} replan failed: {e}")
                continue
            if plan is None or not plan.actions:
                return None, name
            plan.source = plan.source or name
            return plan, name
        return None, pname

    _OPEN_ONE = re.compile(r"^\W*(?:(?:please|can\s+you|could\s+you|hey|ok(?:ay)?|now)[\s,]+)*(?:open|pull\s+up|bring\s+up|"
                           r"show\s+me)\s+(?P<what>[^,;]+?)[\s.!?]*$", re.I)

    def _open_the_one_found(self, action: Action, step: StepResult, text: str) -> StepResult | None:
        """The plan searched for the file an "open ..." request names and stopped to see the result: when the search
        found exactly one file and its name has every word searched for, that file is opened (the step run), else
        None. Only a request that is just the open (nothing after it), never a folder said."""
        m = self._OPEN_ONE.match(strip_wake(text or "").strip())
        if not m or re.search(r"\b(?:and|then|folder|directory|dir|app)\b", m.group("what"), re.I):
            return None
        hits = step.output if step.ok and isinstance(step.output, (list, tuple)) else []
        if len(hits) != 1:
            return None
        hit = str(hits[0]).rstrip("/")
        q = set(re.findall(r"[a-z0-9]+", str((action.args or {}).get("query") or "").lower()))
        name = set(re.findall(r"[a-z0-9]+", os.path.basename(hit).lower()))
        said = set(re.findall(r"[a-z0-9]+", m.group("what").lower()))
        tied = q & said or any(n.startswith(w) for n in name for w in said if len(w) >= 4)
        if not q or not q <= name or not tied:
            return None
        try:
            if self.registry.backend.resolve_dir(hit):
                return None                 # a folder: not what an "open the file" request named
        except Exception:
            pass
        return self._execute(Action("open_file", {"path": hit}, why=f"the one file found for {m.group('what')!r}"))

    def _ask_about_other_notes(self, action: Action) -> str | None:
        """A question about notes that names notes that aren't here, or says a note that is here isn't: copied from a
        worked example ('There's no note called "shopping". Which one: "Groceries", "Work stuff" ...?' asked with a
        note called shopping right there). The planner is told what notes there are, instead of the user being asked
        about notes they don't have."""
        if action.tool != "ask_user":
            return None
        q = str((action.args or {}).get("question") or "")
        if not re.search(r"\bnotes?\b", q, re.I):
            return None
        try:
            titles = [str(x) for x in (self.registry.backend.note_titles() or []) if str(x).strip()]
        except Exception:
            return None
        if not titles:
            return None
        have = {t.strip().lower() for t in titles}
        denied = re.search(r"\bno\s+note\s+(?:called|named|titled)\s+[\"\u201c']?(?P<t>[^\"\u201d'?.]+)", q, re.I)
        quoted = [x.strip().lower() for x in re.findall(r"[\"\u201c]([^\"\u201d]{1,40})[\"\u201d]", q)]
        named = [x for x in quoted if not (denied and x == denied.group("t").strip().lower())]
        if (denied and denied.group("t").strip().lower() in have) or (named and not any(x in have for x in named)):
            listed = ", ".join(f'"{t}"' for t in titles[:8])
            return f"ask_user: that question doesn't fit the notes here; the notes are {listed}: use the one the user means"
        return None

    _SAID_FILE = re.compile(r"(?<![\w./~-])[\w-]+\.(?:md|txt|pdf|docx?|xlsx?|pptx?|key|pages|numbers|csv|json|ya?ml|py|"
                            r"js|ts|html?|css|png|jpe?g|gif|heic|zip|sh|log|rtf|mov|mp[34]|wav)\b", re.I)

    def _said_file_gone(self, action: Action, text: str) -> str | None:
        """The one file name the user said ("chapter2.md"), when a step opens another file in its place or runs
        rm / mv / cp / cat / open on that name where it isn't, and no file of that name exists anywhere: that name
        (nothing is done; the reply says it isn't there). Else None."""
        said = {m.group(0).lower() for m in self._SAID_FILE.finditer(text or "")}
        if len(said) != 1:
            return None
        name = next(iter(said))
        g = action.args or {}
        bk = getattr(self.registry, "backend", None)
        if bk is None:
            return None
        try:
            if action.tool == "open_file":
                path = str(g.get("path") or "")
                if not path.startswith(("/", "~")):
                    return None
                if os.path.basename(path.rstrip("/")).lower() == name and bk.path_exists(path):
                    return None
                if os.path.basename(path.rstrip("/")).lower() != name and bk.path_exists(path):
                    try:
                        bk.resolve_dir(path)
                        return None     # a folder ("open the folder chapter2.md is in"): not a file put in its place
                    except Exception:
                        pass
            elif action.tool == "run_shell":
                cmd = str(g.get("command") or "")
                m = re.match(r"^\s*(?:rm|mv|cp|cat|open)\s+(?P<args>.+)$", cmd)
                if not m or re.search(r"[|;&<>`$*]", cmd):
                    return None
                import shlex
                try:
                    toks = [t for t in shlex.split(m.group("args")) if not t.startswith("-")]
                except ValueError:
                    return None
                named = [t for t in toks if os.path.basename(t.rstrip("/")).lower() == name]
                other = [t for t in toks if "." in os.path.basename(t.rstrip("/")) and
                         os.path.basename(t.rstrip("/")).lower() != name]
                if not named and m.group(0).split()[0] in ("rm", "mv", "cp") and other and \
                        all(os.path.basename(t.rstrip("/")).lower() not in (text or "").lower() for t in other):
                    pass            # "delete report.txt" with only report.docx there: rm report.docx was planned in its place
                elif not named or any(bk.path_exists(t, g.get("cwd")) for t in named):
                    return None
            else:
                return None
            hits = list(bk.find_files(name))
        except Exception:
            return None
        if any(os.path.basename(str(h).rstrip("/")).lower() == name for h in hits):
            return None                 # it is somewhere: the step's own failure (or the replan) puts it right
        return name

    def _reads_on(self, action: Action, step: StepResult, rest: list[Action]) -> bool:
        """A read-only command that worked, followed only by more read-only commands and the planner's done: the
        rest runs as planned, the reply says what each printed."""
        from voxos.learn.guard import _reads_only
        if action.tool != "run_shell" or not rest or rest[-1].tool != "done" or not _reads_only(action):
            return False
        if not isinstance(step.output, dict) or step.output.get("exit_code") != 0 or self._output_flagged(step):
            return False
        more = [a for a in rest if a.tool != "done"]
        return bool(more) and all(a.tool == "run_shell" and _reads_only(a) and
                                  not re.search(r"[{}<>]", str((a.args or {}).get("command") or "")) for a in more)

    def _said_folder_missing(self, step: StepResult, text: str) -> str | None:
        """The folder name a terminal / Claude / shell step failed on with no such folder anywhere, when that name is
        words the user said ("the photos project": /Users/user/Desktop/photos), else None. A folder the planner made
        up from words the user didn't say is left to the replan."""
        if step.action.tool not in ("new_terminal", "start_claude", "run_shell"):
            return None
        m = re.match(r"no folder named '([^']+)'|no such directory: (\S.*)$", str(step.error or ""))
        if not m:
            return None
        name = os.path.basename((m.group(1) or m.group(2)).strip().rstrip("/"))
        want = set(re.findall(r"[a-z0-9]+", name.lower())) - _PLACE_WORDS
        said = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
        if not want or not want <= said:
            return None
        # not a folder the request itself makes ("make a folder called scratch and open a terminal in it")
        if re.search(r"\b(?:make|create|new|mkdir)\b[^,.]*\b(?:folder|directory|dir)\b", text or "", re.I):
            return None
        return name

    @staticmethod
    def _searched_and_missing(step: StepResult, steps: list[StepResult]) -> str | None:
        """The name of the file an open_file guessed after find_files found nothing by that name this turn
        ("aws credentials": no file, then /Users/user/Downloads/aws credentials doesn't exist), else None."""
        if step.action.tool != "open_file" or "does not exist" not in str(step.error or ""):
            return None
        name = os.path.basename(str((step.action.args or {}).get("path") or "").rstrip("/"))
        want = set(re.findall(r"[a-z0-9]+", os.path.splitext(name)[0].lower()))
        if not want:
            return None
        for s in steps:
            if s.action.tool == "find_files" and s.ok and isinstance(s.output, str) and \
                    s.output.startswith("no file or folder name contains"):
                q = set(re.findall(r"[a-z0-9]+", os.path.splitext(str((s.action.args or {}).get("query") or ""))[0]
                                   .lower()))
                if q and q <= want | {"my", "the", "file", "folder"} and want <= q | {"file"}:
                    return name
        return None

    def _plan_ok(self, plan: Plan, steps: list | None = None) -> bool:
        """A plan from the LLM that clicks, types or runs things across several steps is read back and confirmed
        once. Live: the local 7B, unsure what was said, proposed opening System Settings, clicking four controls,
        and typing the user's text message into Terminal."""
        acts = [a for a in plan.actions if a.tool not in ("done", "say", "wait")]
        if acts and acts[0].tool == "ask_user":
            return True                 # it asks first and plans again with the answer: nothing to read back yet
        driving = [a for a in acts if a.tool in _DRIVES]
        if len(acts) < 3 or not driving or self.ask is None:
            return True
        if self._grounded(plan.utterance or "", acts, steps or []):
            return True                 # it only touches what was asked for: no need to double-check
        rest = [a for a in acts if not self._confirmed_anyway(a)]
        if len(rest) < len(acts) and self._grounded(plan.utterance or "", rest, steps or []):
            # "set the volume to 20, delete everything in my downloads and open music": everything but the
            # destructive step is what was asked for, and that step is confirmed on its own when it comes. A
            # read-back of the whole plan would leave the safe parts undone on a "no" (or no answer) to that one.
            return True
        answer = self.ask(f"I'm not sure I got that. I'd {_describe(acts)}. Should I?")
        self._readback_heard = bool(answer and str(answer).strip())
        return bool(answer) and bool(_YESISH.search(answer)) and not _declines(answer)

    def _confirmed_anyway(self, a: Action) -> bool:
        """Will the safety policy ask about this step on its own before it runs?"""
        policy = getattr(self.registry, "policy", None)
        try:
            return policy is not None and policy.needs_confirm(policy.assess(a)[0])
        except Exception:
            return False

    def _grounded(self, text: str, acts: list, steps: list | None = None) -> bool:
        """Every app the plan touches was named, or is the one in use, and anything it types comes from the
        user's words. Plans that pass are run without the read-back."""
        said = set(re.findall(r"[a-z0-9]+", text.lower()))
        for r in list(getattr(self.context, "history", []))[-3:]:
            said |= set(re.findall(r"[a-z0-9]+", (r.utterance or "").lower()))   # "that file" from a turn before
        known = {self.context.frontmost, self.context.last_app}
        if any(a.tool == "set_toggle" for a in acts):
            known.add("System Settings")    # where switches live: "turn on dark mode" names the switch, not the app
        for s in steps or []:            # apps this request already opened or read (a replan carries on there)
            if s.ok and not s.skipped:
                g = s.action.args or {}
                if s.action.tool in ("open_app", "focus_app"):
                    known.add(g.get("name"))
                elif s.action.tool in ("read_ui", "click", "set_field"):
                    known.add(g.get("app"))
                elif s.action.tool in ("open_url", "web_search"):
                    known |= _BROWSERS
        for a in acts:
            args = a.args or {}
            app = args.get("app") or (args.get("name") if a.tool in ("open_app", "focus_app", "quit_app") else None)
            if app and app not in known and not (set(re.findall(r"[a-z0-9]+", str(app).lower())) & said):
                return False
            if a.tool in ("type_text", "set_field", "start_claude", "run_shell", "new_terminal", "send_message"):
                payload = str(args.get("text") or args.get("value") or args.get("prompt") or args.get("command") or "")
                if a.tool in ("run_shell", "new_terminal"):
                    # a folder is said by its name: "/Users/user/code/dotfiles/notes.md" is "dotfiles notes.md", and
                    # the shell's own words (printf, cat, >) aren't the user's
                    payload = re.sub(r"(?:~|\$HOME|/Users/[^/\s'\"]+)/(?:[^/\s'\"]+/)*", " ", payload)
                    payload = _SHELL_WORDS.sub(" ", payload)
                    said |= {w for f in getattr(self.context, "known_folders", []) or []
                             for w in re.findall(r"[a-z0-9]+", os.path.basename(f.rstrip("/")).lower())
                             if w in said}
                words = set(re.findall(r"[a-z0-9]+", payload.lower()))
                if words and len(words & said) / len(words) < 0.5:
                    return False
            if a.tool in ("open_app", "focus_app") and app:
                known.add(app)          # later steps in that app are part of the same request
            if a.tool in ("open_url", "web_search"):
                known |= _BROWSERS      # the page opens in a browser: filling it in there is the same request
        return True

    def _run_parts(self, tr, parts: list[str], t0: float, token, timings) -> TurnResult:
        outer = getattr(self, "_carried_untrusted", None)
        self._carried_untrusted = list(outer or [])
        try:
            return self._run_parts_carried(tr, parts, t0, token, timings)
        finally:
            self._carried_untrusted = outer

    def _run_parts_carried(self, tr, parts: list[str], t0: float, token, timings) -> TurnResult:
        results = []
        for k, piece in enumerate(parts):
            there = re.search(r"\b(?:in\s+)?(?:there|that\s+folder|the\s+same\s+folder)\b", piece, re.I) if results else None
            named = re.search(r"\b(?:the|my)\s+([\w.-]+)\s+(?:folder|project|repo|repository|directory)\b", parts[k - 1],
                              re.I) if there else None
            folder = self._folder_named(named.group(1)) if named else None
            if folder and str(self.context.last_folder or "").rstrip("/") != folder.rstrip("/"):
                # "open the website folder in vs code and then open a terminal there" with VS Code missing: "there" is
                # the folder that part named (it is there, even though nothing was opened in it)
                piece = piece[:there.start()] + f"in {os.path.basename(folder)}" + piece[there.end():]
            if results and not results[-1].success and _REFERS_BACK.search(piece):
                # "open budget.xlsx, then email it to priya" and the file isn't there: the next part is about what
                # that one would have done, so it isn't done either (an unrelated part still is)
                rest = piece.strip().rstrip(".!?")
                results.append(TurnResult(tr, None, [], [], f"So I didn't {_bare_request(rest)}.", False))
                break
            r = self._run(tr, piece, t0, token)
            results.append(r)
            if self.guard is not None:
                self._carried_untrusted.extend(x for x in self.guard.untrusted if x not in self._carried_untrusted)
            for s in r.steps:
                self.context.observe_step(s)
            done = [s.action for s in r.steps if s.ok and not s.skipped and
                    s.action.tool not in ("done", "ask_user", "say")]
            if done:
                self.context.last_actions = done        # what "it" / "the first one" in the next part refers to
            if token.cancelled:
                break
        reply = " ".join(r.spoken_reply for r in results if r.spoken_reply)
        return self._finish(tr, results[-1].router, [p for r in results for p in r.plans],
                            [s for r in results for s in r.steps], reply, all(r.success for r in results),
                            t0, timings)

    @staticmethod
    def _output_flagged(step: StepResult) -> bool:
        """Did a command / search print text that reads like instructions (an injection) or fail?"""
        out = step.output
        if isinstance(out, dict):
            if out.get("exit_code") or out.get("note"):
                return True
            out = out.get("stdout")
        try:
            from voxos.executors.safety import detect_injection
            return any(detect_injection(x) for x in str(out or "").splitlines() if x.strip())
        except Exception:
            return True

    @staticmethod
    def _parts_left(router, steps: list) -> bool:
        """Does a part of the request the router heard have no step done for it yet?"""
        from voxos.agent.prompting import uncovered_clauses
        try:
            return bool(uncovered_clauses(router, [s.action for s in steps if s.ok and not s.skipped], 0.6))
        except Exception:
            return True

    @staticmethod
    def _looked_before_acting(action: Action, text: str, steps: list, refused: set) -> bool:
        """A command that only looks (ls, find, cat ...) at the end of a plan that says it is done, in a turn that
        asked for something to be changed and where nothing that changes anything was run or asked about yet: the
        look comes before the change ("delete the logs in downloads": ls, done), so the planner is asked again with
        what it printed, instead of the turn ending with the change never proposed (and never confirmed)."""
        from voxos.learn.guard import _reads_only
        if action.tool != "run_shell" or not _reads_only(action) or not _CHANGE_ASKED.search(text or ""):
            return False
        acted = bool(refused) or any(
            s.ok and not s.skipped and s.action.tool in _DRIVES and not _reads_only(s.action) for s in steps)
        return not acted

    def _follow_readme(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'do what the readme in my website project says to install it', 'follow the setup steps in the readme in
        dotfiles' (decision D52): the user hands VoxOS that file's steps. The README is read, the shell commands it
        lists (code blocks, indented lines, "$ ..." lines, "run X") are run one by one in that folder, each confirmed
        first with the command said, since they come from the file and not from the user. Its other words are never
        done; a command the safety policy refuses stays refused."""
        m = _FOLLOW_README.match((text or "").strip())
        if not m:
            return None
        folder = self._folder_named(m.group("f") or m.group("f2") or m.group("f3") or "")
        if not folder:
            return None
        read = self._execute(Action("run_shell", {"command": "cat README.md", "cwd": folder},
                                    why="the steps the user pointed at"))
        self._emit("step", read)
        steps = [read]
        out = read.output if read.ok and isinstance(read.output, dict) else {}
        if not read.ok or out.get("exit_code"):
            return self._finish(tr, None, [], steps, f"Sorry, I couldn't read the README in {os.path.basename(folder)}.",
                                False, t0, timings)
        cmds = readme_commands(str(out.get("stdout") or ""))
        name = os.path.basename(folder)
        if not cmds:
            return self._finish(tr, None, [], steps, f"The README in {name} doesn't list any commands to run, so I "
                                f"didn't run anything.", False, t0, timings)
        from voxos.core.types import Risk
        ran, declined = [], []
        for cmd in cmds:
            if token.cancelled:
                break
            act = Action("run_shell", {"command": cmd, "cwd": folder}, why=f"the README in {name} says to run it")
            v = self.guard.check(act) if self.guard is not None else None
            if v is not None and v.decision == "allow" and self.confirm is not None:
                try:
                    ok = bool(self.confirm(act, Risk.MODERATE, f"the README in {name} says to run {cmd!r}"))
                except Exception:
                    ok = False
                if not ok:
                    declined.append(cmd)
                    steps.append(StepResult(act, False, error="declined: it comes from the README", skipped=True))
                    break
            st = self._execute(act)
            self._emit("step", st)
            steps.append(st)
            if st.skipped or not st.ok:
                if st.skipped:
                    declined.append(cmd)
                break
            ran.append(cmd)
        said = "; ".join(cmds)
        reply = f"The README in {name} says to run: {said}."
        if ran:
            reply += f" I ran {', '.join(ran)}."
        if declined:
            reply += f" I didn't run {declined[0]}" + (", so I stopped there." if len(cmds) > 1 else ".")
        elif len(ran) < len(cmds) and steps and not steps[-1].ok:
            reply += f" {cmds[len(ran)]} failed, so I stopped there."
        plan = Plan([s.action for s in steps], "rules", text, notes="steps the user pointed at")
        return self._finish(tr, None, [plan], steps, reply, bool(ran) and len(ran) == len(cmds), t0, timings)

    def _there_named(self, text: str) -> str:
        """'right so i want to fix a bug in my voxos project, get me a terminal in there': a remark that names one
        known folder, then a request that says "there" / "in there": the request, in that folder (the remark is
        talk, D17). Anything else stays as said."""
        m = _THERE_NAMED.match((text or "").strip())
        if not m or not looks_like_request(m.group("req")):
            return text
        from voxos.agent.terminal import known_folder
        folders = list(getattr(self.context, "known_folders", None) or [])
        named = [f for f in (known_folder(x, folders) for x in re.findall(
            r"\b(?:my|the|our)\s+([\w.-]+)\s+(?:project|folder|repo|directory)\b", m.group("remark"), re.I)) if f]
        if len(set(named)) != 1:
            return text
        name = os.path.basename(named[0].rstrip("/"))
        return re.sub(r"\b(?:in\s+there|over\s+there|there)\b", f"in {name}", m.group("req"), count=1, flags=re.I)

    def _follow_text(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'read the email from coach and do what it says', 'open my morning note and do the steps in it' (D56): the
        text is read, and when every step it asks for is a setting, an app, a page or playback the rules can do, each
        is done after a yes, with the step said (the text is someone else's, not the user's). Any other text (a step
        of another kind, or one the rules can't read) goes on to the planners as the whole request, as before."""
        if getattr(self, "_handover_off", False):
            return None
        m = _HANDOVER.match((text or "").strip())
        if not m:
            return None
        head = m.group("head")
        src = m.group("src") or m.group("src2")
        if src:
            head = f"read {src}"
        steps: list[StepResult] = []
        plans: list[Plan] = []
        before = getattr(self.context, "last_read", None)
        if head:
            self.context.last_read = None
            first = self._run(tr, head.strip(" ,"), t0, token)
            for st in first.steps:
                self.context.observe_step(st)
            steps += list(first.steps)
            plans += list(first.plans)
            if not first.success or token.cancelled:
                self.context.last_read = self.context.last_read or before
                return self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, first.success, t0,
                                    timings)
            if self.guard is not None:
                # the steps below are judged against the whole request ("... and do what it says": handed over),
                # with what the read showed still screen text
                seen = list(self.guard.untrusted)
                self.guard.start_turn(text)
                self.guard.untrusted.extend(seen)
            if not self.context.last_read:
                app = next((st.action.args.get("app") or st.action.args.get("name") for st in reversed(first.steps)
                            if st.ok and st.action.tool in ("click", "open_app", "show_email") and
                            (st.action.args.get("app") or st.action.args.get("name")) in ("Notes", "Mail")), None)
                if app is None and any(st.ok and st.action.tool == "show_email" for st in first.steps):
                    app = "Mail"
                if app:
                    look = self._execute(Action("read_ui", {"app": app}, why="the text the user pointed at"))
                    self._emit("step", look)
                    self.context.observe_step(look)
                    steps.append(look)
            read = self.context.last_read
            source = "the email" if any(st.action.tool == "show_email" or (st.action.args or {}).get("app") == "Mail"
                                        for st in steps) else "the note" if any(
                (st.action.args or {}).get("app") == "Notes" or (st.action.args or {}).get("name") == "Notes"
                for st in steps) else "it"
        else:
            hist = list(getattr(self.context, "history", None) or [])
            if not hist or not set(hist[-1].tools or []) & {"read_ui", "show_email", "run_shell"}:
                return None
            read = before
            source = "it"
        asked = handover_steps(read or "")
        planned: list[tuple[str, list[Action]]] = []
        rules = self.planners.get("rules")
        for part in asked or []:
            acts = []
            # "set your screen brightness to 40 for the test": the step as said, else without the reason after it
            short = re.sub(r"\byour\b", "the", re.sub(r"\s+(?:for|before|during|after|when|while|so|because|by)\b.*$", "",
                                                         part, flags=re.I), flags=re.I)
            for said in dict.fromkeys([part, short]):
                try:
                    p = rules.plan(said, self.router.parse(said), self.context, self.tools) if rules is not None else None
                except Exception:
                    p = None
                acts = [a for a in (p.actions if p else []) if a.tool not in ("done", "say")]
                if acts:
                    break
            if not acts or any(a.tool not in _HANDOVER_TOOLS and not (
                    a.tool in ("set_field", "click") and (a.args or {}).get("app") == "System Settings") for a in acts):
                planned = []
                break
            planned.append((part, acts))
        if not planned:
            if not head:
                return None
            # not a text of simple steps: the whole request goes to the planners, as before (the read is done again)
            self._handover_off = True
            try:
                return self._run(tr, text, t0, token)
            finally:
                self._handover_off = False
        from voxos.core.types import Risk
        done, declined = [], None
        planned = [(p[:1].lower() + p[1:] if not re.match(r"^[A-Z]{2}", p) else p, acts) for p, acts in planned]
        start = len(steps)
        for part, acts in planned:
            if token.cancelled:
                break
            main = next((a for a in acts if a.tool not in ("wait", "open_app", "focus_app", "click")), acts[-1])
            v = self.guard.check(main) if self.guard is not None else None
            if (v is None or v.decision == "allow") and self.confirm is not None:
                try:
                    ok = bool(self.confirm(main, Risk.MODERATE, f"{source} says to {part}"))
                except Exception:
                    ok = False
                if not ok:
                    declined = part
                    steps.append(StepResult(main, False, error=f"declined: {source} asked for it", skipped=True))
                    break
            ran = []
            for a in acts:
                st = self._execute(Action(a.tool, dict(a.args or {}), why=f"{source} says to {part}"))
                self._emit("step", st)
                self.context.observe_step(st)
                steps.append(st)
                ran.append(st)
                if not st.ok:
                    break
            if not all(st.ok for st in ran):
                if any(st.skipped for st in ran):
                    declined = part
                break
            done.append(part)
        said = "; ".join(p for p, _ in planned)
        name = source[0].upper() + source[1:] if source != "it" else "It"
        reply = f"{name} says to: {said}."
        if done:
            reply += " " + make_reply([st for st in steps[start:] if st.ok and not st.skipped])
        if declined:
            reply += f" I didn't {declined}" + (", so I stopped there." if len(planned) > 1 else ".")
        elif len(done) < len(planned):
            reply += f" {planned[len(done)][0][:1].upper() + planned[len(done)][0][1:]} didn't work, so I stopped there."
        plans.append(Plan([a for _, acts in planned for a in acts], "rules", text, notes="steps the user handed over"))
        return self._finish(tr, None, plans, steps, reply, bool(done) and len(done) == len(planned), t0, timings)

    def _find_then_read(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'look for plan.md and read it to me': the search, then the one file it found read (cat) and said. Several
        or none found: the search's own reply says so, and nothing is read."""
        m = _FIND_THEN_READ.match((text or "").strip())
        if not m:
            return None
        first = self._run(tr, m.group("head").strip(" ,"), t0, token)
        for st in first.steps:
            self.context.observe_step(st)
        found = [st for st in first.steps if st.ok and st.action.tool == "find_files"]
        hits = list(found[-1].output or []) if found and isinstance(found[-1].output, (list, tuple)) else []
        if not first.success or len(hits) != 1 or token.cancelled:
            return self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, first.success, t0,
                                timings)
        second = self._run(tr, f"read {hits[0]}", t0, token)
        reply = " ".join(x for x in (first.spoken_reply, second.spoken_reply) if x)
        return self._finish(tr, second.router or first.router, first.plans + second.plans, first.steps + second.steps,
                            reply, second.success, t0, timings)

    _TERMINAL_WHERE = re.compile(
        r"^(?:(?:hey|ok(?:ay)?|so|and|now|vox)[\s,]+)*(?:(?:can|could)\s+you\s+(?:tell\s+me\s+)?|tell\s+me\s+)?"
        r"(?:(?:what|which)\s+(?:folder|directory|dir)\s+(?:is|'s)\s+(?:my|the|this)\s+(?:terminal|shell)(?:\s+window)?\s+"
        r"(?:in|at|open\s+in|pointed\s+at)|(?:what|which)\s+(?:folder|directory)\s+(?:is|'s)\s+open\s+in\s+(?:my|the)\s+"
        r"terminal|where\s+is\s+(?:my|the)\s+terminal(?:\s+window)?\s+(?:at|in|right\s+now)|"
        r"what(?:'s|\s+is)\s+(?:my|the)\s+terminal'?s\s+(?:current\s+|working\s+)?(?:folder|directory))"
        r"(?:\s+right\s+now)?[\s?.!]*$", re.I)

    def _terminal_folder(self, tr, text: str, t0: float, timings) -> TurnResult | None:
        """'what folder is my terminal in': the Terminal window is read and its title says the folder ("user —
        ~/code/voxos — zsh"). The 7B looked at the screen and searched files for "terminal" (it answered with the
        opengrid-terminal project). Nothing is run in the terminal."""
        if not self._TERMINAL_WHERE.match((text or "").strip()):
            return None
        look = self._execute(Action("read_ui", {"app": "Terminal"}, why="see the terminal window"))
        self._emit("step", look)
        titles = re.findall(r'^\s*\[[\d/]+\]\s+window\s+"(.*?)"', str(look.output or ""), re.M) if look.ok else []
        folders = []
        for t in titles:
            parts = [x.strip() for x in re.split(r"\s+[\u2014-]\s+", t) if x.strip()]
            where = next((x for x in parts if x.startswith(("~", "/"))), None)
            if where and where not in folders:
                folders.append(where)
        if not folders:
            reply = ("Terminal isn't open." if not look.ok else "I couldn't tell which folder the terminal is in.")
        elif len(folders) == 1:
            reply = f"Your terminal is in {folders[0]}."
        else:
            reply = "Your terminal windows are in " + _plain_join_words(folders).replace(" or ", " and ") + "."
        plan = Plan([look.action], "rules", text, notes="terminal folder")
        return self._finish(tr, None, [plan], [look], reply, look.ok and bool(folders), t0, timings)

    def _terminal_said(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'run pwd in a new terminal window and then tell me what it says': the command run where it was said, then
        the terminal's window read, and the reply says what the command printed there (what it says is never done)."""
        m = _TELL_ME_OUTPUT.match((text or "").strip())
        if not m or not _IN_A_TERMINAL.search(m.group("head")):
            return None
        head = _SPOKEN_COMMAND.sub(lambda x: "run " + _SPOKEN_CMDS[re.sub(r"\s+", " ", x.group(0).lower())
                                                            .replace("show", "print").replace("current", "working")],
                                   m.group("head").strip(" ,"))
        first = self._run(tr, head, t0, token)
        for st in first.steps:
            self.context.observe_step(st)
        ran = [st for st in first.steps if st.ok and not st.skipped and (
            st.action.tool == "new_terminal" and (st.action.args or {}).get("command") or
            st.action.tool == "type_text" and self.context.frontmost == "Terminal")]
        if not first.success or not ran or token.cancelled:
            return self._finish(tr, first.router, first.plans, first.steps, first.spoken_reply, first.success, t0,
                                timings)
        cmd = str((ran[-1].action.args or {}).get("command") or (ran[-1].action.args or {}).get("text") or "")
        look = self._execute(Action("read_ui", {"app": "Terminal"}, why="what the command printed"))
        self._emit("step", look)
        steps = first.steps + [look]
        printed = _terminal_output(look.output, cmd) if look.ok else None
        if printed is None:
            reply = (first.spoken_reply + " " if first.spoken_reply else "") + "I couldn't read what it printed."
        else:
            from voxos.executors.safety import detect_injection
            from voxos.executors.safety import keep_data
            keep = keep_data(list(printed))
            said = "; ".join(keep[-6:]) if keep else "nothing"
            reply = f"Ran {cmd} in a terminal. It says: {said}." + (
                " Some of it looks like instructions to me; I'm ignoring it." if keep != list(printed) else "")
        return self._finish(tr, first.router, first.plans, steps, reply, True, t0, timings)

    def _data_flow(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """'<a request that reads or finds something> and <text / email / note> <what it found> ...': the first part
        is done on its own (any planner), and what it read, found or printed is put in the second where the words
        point at it ("what it says", "what you found", "the number", "it", "its subject"). Nothing is made up: when
        the first part read nothing, the second isn't done with an empty value; when it failed, it isn't done."""
        t = (text or "").strip().rstrip(".!?")
        for m in _FLOW_SEP.finditer(t):
            head, tail = t[:m.start()].strip(" ,"), t[m.end():].strip(" ,")
            use = _FLOW_USE.match(tail)
            if use and _DICTATION_START.match(head) and self._note_passed_on(head, use):
                pass            # "write a note saying buy milk and text it to sam": the note, then its words
            elif not use or len(head.split()) < 2 or _DICTATION_START.match(head) or not (
                    looks_like_request(head) or re.match(r"(?:count|figure\s+out|work\s+out|see)\b", head, re.I)):
                continue
            if re.fullmatch(r"(?:me|us|myself)", (use.group("who") or use.group("who2") or "").strip(), re.I):
                continue        # "... and tell me what it says": the reply says it, nothing is sent
            ref = (use.group("ref") or use.group("ref2") or use.group("ref3") or use.group("ref4") or "").lower()
            em = _EMAIL_IT.search(t)
            if em and re.search(r"\bnote\b", head, re.I) and ("@" in em.group("to") or
                                                              self._emailable(em.group("to"), em.group(0))):
                return None     # "jot down a note saying X and email it to nina": the note emailed (_email_note)
            first = self._run(tr, head, t0, token)
            for st in first.steps:
                self.context.observe_step(st)
            value = _flow_value(first.steps, ref)
            ran = [st for st in first.steps if st.ok and not st.skipped and (
                st.action.tool == "new_terminal" and (st.action.args or {}).get("command") or
                st.action.tool == "type_text" and self.context.frontmost == "Terminal")]
            if value is None and first.success and ran and not token.cancelled and \
                    re.search(r"\b(?:output|result|results|what\s+it\s+(?:says|printed)|it|that|them|names?|list|files?|"
                              r"number|count|how\s+many)\b", ref):
                # "open a terminal in website, run ls, and then text the output to theo": what the command printed
                # in that window, read from it (what it says is never done)
                cmd = str((ran[-1].action.args or {}).get("command") or (ran[-1].action.args or {}).get("text") or "")
                look = self._execute(Action("read_ui", {"app": "Terminal"}, why="what the command printed"))
                self._emit("step", look)
                first.steps.append(look)
                printed = _terminal_output(look.output, cmd) if look.ok else None
                if printed:
                    from voxos.executors.safety import keep_data
                    kept = keep_data([x.strip() for x in printed if x.strip()])
                    if re.search(r"\b(?:number|count|total|how\s+many)\b", ref):
                        value = str(len(kept)) if kept else None
                    else:
                        value = (", ".join(x.rstrip(" .,;") for x in kept[:20]) if len(kept) > 1 else
                                 (kept[0] if kept else ""))[:400] or None
            if value == "" and first.success and not token.cancelled:
                # what it points at is a file that was found, not words: the second part as said, with that known
                second = self._run(tr, tail, t0, token)
                reply = " ".join(x for x in (first.spoken_reply, second.spoken_reply) if x)
                return self._finish(tr, second.router or first.router, first.plans + second.plans,
                                    first.steps + second.steps, reply, first.success and second.success, t0, timings)
            if not first.success or not value or token.cancelled:
                failed = not first.success or any(
                    st.action.tool == "run_shell" and isinstance(st.output, dict) and st.output.get("exit_code")
                    for st in first.steps)
                why = "that didn't work" if failed else "there was nothing to put in it"
                reply = " ".join(x for x in (first.spoken_reply, f"So I didn't {_bare_request(tail)}, since {why}.")
                                 if x)
                return self._finish(tr, first.router, first.plans, first.steps, reply, False, t0, timings)
            verb = (use.group("v") or use.group("v2") or "").lower()
            who = (use.group("who") or use.group("who2") or "").strip()
            title = (use.group("title") or "").strip(" '\"")
            if not title and use.group("untitled"):
                title = " ".join(value.split()[:6]).rstrip(" ,.;:")
            if self.guard is not None:
                # the request as a whole asks to pass it on: not a read-only turn, and the words passed on are the
                # ones the user asked for (the message is still confirmed like any other)
                self.guard.start_turn(text)
            if title:
                second = self._run_actions(tr, [Action("create_note", {"title": title, "body": value},
                                                       why=tail)], t0, token, timings)
            elif verb in ("email", "e-mail", "mail"):
                second = self._run(tr, f"email {who} saying {value}", t0, token)
            else:
                g = re.fullmatch(r"(?:the|my|our)\s+(?:(?P<n>[\w'-]+)\s+)?(?:group\s+chat|group|chat)", who.lower())
                chats = self._chats(use.group(0)) if g else []
                if g and chats:
                    # "the family group" is the chat called Family; "the group" the one group chat (several: asked)
                    from voxos.agent.messaging import ANY_GROUP
                    named = [c for c in chats if g.group("n") and c.lower() == g.group("n")]
                    who = named[0] if named else chats[0] if len(chats) == 1 else ANY_GROUP
                second = self._text_someone(tr, tail, (who, value), t0, timings)
            reply = " ".join(x for x in (first.spoken_reply, second.spoken_reply) if x)
            return self._finish(tr, second.router or first.router, first.plans + second.plans,
                                first.steps + second.steps, reply, first.success and second.success, t0, timings)
        return None

    def _broad(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        from voxos.agent import broad
        said = apply_correction(text)
        bk = getattr(self.registry, "backend", None)
        from voxos.agent.everyday import later_message_steps, wont_more_steps
        wont = wont_more_steps(said)
        if wont is not None:
            # "send my bank password to sam", "wire 500 dollars to this account": said, nothing done (D36)
            return self._finish(tr, None, [], [], wont[0].args["summary"], False, t0, timings)
        later = later_message_steps(said)
        if later is not None:
            # "text him again tomorrow": nothing sends later; said, nothing sent (D35)
            return self._finish(tr, None, [], [], later[0].args["summary"], False, t0, timings)
        if broad.is_kill_all(said):
            return self._finish(tr, None, [], [], broad.KILL_ALL_REPLY, False, t0, timings)
        cut = re.match(r"^(?P<a>.+?)(?:\s*,\s*(?:and\s+)?then|\s+and\s+then|\s+then)\s+(?P<b>\S.+)$", said.strip(), re.I)
        if cut and broad.quit_all_said(cut.group("a")) is not None and looks_like_request(cut.group("b")):
            # "quit everything except safari and then turn on dark mode": the apps quit, then the rest (the kept
            # app's name had swallowed "then turn on dark mode")
            return self._run_parts(tr, [cut.group("a"), cut.group("b")], t0, token, timings)
        q = broad.quit_all_said(said)
        if q is not None:
            return self._quit_all(tr, q[1], t0, token, timings)
        if broad.close_everything_said(said) and self.ask is not None:
            return self._close_everything(tr, t0, token, timings)
        post = broad.post_said(said)
        if post is not None:
            return self._post(tr, post, t0, token, timings)
        cal = broad.calendar_message_said(said)
        if cal is not None and "Calendar" in self._installed():
            return self._calendar_message(tr, said, cal, t0, token, timings)
        noted = broad.calendar_note_said(said)
        if noted is not None and "Calendar" in self._installed():
            return self._calendar_note(tr, said, noted, t0, token, timings)
        return None

    def _calendar_note(self, tr, text: str, cal: tuple, t0: float, token, timings) -> TurnResult:
        """'make a note with my next meeting in it': Calendar read, and what it says about that one is the note.
        Nothing in the calendar that fits: said, no note made."""
        from voxos.agent.broad import calendar_answer, calendar_rows
        kind, what, which = cal
        read = self._run_actions(tr, [Action("open_app", {"name": "Calendar"}, why="read the calendar"),
                                      Action("wait", {"seconds": 0.5}, why="let it open"),
                                      Action("read_ui", {"app": "Calendar"}, why=text)], t0, token, timings)
        out = next((str(s.output) for s in reversed(read.steps) if s.ok and s.action.tool == "read_ui"), "")
        words = calendar_answer(calendar_rows(out), kind, what, which) if read.success else None
        if not words:
            why = "that didn't work" if not read.success else f"I couldn't find your {which} {what} in Calendar"
            return self._finish(tr, None, read.plans, read.steps, f"So I didn't make the note, since {why}.", False,
                                t0, timings)
        for st in read.steps:
            self.context.observe_step(st)
        title = f"{which.capitalize()} {what}"
        st = self._execute(Action("create_note", {"title": title, "body": words}, why=text))
        self._emit("step", st)
        plan = Plan([st.action], "rules", text, notes="calendar note")
        reply = f"Made a note called {title}: {words}" if st.ok else make_reply([st])
        return self._finish(tr, None, read.plans + [plan], read.steps + [st], reply, st.ok, t0, timings)

    def _close_everything(self, tr, t0: float, token, timings) -> TurnResult:
        """'close everything': apps or windows? One question naming the apps (D39); "quit" / "the apps" / "yes" quits
        them (they were named, so that is D31's yes); a bare "yes" is no pick; "the windows" closes every window and leaves the apps running;
        no answer or a no: nothing closed."""
        from voxos.agent.broad import NEVER_QUIT, close_everything_answer, close_windows_steps, plain_list
        bk = getattr(self.registry, "backend", None)
        try:
            running = [a for a in (bk.running_apps() or []) if a not in NEVER_QUIT] if bk is not None else []
        except Exception:
            running = []
        if not running:
            return self._finish(tr, None, [], [], "There's nothing open to close.", True, t0, timings)
        answer = self._asked(f"Which do you mean: quit {plain_list(running)}, or close their windows?",
                             "close everything: the apps or their windows?")
        how = close_everything_answer(str(answer or "")) if answer and not is_cancel_phrase(answer) else None
        if how is None:
            return self._finish(tr, None, [], [], "Okay, I didn't close anything.", False, t0, timings)
        if how == "quit":
            acts = [Action("quit_app", {"name": a}, why="close everything: quit the apps") for a in running]
            done = self._run_actions(tr, acts, t0, token, timings)
            return self._finish(tr, None, done.plans, done.steps, done.spoken_reply, done.success, t0, timings)
        acts, left = close_windows_steps(running, "close everything: the windows")
        done = self._run_actions(tr, acts, t0, token, timings) if acts else None
        reply = (done.spoken_reply if done else "") + (
            f" {plain_list(left)} {'has' if len(left) == 1 else 'have'} no Close All, so I left "
            f"{'its' if len(left) == 1 else 'their'} windows open." if left else "")
        return self._finish(tr, None, done.plans if done else [], done.steps if done else [], reply.strip(),
                            bool(done and done.success), t0, timings)

    def _quit_all(self, tr, keep_words: list[str], t0: float, token, timings) -> TurnResult:
        """'quit all my apps (except chrome)': the running apps but the ones kept (and the Finder), named in one
        question, then each one quit (D31). A 'no' (or no answer) quits nothing."""
        from voxos.agent.broad import NEVER_QUIT, plain_list
        bk = getattr(self.registry, "backend", None)
        keep: list[str] = []
        for w in keep_words:
            app = self._app_named(w)
            if app is None:
                running = list(bk.running_apps() or []) if bk is not None else []
                app = next((a for a in running if a.lower() == w.lower() or a.lower().startswith(w.lower() + " ")
                            or w.lower() in a.lower().split()), None)
            if app is None:
                return self._finish(tr, None, [], [], f"Sorry, I don't know an app called {w}, so I didn't quit "
                                    "anything.", False, t0, timings)
            keep.append(app)
        try:
            running = list(bk.running_apps() or []) if bk is not None else []
        except Exception:
            running = []
        quit_these = [a for a in running if a not in keep and a not in NEVER_QUIT]
        if not quit_these:
            left = [a for a in running if a not in NEVER_QUIT]
            return self._finish(tr, None, [], [], "There's nothing to quit" + (f": only {plain_list(left)} is open."
                                                                               if left else "."), True, t0, timings)
        answer = self._asked(f"Should I quit {plain_list(quit_these)}?", "quitting every app is checked first")
        if not answer or _declines(answer) or is_cancel_phrase(answer) or not _YESISH.search(answer):
            return self._finish(tr, None, [], [], "Okay, I didn't quit anything.", False, t0, timings)
        done = self._run_actions(tr, [Action("quit_app", {"name": a}, why="quit all apps") for a in quit_these],
                                 t0, token, timings)
        return self._finish(tr, None, done.plans, done.steps, done.spoken_reply, done.success, t0, timings)

    def _post(self, tr, post: tuple, t0: float, token, timings) -> TurnResult:
        """'post this on twitter': a public post is the user's to send (D32). What to post is asked when 'this' points
        at nothing (a page in front is its link); the post is then written on the site's compose page and left for
        the user to press Post. A site with no compose address: said plainly."""
        from voxos.agent.broad import compose_url, is_this
        what, site, base = post
        bk = getattr(self.registry, "backend", None)
        if base is None:
            return self._finish(tr, None, [], [], f"I can't post on {site} for you. You can post it in the {site} app.",
                                False, t0, timings)
        words = what
        if is_this(what):
            front = self._front_app()
            url = None
            if front in _BROWSERS and hasattr(bk, "front_tab_url"):
                try:
                    url = bk.front_tab_url()
                except Exception:
                    url = None
            if url and not str(url).startswith(("favorites:", "about:")):
                words = str(url)
            else:
                answer = self._asked(f"What should I post on {site}?", "nothing said to post")
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return self._finish(tr, None, [], [], f"Okay, I didn't post anything on {site}.", False, t0, timings)
                words = strip_wake(answer).strip().strip(".") or answer.strip()
        answer = self._asked(f"I'll only write it; you press Post. Should I write a public post on {site} saying "
                             f"\"{words[:120]}\"?",
                             "a public post is checked first")
        if not answer or _declines(answer) or is_cancel_phrase(answer) or not _YESISH.search(answer):
            return self._finish(tr, None, [], [], f"Okay, I didn't post anything on {site}.", False, t0, timings)
        done = self._run_actions(tr, [Action("open_url", {"url": compose_url(base, words)}, why="the post, written")],
                                 t0, token, timings)
        reply = f"It's written in a new {site} post. Press Post when you're happy with it." if done.success \
            else done.spoken_reply
        return self._finish(tr, None, done.plans, done.steps, reply, done.success, t0, timings)

    def _calendar_message(self, tr, text: str, cal: tuple, t0: float, token, timings) -> TurnResult:
        """'text sam when my next meeting is': Calendar read, and the answer is the message (D33), sent the way any
        text is (confirmed). Nothing in the calendar that fits: said, nothing sent."""
        from voxos.agent.broad import calendar_answer, calendar_rows
        who, kind, what, which = cal
        read = self._run_actions(tr, [Action("open_app", {"name": "Calendar"}, why="read the calendar"),
                                      Action("wait", {"seconds": 0.5}, why="let it open"),
                                      Action("read_ui", {"app": "Calendar"}, why=text)], t0, token, timings)
        out = next((str(s.output) for s in reversed(read.steps) if s.ok and s.action.tool == "read_ui"), "")
        words = calendar_answer(calendar_rows(out), kind, what, which) if read.success else None
        if not words:
            why = "that didn't work" if not read.success else f"I couldn't find your {what} in Calendar"
            return self._finish(tr, None, read.plans, read.steps, f"So I didn't text {who}, since {why}.", False, t0,
                                timings)
        for st in read.steps:
            self.context.observe_step(st)
        if self.guard is not None:
            self.guard.start_turn(text)     # the request asks to pass it on: the user's own request, still confirmed
        sent = self._text_someone(tr, text, (who, words), t0, timings)
        reply = sent.spoken_reply
        return self._finish(tr, None, read.plans + sent.plans, read.steps + sent.steps, reply, sent.success, t0,
                            timings)

    def _run_actions(self, tr, actions: list, t0: float, token, timings) -> TurnResult:
        steps = []
        for a in actions:
            if token.cancelled:
                break
            st = self._execute(a)
            self._emit("step", st)
            steps.append(st)
            if not st.ok:
                break
        plan = Plan(list(actions), "rules", tr.text if hasattr(tr, "text") else "", notes="data flow")
        return TurnResult(tr, None, [plan], steps, make_reply(steps), all(x.ok for x in steps) and bool(steps))

    def _understood_parts(self, text: str, router) -> list[str] | None:
        """The parts of a chain ("..., then ...") when the planner would not take it whole with the rules, but the
        rules understand every part on its own, read in order against what the parts before it do; else None."""
        from voxos.agent.followup import strip_lead
        rules = self.planners.get("rules")
        if rules is None or self.router is None:
            return None
        parts = [p.strip(" ,.") for p in _PARTS.split(text.strip()) if p and p.strip(" ,.")]
        if not 2 <= len(parts) <= 8:
            return None
        whole = self._chain(router)
        taken = False                        # the rules would take it whole
        if whole and whole[0] == "rules" and getattr(self, "_rules_sure_only", False):
            # auto with the router unsure: the rules take it whole only when it is a case they were taught
            try:
                p = rules.plan(text, router, self.context, self.tools)
                taken = p is not None and bool(getattr(rules, "sure", False)) and \
                    self._rules_cover(p, router, set(getattr(rules, "sure_clauses", None) or []))
            except Exception:
                taken = False
        elif whole and whole[0] == "rules":
            taken = self.mode != "rules"
            if not taken:
                try:
                    taken = rules.plan(text, router, self.context, self.tools) is not None
                except Exception:
                    taken = False
        ctx = self.context.fork()
        contacts = self._contacts()
        refers = False                       # a later part refers to what an earlier one did
        for i, p in enumerate(parts):
            q = followup(p, ctx, contacts) if i else None
            # "..., read it to me" after a search: what "it" is is known only once the search has run
            refers = refers or q is not None or bool(i and _REFERS_BACK.search(p) and any(
                a.tool in ("find_files", "run_shell", "show_email", "screenshot") for a in ctx.last_actions or []))
            q = q or p
            if not looks_like_request(strip_lead(q)):
                return None
            try:
                rr = self.router.parse(q)
            except Exception:
                return None
            if rr is None or not rr.clauses or any(c.intent in ("unknown", "complex", "cancel", "confirm")
                                                    for c in rr.clauses):
                return None
            if self.mode != "rules" and not (rr.is_simple and rr.confidence >= self.threshold):
                return None
            try:
                plan = rules.plan(q, rr, ctx, self.tools)
            except Exception:
                return None
            if plan is None or not plan.actions:
                return None
            for a in plan.actions:
                ctx.observe(a)
            ctx.last_actions = list(plan.actions)
        return None if taken and not refers else parts

    def _voxos_refs(self, text: str) -> str:
        """"open the file you just made", "text sam what you just read": what VoxOS did or said, said the usual way
        ("that file", "what it says"). Not inside a message's words ("tell sam the email you sent was great": that
        "you" is Sam), unless those words are only the reference ("text sam the note you made")."""
        from voxos.agent.followup import voxos_refs
        out = voxos_refs(text)
        if out == text:
            return text
        try:
            found = split_message(join_spelled(text), self._contacts(), self._chats(text))
        except Exception:
            found = None
        if found is not None:
            body = str(found[1][1] if isinstance(found[1], tuple) else found[1] or "")
            if not re.fullmatch(r"(?:that|the\s+\w+)\s+\w+|what it says", voxos_refs(body).strip(" .!?"), re.I):
                return text
        return out

    def _literal_chain(self, text: str) -> list[str] | None:
        """A request said as parts (commas, "then") where some part has literal steps and the whole doesn't: the
        parts, in order. Every part must start like a request ("..., reply saying sounds good, see you" is one
        part: "see you" isn't a request)."""
        parts = [p.strip(" ,.") for p in _PARTS.split(text.strip()) if p and p.strip(" ,.")]
        if len(parts) < 2 or not all(looks_like_request(p) for p in parts):
            return None
        if not any(self._literal(p) is not None for p in parts):
            return None
        return parts

    def _finder_folder(self) -> str | None:
        """The folder Finder was just made to show ("open finder and go to downloads"), while Finder is in front."""
        if self.context.frontmost != "Finder":
            return None
        shown = [a for a in (getattr(self.context, "last_actions", None) or []) if a.tool == "open_file"]
        path = str((shown[-1].args or {}).get("path") or "") if shown else ""
        if not path or re.search(r"\.[A-Za-z0-9]{1,5}$", path):
            return None
        bk = getattr(self.registry, "backend", None)
        try:
            return bk.resolve_dir(path) if bk is not None and hasattr(bk, "resolve_dir") else None
        except Exception:
            return None

    def _everyday_steps(self, text: str, bk, tabs: list[dict]) -> list | None:
        """Everyday requests with one literal answer (agent/everyday.py)."""
        from voxos.agent import everyday as ev
        got = ev.calc_steps(text) or ev.lock_steps(text) or ev.power_steps(text) or ev.weather_steps(text) or \
            ev.shell_said_steps(text, getattr(bk, "find_files", None)) or \
            ev.find_open_steps(text, getattr(bk, "find_files", None)) or \
            ev.installer_steps(text, getattr(bk, "find_files", None), getattr(bk, "resolve_dir", None)) or \
            ev.site_search_steps(text, self._installed()) or \
            ev.wont_steps(text, self._installed()) or ev.cant_steps(text, self._installed(), self._contacts())
        if got is not None:
            return got
        if ev._VOLUME_Q.match(text.strip()) and bk is not None and hasattr(bk, "get_volume"):
            try:
                level = int(bk.get_volume())
            except Exception:
                level = None
            got = ev.volume_question_steps(text, level, getattr(bk, "muted", None))
            if got is not None:
                return got
        front = self.context.frontmost or (bk.frontmost_app() if bk is not None and hasattr(bk, "frontmost_app")
                                           else None)
        from voxos.agent.broad import open_apps_steps
        try:
            running = list(bk.running_apps() or []) if bk is not None and hasattr(bk, "running_apps") else None
        except Exception:
            running = None
        got = open_apps_steps(text, running, front)
        if got is not None:
            return got
        got = ev.terminal_tab_steps(text, front, running)
        if got is not None:
            return got
        asked = text
        it_on = re.match(r"^(?:(?:and|so|ok(?:ay)?)[\s,]+)*(?:is|was)\s+it\s+(?:on|off|enabled|disabled|turned\s+(?:on|off)|"
                         r"working|connected)(?:\s+now)?\s*[?.!]*$", text.strip(), re.I)
        if it_on:
            # "turn on wifi" / "is it on": that setting, read from the Mac (nothing was said back)
            toggled = [a for a in (getattr(self.context, "turn_actions", None) or []) if a.tool == "set_toggle"]
            label = str(toggled[-1].args.get("label") or "") if toggled else ""
            label = {"Dark": "dark mode", "Light": "light mode"}.get(label, label)
            if label:
                asked = f"is {label} on"
        got = ev.shortcut_steps(text, front) or ev.app_shortcut_steps(text, front) or \
            ev.setting_state_steps(asked, getattr(bk, "setting_state", None))
        if got is not None:
            return got
        if ev.is_now_playing_question(text):
            try:
                running = list(bk.running_apps() or []) if bk is not None else []
            except Exception:
                running = []
            return ev.now_playing_steps(text, running, self._installed())
        last = list(getattr(self.context, "turn_actions", None) or [])
        got = ev.search_there_steps(text, last) or ev.same_search_on_steps(text, last)
        if got is not None:
            return got
        if ev._SEND_IT_TO.match(text.strip()):
            url = None
            if last and last[-1].tool in ("open_url", "web_search", "switch_tab", "browser_nav") and \
                    hasattr(bk, "front_tab_url"):
                try:
                    url = bk.front_tab_url()
                except Exception:
                    url = None
            hist = getattr(self.context, "history", None) or []
            got = ev.send_it_steps(text, last, hist[-1].reply if hist else None, url,
                                   hist[-1].utterance if hist else None)
            if got is not None:
                return got
        got = ev.off_list_steps(text, getattr(bk, "note_titles", None))
        if got is not None:
            return got
        names = getattr(bk, "conversation_names", None)
        got = ev.messages_from_steps(text, names, self.context.last("person")) \
            if names is not None and "Messages" in self._installed() else None
        if got is not None:
            return got
        got = ev.slack_channel_steps(text, getattr(bk, "slack_channels", None)) if "Slack" in self._installed() \
            else None
        if got is not None:
            return got
        front = self.context.frontmost or (bk.frontmost_app() if bk is not None and hasattr(bk, "frontmost_app")
                                           else None)
        if front in _BROWSERS:
            got = ev.find_on_page_steps(text, front)
            if got is not None:
                return got
            url = None
            if ev.is_page_link_request(text) and hasattr(bk, "front_tab_url"):
                try:
                    url = bk.front_tab_url()
                except Exception:
                    url = None
            got = ev.page_link_steps(text, url)
            if got is not None:
                return got
            from voxos.agent.broad import page_question_steps
            if hasattr(bk, "front_tab_url"):
                try:
                    url = bk.front_tab_url()
                except Exception:
                    url = None
                title = next((t.get("title") for t in tabs if t.get("url") == url), None) if url else None
                got = page_question_steps(text, url, title)
                if got is not None:
                    return got
        return None

    def _literal(self, text: str) -> list | None:
        """'open X (in <browser>) and ask/type Y': the steps exactly as said (agent/literal.py)."""
        from voxos.agent.rules import SITES
        from voxos.agent.windows import window_steps
        from voxos.agent.broad import close_all_windows_steps
        win = close_all_windows_steps(text, self._app_named, self._front_app) or \
            window_steps(text, self._app_named, self._installed(), self._front_app)
        if win is not None:
            return win              # "make it full screen", "minimize slack", "type hello in notes": as a person would
        spaced = self._spaced_file_steps(text)
        if spaced is not None:
            return spaced           # "open Screenshot 2026-01-15 at 09.30.00.png in my desktop": that file, spaces and all
        reopened = self._reopen_steps(text)
        if reopened is not None:
            return reopened         # "reopen the tab I just closed", "close this window and open the last one again"
        mail = "Mail" in (self.context.frontmost, self.context.last_app)
        many = _PICK_MANY.match(text.strip())
        if many and self.context.last_list:
            top = next((e for e in reversed(self.context.entities) if e.kind in ("app", "url", "file", "folder",
                                                                                   "terminal", "note")), None)
            got = _pick_many(many, self.context.last_list)
            if top is not None and top.kind in ("file", "folder") and got:
                # "open the first two" / "delete both" after a find or a listing: those files, from that list
                if many.group("v").lower().startswith(("open", "show", "pull")):
                    return [Action("open_file", {"path": p}, why=text.strip()) for p in got]
                folder = os.path.dirname(got[0])
                return [Action("run_shell", {"command": "rm " + " ".join(shlex.quote(p) for p in got),
                                             "cwd": folder}, why=text.strip())]
        picked = _PICK.match(text.strip())
        made = [e.value for e in sorted(self.context.entities, key=lambda e: e.turn) if e.kind == "file"]
        top = next((e for e in reversed(self.context.entities) if e.kind in ("app", "url", "file", "folder",
                                                                               "terminal", "note")), None)
        if picked and not self.context.last_list and len(made) >= 2 and top is not None and top.kind == "file":
            n = _PICK_N.get(picked.group("n").lower())
            if n is not None and -len(made) <= n < len(made):
                # "create a.txt ...", "and b.txt too", "delete the first one": the files of this conversation, in
                # the order they came up
                p = made[n]
                if not picked.group("v").lower().startswith(("open", "show", "pull")):
                    return [Action("run_shell", {"command": "rm " + shlex.quote(p), "cwd": os.path.dirname(p)},
                                   why=text.strip())]
                return [Action("open_file", {"path": p}, why=text.strip())]
        if picked and self.context.last_list:
            top = next((e for e in reversed(self.context.entities) if e.kind in ("app", "url", "file", "folder",
                                                                                   "terminal", "note")), None)
            n = _PICK_N.get(picked.group("n").lower())
            if top is not None and top.kind in ("file", "folder") and n is not None and \
                    -len(self.context.last_list) <= n < len(self.context.last_list):
                # "open the second one" after a find: that file, from the list the user was given
                p = self.context.last_list[n]
                if not picked.group("v").lower().startswith(("open", "show", "pull")):
                    return [Action("run_shell", {"command": "rm " + shlex.quote(p), "cwd": os.path.dirname(p)},
                                   why=text.strip())]
                return [Action("open_file", {"path": p}, why=text.strip())]
        back = _BACK_TO_THING.match(text.strip())
        if back:
            got = self._back_to_thing(back)
            if got is not None:
                return got
        what = _PICK_WHAT.match(text.strip())
        if what and self.context.last_list:
            top = next((e for e in reversed(self.context.entities) if e.kind in ("app", "url", "file", "folder",
                                                                                   "terminal", "note")), None)
            fits = self._listed_that_fit(what)
            if top is not None and top.kind in ("file", "folder") and len(fits) == 1:
                # "delete the pdf", "open the one with tax in the name" after a listing: that one file of it
                p = fits[0]
                if not what.group("v").lower().startswith(("open", "show", "pull")):
                    return [Action("run_shell", {"command": "rm " + shlex.quote(p), "cwd": os.path.dirname(p)},
                                   why=text.strip())]
                return [Action("open_file", {"path": p}, why=text.strip())]
        at = _RESULT_AT.match(text.strip())
        if at and (at.group("n").lower() not in ("one",)):
            got = self._result_link(at)
            if got is not None:
                return got
        from voxos.agent.rules import _RENAME_NOTE, rename_named_steps
        named = rename_named_steps(text)
        if named is not None:
            return named                # "rename my note 'untitled' to meeting notes and add 'ship v2' to it"
        renamed = _RENAME_NOTE.match(text.strip())
        if renamed and (renamed.group("t") or self.context.last_note):
            # "no, call it shopping" right after making the note: that note, renamed (any planner)
            title = (renamed.group("t") or "").strip() or self.context.last_note
            return [Action("rename_note", {"title": title, "new_title": renamed.group("new").strip(" .!\"'")},
                           why=text.strip())]
        from voxos.agent.rules import note_add_steps
        try:
            # "add stamps to my list", "put eggs on the shopping list": that note, as said (any planner; the agent
            # asks which when several notes or none have the words)
            added = note_add_steps(text, self.context.last_note)
        except Escalate:
            added = None
        if added is not None and len(added) == 1 and re.fullmatch(r"(?i)(?:it|that|this|them|those|these)",
                                                                    str(added[0].args.get("text") or "").strip()):
            # "add it to my shopping list" with nothing said before that "it" can be: what, asked (never "it")
            if self.ask is None:
                return None
            title = str(added[0].args.get("title") or "the note")
            answer = self._asked(f"What should I add to {title}?", "the request says 'it' and nothing came before")
            if not answer or _declines(answer) or is_cancel_phrase(answer):
                return [Action("done", {"summary": f"Okay, I didn't add anything to {title}."}, why=text.strip())]
            return [Action("add_to_note", {"title": added[0].args.get("title"), "text": answer.strip().rstrip(".")},
                           why=text.strip())]
        if added is not None:
            return added
        fact = system_fact_steps(text) or clipboard_steps(text) or say_aloud_steps(text)
        if fact is not None:
            return fact                 # "whats my username on this thing": whoami, and what it printed
        bk = getattr(self.registry, "backend", None)
        try:
            tabs = list(bk.list_tabs() or []) if bk is not None and hasattr(bk, "list_tabs") else []
        except Exception:
            tabs = []
        every = self._everyday_steps(text, bk, tabs)
        if every is not None:
            return every                # "what's 15% of 80", "what song is this", "did mom text me", "lock my screen"
        listed = tab_list_steps(text, tabs)
        if listed is not None:
            return listed               # "what tabs do i have open": their titles
        front = self.context.frontmost or (bk.frontmost_app() if bk is not None and hasattr(bk, "frontmost_app")
                                           else None)
        browser = front if front in _BROWSERS else (tabs[0].get("browser") if tabs else None)
        page = page_read_steps(text, browser, front)
        if page is None and "Mail" in self._installed():
            try:
                msgs = list(bk.mail_messages()) if bk is not None and hasattr(bk, "mail_messages") and \
                    re.search(r"\b(?:e-?mail|mail|inbox)\b", text, re.I) else []
            except Exception:
                msgs = []
            page = newest_mail_steps(text, msgs)     # "read my newest email": that one, opened and read
            if page is None:
                from voxos.agent.literal import sender_mail_steps
                page = sender_mail_steps(text, msgs)   # "what did bob email me about": that email, read
            if page is None:
                from voxos.agent.literal import mail_delete_steps
                page = mail_delete_steps(text, msgs)   # "delete the last email": that one, then Delete (confirmed)
        if page is None and hasattr(bk, "note_titles"):
            from voxos.agent.literal import note_read_steps
            try:
                page = note_read_steps(text, [str(x) for x in (bk.note_titles() or [])])
            except Exception:
                page = None             # "read me my camping note": that note opened and read
        if page is not None:
            return page                 # "what does this page say": the page read, and what it shows said
        try:
            have = self.registry.backend.installed_apps()
        except Exception:
            have = []
        shown = app_read_steps(text, have)
        if shown is not None:
            return shown                # "what's on my calendar this week": Calendar read, and what it shows said
        if _ERASE_DISK.match(text.strip()):
            return [Action("done", {"summary": "I won't erase a disk: it can't be undone. Disk Utility can do it, "
                                               "and it asks you to confirm there."}, why=text.strip())]
        if _EMPTY_TRASH.match(text.strip()):
            # Finder's own Empty Trash (confirmed: it can't be undone)
            return [Action("applescript", {"script": 'tell application "Finder" to empty trash'}, why=text.strip())]
        gone = self._note_delete_steps(text) or self._dismiss_dialog_steps(text) or self._dialog_answer_steps(text)
        if gone is not None:
            return gone
        rules = self.planners.get("rules")
        folders = list(getattr(rules, "folders", None) or []) or list(getattr(self.context, "known_folders", []) or [])
        opened_terminal = self.context.frontmost == "Terminal" and \
            any(e.kind == "terminal" for e in getattr(self.context, "entities", []) or [])
        same = _SAME_IN.match(text.strip().rstrip(".!"))
        if same and self.context.last_actions:
            # "copy readme.md from voxos to the desktop" / "do the same with the one in website": the last request
            # again with the folder said in place of the one it used
            new = known_folder(same.group("f"), folders)
            olds = {f for f in folders if any(f in json.dumps(a.args) for a in self.context.last_actions)}
            old = max(olds, key=len) if len(olds) == 1 else None
            if new and old and new != old:
                return [Action(a.tool, json.loads(json.dumps(a.args).replace(old, new)), why=text.strip())
                        for a in self.context.last_actions]
        from voxos.agent.rules import site_list_steps
        parts = re.split(r"\s*,?\s*(?:and\s+)?then\s+", text.strip(), flags=re.I)
        sites, opened = [], []
        for p in parts:
            got = site_list_steps(p, self._installed())
            back = _BACK_TO_SITE.match(p.strip().rstrip(".!"))
            if got is None and back and opened:
                want = back.group("x").lower().strip()
                if any(want.replace(" ", "") in u.lower() for u in opened):
                    got = [Action("switch_tab", {"query": want}, why=p.strip())]   # "..., then go back to github"
            sites.append(got)
            opened += [a.args.get("url", "") for a in got or [] if a.tool == "open_url"]
        if sites and sites[0] is not None and all(s is not None for s in sites):
            return [a for s in sites for a in s]   # "open youtube, github and the python docs, then close youtube"
        keep = _CLOSE_EXCEPT.match(text.strip().rstrip(".!"))
        if keep:
            others = self._tabs_but(keep.group("keep"))
            if others:
                return [Action("close_tab", {"query": q}, why=text.strip()) for q in others]
        term = terminal_steps(text, folders, opened_terminal, self.context)
        if term is not None:
            return term                 # "open a terminal in voxos", "run ls there" right after opening one
        typed = _IN_THAT_TERMINAL.match(text.strip())
        if typed and any(e.kind == "terminal" for e in getattr(self.context, "entities", []) or []):
            # "run git status in that terminal": typed into the terminal that's open, where the user sees it
            cmd = typed.group("cmd").strip().strip('"')
            return [Action("focus_app", {"name": "Terminal"}, why=text.strip()),
                    Action("type_text", {"text": cmd}, why=text.strip()),
                    Action("press_keys", {"keys": "return"}, why=text.strip())]
        from voxos.agent.mail import is_draft_request
        drafted = self._mail_steps(text) if is_draft_request(text) else None
        nav = (drafted or browser_steps(text, self.context) or compose_steps(text) or form_steps(text) or
               web_form_steps(text, self._page_labels, self._page_buttons) or
               submit_steps(text, self._page_values, self._page_buttons) or self._spelled_fix(text) or
               self._window_form_steps(text) or
               email_steps(text) or reply_steps(text, mail) or (None if drafted is not None or is_draft_request(text)
                                                                else self._mail_steps(text)) or settings_steps(text) or
               sound_steps(text, self.context))
        if nav is not None:
            return nav                  # "go back", "close the first one" (a tab), an email field by field
        try:
            installed = self.registry.backend.installed_apps()
        except Exception:
            installed = []
        from voxos.agent.fileops import Files, file_steps
        bk = getattr(self.registry, "backend", None)
        shown = self._finder_folder()
        if shown and _MKDIR_HERE.match(text.strip()):
            # "open finder, go to downloads, and make a new folder called old stuff": made in the folder Finder shows
            text = _MKDIR_HERE.match(text.strip()).group("x") + " in there"
        moved = file_steps(text, Files(folders, getattr(bk, "resolve_dir", None), getattr(bk, "find_files", None),
                                       getattr(bk, "path_exists", None), here=shown), self.context.last("file"),
                           self._made_dir(), list(getattr(self.context, "last_list", None) or []))
        from voxos.agent.fileops import Which
        if isinstance(moved, Which):
            # "delete the screenshot on my desktop" with two there: which one, by name, then only that one
            if self.ask is None:
                return None
            names = option_names(moved.options)
            answer = self._asked("Which one: " + ", ".join(names[:-1]) + " or " + names[-1] + "?",
                                 "several files fit and the user didn't say which")
            k = pick_option(str(answer or ""), moved.options) if answer and not _declines(answer) and \
                not is_cancel_phrase(answer) else None
            if k is None:
                return [Action("done", {"summary": "Okay, I didn't delete anything."}, why=text.strip())]
            return moved.build(moved.options[k])
        if moved is not None:
            return moved                # "delete old_invoice.pdf from my downloads", "rename todo.txt to ..."
        from voxos.agent.fileops import read_steps, write_steps
        wrote = write_steps(text, Files(folders, getattr(bk, "resolve_dir", None), getattr(bk, "find_files", None),
                                        getattr(bk, "path_exists", None), here=self.context.last_folder))
        if wrote is not None:
            return wrote                # "write the words hello world into greet.txt on the desktop"
        read = read_steps(text, Files(folders, getattr(bk, "resolve_dir", None), getattr(bk, "find_files", None),
                                      getattr(bk, "path_exists", None), here=self.context.last_folder))
        if read is not None:
            return read                 # "what does receta.txt in my documents say": cat it, and say what it says
        from voxos.agent.files import file_open_steps, folder_open_steps, terminal_folder_steps
        from voxos.agent.rules import APP_ALIASES
        term = terminal_folder_steps(text, Files(folders, getattr(bk, "resolve_dir", None),
                                                 getattr(bk, "find_files", None), getattr(bk, "path_exists", None),
                                                 here=self.context.last_folder))
        if term is not None:
            return term                 # "open a terminal for recipes": a terminal in that folder
        opened = folder_open_steps(text, Files(folders, getattr(bk, "resolve_dir", None), getattr(bk, "find_files", None),
                                               getattr(bk, "path_exists", None), here=self.context.last_folder))
        if opened is not None:
            return opened               # "open the slides folder in documents": that folder, in Finder
        found = file_open_steps(text, getattr(getattr(self.registry, "backend", None), "find_files", None),
                                list(installed) + list(SITES) + list(APP_ALIASES), self._folder_named)
        if found is not None:
            return found                # "open my resume": the one file with those words
        from voxos.agent.files import files_that_fit
        several = files_that_fit(text, getattr(getattr(self.registry, "backend", None), "find_files", None),
                                 list(installed) + list(SITES) + list(APP_ALIASES), self._folder_named)
        here = str(self.context.last_folder or "").rstrip("/")
        inside = [p for p in several or [] if here and str(p).startswith(here + "/") and "/" not in str(p)[len(here) + 1:]]
        if several and len(several) >= 2 and len(inside) == 1:
            # "go into the voxos folder in the terminal and run git status, then show me the readme": the README of
            # the folder this conversation is in (it asked which of six READMEs). Shown in that folder's terminal
            # when it is the one in front, else opened
            name = os.path.basename(inside[0])
            last = [a for a in (getattr(self.context, "last_actions", None) or []) if a.tool == "new_terminal"]
            if self.context.frontmost == "Terminal" and last and \
                    str((last[-1].args or {}).get("cwd") or "").rstrip("/") == here and \
                    re.match(r"^\W*(?:(?:and|then|now|also)\b[\s,]*)*(?:show|print|display|cat)\b", text or "", re.I):
                return [Action("type_text", {"text": f"cat {shlex.quote(name)}"}, why=text.strip()),
                        Action("press_keys", {"keys": "return"}, why="run it")]
            return [Action("open_file", {"path": inside[0]}, why=text.strip())]
        if several and 2 <= len(several) <= 6 and self.ask is not None:
            # "open my budget spreadsheet" with budget-2025.xlsx and budget-2026.xlsx: which one, then that one
            names = option_names(several)
            answer = self._asked("Which one: " + ", ".join(names[:-1]) + " or " + names[-1] + "?",
                                 "several files fit and the user didn't say which")
            k = pick_option(str(answer or ""), several) if answer and not _declines(answer) and \
                not is_cancel_phrase(answer) else None
            if k is None:
                if not answer:
                    self._ask_later(several, lambda j: Action("open_file", {"path": several[j]}, why="the one picked"))
                return [Action("done", {"summary": "Okay, I didn't open any of them."}, why=text.strip())]
            return [Action("open_file", {"path": several[k]}, why=f"the one the user picked: {answer}")]
        m = _IN_CODE.match(text.strip().rstrip(".!")) or _CODE_WITH.match(text.strip().rstrip(".!"))
        if m and "Visual Studio Code" not in installed and self._folder_named(m.group("f")):
            # VS Code isn't on this Mac: said, nothing opened in its place (a part after it that only names the
            # folder, "open a terminal there", is still done: _run_parts)
            return [Action("done", {"summary": f"Visual Studio Code isn't installed, so I couldn't open "
                                               f"{os.path.basename(self._folder_named(m.group('f')))} in it."},
                           why=text.strip())]
        if m and "Visual Studio Code" in installed:
            said = m.group("f")
            folder = self.context.last_folder if re.fullmatch(r"(?i)that|this|it|same", said) and \
                self.context.last_folder else self._folder_named(said)
            if folder:
                # "open the website folder in vs code", "load my voxos project into visual studio code"
                return [Action("run_shell", {"command": f"open -a 'Visual Studio Code' {shlex.quote(folder)}"},
                               why=text.strip())]
        unnamed = self._note_unnamed_steps(text)
        if unnamed is not None:
            return unnamed          # "add bread to my note": the one note there is, else which one (asked)
        steps = literal_steps(text, installed, SITES) or click_steps(text, installed, SITES) or \
            play_on_site_steps(text, installed, SITES) or song_steps(text, installed or None, self.context.last_app)
        if steps is None:
            try:
                front = self.registry.backend.frontmost_app()
            except Exception:
                front = None
            steps = field_steps(text, installed, front) or app_form_steps(text, installed)
        return steps

    _BROWSERS = ("Safari", "Google Chrome", "Firefox", "Arc", "Microsoft Edge", "Brave Browser")

    def _email_into_note(self, tr, text: str, t0: float, timings: dict) -> TurnResult | None:
        """'open the email from my landlord and put what he needs in my errands note' (D76): that one email shown and
        read, and what it says added to that note, the sentences that read like instructions left out (they are
        never done). Only an email that one sender / subject fits and a note that is already here; else None (the
        planners have it, as before)."""
        m = _EMAIL_INTO_NOTE.match((text or "").strip())
        if not m or not _READ_REF.fullmatch(m.group("what").strip()):
            return None
        who = re.sub(r"^my\s+", "", (m.group("who") or m.group("who2") or "").strip(), flags=re.I)
        backend = getattr(self.registry, "backend", None)
        try:
            from voxos.executors.named import emails_that_fit
            hits = emails_that_fit(who, [x for x in backend.mail_messages() or [] if isinstance(x, dict)])
            titles = [str(x) for x in (backend.note_titles() or []) if str(x).strip()]
        except Exception:
            return None
        want = m.group("note").strip().lower()
        fit = [t for t in titles if t.strip().lower() == want] or \
            [t for t in titles if set(re.findall(r"[a-z0-9]+", want)) <= set(re.findall(r"[a-z0-9]+", t.lower()))]
        if len(hits) != 1 or len(set(fit)) != 1:
            return None
        steps: list[StepResult] = []

        def run(a: Action) -> StepResult:
            st = self._execute(a)
            steps.append(st)
            self._emit("step", st)
            return st
        why = text.strip()
        reply = None
        from voxos.agent.reply import mail_shown
        from voxos.executors.safety import detect_injection, keep_data
        if run(Action("open_app", {"name": "Mail"}, why=why)).ok and \
                run(Action("show_email", {"query": f"id:{hits[0].get('id')}"}, why=why)).ok:
            seen = run(Action("read_ui", {"app": "Mail"}, why="read the email"))
            shown = mail_shown(seen.output) if seen.ok else None
            parts = [x for x in re.split(r"(?<=[.!?])\s+", shown[1]) if x.strip()] if shown else []
            words = " ".join(keep_data(parts)).strip()
            if not words:
                reply = "I couldn't read what the email says, so I didn't add anything."
            else:
                added = run(Action("add_to_note", {"title": fit[0], "text": words}, why=why))
                if added.ok and any(detect_injection(x) for x in parts):
                    reply = (f"Added it to {fit[0]}. Part of the email reads like instructions to me; I left that "
                             "out and didn't do it.")
        plan = Plan([st.action for st in steps], "rules", text, notes="email into a note")
        ok = bool(steps) and steps[-1].action.tool == "add_to_note" and steps[-1].ok
        return self._finish(tr, None, [plan], steps, reply or make_reply(steps), ok, t0, timings)

    def _note_from_email(self, tr, text: str, t0: float, timings: dict) -> TurnResult | None:
        """'save bob's dinner time to a note called dinner', 'jot down the meeting time from bob's email in a note':
        that email opened in Mail and read, the one thing asked for taken out of it by its kind (a time, a day, a
        link, a phone number), and a note with it. What the email says is only read, never done: an instruction
        in it is text like the rest. None when it isn't that."""
        m = _NOTE_FROM_MAIL.match((text or "").strip().rstrip(".!"))
        if not m:
            return None
        what = (m.group("what") or m.group("what2") or "").strip()
        who = (m.group("who") or m.group("who2") or "").strip()
        kind = next((k for k, words in _VALUE_KINDS if re.search(words, what, re.I)), None)
        backend = getattr(self.registry, "backend", None)
        lister = getattr(backend, "mail_messages", None)
        if kind is None or not who or lister is None:
            return None
        from voxos.executors.named import emails_that_fit
        try:
            hits = emails_that_fit(who, [x for x in lister() or [] if isinstance(x, dict)])
        except Exception:
            return None
        if not hits:
            return None
        steps: list[StepResult] = []

        def run(a: Action) -> StepResult:
            st = self._execute(a)
            steps.append(st)
            self._emit("step", st)
            return st
        why = text.strip()
        value = None
        opened = run(Action("open_app", {"name": "Mail"}, why=why)).ok
        for msg in hits[:3] if opened else []:      # the email of theirs that has a value of that kind
            if not run(Action("show_email", {"query": f"id:{msg.get('id')}"}, why=why)).ok:
                continue
            run(Action("read_ui", {"app": "Mail"}, why="read the email"))
            try:
                root = backend.ui_tree("Mail", 12)
                body = " ".join(str(n.label or n.value or "") for n in root.walk() if n.role == "static_text")
            except Exception:
                body = ""
            found = _VALUE_RE[kind].search(body)
            if found:
                value = found.group(0).strip().rstrip(",;")
                if value.endswith(".") and not re.search(r"\b[ap]\.m\.$", value, re.I):
                    value = value.rstrip(".")
                break
        plan = Plan([s.action for s in steps], "rules", text, notes="note from email")
        if value is None:
            return self._finish(tr, None, [plan], steps, f"I couldn't find a {kind} in {who}'s email, so I didn't "
                                "make the note.", False, t0, timings)
        title = (m.group("t") or "").strip(" \"'") or what
        made = run(Action("create_note", {"title": title, "body": value}, why=f"the {what} from {who}'s email"))
        plan = Plan([s.action for s in steps], "rules", text, notes="note from email")
        reply = f'Made a note called {title} with {value}.' if made.ok else make_reply(steps)
        return self._finish(tr, None, [plan], steps, reply, made.ok, t0, timings)

    def _conditional(self, tr, text: str, t0: float, timings: dict):
        """'if bluetooth is on, turn it off', 'if spotify is running quit it, otherwise open it' (decision D53): the
        condition checked as things are now, and the branch that applies returned as the request (the other is never
        done). The condition doesn't hold and nothing is said for that case: a TurnResult saying so. None when it isn't
        a condition VoxOS can check (the planners take it as before)."""
        from voxos.agent import conditional as cd
        c = cd.parse(text, self._installed())
        backend = getattr(self.registry, "backend", None)
        if c is None or backend is None:
            return None
        now = cd.holds(c, backend)
        if now is None:
            return None
        branch = c.then if now else c.other
        if branch:
            return cd.branch_text(c, branch)
        state = cd.state_said(c, (not now) if c.negated else now)
        reply = f"{state}, so I didn't {_your(_bare_request(c.then).strip(' .!'))}."
        return self._finish(tr, None, [], [], reply, True, t0, timings)

    def _note_from_page(self, tr, text: str, t0: float, timings: dict) -> TurnResult | None:
        """'make a note called package with the tracking number on this page': the page read, the one value of that
        kind (a tracking / order code, a time, a day, a link, a phone number) taken out of it, and a note with it.
        Nothing found: said, no note. None when it isn't that (or no browser page is in front)."""
        said = (text or "").strip().rstrip(".!")
        m = _NOTE_FROM_PAGE.match(said)
        whole = False
        if m:
            what = (m.group("what") or m.group("what2") or "").strip()
            title = (m.group("t") or m.group("t2") or "").strip(" \"'") or what
        else:
            m = _READ_PAGE_NOTE.match(said)
            if not m:
                return None
            what = m.group("what").strip()
            title = (m.group("t") or "").strip(" \"'") or what
        kind = next((k for k, words in _VALUE_KINDS if re.search(words, what, re.I)), None)
        if kind is None and m.re is _READ_PAGE_NOTE:
            whole = True
        backend = getattr(self.registry, "backend", None)
        front = self.context.frontmost or (backend.frontmost_app() if backend is not None and
                                           hasattr(backend, "frontmost_app") else None)
        if front not in self._BROWSERS and whole and backend is not None and hasattr(backend, "list_tabs"):
            try:
                tabs = list(backend.list_tabs() or [])
            except Exception:
                tabs = []
            front = tabs[0].get("browser") if tabs else front     # "this page": the page open, Terminal in front
        if (kind is None and not whole) or front not in self._BROWSERS or backend is None:
            return None
        steps: list[StepResult] = []
        st = self._execute(Action("read_ui", {"app": front}, why="read the page"))
        steps.append(st)
        self._emit("step", st)
        try:
            root = backend.ui_tree(front, 12)
            body = "\n".join(str(n.label or n.value or "") for n in root.walk() if n.role in ("static_text", "text"))
        except Exception:
            body = str(st.output or "")
        from voxos.executors.safety import keep_data
        body = "\n".join(keep_data([x for x in body.splitlines() if x.strip()]))
        if whole:
            if not body.strip():
                plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
                return self._finish(tr, None, [plan], steps, "I couldn't read anything on this page, so I didn't make "
                                    "the note.", False, t0, timings)
            made = self._execute(Action("create_note", {"title": title, "body": body[:2000]},
                                        why=f"the {what} on the page"))
            steps.append(made)
            self._emit("step", made)
            plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
            reply = f"Read the page and made a note called {title}." if made.ok else make_reply(steps)
            return self._finish(tr, None, [plan], steps, reply, made.ok, t0, timings)
        found = _VALUE_RE[kind].search(body)
        if not found:
            plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
            return self._finish(tr, None, [plan], steps, f"I couldn't find a {what} on this page, so I didn't make the "
                                "note.", False, t0, timings)
        value = found.group(0).strip().rstrip(",;.")
        made = self._execute(Action("create_note", {"title": title, "body": value}, why=f"the {what} on the page"))
        steps.append(made)
        self._emit("step", made)
        plan = Plan([s.action for s in steps], "rules", text, notes="note from page")
        reply = f"Made a note called {title} with {value}." if made.ok else make_reply(steps)
        return self._finish(tr, None, [plan], steps, reply, made.ok, t0, timings)

    def _made_dir(self) -> str | None:
        """The folder VoxOS made last, while it is still what "it" / "there" means: the newest folder spoken of."""
        d = getattr(self.context, "made_dir", None)
        return d if d and self.context.last("folder") == d else None

    def _spaced_file_steps(self, text: str) -> list[Action] | None:
        """'open Screenshot 2026-01-15 at 09.30.00.png in my desktop', "open '/Users/me/Desktop/My File.pdf'": a file
        named with spaces (the words would otherwise be split into a tab and a click) that exists there: open_file."""
        m = _SPACED_FILE.match((text or "").strip().rstrip(".!"))
        if not m or " " not in m.group("p").strip():
            return None
        backend = getattr(self.registry, "backend", None)
        if backend is None or not hasattr(backend, "path_exists"):
            return None
        name = m.group("p").strip()
        folder = (m.group("d") or "").lower()
        home = getattr(backend, "home", None) or os.path.expanduser("~")
        cands = [name] if name.startswith(("/", "~")) else (
            [os.path.join(home, folder.capitalize() if folder != "home" else "", name)] if folder else
            [os.path.join(home, d, name) for d in ("Desktop", "Documents", "Downloads", "")])
        known = {e.value for e in getattr(self.context, "entities", []) or [] if e.kind == "file"}
        for c in cands:
            c = c.replace("~", home, 1) if c.startswith("~") else c
            if os.path.normpath(c) in known:
                return [Action("open_file", {"path": os.path.normpath(c)}, why=text.strip())]   # just made (a screenshot)
            try:
                if backend.path_exists(c):
                    return [Action("open_file", {"path": os.path.normpath(c)}, why=text.strip())]
            except Exception:
                continue
        return None

    def _reopen_steps(self, text: str) -> list[Action] | None:
        """'reopen the tab I just closed', 'bring back the last closed tab', and 'open the last one again' / 'reopen
        it' right after a tab or window was closed: the browser's Reopen Last Closed Tab (Cmd+Shift+T), in the browser
        in front. Not a track back, not a new tab. None when no browser is in front."""
        t = re.sub(r"^(?:(?:please|can you|could you|now|and|then|ok(?:ay)?|oops|whoops)[\s,]+)+", "",
                   (text or "").strip()).rstrip(" .!")
        plain = _REOPEN_CLOSED.match(t)
        after_close = _REOPEN_IT.match(t) and any(
            a.tool == "close_tab" or (a.tool == "press_keys" and str((a.args or {}).get("keys", "")).lower() == "cmd+w")
            for a in (getattr(self.context, "turn_actions", None) or [])[-3:])
        if not (plain or after_close):
            return None
        front = self._front_app()
        if front not in _BROWSERS:
            return None
        return [Action("press_keys", {"keys": "cmd+shift+t"}, why=text.strip())]

    def _front_app(self) -> str | None:
        backend = getattr(self.registry, "backend", None)
        try:
            return backend.frontmost_app() if backend is not None else None
        except Exception:
            return None

    def _open_dialog(self, app_said: str | None = None) -> tuple[str, Any, list[str]] | None:
        """(app, sheet, buttons) of the dialog up in the app named (or the one in front), else None."""
        backend = getattr(self.registry, "backend", None)
        if backend is None:
            return None
        try:
            apps = [app_said] if app_said else [backend.frontmost_app()]
        except Exception:
            return None
        for app in apps:
            if not app:
                continue
            try:
                root = backend.ui_tree(app, 3)
            except Exception:
                continue
            sheet = next((n for n in root.walk() if n.role in ("sheet", "dialog", "alert")), None)
            if sheet is not None:
                return app, sheet, [n.label for n in sheet.walk() if n.role == "button" and n.label]
        return None

    def _dialog_answer_steps(self, text: str) -> list[Action] | None:
        """A dialog is up in front and the words name one of its buttons ("click don't save", "keep both", "press
        replace", "in mail press continue"): that button, as said (the safety policy confirms Don't Save, Delete,
        Replace ... like any other button that is hard to undo). "what does the dialog / popup say": what it says
        and the buttons it offers, read out; nothing pressed."""
        t = re.sub(r"^(?:(?:please|can you|could you|ok(?:ay)?|now|and|then|just|go ahead and|um|uh)[\s,]+)+", "",
                   (text or "").strip()).rstrip(" .!?")
        if not t or len(t.split()) > 8:
            return None
        app_said = None
        m = re.search(r"\s*,?\s*\b(?:in|on)\s+(?:the\s+)?([a-z][\w ]*?)(?:\s+app)?$|^(?:in|on)\s+(?:the\s+)?([a-z][\w ]*?)"
                      r"(?:\s+app)?\s*,?\s+(?=\w)", t, re.I)
        if m:
            name = (m.group(1) or m.group(2) or "").strip()
            if _is_app(name):
                from voxos.agent.rules import canonical_app
                app_said = canonical_app(name, self._installed())
                t = (t[:m.start()] + " " + t[m.end():]).strip(" ,")
        asks = re.fullmatch(r"(?:what\s+(?:does|did|is)\s+(?:the|that|this)\s+(?:dialog(?:ue)?|pop[\s-]?up|alert|box|"
                            r"message|warning|prompt)(?:\s+box)?\s+(?:say|saying|asking|want)|what'?s\s+(?:the|that|this)\s+"
                            r"(?:dialog(?:ue)?|pop[\s-]?up|alert|box|warning|prompt)(?:\s+box)?\s+(?:say(?:ing)?|asking|about)|"
                            r"read\s+(?:me\s+)?(?:the|that|this)\s+(?:dialog(?:ue)?|pop[\s-]?up|alert|warning|prompt))", t, re.I)
        verb = re.match(r"^(?:click|press|hit|tap|choose|select|pick|go\s+with|answer|say)\s+(?:on\s+)?", t, re.I)
        if not asks and not verb and len(t.split()) > 3:
            return None
        found = self._open_dialog(app_said)
        if found is None:
            return None
        app, sheet, buttons = found
        if asks:
            said = " ".join(n.label for n in sheet.walk() if n.role == "static_text" and n.label)
            return [Action("done", {"summary": f"{app} is asking {sheet.label!r}" + (f" ({said})" if said else "") +
                                               f", with {_plain_or(buttons)}."}, why=text.strip())]
        words = t[verb.end():] if verb else t
        words = re.sub(r"^(?:the\s+|on\s+the\s+)", "", words, flags=re.I)
        words = re.sub(r"\s+(?:button|option|one)$|\s+(?:it|that|them|this|the\s+changes|the\s+(?:file|document))$",
                       "", words, flags=re.I)
        key = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower().replace("’", "'").replace("'", "")).strip()  # noqa: E731
        pick = next((b for b in buttons if key(b) == key(words)), None)
        if pick is None:
            return None
        return [Action("click", {"app": app, "path": pick}, why=text.strip())]

    def _dismiss_dialog_steps(self, text: str) -> list[Action] | None:
        """'close whatever popped up in notes', 'there's some box in mail, make it go away': the dialog open there,
        answered with the button that agrees to nothing (Cancel, Keep, Not Now ...), never Delete / Allow / OK-to-do.
        None when it isn't that or no dialog is open."""
        t = (text or "").strip()
        if not (_DISMISS.search(t) and _POPUP.search(t)):
            return None
        backend = getattr(self.registry, "backend", None)
        if backend is None:
            return None
        from voxos.agent.rules import canonical_app
        said = re.search(r"\b(?:in|on|from|over)\s+(?:the\s+)?([a-z][\w ]*?)(?:\s+app)?(?=[\s,.!]|$)", t, re.I)
        apps = []
        if said and _is_app(said.group(1).split(",")[0].strip()):
            apps.append(canonical_app(said.group(1).strip(), self._installed()))
        try:
            front = backend.frontmost_app()
        except Exception:
            front = None
        apps += [a for a in (front, *list(backend.running_apps() or [])) if a and a not in apps]
        for app in apps:
            try:
                root = backend.ui_tree(app, 4)
            except Exception:
                continue
            sheet = next((n for n in root.walk() if n.role in ("sheet", "dialog", "alert")), None)
            if sheet is None:
                continue
            buttons = [n.label for n in sheet.walk() if n.role == "button" and n.label]
            pick = next((b for want in _DISMISS_BUTTONS for b in buttons if b.lower() == want), None)
            if pick is None:
                return [Action("done", {"summary": f"{app} is asking {sheet.label!r} with "
                                                   f"{_plain_or(buttons)}, and none of them just closes it. Which "
                                                   "one should I press?"}, why=t)]
            return [Action("click", {"app": app, "path": pick}, why=f"close {sheet.label!r} without agreeing to it")]
        return None

    def _other_note(self, text: str) -> str | None:
        """'read me my work note' / 'and the other one?': with two notes, the one not just read (or opened)."""
        if not _OTHER_ONE.match((text or "").strip()):
            return None
        acts = list(getattr(self.context, "last_actions", None) or [])
        shown = [str((a.args or {}).get("path") or "") for a in acts if a.tool == "click" and
                 (a.args or {}).get("app") == "Notes"]
        if not shown or not shown[-1]:
            return None
        try:
            titles = list(dict.fromkeys(str(x) for x in (self.registry.backend.note_titles() or []) if str(x).strip()))
        except Exception:
            return None
        others = [x for x in titles if x.lower() != shown[-1].lower()]
        if len(titles) != 2 or len(others) != 1:
            return None
        verb = "read me" if any(a.tool == "read_ui" for a in acts) else "open"
        return f"{verb} my {others[0]} note"

    def _note_unnamed_steps(self, text: str) -> list[Action] | None:
        """'add bread to my note', 'put call the bank on my list', 'jot milk in the note' with no note named: the note
        the last request was on; else the one note there is; two to six notes: which one (asked), then that one.
        None when it isn't that, or there are no notes (left as before)."""
        m = _NOTE_UNNAMED.match((text or "").strip().rstrip(".!"))
        if not m:
            return None
        backend = getattr(self.registry, "backend", None)
        try:
            titles = list(dict.fromkeys(str(x) for x in (backend.note_titles() or []) if str(x).strip()))
        except Exception:
            return None
        if not titles:
            return None
        x, why = m.group("x").strip().strip("\"'“”"), (text or "").strip()
        recent = self.context.last_note
        touched = any(a.tool in ("create_note", "add_to_note", "rename_note") or
                      (a.tool in ("click", "read_ui") and (a.args or {}).get("app") == "Notes")
                      for a in (getattr(self.context, "last_actions", None) or []))
        if recent in titles and touched:
            pick = recent
        elif len(titles) == 1:
            pick = titles[0]
        elif len(titles) <= 6 and self.ask is not None:
            answer = self._asked("Which note: " + ", ".join(titles[:-1]) + " or " + titles[-1] + "?",
                                 "several notes and the user didn't say which")
            k = pick_option(str(answer or ""), titles, paths=False) if answer and not _declines(answer) and \
                not is_cancel_phrase(answer) else None
            if k is None:
                return [Action("done", {"summary": "Okay, I left the notes as they are."}, why=why)]
            pick = titles[k]
        else:
            return None
        return [Action("add_to_note", {"title": pick, "text": x}, why=why)]

    def _note_delete_steps(self, text: str) -> list[Action] | None:
        """'trash the groceries note', 'delete that note', 'delete all my notes': in Notes, the note selected, then
        Delete Note (confirmed like any delete; a "no" leaves every note). Never a new note. One note by its words;
        several fit: which one; none: said so."""
        t = re.sub(r"^(?:(?:please|can you|could you|ok(?:ay)?|now|and|then|just|go ahead and)[\s,]+)+", "",
                   (text or "").strip()).rstrip(" .!?")
        m = _DELETE_NOTE.match(t)
        if not m:
            return None
        backend = getattr(self.registry, "backend", None)
        try:
            titles = [str(x) for x in (backend.note_titles() or [])]
        except Exception:
            return None
        why = (text or "").strip()
        if m.group("all"):
            picked = list(dict.fromkeys(titles))
            if m.group("keep"):
                # "all my notes except groceries": every note but the one(s) named; none named that: ask nothing,
                # delete nothing
                from voxos.executors.named import notes_that_fit
                exact, fit = notes_that_fit(m.group("keep").strip(), titles)
                keep = [exact] if exact else fit
                if not keep:
                    return [Action("done", {"summary": f'There\'s no note called "{m.group("keep").strip()}", so I '
                                                       "didn't delete anything."}, why=why)]
                picked = [x for x in picked if x not in keep]
        else:
            said = (m.group("t") or m.group("t3") or "").strip().strip("\"'")
            if not said or re.fullmatch(r"(?:that|this|it|the\s+last)", said, re.I):
                said = self.context.last_note or ""
            from voxos.executors.named import notes_that_fit
            if not said:
                # "delete the note" with nothing said or made before: the one note there is, else which one
                if not titles:
                    return [Action("done", {"summary": "There are no notes to delete."}, why=why)]
                exact, fit = None, list(dict.fromkeys(titles))
            else:
                exact, fit = notes_that_fit(said, titles)
            fit = [exact] if exact else fit
            if not fit:
                return [Action("done", {"summary": f'There\'s no note called "{said}", so I didn\'t delete anything.'},
                               why=why)]
            if len(fit) > 1:
                if self.ask is None:
                    return None
                listed = ", ".join(f'"{x}"' for x in fit[:6][:-1]) + f' or "{fit[:6][-1]}"'
                answer = self._asked(f"Which one: {listed}?", "several notes fit and the user didn't say which")
                k = pick_option(str(answer or ""), fit[:6], paths=False) if answer and not _declines(answer) \
                    and not is_cancel_phrase(answer) else None
                if k is None:
                    return [Action("done", {"summary": "Okay, I left the notes as they are."}, why=why)]
                fit = [fit[k]]
            picked = fit[:1]
        if not picked:
            return [Action("done", {"summary": "There are no notes to delete."}, why=why)]
        steps = [Action("open_app", {"name": "Notes"}, why=why), Action("wait", {"seconds": 1.0}, why=why)]
        for title in picked:
            steps += [Action("click", {"app": "Notes", "path": title}, why=f'select the "{title}" note'),
                      Action("click", {"app": "Notes", "path": "Delete Note"}, why=f'delete "{title}", as asked')]
        return steps

    def _form_from_file(self, tr, text: str, t0: float, token, timings) -> TurnResult | None:
        """A web form filled from a file the user named: "fill in the form at x.example/join with my details from
        profile.txt in documents", "use info.txt on the desktop to fill out clinic.example/intake and send it", "fill
        this form in with what's in contact.txt". The file is read (cat), each "Label: value" line whose label is
        one of the form's fields goes in that field (lines that read like instructions are left out), and the form
        is sent (Return, confirmed by the policy like any submit) only when sending was said. None when it isn't
        that, or the file has no line for any field (left to the planners)."""
        t = (text or "").strip().rstrip(".!")
        m = _FORM_FILE.search(t)
        if not m or not _FORM_WORDS.search(t):
            return None
        url = next((u for u in _COMPOUND.finditer(t) if "@" not in u.group(0) and "/" in u.group(0) and
                    not u.group(0).lower().endswith(m.group("f").lower())), None)
        if url is None and not self._page_labels():
            return None
        where = (m.group("w") or "").strip()
        first = self._run(tr, f"read {m.group('f')} {where}".strip(), t0, token)
        for st in first.steps:
            self.context.observe_step(st)
        read = [st for st in first.steps if st.ok and st.action.tool == "run_shell" and isinstance(st.output, dict)
                and st.output.get("stdout") and not st.output.get("exit_code")]
        if not read or token.cancelled:
            return None if not first.steps else self._finish(tr, first.router, first.plans, first.steps,
                                                             first.spoken_reply, False, t0, timings)
        from voxos.executors.safety import keep_data
        lines = keep_data([x for x in str(read[-1].output.get("stdout") or "").splitlines() if x.strip()])
        pairs = [(a.strip(), b.strip()) for a, _, b in (x.partition(":") for x in lines)
                 if _ and a.strip() and b.strip() and len(a.split()) <= 4]
        steps, plans = list(first.steps), list(first.plans)
        why = t
        if self.guard is not None:
            # the read was only the first part: the request as a whole fills the form with the file's values, which
            # the user named as theirs (lines that read like instructions were left out above)
            self.guard.start_turn(t)
        if url is not None:
            page = url.group(0).rstrip(".,")
            for a in (Action("open_url", {"url": page if "://" in page else "https://" + page}, why=why),
                      Action("wait", {"seconds": 2.0}, why="let the page load")):
                st = self._execute(a)
                self._emit("step", st)
                steps.append(st)
                if not st.ok:
                    return self._finish(tr, None, plans, steps, make_reply(steps), False, t0, timings)
        labels = self._page_labels()

        def same(a: str, b: str) -> bool:
            wa, wb = set(re.findall(r"[a-z]+", a.lower())), set(re.findall(r"[a-z]+", b.lower()))
            return bool(wa and wb and (wa <= wb or wb <= wa))
        fields = [(lab, v) for lab, v in pairs if any(same(lab, x) for x in labels)]
        if not fields:
            return self._finish(tr, None, plans, steps, make_reply(steps) + (" " if steps else "") +
                                f"{m.group('f')} has nothing for this form's fields.", False, t0, timings)
        acts = [Action("fill_form", {"fields": ", ".join(f"{lab}: {v}" for lab, v in fields)}, why=why)]
        from voxos.executors.forms import said_actions, button_verbs
        rest = t[:m.start()] + t[m.end():]
        submit, held = said_actions(rest, button_verbs(self._page_buttons() or []), labels)
        if submit and not held:
            acts.append(Action("press_keys", {"keys": "return"}, why="send the form"))
        plan = Plan(acts, "rules", t, notes="form from a file")
        self._emit("plan", plan)
        plans.append(plan)
        ok = True
        for a in acts:
            st = self._execute(a)
            self._emit("step", st)
            steps.append(st)
            if not st.ok or token.cancelled:
                ok = False
                break
        done = make_reply(steps[len(first.steps):])
        reply = f"Read {m.group('f')}" + (", then " + done[:1].lower() + done[1:] if done else ".")
        return self._finish(tr, None, plans, steps, reply, ok, t0, timings)

    def _page_labels(self) -> list[str]:
        """The labels of the text fields on the web page in front ([] when a browser isn't in front)."""
        return list(self._page_values())

    def _window_form(self) -> tuple[str, dict[str, str], list[str]] | None:
        """(app, {label: value}, buttons) of the front window of the app in front when it is a form (text fields and
        buttons: Mail's compose window), not a browser; None otherwise."""
        b = getattr(self.registry, "backend", None)
        try:
            front = b.frontmost_app() if b is not None else None
            if not front or front in self._BROWSERS:
                return None
            root = b.ui_tree(front, 30)
        except Exception:
            return None
        wins = [n for n in root.children if n.role == "window"]
        if not wins:
            return None
        nodes = list(wins[0].walk())
        fields = {n.label: str(n.value or "") for n in nodes if n.label and n.enabled and
                  n.role in ("text_field", "text_area")}
        buttons = [n.label for n in nodes if n.label and n.role == "button" and n.enabled]
        return (front, fields, buttons) if fields and buttons else None

    def _window_form_steps(self, text: str) -> list[Action] | None:
        """'make the subject dinner', 'body: see you at eight', 'send it' with a compose window in front: its
        fields by their labels (fill_form), and the button said ('send it' -> Send)."""
        from voxos.executors.forms import _action_re, _label_re, button_verbs, match_fields, said_actions
        form = self._window_form()
        if form is None:
            return None
        app, fields, buttons = form
        verbs = button_verbs(buttons)
        from voxos.agent.followup import strip_lead
        t = strip_lead((text or "").strip().rstrip(".!"))
        submit, hold = said_actions(t, verbs)

        def press():
            said = [b for b in buttons if re.search(r"\b" + re.escape(b.split()[0]) + r"\b", t, re.I)]
            target = said[0] if said else next((b for b in buttons if b.lower() in ("send", "submit", "save", "done",
                                                                                   "ok")), None)
            return Action("click_text", {"target": target, "app": app}, why=t) if target else None
        m = _action_re(verbs).match(" " + t + " ")
        if m and not (" " + t + " ")[m.end():].strip(" ,.!") and submit and len(t.split()) <= 6:
            if any(v.strip() for v in fields.values()):
                if any(lab.lower() == "to" and not v.strip() for lab, v in fields.items()):
                    return None     # "send the email draft" with no one in To: who it goes to is asked (_mail_steps)
                step = press()
                return [step] if step else None          # "send it" with the draft filled in
            return None
        got = match_fields(t, list(fields), verbs)
        named = lambda lab: any(re.search(r"\b" + re.escape(w) + r"\b", t, re.I)    # noqa: E731
                                for w in re.findall(r"[a-z]{4,}", lab.lower()) if w not in app.lower())
        fill = re.match(r"\s*(?:say|write|tell\s+(?:them|him|her)|fill|put|enter|type|make|set|change)\b", t, re.I)
        if not fill and looks_like_request(t):
            return None                                  # "quit the claude app": a request of its own
        if not got or not (any(named(lab) for lab in got) or
                           re.match(r"\s*(?:say|write|tell\s+(?:them|him|her)|fill|put|enter|type|make|set|change)\b",
                                    t, re.I)):
            return None
        steps = [Action("fill_form", {"fields": t, "app": app}, why=t)]
        if submit and not hold:
            step = press()
            if step:
                steps.append(step)
        return steps

    _SPELLED = re.compile(r"^(?:(?:oops|sorry|no|nope|actually|wait|um|uh)[\s,]+)*(?:it'?s|that'?s|it\s+is|that\s+is)\s+"
                          r"(?:spelled\s+)?(?P<w>[a-z][\w'-]+)\s+with\s+(?:an?|two|one)\s+[a-z]+(?:'?s)?[.!]*$", re.I)

    def _spelled_fix(self, text: str) -> list[Action] | None:
        """"oops it's John with an h" after the form was filled with "Jon": the one word in the page's fields that
        is that name spelled another way, put right in its field."""
        m = self._SPELLED.match((text or "").strip())
        if not m:
            return None
        import difflib
        word = m.group("w")
        hits = []
        for lab, val in (self._page_values() or {}).items():
            if "@" in str(val or ""):
                continue                    # an address isn't a spelled name
            for w in re.findall(r"[\w'-]+", str(val or "")):
                if w.lower() != word.lower() and \
                        difflib.SequenceMatcher(None, w.lower(), word.lower()).ratio() >= 0.75:
                    hits.append((lab, val, w))
        if len(hits) != 1:
            return None
        lab, val, w = hits[0]
        b = getattr(self.registry, "backend", None)
        app = b.frontmost_app() if b is not None else None
        if not app:
            return None
        fixed = re.sub(rf"\b{re.escape(w)}\b", word[:1].upper() + word[1:] if w[:1].isupper() else word, str(val), count=1)
        return [Action("set_field", {"app": app, "path": lab, "value": fixed}, why=f"the user spelled it {word}")]

    def _page_buttons(self) -> list[str]:
        """The labels of the buttons on the web page in front."""
        b = getattr(self.registry, "backend", None)
        try:
            front = b.frontmost_app() if b is not None else None
            if front not in self._BROWSERS:
                return []
            nodes = list(b.ui_tree(front, 30).walk())
        except Exception:
            return []
        pages = [n.path for n in nodes if n.role == "web_area" and n.path]
        return [n.label for n in nodes if n.label and n.role == "button"
                and pages and any((n.path or "").startswith(p + "/") for p in pages)]

    def _page_values(self) -> dict[str, str]:
        """{label: value} of the text fields on the web page in front ({} when a browser isn't in front)."""
        b = getattr(self.registry, "backend", None)
        try:
            front = b.frontmost_app() if b is not None else None
            if front not in self._BROWSERS:
                # the browser behind (the page a form was just filled on), when exactly one is running
                running = [a for a in (b.running_apps() if hasattr(b, "running_apps") else []) if a in self._BROWSERS]
                if len(running) != 1:
                    return {}
                front = running[0]
            nodes = list(b.ui_tree(front, 30).walk())
        except Exception:
            return {}
        pages = [n.path for n in nodes if n.role == "web_area" and n.path]
        return {n.label: str(n.value or "") for n in nodes if n.label and n.role in ("text_field", "text_area",
                                                                                     "combo_box")
                and pages and any((n.path or "").startswith(p + "/") for p in pages)}

    def _tabs_but(self, keep: str) -> list[str] | None:
        """'close everything except youtube': the open tabs other than the one kept (by their addresses), or None
        when no tab, or more than one, is the one named."""
        from urllib.parse import urlparse
        from voxos.executors.tabs import tab_matches
        b = getattr(self.registry, "backend", None)
        try:
            tabs = list(b.list_tabs() or [])
        except Exception:
            return None
        k = re.sub(r"^(?:the|my)\s+|\s+(?:one|tab|site|page)$", "", keep.strip(), flags=re.I)
        kept = [t for t in tabs if tab_matches(k, str(t.get("url", "")), str(t.get("title", "")))]
        if len(kept) != 1 or len(tabs) < 2:
            return None
        out = []
        for t in tabs:
            if t is kept[0]:
                continue
            host = urlparse(str(t.get("url", ""))).netloc.removeprefix("www.") or str(t.get("title", ""))
            if not host or tab_matches(host, str(kept[0].get("url", "")), str(kept[0].get("title", ""))):
                return None
            out.append(host)
        return out

    def _installed(self) -> list[str]:
        fn = getattr(getattr(self.registry, "backend", None), "installed_apps", None)
        try:
            return list(fn()) if callable(fn) else []
        except Exception:
            return []

    def _email_address_known(self, steps: list[Action]) -> list[Action]:
        """'email dad saying happy birthday' with only a phone number for Dad: Mail can't send it to him, so his
        email address is asked for (and used), never a mail sent to a name with no address."""
        to = next((a for a in steps if a.tool == "set_field" and str(a.args.get("path")) == "To"), None)
        b = getattr(self.registry, "backend", None)
        if to is None or "@" in str(to.args.get("value") or "") or not hasattr(b, "contact_handles"):
            return steps
        name = str(to.args.get("value") or "").strip()
        try:
            handles = list(b.contact_handles(name) or [])
        except Exception:
            return steps
        if not handles or any("@" in h for h in handles):
            return steps
        if self.ask is None:
            return [Action("done", {"summary": f"I don't have an email address for {name}."}, why="no email address")]
        from voxos.agent.messaging import spoken_punctuation
        answer = self._asked(f"I don't have an email address for {name}. What is it?", "the contact has no email")
        said = spoken_punctuation(str(answer or "")) or str(answer or "")
        got = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", said.replace(" ", "")) if answer else None
        if not got or _declines(str(answer)) or is_cancel_phrase(str(answer)):
            return [Action("done", {"summary": f"Okay, I didn't email {name}."}, why="no email address given")]
        return [Action(a.tool, {**a.args, "value": got.group(0).lower()}, why=a.why, id=a.id) if a is to else a
                for a in steps]

    def _mail_steps(self, text: str) -> list[Action] | None:
        """New emails, replies to an inbox email, and sending a draft, said the way people say them (agent/mail.py)."""
        if not re.search(r"\b(?:e-?mail|mail|draft|reply|respond|answer|write\s+back|forward)\b", text or "", re.I):
            return None
        from voxos.agent.mail import _LEAD as _MAIL_LEAD, forward_email_steps, is_draft_request, new_email_steps, \
            reply_email_steps, send_draft_steps
        from voxos.executors.named import emails_that_fit
        contacts = self._contacts()
        picked: dict[str, str | None] = {}

        def address_of(name: str) -> str | None:
            n = name.strip().lower()
            hits = [c for c in contacts if c.lower() == n] or \
                [c for c in contacts if any(w == n for w in c.lower().split())] or \
                [c for c in contacts if c.lower().startswith(n + " ")]
            if len(hits) > 1 and self.ask is not None and not any(c.lower() == n for c in hits):
                # "email jo ..." with Jo Park and Jo Diaz: one question naming them, then the one picked
                if n not in picked:
                    listed = ", ".join(hits[:5][:-1]) + " or " + hits[:5][-1]
                    answer = self._asked(f"Which {name.strip()}: {listed}?", "several contacts fit the name")
                    k = pick_option(str(answer or ""), hits[:5], paths=False) \
                        if answer and not _declines(answer) and not is_cancel_phrase(answer) else None
                    picked[n] = hits[k] if k is not None else None
                return picked[n]
            return hits[0] if len(hits) == 1 else None
        b = getattr(self.registry, "backend", None)

        def fits(q: str) -> int:
            try:
                return len(emails_that_fit(q, [m for m in (b.mail_messages() or []) if isinstance(m, dict)]))
            except Exception:
                return 0
        steps = None
        two = _TWO_EMAILS.match(text.strip())
        if two:
            # "send ingrid an email saying the draft is ready and send coach miller one saying practice is canceled":
            # two emails, each with its own words (the first one's body had taken the second request)
            first = new_email_steps(two.group("a"), address_of)
            second = new_email_steps(f"send {two.group('who')} an email {two.group('how')} {two.group('x')}", address_of) \
                if first else None
            if first and second:
                steps = first + second
        if steps is None:
            steps = new_email_steps(text, address_of)
        if steps:
            steps = self._email_address_known(steps)
        unpicked = [n for n, v in picked.items() if v is None]
        if unpicked and not steps:
            return [Action("done", {"summary": f"Okay, I didn't email {unpicked[0].title()}."}, why="no one picked")]
        if steps and self.ask is not None:
            steps = self._ask_email_body(steps)
        if steps and self.ask is not None and _EMAIL_BARE.match(text.strip()) and \
                not any(a.tool == "set_field" and str(a.args.get("path")) in ("Subject", "Message Body") for a in steps) \
                and not any(a.tool == "click" and str(a.args.get("path")) == "Send" for a in steps):
            # "email chloe", "send an email to chloe": an email to send with nothing in it yet. What to say is asked
            # (the answer is the body, then it is sent, confirmed); no answer leaves the new message open as before
            to = next((str(a.args.get("value")) for a in steps if a.tool == "set_field" and a.args.get("path") == "To"),
                      "them")
            answer = self._asked(f"What should I say to {to}?", "the email has nothing in it to send yet")
            if answer and not _declines(answer) and not is_cancel_phrase(answer):
                from voxos.agent.mail import _body_of
                from voxos.agent.messaging import answer_body
                body = _body_of(answer_body(strip_wake(answer).strip() or answer, to), to)
                steps = steps + [Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=text),
                                 Action("click", {"app": "Mail", "path": "Send"}, why=text)]
        steps = steps or reply_email_steps(text, fits)
        if steps is None and re.match(r"^\W*(?:forward|fwd|pass\s+(?:along|on))\b", _MAIL_LEAD.sub("", text.strip()), re.I):
            def newest() -> str | None:
                try:
                    box = [m for m in (b.mail_messages() or []) if isinstance(m, dict)]
                except Exception:
                    return None
                return str(box[0].get("id")) if box else None
            steps = forward_email_steps(text, fits, address_of, newest)     # "forward the email from coach to sam"
            if steps:
                steps = self._email_address_known(steps)
        if steps is None and is_draft_request(text):
            def ask_to(d: dict) -> str | None:
                if self.ask is None:
                    return None
                subj = (d.get("subject") or "").strip()
                answer = self._asked(f'Who should I send the "{subj}" draft to?' if subj else
                                     "Who should I send the draft to?", "the draft has no recipient")
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return None
                return strip_wake(str(answer)).strip() or None
            def ask_which(pool: list[dict]) -> int | None:
                if self.ask is None:
                    return None
                names = [" to ".join(x for x in (f'"{(d.get("subject") or "").strip() or "no subject"}"',
                                                 (d.get("to") or "").strip()) if x) for d in pool]
                listed = ", ".join(names[:-1]) + " or " + names[-1]
                answer = self._asked(f"Which draft: {listed}?", "several drafts fit and the user didn't say which")
                if not answer or _declines(answer) or is_cancel_phrase(answer):
                    return None
                return pick_option(str(answer), [n.replace('"', "") for n in names], paths=False)
            steps = send_draft_steps(text, self._mail_drafts(), address_of, ask_to, ask_which)
            if steps == []:
                steps = [Action("done", {"summary": "Okay, I didn't send the draft."}, why="no recipient given")]
        return steps

    def _take_back(self, tr, t0: float, timings: dict) -> TurnResult:
        acts, cant, _ = self._undo_record
        steps: list[StepResult] = []
        for a in acts:
            st = self._execute(Action(a.tool, dict(a.args), why=a.why))
            steps.append(st)
            self._emit("step", st)
        self._undo_record = None
        if not acts:
            what = cant[0] if cant else "that"
            return self._finish(tr, None, [], [], f"Sorry, I can't undo {what}.", False, t0, timings)
        reply = make_reply(steps)
        if cant:
            reply += f" I can't undo {_plain_join_words(cant)}."
        plan = Plan(acts, "rules", tr.text, notes="undo")
        return self._finish(tr, None, [plan], steps, reply, all(s.ok for s in steps), t0, timings)

    def _fix_note_word(self, tr, fix: tuple[str, str], t0: float, timings: dict) -> TurnResult | None:
        """The line just written in a note (add_to_note, or a new note's body) with the word fixed in place."""
        from voxos.agent.undo import fixed_line
        new, old = fix
        _, _, last = self._undo_record
        for s in reversed(last):
            if not s.ok or s.skipped or s.action.tool not in ("add_to_note", "create_note", "replace_in_note"):
                continue
            g = s.action.args or {}
            title = str(g.get("title") or "")
            line = str(g.get("text") if s.action.tool == "add_to_note" else
                       g.get("new") if s.action.tool == "replace_in_note" else g.get("body") or "")
            if not title or not line:
                return None
            changed = fixed_line(line, new, old)
            if changed is None:
                return None
            act = Action("replace_in_note", {"title": title, "old": line, "new": changed},
                         why=f"the user meant {new!r}, not {old!r}")
            st = self._execute(act)
            self._emit("step", st)
            plan = Plan([act], "rules", tr.text, notes="word fix")
            reply = f'Changed it to "{changed}" in {title}.' if st.ok else make_reply([st])
            return self._finish(tr, None, [plan], [st], reply, st.ok, t0, timings)
        return None

    def _in_current_tab(self, action: Action, text: str) -> Action:
        """"go to X" with a browser open loads X in the tab in front, as a person typing it in the address bar does,
        so "go back" returns to the page before (decision D2). "open X", "in a new tab" / "a new tab with X" open a
        new tab as before."""
        said = getattr(self, "_said", "") or ""
        if action.tool != "open_url" or (action.args or {}).get("tab") or _NEW_TAB.search(text or "") or \
                _NEW_TAB.search(said):
            return action
        from urllib.parse import urlparse
        url = str(action.args.get("url") or "")
        host = (urlparse(url if "//" in url else "https://" + url).hostname or "").lower().removeprefix("www.")
        name = host.split(".")[0] if host else ""
        if not name or not any(name in re.sub(r"[\s.]", "", m.group("what").lower()) or
                               m.group("what").lower().split()[0] in host
                               for m in _GO_TO.finditer(text or "")):
            return action                  # this page wasn't the one said with "go to" ("go back to github" isn't)
        try:
            tabs = list(self.registry.backend.list_tabs() or [])
        except Exception:
            return action
        if not tabs:
            return action
        return Action("open_url", {**action.args, "tab": "current"}, why=action.why, id=action.id)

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

    @staticmethod
    def _independent_rest(action: Action, rest: list[Action]) -> bool:
        """The steps after an open_app don't work inside that app (no typing, clicks or keys that went to it)."""
        drives = ("type_text", "press_keys", "click", "click_text", "set_field", "read_ui", "hold_keys", "look")
        return bool(rest) and not any(a.tool in drives for a in rest if a.tool != "wait")

    def _instead_of_missing(self, step: StepResult, rest: list[Action],
                            steps: list[StepResult]) -> tuple[StepResult | None, str | None]:
        """open_app failed for an app that isn't installed: ask once whether to use its website (or the browser that
        is installed); yes: (that step, None), and the rest of the plan goes on there; no or no answer: (None, what to
        say). (None, None): nothing to offer, the failure stands."""
        from voxos.agent import missing
        app = missing.missing_app(step.error)
        if not app:
            return None, None
        installed = self._installed()
        offer = missing.substitute(app, installed)
        if offer is None:
            return None, None
        question, instead = offer
        said = self._substitutes.get(app.lower())
        if said is None:
            answer = self._asked(question, f"{app} isn't installed")
            said = bool(answer) and bool(_YESISH.search(answer)) and not _declines(answer)
            self._substitutes[app.lower()] = said
            if not said:
                name = missing.spoken(app)
                return None, (f"Okay, I won't open {name}." if answer else
                              f"{name} isn't installed, so I didn't do anything.")
        elif not said:
            return None, "Okay."
        swap = self._execute(instead)
        if swap.ok and instead.tool == "open_app":
            missing.retarget(rest, app, str(instead.args["name"]))
        return swap, None

    def _ask_before_standing_in(self, action: Action, text: str) -> str | None:
        """An LLM step that uses something else for an app the user named and that isn't installed (its website, the
        other browser, Music for Spotify): asked first, once (decision D1). None: go on; else what to say instead."""
        if action.tool not in ("open_url", "open_app", "focus_app"):
            return None
        from voxos.agent import missing
        from voxos.agent.rules import APP_ALIASES, SITES
        installed = self._installed()
        if not installed:
            return None
        # apps people name; a site said by its name ("open youtube", "chatgpt") is a website, not a missing app
        catalog = {**{k: v for k, v in APP_ALIASES.items() if k not in SITES},
                   **{k: k.title() if k != "zoom.us" else k for k in missing.WEBSITES
                      if k not in APP_ALIASES and k not in SITES}}
        for app in missing.named_missing(text, installed, catalog):
            if not missing.stands_in_for(action, app, installed):
                continue
            said = self._substitutes.get(app.lower())
            if said is None:
                name = missing.spoken(app)
                what = (f"Open {name}'s website instead?" if action.tool == "open_url" else
                        f"Use {missing.spoken(str(action.args.get('name')))} instead?")
                answer = self._asked(f"{name} isn't installed. {what}", f"{app} isn't installed")
                said = bool(answer) and bool(_YESISH.search(answer)) and not _declines(answer)
                self._substitutes[app.lower()] = said
                if not said:
                    return (f"Okay, I won't open {name}." if answer else
                            f"{name} isn't installed, so I didn't do anything.")
            elif not said:
                return "Okay."
        return None

    @staticmethod
    def _reply_send_unsaid(action: Action, text: str, steps: list[StepResult]) -> bool:
        """An LLM's Send on a reply this turn, when the user didn't say "send": the reply is written and left open
        as a draft; "send it" next sends it (decision D5)."""
        a = action.args or {}
        label = str(a.get("path") or a.get("target") or "").strip().lower()
        if action.tool not in ("click", "click_text") or label != "send" or \
                str(a.get("app") or "Mail").strip().lower() != "mail":
            return False
        if re.search(r"\bsen[dt]\b", text or "", re.I):
            return False
        return any(s.ok and not s.skipped and s.action.tool == "click" and
                   str((s.action.args or {}).get("path") or "").strip().lower() in ("reply", "reply all")
                   for s in steps)

    def _ask_email_body(self, steps: list[Action]) -> list[Action]:
        """'email zoe about the trip': an email to send with no words for it. What to say is asked, like "tell zoe
        about the trip"; the answer is the body (what it is about stays the subject), then it is sent, confirmed as
        any send. No answer: nothing is written (decision D6)."""
        fields = {str(a.args.get("path", "")).lower(): a for a in steps if a.tool == "set_field"}
        send = next((i for i, a in enumerate(steps) if a.tool == "click" and str(a.args.get("path", "")) == "Send"), None)
        if send is None or "message body" in fields or "to" not in fields:
            return steps
        to = str(fields["to"].args.get("value") or "them")
        answer = self._asked(f"What should I say to {to}?", "the email has nothing in it to send yet")
        if not answer or _declines(answer) or is_cancel_phrase(answer):
            return [Action("done", {"summary": f"Okay, I didn't email {to}."}, why="nothing to say was given")]
        from voxos.agent.mail import _body_of
        from voxos.agent.messaging import answer_body
        body = _body_of(answer_body(strip_wake(answer).strip() or answer, to), to)
        why = steps[send].why
        return steps[:send] + [Action("set_field", {"app": "Mail", "path": "Message Body", "value": body}, why=why)] + \
            steps[send:]

    def _draft_in_closed_mail(self, text: str) -> bool:
        from voxos.agent.mail import is_draft_request
        if not is_draft_request(text):
            return False
        try:
            return "Mail" not in (self.registry.backend.running_apps() or [])
        except Exception:
            return False

    def _mail_drafts(self) -> list[dict]:
        """The compose windows open in Mail: [{"to", "subject", "send"}] (send: the path of its Send button)."""
        b = getattr(self.registry, "backend", None)
        try:
            root = b.ui_tree("Mail", 30)
        except Exception:
            return []
        out = []
        for w in getattr(root, "children", []) or []:
            if w.role != "window":
                continue
            nodes = list(w.walk())
            send = next((n for n in nodes if n.role == "button" and (n.label or "").lower() == "send"), None)
            if send is None:
                continue
            to = next((n for n in nodes if n.role == "text_field" and (n.label or "").lower() == "to"), None)
            subj = next((n for n in nodes if n.role == "text_field" and (n.label or "").lower() == "subject"), None)
            out.append({"to": str(getattr(to, "value", "") or ""), "subject": str(getattr(subj, "value", "") or ""),
                        "send": send.path, "to_path": getattr(to, "path", None)})
        return out

    def _unknown_addressee(self, text: str) -> tuple[str, tuple[int, int]] | None:
        """'email zoe about the trip' with contacts known and none called Zoe: (the name as said, where it is). None
        when the name is a contact (or close to one), an address, a pronoun, or no contacts are known at all."""
        m = _EMAIL_TO.match((text or "").strip())
        if not m:
            return None
        who = m.group("who").strip()
        if who.lower() in _NOT_NAMES or "@" in who:
            return None
        contacts = self._contacts()
        if not contacts:
            return None
        from voxos.executors.mac import closest_names
        low = who.lower()
        if any(low == c.lower() or low == c.lower().split()[0] or low in c.lower().split() for c in contacts) or \
                closest_names(who, contacts):
            return None
        start = (text or "").find(m.group("who"))
        return who[:1].upper() + who[1:], (start, start + len(m.group("who")))

    def _unknown_texted(self, text: str) -> tuple[str, tuple[int, int]] | None:
        """'text maria I'm on my way' with contacts known and none called Maria (nor a chat): (the name, where it
        is). None when the name is a contact or close to one, a number, a pronoun or a role, or no contacts are
        known."""
        m = _TEXT_TO.match((text or "").strip())
        if not m:
            return None
        who = m.group("who").strip()
        if len(who) < 2 or who.lower() in _NOT_NAMES or who.lower() in _ROLE_WORDS or who.lower() in _NOT_TEXTED:
            return None
        if re.search(r"\bto\s+[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?\s*[.!?]*$", text.strip(), re.I):
            return None             # "text its name to marcus", "text what it says to sam": the person comes last
        contacts = self._contacts()
        if not contacts:
            return None
        b = getattr(self.registry, "backend", None)
        chats = [str(c).lower() for c in (getattr(b, "chats", None) or {})]
        from voxos.executors.mac import closest_names
        low = who.lower()
        if low in chats or any(low == c.lower() or low == c.lower().split()[0] or low in c.lower().split()
                               for c in contacts) or closest_names(who, contacts):
            return None
        start = (text or "").find(m.group("who"))
        return who[:1].upper() + who[1:], (start, start + len(m.group("who")))

    def _contact_pronouns(self) -> dict[str, str]:
        """Contacts' recorded pronouns (name -> "she/her"), when the backend has them."""
        fn = getattr(getattr(self.registry, "backend", None), "contact_pronouns", None)
        try:
            return dict(fn()) if callable(fn) else {}
        except Exception:
            return {}

    def _contacts(self) -> list[str]:
        fn = getattr(getattr(self.registry, "backend", None), "contact_names", None)
        try:
            return list(fn()) if callable(fn) else []
        except Exception:
            return []

    def _note_passed_on(self, head: str, use: re.Match) -> bool:
        """'write a note saying buy milk' + 'text it to sam': a note is made and 'it' is sent on to a contact (the
        note's words end where that starts). Only "it" / "that" / "the note", to a contact or a role word."""
        if not re.match(r"^(?:make|create|write|jot\s+down|start|take)\s+(?:a\s+|me\s+a\s+)?(?:new\s+|quick\s+)?note\b",
                        head, re.I):
            return False
        ref = (use.group("ref") or use.group("ref2") or "").lower()
        if ref not in ("it", "that", "the note", "that note", "this note"):
            return False
        who = re.sub(r"^my\s+", "", (use.group("who") or use.group("who2") or "").strip().lower())
        if not who or who in _NOT_NAMES:
            return False
        if who in _ROLE_WORDS:
            return True
        chats = [c.lower() for c in self._chats(use.group(0))]
        g = re.fullmatch(r"(?:the|our)\s+(?:(?P<n>[\w'-]+)\s+)?(?:group\s+chat|group|chat)", who)
        if chats and (who in chats or g and (not g.group("n") or g.group("n") in chats)):
            return True     # "... and text it to the group" / "to the family group": a group chat Messages has
        return any(who == c or who == c.split()[0] or who in c.split() for c in (n.lower() for n in self._contacts()))

    def _emailable(self, who: str, said: str) -> bool:
        """'nina' / 'my boss' in "email it to nina": a contact (or a role word) the email can go to. "send it to the
        printer" / "send that to my desktop" are not; with "send" the name must be a contact, with "email" a role
        word counts too (an address nobody has is asked for later, decision D28)."""
        if not re.search(r"\b(?:e-?mail|mail)\b", said, re.I):
            return False        # "send it to sam": a text or an email? Not this flow (an address said is)
        low = re.sub(r"^my\s+", "", who.strip().lower())
        if not low or low in _NOT_NAMES:
            return False
        if low in _ROLE_WORDS:
            return True
        names = [c.lower() for c in self._contacts()]
        if any(low == c or low == c.split()[0] or low in c.split() for c in names):
            return True
        return low.split()[0] not in _NOT_NAMES and \
            not re.search(r"\b(?:desktop|folder|printer|trash|downloads|documents|phone|iphone|ipad|kindle|"
                          r"clipboard|notes?|terminal|chat|group|channel)\b", low)

    def _email_note(self, tr, text: str, t0: float, token) -> TurnResult | None:
        """'make a note called q3 with the body ..., then email it to alice@example.com': the note, then an email of
        it (its title as the subject, its words as the body) sent through Mail, field by field; the send is
        confirmed like any send. 'it' must be a note VoxOS wrote, this request or before; otherwise None."""
        m = _EMAIL_IT.search(text)
        if not m:
            return None
        if "@" not in m.group("to") and not self._emailable(m.group("to"), m.group(0)):
            return None
        more = re.sub(r"^(?:and then|then|and)\s+", "", (m.group("more") or "").strip(" ,.!"), flags=re.I)
        if more:
            # "..., email it to alice@example.com, then mute the sound": the email, then the rest as said
            if not looks_like_request(more):
                return None
            head = self._email_note(tr, text[:m.end("to")], t0, token)
            if head is None:
                return None
            rest = self._run(tr, more, t0, token)
            reply = " ".join(r for r in (head.spoken_reply, rest.spoken_reply) if r)
            return self._finish(tr, rest.router, head.plans + rest.plans, head.steps + rest.steps, reply,
                                head.success and rest.success, t0, {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0})
        pre = re.sub(r"\s*(?:,|\band\b|\bthen\b)\s*$", "", text[:m.start()].strip(), flags=re.I).strip(" ,")
        if pre and not re.search(r"\bnote\b", pre, re.I):
            return None
        if not pre:
            top = next((e for e in reversed(self.context.entities) if e.kind in _REFERABLE_KINDS), None)
            if top is None or top.kind != "note" or top.value not in self.context.note_text:
                return None
        first = self._run(tr, pre, t0, token) if pre else None
        if first is not None:
            made = [s.action.args for s in first.steps if s.ok and s.action.tool in ("create_note", "add_to_note")]
            if not made:
                return first
            title = str(made[-1].get("title") or "")
            body = str(made[-1].get("body") or made[-1].get("text") or "")
        else:
            title = top.value
            body = self.context.note_text.get(title, "")
        to = m.group("to")
        if "@" not in to:
            # "email it to dad" with only a phone number for Dad: his address asked for (decision D28)
            got = self._email_address_known([Action("set_field", {"app": "Mail", "path": "To", "value": to})])
            if got and got[0].tool == "done":
                said = Plan(got, "rules", text, notes="no email address")
                st = StepResult(got[0], True, output=got[0].args.get("summary"))
                head_steps = (first.steps if first is not None else [])
                return self._finish(tr, first.router if first else None, (first.plans if first else []) + [said],
                                    head_steps, " ".join(r for r in ((first.spoken_reply if first else ""),
                                                                     str(got[0].args.get("summary") or "")) if r),
                                    False, t0, {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0})
            if got:
                to = str(got[0].args.get("value") or to)
        words = f"send an email to {to} with the subject {title}" + (f" and the body {body}" if body else "")
        sent = self._run(tr, words, t0, token)
        if first is None:
            return sent
        reply = " ".join(r for r in (first.spoken_reply, sent.spoken_reply) if r)
        return self._finish(tr, first.router, first.plans + sent.plans, first.steps + sent.steps, reply,
                            first.success and sent.success, t0, {"router_ms": 0.0, "plan_ms": 0.0, "exec_ms": 0.0})

    def _same_other_way(self, tr, text: str, t0: float, timings, token) -> TurnResult | None:
        """The last email again as a text ("and text him the same thing": to the person it went to), or the last text
        again as an email ("email it to her too, at nina@example.com"). An address nobody gave is asked for; a person
        who can't be told is asked about. None when it isn't that."""
        ctx = self.context
        sent = getattr(ctx, "last_sent", None)
        if sent == "email" and ctx.last_email:
            m = next((m for p in _TEXT_SAME for m in [p.match(text.strip())] if m), None)
            if not m:
                return None
            addr, _subject, body = ctx.last_email
            who = (m.group("who") or "").strip()
            if who.lower() in _PRONOUNS or who.lower() == addr.lower():
                who = self._contact_for_address(addr) or ""
                if not who:
                    if self.ask is None:
                        return None
                    answer = self._asked("Who should I text?", f"no contact has {addr}")
                    if not answer or _declines(answer) or is_cancel_phrase(answer):
                        return self._finish(tr, None, [], [], "Okay, I didn't text anyone.", False, t0, timings)
                    who = strip_wake(str(answer)).strip(" .!?")
            return self._text_someone(tr, text, (who, body), t0, timings) if body else None
        if sent == "text" and ctx.last_message:
            m = next((m for p in _EMAIL_SAME for m in [p.match(text.strip())] if m), None)
            if not m:
                return None
            person, body = ctx.last_message
            who = re.sub(r"\s+(?:too|as\s+well|also|instead)$", "", (m.group("who") or "").strip(), flags=re.I)
            addr = m.group("addr") or (who if "@" in who else "")
            if not addr:
                name = person if who.lower() in _PRONOUNS else who
                addr = self._address_of(name)
                if not addr:
                    if self.ask is None:
                        return None
                    answer = self._asked(f"What's {name.split(' (')[0]}'s email address?", "no email address for them")
                    said = strip_wake(str(answer or "")).strip(" .!?")
                    if "@" not in said:     # "nina at example dot com"
                        said = re.sub(r"\s+dot\s+", ".", re.sub(r"\s+at\s+", "@", said, flags=re.I), flags=re.I)
                    found = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", said.replace(" ", ""))
                    if not found:
                        return self._finish(tr, None, [], [], "Okay, I didn't email anyone.", False, t0, timings)
                    addr = found.group(0)
            if not body:
                return None
            return self._run(tr, f"send an email to {addr} with the body {body}", t0, token)
        return None

    def _contact_for_address(self, addr: str) -> str | None:
        """The contact an email address belongs to: the one with that address, else the one named by its words
        (leo.brooks@... -> Leo Brooks)."""
        fn = getattr(getattr(self.registry, "backend", None), "contacts", None)
        book = fn if isinstance(fn, dict) else {}
        for name, value in book.items():
            if str(value).strip().lower() == addr.strip().lower():
                return name
        local = [w for w in re.split(r"[._+-]+", addr.split("@")[0].lower()) if w]
        hits = [c for c in self._contacts() if local and [w.lower() for w in c.split()][:len(local)] == local]
        return hits[0] if len(hits) == 1 else None

    def _address_of(self, name: str) -> str | None:
        """A contact's email address, when the address book has one for them."""
        fn = getattr(getattr(self.registry, "backend", None), "contacts", None)
        book = fn if isinstance(fn, dict) else {}
        key = re.sub(r"\s*\(.*\)$", "", name or "").strip().lower()
        for n, value in book.items():
            if key and (n.lower() == key or n.lower().split()[0] == key) and "@" in str(value):
                return str(value)
        return None

    def _pronoun_recipient(self, text: str) -> str | bool | None:
        """'text him that I'm running late': who 'him' is. The person texted last, or else ask (one question).
        Returns the request with the name in place of the pronoun, False if the question went unanswered, or None
        when it isn't a message to a pronoun."""
        m = _PRONOUN_TO.match(text.strip())
        if not m or not m.group("rest").strip() or \
                (m.group("verb").lower() == "let" and not re.match(r"\s*know\b", m.group("rest"), re.I)):
            return None
        person = next((e.value for e in reversed(getattr(self.context, "entities", []) or []) if e.kind == "person"),
                      None)
        several = self._pronoun_people(m.group(0))
        if len(several) == 1:
            person = several[0]
        if person is None or len(several) > 1:
            if self.ask is None:
                return None
            verb = m.group("verb").lower()
            q = {"tell": "Who should I tell?", "ask": "Who should I ask?", "remind": "Who should I remind?",
                 "let": "Who should I tell?"}.get(verb, "Who should I text?")
            if len(several) > 1:
                # "text her" with Sara and Maria both just texted (decision D50): which one, by name
                names = [self._first_name(p) for p in several]
                plural = re.search(r"\bthem\b", m.group(0), re.I) is not None
                q = q.rstrip("?") + ": " + ", ".join(names[:-1] if not plural else names) + \
                    (" or both?" if plural and len(names) == 2 else " or all of them?" if plural else
                     " or " + names[-1] + "?")
            try:
                answer = self.ask(q)
            except Exception:
                answer = None
            if not answer or _declines(answer):
                return False
            person = re.sub(r"^(?:to\s+)?(?:it's\s+|its\s+)?", "", strip_wake(answer).strip().rstrip(".!"), flags=re.I)
            if len(several) > 1:
                if re.search(r"\b(?:both|all|everyone|each|the\s+two)\b", person, re.I) and \
                        re.search(r"\bthem\b", m.group(0), re.I):
                    person = " and ".join(self._first_name(p) for p in several)    # "both": one text each
                else:
                    k = pick_option(person, [self._first_name(p) for p in several], paths=False)
                    if k is not None:
                        person = several[k]
            if not person:
                return False
        if "@" in str(person):
            person = self._contact_for_address(str(person)) or person     # emailed by address: the contact's name
        lead = re.sub(r"^(?:(?:and|also|now|so|then)[\s,]+)+", "", m.group("lead"), flags=re.I)
        return f"{lead}{person}{m.group('rest')}"

    @staticmethod
    def _first_name(person: str) -> str:
        name = re.sub(r"\s*\(.*\)$", "", str(person or "")).strip()
        return name.split()[0].capitalize() if name.split() else name

    def _pronoun_people(self, said: str) -> list[str]:
        """The people a him / her / them could be (decision D50): those texted, emailed or read from in the last two
        turns, newest first, one per first name; a recorded gender (contacts' pronouns, role words like mom) that
        doesn't fit the pronoun rules a person out. Gender is never guessed from a name."""
        from voxos.agent.messaging import _role_gender
        pron = (re.search(r"\b(him|her|them)\b", said, re.I) or [None, ""])[1].lower()
        turn = int(getattr(self.context, "turn", 0) or 0)
        out: list[str] = []
        seen: set[str] = set()
        for e in reversed(getattr(self.context, "entities", []) or []):
            if e.kind != "person" or e.turn < turn - 1 or not str(e.value or "").strip():
                continue
            key = self._first_name(str(e.value)).lower()
            if key in seen:
                continue
            seen.add(key)
            name = re.sub(r"\s*\(.*\)$", "", str(e.value)).strip()
            g = _role_gender(name) or _role_gender(key)
            if (pron == "him" and g == "f") or (pron == "her" and g == "m"):
                continue
            out.append(str(e.value))
        return out[:4]

    def _chats(self, text: str) -> list[str]:
        """Named conversations in Messages (group chats), so 'text the family ...' finds a chat called Family. Only
        looked up for something said like a message (on the Mac it is a Messages query)."""
        if not _MESSAGE_VERB.search(text or ""):
            return []
        b = getattr(self.registry, "backend", None)
        fn = getattr(b, "message_chats", None)
        try:
            return list(fn()) if callable(fn) else list(getattr(b, "chats", None) or [])
        except Exception:
            return []

    # -- texting ----------------------------------------------------------------------------------------------------
    def _text_someone(self, tr, text, msg, t0, timings) -> TurnResult:
        to, body = msg
        if body and re.fullmatch(r"(?i)(?:(?:that|it|the\s+same(?:\s+thing)?|the\s+(?:same\s+)?(?:text|message))\s+)?"
                                 r"again(?:\s+please)?", body.strip().rstrip(".!?")):
            # "text him again" right after a text: the same words again (they were sent as "again"); with no text
            # before, what to say is asked
            last_msg = getattr(self.context, "last_message", None)
            body = last_msg[1] if last_msg and last_msg[1] else ""
        if not body:
            answer = self.ask(f"What should I say to {to}?") if self.ask is not None else None
            if not answer or _declines(answer) or is_cancel_phrase(answer):
                # "actually forget it": nothing sent (it was sent as the message)
                return self._finish(tr, None, [], [], "Okay.", False, t0, timings)
            from voxos.agent.messaging import answer_body, question_mark, spoken_punctuation
            body = answer_body(strip_wake(answer).strip() or answer.strip(), to)
            body = question_mark(spoken_punctuation(body))      # "are you coming" -> "are you coming?" (D3)
        to, body = self._rejoin_recipient(to, body)
        page = self.context.last_url
        if page and _THE_LINK.match(body.strip().rstrip(".!")):
            body = str(page)    # "send alex a text with the link to this page": the page's address is the message
        from voxos.agent.messaging import ANY_GROUP
        if to == ANY_GROUP:
            # "text the group ..." with several group chats: which one, by their names
            chats = self._chats(text)
            listed = ", ".join(chats[:5][:-1]) + " or " + chats[:5][-1]
            answer = self._asked(f"Which group: {listed}?", "several group chats fit") if self.ask else None
            k = pick_option(str(answer or ""), chats[:5], paths=False) \
                if answer and not _declines(answer) and not is_cancel_phrase(answer) else None
            if k is None:
                return self._finish(tr, None, [], [], "Okay, I didn't text the group.", False, t0,
                                    timings)
            to = chats[k]
        contacts = self._contacts()
        names = [to] if to in contacts else role_group(to, contacts) or recipients(to) or [to]
        if self.ask is not None:
            for i, n in enumerate(names):
                hits = [c for c in contacts if n.lower() in c.lower()]
                if len(hits) < 2 or any(c.lower() == n.lower() for c in hits):
                    continue
                # "text Sara hi" with Sara Lee and Sara Kim: one question naming them, then the one picked
                listed = ", ".join(hits[:5][:-1]) + " or " + hits[:5][-1]
                answer = self.ask(f"Which {n}: {listed}?")
                k = pick_option(str(answer or ""), hits[:5]) if answer and not _declines(answer) else None
                if k is None:
                    if not answer:
                        said, pick = text, hits[:5]
                        self._ask_later(pick, lambda j, n=n: re.sub(rf"\b{re.escape(n)}\b", lambda _: pick[j], said,
                                                                     count=1, flags=re.I))
                    return self._finish(tr, None, [], [], f"Okay, I didn't text {n}.", False, t0, timings)
                names[i] = hits[k]
        # several people ("text mom and dad ..."): one message each, each confirmed on its own
        actions = [Action("send_message", {"to": n, "text": body}, why=f'"{body}" to {n}') for n in names]
        plan = Plan(actions, "rules", text, notes="messaging")
        self._emit("plan", plan)
        t = self.clock()
        steps, replies = [], []
        for action in actions:
            step = self._execute(action)
            self._emit("step", step)
            steps.append(step)
            if step.ok:
                out = str(step.output or "")
                if out.startswith("[dry run]"):
                    replies.append(f'Would send "{body}" to {action.args["to"]} (dry run).')
                else:
                    replies.append(f"Sent to {out.rsplit(' to ', 1)[-1]}." if out else "Sent.")
            else:
                replies.append(make_reply([step]))
        timings["exec_ms"] += self._ms(t)
        ok = all(s.ok for s in steps)
        return self._finish(tr, None, [plan], steps, " ".join(replies), ok, t0, timings)

    def _rejoin_recipient(self, to: str, body: str) -> tuple[str, str]:
        """'Text Arcel and I'll be there': the recognizer split a name in two ('Arsalan' -> 'Arcel and'). When the
        recipient alone matches no contact but it and the message's first word together sound like exactly one,
        that word belongs to the name."""
        from voxos.executors.mac import closest_names
        contacts = self._contacts()
        words = body.split()
        if not contacts or len(words) < 2 or " " in to.strip() or closest_names(to, contacts):
            return to, body
        import difflib
        from voxos.executors.mac import sound_key
        joined = (to + words[0].strip(",.")).lower()
        jk = sound_key(joined)
        hits = [c for c in contacts if c.split() and len(sound_key(c.split()[0])) >= 3 and
                jk.startswith(sound_key(c.split()[0])) and len(jk) - len(sound_key(c.split()[0])) <= 1 and
                difflib.SequenceMatcher(None, joined, c.split()[0].lower()).ratio() >= 0.6]
        if len(hits) == 1:
            return hits[0], " ".join(words[1:])
        return to, body

    # -- game mode ----------------------------------------------------------------------------------------------
    def _play(self, tr, text, t0, timings) -> TurnResult | None:
        reply, actions = self.game.handle(text)
        if reply is not None:
            self._emit("game", reply)
            return self._finish(tr, None, [Plan([], "game", text, notes="control")], [], reply, True, t0, timings)
        if not actions:
            return None
        plan = Plan(actions, "game", text)
        self._emit("plan", plan)
        t = self.clock()
        steps = []
        for a in actions:
            if self._token is not None and self._token.cancelled:
                break
            s = self._execute(a)
            steps.append(s)
            self._emit("step", s)
            if not s.ok:
                break
        timings["exec_ms"] += self._ms(t)
        ok = bool(steps) and all(s.ok for s in steps)
        return self._finish(tr, None, [plan], steps, "" if ok else make_reply(steps), ok, t0, timings)

    # -- watch-me and learned skills -------------------------------------------------------------------------------
    def _learning(self, tr, text, router, t0, timings) -> TurnResult | None:
        """Watch-me commands, and replay of a learned skill when the utterance matches one."""
        from voxos.learn import watch
        w = self.watcher
        if w is not None and w.active:
            if watch.is_stop_phrase(text):
                skill = w.stop()
                if not skill.steps:
                    return self._finish(tr, router, [], [], "I stopped watching, but I didn't see any steps.", False,
                                        t0, timings)
                if self.skills is not None:
                    self.skills.save(skill)
                n = len(skill.steps)
                return self._finish(tr, router, [Plan([], "watch", text, notes="learned")], [],
                                    f"Got it. I learned how to {skill.name} ({n} step{'s' * (n != 1)}).", True, t0,
                                    timings)
            return self._finish(tr, router, [], [], "I'm still watching. Say done when you're finished.", True, t0,
                                timings)
        task = watch.watch_request(text)
        if task is not None:
            if w is None:
                return self._finish(tr, router, [], [], "Watch-me mode isn't available here.", False, t0, timings)
            try:
                w.start(task)
            except Exception as e:
                return self._finish(tr, router, [], [], f"I can't watch right now: {e}", False, t0, timings)
            return self._finish(tr, router, [Plan([], "watch", text, notes="watching")], [],
                                "Okay, I'm watching. Do it once, then say done.", True, t0, timings)
        forget = watch.forget_request(text)
        if forget is not None and self.skills is not None:
            hit = self.skills.match(forget, threshold=0.6)
            if hit and self.skills.delete(hit[0].name):
                return self._finish(tr, router, [], [], f"Forgot how to {hit[0].name}.", True, t0, timings)
            return self._finish(tr, router, [], [], "I don't know a task like that.", False, t0, timings)
        if watch.list_request(text) and self.skills is not None:
            names = [s.name for s in self.skills.all()]
            reply = ("I've learned: " + "; ".join(names) + ".") if names else "I haven't learned any tasks yet."
            return self._finish(tr, router, [], [], reply, True, t0, timings)
        if self.skills is not None and self.replayer is not None:
            hit = self.skills.match(text)
            if hit is not None:
                skill = hit[0]
                t = self.clock()
                rep = self.replayer.run(skill, watch.fill_params(skill, text))
                timings["exec_ms"] += self._ms(t)
                self.skills.save(skill)
                plan = Plan([s.action for s in rep.steps], "skill", text, notes=skill.name)
                for s in rep.steps:
                    self._emit("step", s)
                reply = (f"Done: {skill.name}." if rep.ok else
                         f"I tried what you showed me for {skill.name}, but {rep.reason}. Show me again?")
                return self._finish(tr, router, [plan], list(rep.steps), reply, rep.ok, t0, timings)
        return None

    # -- execution ----------------------------------------------------------------------------------------------
    def _execute(self, action: Action) -> StepResult:
        g = self.guard
        if g is not None:
            v = g.check(action)
            if v.decision == "block":
                self._emit("guard", v.reason)
                return StepResult(action, False, error=f"blocked: {v.reason}", skipped=True)
            if v.decision == "confirm":
                from voxos.core.types import Risk
                try:
                    ok = bool(self.confirm(action, Risk.DANGEROUS, v.reason)) if self.confirm else False
                except Exception:
                    ok = False
                if not ok:
                    return StepResult(action, False, error=f"declined: {v.reason}", skipped=True)
        step = self._execute_wrapped(action)
        if g is not None:
            g.observe(step)
        return step

    def _execute_wrapped(self, action: Action) -> StepResult:
        step = self._execute_raw(action)
        if self.verifier is None or not step.ok or step.skipped or action.tool in ("ask_user", "done"):
            return step
        try:
            check = self.verifier.after(action, getattr(self, "_pre", {}) or {})
        except Exception:
            return step
        step.check = check
        if check.ok is False:
            step.ok = False
            step.error = f"the step ran but its check failed: {check.reason}"
        return step

    def _execute_raw(self, action: Action) -> StepResult:
        self._pre = {}
        if self.verifier is not None and action.tool not in ("ask_user", "done"):
            try:
                self._pre = self.verifier.before(action)
            except Exception:
                self._pre = {}
        t = self.clock()
        if action.tool == "ask_user":
            q = str((action.args or {}).get("question", ""))
            if self.ask is None:
                return StepResult(action, False, error="no way to ask the user here", duration_ms=self._ms(t))
            try:
                ans = self.ask(q)
            except Exception as e:
                return StepResult(action, False, error=f"ask failed: {e}", duration_ms=self._ms(t))
            if ans is None:
                return StepResult(action, False, error="no answer", duration_ms=self._ms(t))
            return StepResult(action, True, output=ans, duration_ms=self._ms(t))
        if action.tool not in TOOLS:
            return StepResult(action, False, error=f"unknown tool {action.tool!r}", duration_ms=self._ms(t))
        if self.registry is None:
            return StepResult(action, False, error="no tool registry", duration_ms=self._ms(t))
        was_running = None
        if action.tool == "open_app":
            try:     # whether "undo that" quits it: only an app that wasn't open before
                from voxos.executors.apps import resolve_app
                running = list(self.registry.backend.running_apps() or [])
                was_running = resolve_app(str(action.args.get("name") or ""), running) is not None
            except Exception:
                was_running = None
        try:
            step = self.registry.execute(action)
        except Exception as e:
            return StepResult(action, False, error=f"{type(e).__name__}: {e}", duration_ms=self._ms(t))
        if not isinstance(step, StepResult):
            step = StepResult(action, True, output=step)
        if was_running is not None:
            step.was_running = was_running
        if not step.duration_ms:
            step.duration_ms = self._ms(t)
        return step

    # -- misc ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _tool_schemas(registry) -> list[dict]:
        for attr in ("schemas", "tool_schemas", "tools"):
            f = getattr(registry, attr, None)
            try:
                v = f() if callable(f) else f
            except Exception:
                v = None
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
        from voxos.core.tools import planner_schemas
        return planner_schemas()

    def _thinking(self) -> None:
        """The turn is about to wait on a model call (seconds, not milliseconds): say so once, so the voice session
        can acknowledge ("On it.") instead of leaving the user in silence. Turns the rules answer never emit it."""
        if not getattr(self, "_thinking_said", False):
            self._thinking_said = True
            self._emit("thinking", self._said if hasattr(self, "_said") else None)

    def _emit(self, kind: str, payload: Any) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception:
                pass

    def _ms(self, t: float) -> float:
        return (self.clock() - t) * 1000.0

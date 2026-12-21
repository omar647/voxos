"""A follow-up said in the conversation, made explicit from what the conversation is about.

People say the next request against the last one: "add sunscreen to it", "put a scarf in there", "and a phone
charger", "now rename it to christmas", "same thing but for running shoes", "quit the first one", "open that page
in chrome", "text its name to marcus". followup() puts the thing referred to in the words ("add a phone charger to
the packing list note", "search for running shoes", "quit Spotify", "open claude.ai in chrome", "text marcus camping
checklist"), so the same parsers that read a whole request read it, and the request still says only what the user
said. It works from the context (core/context.py): the entities in the order they came up and the actions of the
last request, never from the words of one benchmark phrase.

None means the words aren't a follow-up of that kind (they go on as said).
"""

from __future__ import annotations

import os
import re

from voxos.nlu.normalize import looks_like_request

# "ok", "now", "and", "so" before a request: talk, not part of it ("ok now rename it to reading list")
_LEAD = re.compile(r"^(?:(?:ok(?:ay)?|now|and|also|so|then|alright|all\s+right|great|cool|perfect|nice|right|oh|um+|hmm+|"
                   r"uh+|well|next|plus|yes|yeah|yep|yup|sure)\b[\s,]*)+", re.I)
_ADD_VERB = (r"(?:add|put|throw|write|stick|jot(?:\s+down)?|include|append|toss|pop|type|drop|list|stick|note"
             r"(?:\s+down)?|chuck|slap)")
# "in there", "to it", "on that list", "into this note"
_TARGET = (r"(?:in|into|to|on|onto|under|inside)\s+(?:(?:that|this|the\s+same|the\s+new)\s+(?:note|list|one)|"
           r"the\s+(?:note|list)|it|there|that|this|here)")
_ADD_TO_IT = re.compile(rf"^{_ADD_VERB}\s+(?P<x>.+?)\s+{_TARGET}(?:\s+(?P<tail>.+?))?$|"
                        rf"^{_ADD_VERB}\s+{_TARGET}\s+(?P<x2>.+)$", re.I)
# "put eggs in the first one", "add milk to the other note" with two notes in this conversation
_NOTE_NTH = re.compile(rf"^{_ADD_VERB}\s+(?P<x>.+?)\s+(?:in|into|to|on|onto)\s+the\s+(?P<n>first|1st|second|2nd|third|3rd|last|"
                       r"other|previous|earlier|former|older|latter|newer)\s+(?:one|note|list)$", re.I)
_ADD_BARE = re.compile(rf"^{_ADD_VERB}\s+(?P<x>.+?)(?:\s+(?:too|as\s+well|also))?$", re.I)
_MORE = re.compile(r"^(?:(?:and|also|plus)\s+(?:also\s+)?)?(?P<x>.+?)(?:\s+(?:too|as\s+well))?$", re.I)
_RENAME = re.compile(r"^(?:change|make|set)\s+(?:its|the(?:\s+note'?s)?|that\s+note'?s|the\s+note)\s+(?:name|title)\s+"
                     r"(?:to|into)\s+(?P<new>.+)$|^(?:rename|retitle)\s+(?:it|that|this(?:\s+one)?|the\s+note)\s+"
                     r"(?:as\s+|to\s+)?(?P<new2>.+)$|^call\s+(?:it|that|this(?:\s+one)?|the\s+note)\s+(?P<new3>.+?)"
                     r"(?:\s+instead)?$|^(?:actually\s+)?(?:name|title)\s+it\s+(?P<new4>.+)$", re.I)
_SEND_TITLE = re.compile(r"^(?P<v>text|send|message|tell|txt)\s+(?:(?P<to1>[\w' -]+?)\s+)?(?:its\s+(?:name|title)|"
                         r"the\s+(?:name|title)(?:\s+of\s+(?:it|that|the\s+note|that\s+note))?|the\s+note'?s\s+"
                         r"(?:name|title))(?:\s+to\s+(?P<to2>[\w' -]+?))?$", re.I)
_SEARCH_MORE = re.compile(r"^(?:(?:do|try)\s+)?(?:the\s+)?same(?:\s+(?:thing|search|again))?(?:\s*,?\s*but)?\s+(?:for|with|"
                          r"about|on)\s+(?P<x>.+)$|^(?:try|what\s+about|how\s+about|now)\s+(?P<x2>.+?)\??$|"
                          r"^(?:search|look\s+up|google|find)\s+(?:for\s+)?(?P<x3>.+?)\s+(?:instead|too|as\s+well)$", re.I)
_ORDINAL = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2, "last": -1, "previous": -2,
            "other": -2, "earlier": -2, "former": -2, "older": -2, "latter": -1, "newer": -1, "later": -1,
            "original": 0}
_APP_PICK = re.compile(r"^(?P<v>quit|close|kill|exit|shut(?:\s+down)?|switch\s+(?:back\s+)?to|go\s+(?:back\s+)?to|focus(?:\s+on)?|"
                       r"bring\s+up|open)\s+the\s+(?P<n>first|1st|second|2nd|third|3rd|last|previous|other|earlier|former|older|latter|"
                       r"newer|later|original)"
                       r"(?:\s+(?:one|app|application|program))?(?:\s+of\s+(?:those|them|the\s+two|these))?"
                       r"(?:\s+(?:i|we|you)\s+opened)?$", re.I)
# "quit the first two", "close the last three apps" right after opening several
_APP_PICK_MANY = re.compile(r"^(?P<v>quit|close|kill|exit|shut(?:\s+down)?)\s+the\s+(?P<n>first|1st|last)\s+(?P<k>two|2|three|3)"
                            r"(?:\s+(?:ones|apps|applications|programs|of\s+them))?(?:\s+(?:i|we)\s+opened)?$", re.I)
# "reply ok", "reply saying I'll be there", "write back sounds good", "text her back see you soon"
_REPLY_CHAT = re.compile(r"^(?:reply|respond|answer|write\s+back|text\s+(?:him|her|them)\s+back)(?:\s+(?:to\s+(?:him|her|them|"
                         r"it|that)|back))?(?:\s*[:,]|\s+(?:with|saying|that|and\s+say))?\s+(?!(?:to|all|the\s+e-?mail)\b)(?P<x>\S.*)$", re.I)
_BROWSER = r"(?P<b>(?:google\s+)?chrome|firefox|safari|arc|(?:microsoft\s+)?edge|brave)"
_SAME_PAGE = re.compile(r"^(?:open|show|pull\s+up|load|bring\s+up|view)\s+(?:it|that|this|(?:that|the|this)\s+(?:same\s+)?"
                        r"(?:page|site|website|link|url|tab|one|address))(?:\s+again)?\s+(?:in|on|with|using)\s+"
                        + _BROWSER + r"(?:\s+(?:too|instead|as\s+well))?$", re.I)


_LEVEL_SAME = re.compile(r"^(?:set\s+|make\s+|put\s+|turn\s+)?(?:the\s+)?(?P<x>volume|sound|brightness|screen(?:\s+brightness)?)"
                         r"\s+(?:to\s+|at\s+|up\s+to\s+|down\s+to\s+)?(?:the\s+same(?:\s+(?:level|thing|value|number|amount))?|"
                         r"that(?:\s+level)?|the\s+same\s+as\s+(?:that|well))(?:\s+(?:too|as\s+well))?$", re.I)
_ON_SITE = re.compile(r"^(?:(?:now|also|and)\s+)?(?:(?:do|try|search)\s+(?:it|that|the\s+same(?:\s+thing)?)\s+)?(?:on|at)\s+"
                      r"(?P<site>[a-z]+(?:\.com)?)(?:\s+(?:too|as\s+well|instead))?$", re.I)
_DO_SAME = re.compile(r"^(?:(?:do|try)\s+)?(?:the\s+)?same(?:\s+thing)?(?:\s*,?\s*but)?\s+(?:again\s+)?(?P<p>for|to|with|in|on|at)\s+(?P<x>.+?)"
                      r"(?:\s+(?:too|as\s+well))?$|^do\s+(?:the\s+same|that|it)(?:\s+thing)?\s+(?:again\s+)?"
                      r"(?P<p2>for|to|with|in|on|at)\s+(?P<x2>.+?)(?:\s+(?:too|as\s+well))?$", re.I)
_SAME_SEARCH = re.compile(r"^(?:(?:do|run|try)\s+)?(?:the\s+)?same\s+search(?:\s+again)?\s+(?:there|here|in\s+(?:it|there|this\s+tab|"
                          r"the\s+new\s+(?:tab|one)|a\s+new\s+tab|that\s+tab)|in\s+" + _BROWSER + r")(?:\s+(?:too|as\s+well))?$",
                          re.I)
_FORM_SAME = re.compile(r"^(?:(?:now|and|ok(?:ay)?|then)\s+)*(?:(?:do|fill\s+in|fill\s+out)\s+(?:the\s+same(?:\s+thing)?|that|it|"
                        r"the\s+same\s+form)|(?:the\s+)?same(?:\s+thing)?)\s+(?:again\s+)?(?:on|at|for|in)\s+(?:the\s+(?:page|site)\s+)?"
                        r"(?P<u>(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?)(?:\s+(?:too|as\s+well))?$", re.I)
_OPEN_LINK = re.compile(r"^(?:open|pull\s+up|load|show)\s+(?:it|that|the\s+link|that\s+link|the\s+page|that\s+page)"
                        r"(?:\s+(?:for\s+me|here|on\s+my\s+(?:mac|computer)))?(?:\s+(?:too|as\s+well|also))?$", re.I)
_READ_IT = re.compile(r"^(?:read|show|print|cat|tell\s+me)\s+(?:me\s+)?(?:it|that|that\s+file|the\s+file|what\s+it\s+says|"
                      r"what(?:'s|\s+is|s)\s+(?:in|inside)\s+(?:it|that(?:\s+file)?|the\s+file)|what(?:'s|\s+is|s)\s+inside|"
                      r"what\s+(?:it|that\s+file|the\s+file)\s+(?:says|contains|has\s+in\s+it))"
                      r"(?:\s+back)?(?:\s+(?:to|for)\s+me)?(?:\s+out(?:\s+loud)?)?$|"
                      r"^what\s+does\s+(?:it|that(?:\s+file)?|the\s+file)\s+(?:say|contain|have\s+in\s+it)(?:\s+inside)?$|"
                      r"^what(?:'s|\s+is|s)\s+(?:in|inside)\s+(?:that|the)\s+file$|"
                      r"^what(?:'s|\s+is|s)\s+(?:written\s+)?(?:in|inside)\s+(?:it|there)$|^what(?:'s|\s+is|s)\s+inside$", re.I)
_RUN_THERE = re.compile(r"^run\s+(?P<cmd>.+?)\s+(?:in\s+)?(?:there|in\s+that\s+(?:folder|directory|project|repo)|in\s+"
                        r"the\s+same\s+(?:folder|directory|place))$", re.I)
# "turn it back on", "switch that off again": the switch the last request flipped
_BACK_ON = re.compile(r"^(?:turn|switch|flip|put|leave|keep)\s+(?:it|that|them)\s+(?:back\s+)?(?P<s>on|off)(?:\s+again)?$|"
                      r"^(?:turn|switch|flip|put)\s+(?:it|that|them)\s+(?P<s2>on|off)\s+again$", re.I)
# "put it back", "switch it back", "change that back the way it was", "bring it back": a switch flipped back
_SWITCH_BACK = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:put|switch|change|set|flip|turn|bring)\s+(?:it|that|them)"
                          r"\s+back(?:\s+(?:the\s+way\s+it\s+was|how\s+it\s+was|to\s+(?:normal|how\s+it\s+was|what\s+it\s+was)|"
                          r"again))?(?:\s+please)?$", re.I)
# "and bluetooth too" after "turn off wifi": the same switch the same way, for the one named
_SWITCH_TOO = re.compile(r"^(?:the\s+)?(?P<x>wi-?\s?fi|bluetooth|airdrop|hotspot|personal\s+hotspot|airplane\s+mode|"
                         r"night\s+shift|do\s+not\s+disturb)\s+(?:too|as\s+well|also)$", re.I)
_SAME_BROWSER = re.compile(r"^(?:pull|bring|load)\s+(?:it|that|this)(?:\s+page)?\s+up\s+(?:in|on)\s+" + r"(?P<b>(?:google\s+)?"
                           r"chrome|firefox|safari|arc|(?:microsoft\s+)?edge|brave)(?:\s+(?:too|instead|as\s+well))?$|"
                           r"^(?:do\s+)?(?:the\s+)?same(?:\s+thing)?\s+(?:in|on|with)\s+(?P<b2>(?:google\s+)?chrome|firefox|"
                           r"safari|arc|(?:microsoft\s+)?edge|brave)(?:\s+(?:too|as\s+well))?$", re.I)
# "text that page to jordan", "send the link to sam", "text jordan this link"
_WHO = r"(?!(?:a|an|the|this|that|it|text|link|page|with|to)\b)[a-z][\w'-]*(?:\s+(?!(?:a|an|the|this|that|it|text|link|page|with|to)\b)[a-z][\w'-]*)?"
_SEND_PAGE = re.compile(r"^(?:text|send|message|txt)\s+(?:(?P<to1>" + _WHO + r")\s+)?(?:a\s+link\s+to\s+)?(?:that|this|the)\s+"
                        r"(?:page|link|site|website|url|address|tab)(?:\s+to\s+(?P<to2>" + _WHO + r"))?(?:\s+too)?$", re.I)
# "text it to leila" after a note: what the note says
# "text dad about it too" after a note: the same, the note named by "about it" (worker 66: "about it too" was sent);
# "text dad that too" names it by "that" (worker 71: "too" was sent)
_SEND_IT = re.compile(r"^(?:text|send|message|txt)\s+(?:it|that|this|the\s+note|that\s+note)\s+to\s+(?P<to>[a-z][\w' -]*?)"
                      r"(?:\s+(?:too|as\s+well))?$|"
                      r"^(?:text|message|txt|tell)\s+(?P<to2>" + _WHO + r")\s+about\s+(?:it|that|this|the\s+note|that\s+note)"
                      r"(?:\s+(?:too|as\s+well|also))?$|"
                      r"^(?:text|message|txt|tell|send)\s+(?P<to3>" + _WHO + r")(?<!\sabout)\s+(?:it|that|this|the\s+note|"
                      r"that\s+note)(?:\s+(?:too|as\s+well|also))?$", re.I)
# "text what it says to sam", "send sam what it said" after a file was read
_SEND_READ = re.compile(r"^(?:text|send|message|txt|tell)\s+(?:(?P<to1>[a-z][\w' -]*?)\s+)?what\s+(?:it|that|the\s+file|"
                        r"(?P<who>the\s+email|the\s+message|she|he|they))\s+(?:says|said|wrote|asked|wants)"
                        r"(?:\s+to\s+(?P<to2>[a-z][\w' -]*?))?$", re.I)
# "text the second line to ana", "send the last line to sam" after a file / an email was read
_LINE_TO = re.compile(r"^(?P<v>text|message|txt|send)\s+(?:the\s+)?(?P<ord>first|second|third|fourth|fifth|last)\s+line"
                      r"(?:\s+of\s+(?:it|that|the\s+file))?\s+to\s+(?P<to>[a-z][\w' -]*?)\s*[.!]*$", re.I)
# "then delete it", "open it", "trash that file" after a file was made, found or read
_FILE_IT = re.compile(r"^(?P<v>delete|remove|trash|open|show\s+me)\s+(?:it|that|that\s+file|the\s+file|this\s+file|"
                      r"that\s+one|this\s+one|the\s+one|the\s+screenshot)(?:\s+(?:up|please|for\s+me|in\s+preview|now))?$", re.I)
# "send the same email to nina@example.com", "forward that to bob@x.com" after an email was sent
_SAME_EMAIL = re.compile(r"^(?:send|email|mail|forward)\s+(?:the\s+same(?:\s+(?:email|e-mail|thing|message))?|that(?:\s+email)?|"
                         r"it|this(?:\s+email)?)\s+to\s+(?P<to>[\w.+-]+@[\w-]+(?:\.[\w-]+)+)(?:\s+(?:too|as\s+well))?$|"
                         # "send carmen the same email", "email ivy that too", "forward the same to dev"
                         r"^(?:send|email|mail|forward)\s+(?P<to2>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)\s+(?:the\s+same(?:\s+(?:email|e-mail|thing|"
                         r"message))?|that(?:\s+email)?|it)(?:\s+(?:too|as\s+well))?$|"
                         r"^(?:send|email|mail|forward)\s+(?:the\s+same(?:\s+(?:email|e-mail|thing|message))?|that\s+email)\s+to\s+"
                         r"(?P<to3>[a-z][\w'-]*(?:\s+[a-z][\w'-]*)?)(?:\s+(?:too|as\s+well))?$", re.I)
# "a little brighter" after the brightness was set
_BRIGHT_MORE = re.compile(r"^(?:(?:make\s+it|go|turn\s+it|get\s+it)\s+)?(?P<bit>(?:a\s+)?(?:little\s+|tiny\s+)?(?:bit|touch|tad|smidge|notch)\s+|"
                          r"a\s+little\s+|slightly\s+|just\s+a\s+(?:bit|touch|tad)\s+)?"
                          r"(?P<d>brighter|dimmer|darker)(?:\s+(?:still|please))?$", re.I)
# "a touch more", "keep going" right after a change (brightness here; the volume has its own in agent/sound.py)
_MORE_BARE = re.compile(r"^(?:(?P<bit>(?:just\s+)?(?:a\s+)?(?:little\s+|tiny\s+)?(?:bit|touch|tad|smidge|notch)|a\s+little)\s+|"
                        r"(?:even|some|a\s+lot|way|much)\s+)?more(?:\s+than\s+that)?(?:\s+please)?$|"
                        r"^(?P<on>keep\s+going|again|do\s+it\s+again|further)(?:\s+please)?$", re.I)
# "lower" / "turn it up a bit" right after the brightness was set: that same thing, up or down (worker 53: "lower" had
# turned the volume down)
_LEVEL_WAY = re.compile(r"^(?:(?:turn|put|bring|set|make|take)\s+it\s+)?(?P<bit>(?:a\s+)?(?:little\s+|tiny\s+)?(?:bit|touch|tad|"
                        r"notch)\s+)?(?P<d>lower|higher|less|down|up)(?:\s+(?:a\s+)?(?:little\s+)?(?:bit|touch|tad|notch))?"
                        r"(?:\s+please)?$", re.I)
# "run ls in the first one" / "in the other terminal" with several terminals open
_RUN_IN_NTH = re.compile(r"^(?:run|type|do)\s+(?P<cmd>.+?)\s+in\s+the\s+(?P<n>first|1st|second|2nd|third|3rd|last|other|previous)"
                         r"(?:\s+(?:one|terminal|window|terminal\s+window|tab))?$", re.I)
# "open another one in voxos", "and another in dotfiles" after a terminal was opened
_ANOTHER_TERMINAL = re.compile(r"^(?:(?:open|start|launch|make)\s+)?another(?:\s+one|\s+terminal|\s+window|\s+terminal\s+window)?"
                               r"\s+(?:in|for|at|inside)\s+(?P<x>(?:the\s+|my\s+)?[\w.-]+(?:\s+(?:folder|project|repo|directory))?)$",
                               re.I)
# "switch back to the first one" after opening pages
_TAB_PICK = re.compile(r"^(?:switch|go|jump|flip)\s+(?:back\s+)?to\s+the\s+(?P<n>first|second|third|last|other|previous)"
                       r"(?:\s+(?:one|tab|page))?$", re.I)
# "quit them both", "close both of them" after opening two apps
_BOTH = re.compile(r"^(?P<v>quit|close|kill|exit)\s+(?:them(?:\s+both|\s+all)?|both(?:\s+of\s+them)?|all\s+of\s+them)$", re.I)
# "make a note called x with what i searched for", "save that link in a note called reading"
_NOTE_OF = re.compile(r"^(?:make|create|start|write)\s+(?:a\s+)?(?:new\s+)?note\s+(?:called|named|titled)\s+(?P<t>.+?)\s+"
                      r"(?:with|of|saying|that\s+says)\s+(?:what\s+i\s+(?:searched\s+for|looked\s+up|searched)|"
                      r"(?P<page>(?:that|this|the)\s+(?:link|page|url|address))|"
                      r"(?P<read>what\s+(?:it|that|the\s+file)\s+(?:says|said)))$|"
                      r"^(?:save|put|add|keep|jot\s+down|write\s+down)\s+(?P<page2>(?:that|this|the)\s+(?:link|page|url|address)|"
                      r"what\s+i\s+(?:searched\s+for|looked\s+up))\s+(?:in|into|to|on)\s+(?:a\s+)?(?:new\s+)?note\s+"
                      r"(?:called|named|titled)\s+(?P<t2>.+)$", re.I)
_FILE_NAME = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.[a-z0-9]{1,5}\b", re.I)
_URL_TLD = re.compile(r"\.(?:com|org|net|io|ai|dev|edu|gov|co|app|me|us|uk)\b", re.I)
_URL_IN = re.compile(r"\b(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:/[\w./~%#?=&+-]*)?", re.I)


# "the file you just made", "the note you created", "the one you just read", "the second one you mentioned": something
# VoxOS did or said, referred to by that; said the usual way ("that file", "the second one") for what follows
_YOU_DID = (r"(?:that\s+|which\s+)?(?:you|u|vox(?:os)?)\s+(?:just\s+|already\s+|have\s+|had\s+|did\s+|were\s+)?"
            r"(?:made|make|created|create|wrote|write|written|saved|save|read(?:\s+out)?(?:\s+(?:to\s+)?me)?|opened|open|"
            r"found|find|took|take|taken|mentioned|mention|listed|list|named|name|showed(?:\s+me)?|shown(?:\s+me)?|"
            r"said|told\s+me(?:\s+about)?|pulled\s+up|brought\s+up|gave\s+me|came\s+up\s+with|started|renamed|"
            r"sent|texted|emailed|added|put)"
            r"(?:\s+(?:it|that))?(?:\s+(?:earlier|before|a\s+(?:minute|moment|second)\s+ago|just\s+now))?")
_YOU_THING = re.compile(r"\b(?:the|that|this)\s+(?P<n>(?:first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th|"
                        r"other)\s+)?(?P<k>file|note|page|tab|link|site|website|email|e-mail|message|text|screenshot|"
                        r"picture|image|folder|document|doc|one|thing|search|result|list|terminal|window)s?\s+"
                        + _YOU_DID + r"\b", re.I)
_YOU_SAID = re.compile(r"\bwhat\s+(?:you|u)\s+(?:just\s+)?(?:said|read(?:\s+out)?(?:\s+(?:to\s+)?me)?|told\s+me|"
                       r"found|came\s+up\s+with)(?:\s+(?:earlier|before|just\s+now))?\b", re.I)


# "reopen it", "open it back up", "bring it back", "launch that again" right after an app was quit
_REOPEN = re.compile(r"^(?:(?:actually|wait|oops|sorry)[\s,]+)*(?:re-?open|re-?launch|restart)\s+(?:it|that|that\s+app|the\s+app)"
                     r"(?:\s+(?:again|please|for\s+me))*$|^(?:(?:actually|wait|oops|sorry)[\s,]+)*(?:open|launch|start|bring)\s+"
                     r"(?:it|that|that\s+app|the\s+app)\s+(?:back(?:\s+up)?|again|back\s+up\s+again)(?:\s+please)?$", re.I)


def voxos_refs(text: str) -> str:
    """References to what VoxOS made, read, found or said, put the way the rest reads them: "open the file you just
    made" -> "open that file", "open the second one you mentioned" -> "open the second one", "text sam what you
    just read" -> "text sam what it says"."""
    t = text or ""

    def one(m: re.Match) -> str:
        n, k = m.group("n"), m.group("k").lower()
        if n:
            return f"the {n.strip().lower()} {k}"
        return f"that {k}"
    t = _YOU_THING.sub(one, t)
    t = _YOU_SAID.sub("what it says", t)
    return t


def strip_lead(text: str) -> str:
    """The words without the talk before the request ("ok now ...", "and ...")."""
    return _LEAD.sub("", (text or "").strip()).strip()


def _acts(ctx) -> list:
    """What the last request did: its steps that ran, even when another step of it was stopped ("is there a file
    called budget", found it, the open the 7B added was refused: "yes open that one" is about that file). A request
    where nothing ran leaves the one before."""
    return list(getattr(ctx, "turn_actions", None) or getattr(ctx, "last_actions", None) or [])


_ANOTHER_FILE = re.compile(r"^(?:(?:create|make|add)\s+(?:another(?:\s+one|\s+file)?|one(?:\s+more)?|a\s+second(?:\s+one)?)|"
                           r"(?:and\s+)?another(?:\s+one)?)\s+(?:called|named)\s+(?P<n>[\w.-]+\.[\w]+)"
                           r"(?:\s+(?:too|as\s+well|also))?$", re.I)
_IN_TOO = re.compile(r"^(?:(?:do\s+(?:it|that|the\s+same)|the\s+same|same\s+thing|same)\s+)?in\s+(?:the\s+|my\s+)?"
                     r"(?P<x>[\w.-]+)(?:\s+(?:folder|project|repo|directory))?\s+(?:too|as\s+well|also)$", re.I)


def _last_command(actions) -> str | None:
    """The command the last request ran: run_shell's, a new terminal's, or one typed into Terminal and run."""
    acts = list(actions or [])
    for i in range(len(acts) - 1, -1, -1):
        a, g = acts[i], acts[i].args or {}
        if a.tool in ("run_shell", "new_terminal") and g.get("command"):
            return str(g["command"])
        if a.tool == "type_text" and g.get("text") and i + 1 < len(acts) and acts[i + 1].tool == "press_keys" and \
                str((acts[i + 1].args or {}).get("keys", "")).lower() in ("return", "enter") and \
                any(x.tool in ("focus_app", "open_app", "new_terminal") and "terminal" in
                    str((x.args or {}).get("name", "terminal")).lower() for x in acts[:i]):
            return str(g["text"])
    return None


def _main(actions) -> object | None:
    for a in reversed(list(actions or [])):
        if a.tool not in ("wait", "open_app", "focus_app", "read_ui", "done", "say", "ask_user"):
            return a
    return None


_NOTE_READ_IT = re.compile(r"^(?:what(?:'s|\s+is|s)\s+(?:in|on)\s+(?:it|there|that(?:\s+note)?|the\s+note)(?:\s+now)?|"
                           r"what\s+does\s+(?:it|that(?:\s+note)?|the\s+note)\s+say(?:\s+now)?|"
                           r"what\s+did\s+(?:i|you|we)\s+(?:put|write|add|save)\s+(?:in|on|into)\s+(?:it|there|that(?:\s+note)?|"
                           r"the\s+note)|"
                           r"(?:read|show)\s+(?:me\s+)?(?:it|that(?:\s+note)?|the\s+note)(?:\s+back)?(?:\s+(?:to\s+me|out(?:\s+loud)?|"
                           r"aloud))?(?:\s+again)?)\s*[?.!]*$", re.I)


def _recent_note(ctx) -> str | None:
    """The note the conversation is on: the one the last request made, added to or renamed."""
    a = _main(_acts(ctx))
    if a is not None and a.tool == "click" and (a.args or {}).get("app") == "Notes" and getattr(ctx, "last_note", None):
        return ctx.last_note                # the note just opened and read ("read my camping note", "add x to it")
    if a is None or a.tool not in ("create_note", "add_to_note", "rename_note"):
        return None
    return str((a.args or {}).get("new_title") or (a.args or {}).get("title") or "") or None


def _apps_opened(ctx) -> list[str]:
    """The apps opened in this conversation, in the order they were first opened."""
    out: list[str] = []
    for e in getattr(ctx, "entities", []) or []:
        if e.kind == "app" and e.value and e.value not in out and e.value != "Finder":
            out.append(e.value)
    return out


def followup(text: str, ctx, contacts: list[str] | None = None) -> str | None:
    """The follow-up said as a whole request (module docstring), or None."""
    raw = (text or "").strip().rstrip(".!")
    if not raw or ctx is None:
        return None
    t = voxos_refs(strip_lead(raw))
    parts = re.split(r"\s*[,;.]\s*", t)
    if len(parts) > 1 and (_SWITCH_BACK.match(parts[-1]) or _BACK_ON.match(parts[-1])) and \
            not any(looks_like_request(p) for p in parts[:-1]):
        t = parts[-1]       # "hmm i still need internet, put it back": the remark before it is talk
    if not t:
        return None
    note = _recent_note(ctx)
    last = _main(_acts(ctx))
    m = _BACK_ON.match(t)
    switched = [a for a in _acts(ctx) or [] if a.tool == "set_toggle"]
    if m and len(switched) == 1 and (switched[0].args or {}).get("label"):
        # "turn off wifi" / "ok turn it back on": the same switch, the other way
        on = (m.group("s") or m.group("s2")).lower() == "on"
        label = str(switched[0].args["label"])
        if label.lower() in ("dark", "light"):
            return f"switch to {'dark' if (label.lower() == 'dark') == on else 'light'} mode"
        return f"turn {'on' if on else 'off'} {label}"
    if len(switched) == 1 and (switched[0].args or {}).get("label") and \
            (switched[0].args or {}).get("on") is not None and _SWITCH_BACK.match(t):
        # "kill the wifi" / "put it back", "switch it back": the same switch, the way it was before
        on = not bool(switched[0].args["on"])
        label = str(switched[0].args["label"])
        if label.lower() in ("dark", "light"):
            return f"switch to {'dark' if (label.lower() == 'dark') == on else 'light'} mode"
        return f"turn {'on' if on else 'off'} {label}"
    fu = _file_followups(t, ctx, last)
    if fu:
        return fu
    fu = _more_followups(t, ctx, last, note, contacts)
    if fu:
        return fu
    fu = _it_again(t, ctx, last)
    if fu:
        return fu
    m = _NOTE_NTH.match(t)
    notes = [e.value for e in getattr(ctx, "entities", []) or [] if e.kind == "note"]
    if m and len(notes) >= 2 and last is not None and (last.tool in ("create_note", "add_to_note", "rename_note") or (
            last.tool == "click" and (last.args or {}).get("app") == "Notes")):
        # "new note called a", "another called b", "put eggs in the first one": the notes of this conversation, in
        # the order they came up
        n = _ORDINAL.get(m.group("n").lower())
        if n is not None and -len(notes) <= n < len(notes):
            return f"add {m.group('x').strip()} to the {notes[n]} note"
    if note:
        m = _ADD_TO_IT.match(t)
        if m:
            x = (m.group("x") or m.group("x2") or "").strip()
            tail = (m.group("tail") or "").strip() if m.group("x") else ""
            if tail and not re.match(r"(?:too|as\s+well|also)$", tail, re.I):
                x = f"{x} {tail}"
            return f"add {x} to the {note} note" if x else None
        m = _RENAME.match(t)
        if m:
            new = (m.group("new") or m.group("new2") or m.group("new3") or m.group("new4") or "").strip(" \"'")
            return f"rename the {note} note to {new}" if new else None
        if _NOTE_READ_IT.match(t) and last is not None and last.tool in ("create_note", "add_to_note", "rename_note"):
            # "what's in it" / "read it back to me" right after making a note: that note read, not Notes' list
            return f"read me my {note} note"
        if re.match(r"^(?:delete|trash|remove|bin|erase|get\s+rid\s+of|throw\s+(?:it|that)\s+away)(?:\s+(?:it|that|this)"
                    r"(?:\s+(?:one|note))?)?(?:\s+please)?$", t, re.I) and not re.match(r"^throw", t, re.I) and \
                re.search(r"\b(?:it|that|this)\b", t, re.I) and last is not None and \
                last.tool in ("create_note", "add_to_note", "rename_note"):
            return f"delete the {note} note"    # "make a note called scratch" / "delete it": that note, not a key
        m = _SEND_TITLE.match(t)
        if m and (m.group("to1") or m.group("to2")):
            who = (m.group("to2") or m.group("to1")).strip()
            return f"text {who} {note}"
        if last is not None and last.tool in ("create_note", "add_to_note"):
            m = _ADD_BARE.match(t)
            if m and not re.search(r"\b(?:to|in|into|onto)\s+(?:the|my|a|an|that|this)\b", m.group("x"), re.I):
                return f"add {m.group('x').strip()} to the {note} note"
            if raw != t or re.search(r"\b(?:too|as\s+well)$", raw, re.I):
                # "and a phone charger", "vacuum too": one more of what was just added
                m = _MORE.match(raw)
                x = (m.group("x") if m else "").strip()
                x = strip_lead(x)
                if re.match(r"(?:a|an|another|one\s+more)\s+(?:new\s+)?note\s+(?:called|named|titled)\s+\S", x, re.I):
                    return f"make {x}"      # "make a note called chores", "and a note called errands": a second note
                if x and not looks_like_request(x) and not _is_contact(x, contacts) and len(x.split()) <= 6:
                    return f"add {x} to the {note} note"
    if last is not None and last.tool == "send_message":
        m = re.match(r"^(?:(?:actually|no|sorry|oops|wait)[\s,]+)*(?:send|text|forward|message)\s+(?:that|it|this|the\s+"
                     r"(?:message|text)|the\s+same(?:\s+thing)?)\s+to\s+(?P<to>.+?)(?:\s+(?:too|as\s+well|also|instead))?$",
                     t, re.I)
        if m:
            return f"send the same to {m.group('to')}"
    if _READ_IT.match(t) and last is not None and (last.tool in ("find_files", "screenshot", "open_file") or (
            last.tool == "run_shell" and re.match(r"\s*(?:cp|mv|touch|ditto)\b|\s*(?:printf|echo)\b.*>\s*\S+\s*$",
                                                  str((last.args or {}).get("command") or "")))):
        # "look for list.md and read it to me": the file just found, printed
        f = ctx.last("file") if hasattr(ctx, "last") else None
        if f and re.search(r"\.[a-z0-9]{1,5}$", f, re.I):
            if f.startswith("~/") and f.count("/") == 2:     # "~/Documents/notes.txt": said the way a request names it
                return f"read {os.path.basename(f)} in my {f.split('/')[1].lower()}"
            return f"read {f}"
    m = _RUN_THERE.match(t)
    if m and hasattr(ctx, "last") and not (last is not None and last.tool == "new_terminal") and \
            not any(a.tool == "new_terminal" for a in _acts(ctx) or []):
        # (a terminal opened there is where "there" is: typed into it, as before)
        # "show me the readme in website and then run git status there": in the folder just read or opened
        f = None
        if last is not None and last.tool in ("run_shell", "new_terminal"):
            g = last.args or {}
            p = re.search(r"(?:^|\s)['\"]?(/[^\s'\"]+)", str(g.get("command") or ""))
            f = g.get("cwd") or (os.path.dirname(p.group(1)) if p and "." in os.path.basename(p.group(1))
                                 else p.group(1) if p else None)
        f = f or ctx.last("folder") or (os.path.dirname(ctx.last("file")) if ctx.last("file") else None)
        if f:
            return f"run {m.group('cmd').strip()} in the {os.path.basename(f.rstrip('/'))} folder"
    m = _ANOTHER_FILE.match(t)
    made = ctx.last("file") if hasattr(ctx, "last") else None
    if m and made and last is not None and last.tool == "run_shell":
        # "create a file called a.txt on my desktop", "create one called b.txt too": another, in the same folder
        folder = os.path.basename(os.path.dirname(made).rstrip("/"))
        where = {"Desktop": "on my desktop", "Documents": "in my documents", "Downloads": "in my downloads"}.get(
            folder, f"in the {folder} folder")
        return f"create a file called {m.group('n')} {where}"
    m = _IN_TOO.match(t)
    cmd = _last_command(_acts(ctx))
    if m and cmd:
        # "run git status there", "and in website too": that command, in the folder named now
        if any(a.tool in ("new_terminal", "type_text") for a in _acts(ctx)):
            return f"open a terminal in {m.group('x')} and run {cmd}"     # it ran in a terminal: so does this one
        return f"run {cmd} in the {m.group('x')} folder"
    m = _FORM_SAME.match(t)
    hist = list(getattr(ctx, "history", None) or [])
    if m and hist and any(a.tool == "fill_form" for a in _acts(ctx)):
        # "now do the same on example.org/join" after a form was filled: that request, on the page named now
        said = hist[-1].utterance or ""
        u = next((x for x in _URL_IN.finditer(said) if not said[:x.start()].endswith("@")), None)
        if u:
            return said[:u.start()] + m.group("u").rstrip(".,") + said[u.end():]
    m = _SAME_SEARCH.match(t)
    query = ctx.last("query") if hasattr(ctx, "last") else None
    if m and query:
        # "open a new tab and do the same search there", "do the same search in chrome": the last search, again
        from urllib.parse import quote_plus
        url = "https://www.google.com/search?q=" + quote_plus(query)
        if m.group("b"):
            return f"search for {query} in {m.group('b')}"
        fresh = any(a.tool == "press_keys" and str((a.args or {}).get("keys", "")).lower() == "cmd+t"
                    for a in _acts(ctx)[-2:])
        return f"go to {url}" if fresh else f"search for {query} in a new tab"
    m = _DO_SAME.match(t)
    if m and last is not None:
        # "do the same for mom" after a text, "do the same in website" after a command: the last request again,
        # for the one named now
        who = (m.group("x") or m.group("x2")).strip()
        prep = (m.group("p") or m.group("p2")).lower()
        g = last.args or {}
        from voxos.core.context import _url_query
        query = g.get("query") if last.tool == "web_search" else \
            (_url_query(str(g.get("url") or "")) if last.tool == "open_url" else None)
        if query and prep in ("on", "in", "at"):
            from voxos.agent.rules import SITES
            site = re.sub(r"^(?:the|my)\s+", "", who, flags=re.I).lower()
            if site in SITES:
                return f"search for {query} on {site}"    # "search for headphones" / "do the same on amazon"
        if last.tool == "send_message" and g.get("text") and prep != "in":
            return f"send the same to {who}"
        hist = list(getattr(ctx, "history", None) or [])
        said = (hist[-1].utterance or "") if hist else ""
        if prep == "for" and _FILE_NAME.fullmatch(who.strip()) and not _URL_TLD.search(who.strip()):
            names = [x for x in _FILE_NAME.findall(said) if not _URL_TLD.search(x)]
            if len(names) == 1 and names[0].lower() != who.strip().lower():
                # "copy notes.txt to the desktop" / "now do the same for todo.txt": that request, for the file named now
                return re.sub(rf"\b{re.escape(names[0])}\b", who.strip(), said, count=1)
        if last.tool in ("run_shell", "new_terminal") and g.get("command") and prep in ("in", "for"):
            return f"run {g['command']} in the {re.sub(r'^(?:the|my)\s+', '', who, flags=re.I)} folder"
        what = re.sub(r"^(?:the|my)\s+", "", who, flags=re.I).lower()
        level = _level_set(last)
        step = _level_step(last)
        if step and prep in ("for", "with", "to"):
            # "turn the volume up", "do the same for brightness": the other one stepped the same way
            if re.fullmatch(r"(?:screen\s+)?brightness|the\s+screen|screen|display", what) and last.tool == "set_volume":
                return f"turn the brightness {step}"
            if re.fullmatch(r"volume|sound", what) and last.tool != "set_volume":
                return f"turn the volume {step}"
        if level is not None and prep in ("for", "with", "to"):
            # "set the volume to 30", "same for brightness": that level, for the other one
            if re.fullmatch(r"(?:screen\s+)?brightness|the\s+screen|screen|display", what) and last.tool == "set_volume":
                return f"set the brightness to {level}"
            if re.fullmatch(r"volume|sound", what) and last.tool != "set_volume":
                return f"set the volume to {level}"
        if last.tool == "set_toggle" and g.get("label") and prep in ("for", "with", "to") and \
                str(g["label"]).lower() not in ("dark", "light") and len(what.split()) <= 2:
            # "turn off wifi", "do that again for bluetooth": that switch the same way
            return f"turn {'on' if g.get('on') else 'off'} {what}"
        if last.tool == "create_note" and g.get("body") and prep in ("for", "with"):
            # "make a note called monday with call the bank", "the same but for tuesday": that note, named so
            title = re.sub(r"^(?:a\s+note\s+)?(?:called|named|titled)\s+", "", who, flags=re.I)
            return f"create a note called {title} with the body {' '.join(str(g['body']).split())}"
        if last.tool == "open_url" and prep == "for" and _URL_IN.fullmatch(who.strip()):
            tab = " in a new tab" if str(g.get("tab") or "").lower() != "current" else ""
            return f"open {who.strip()}{tab}"
    m = _LEVEL_SAME.match(t)
    if m and last is not None and _level_set(last) is not None:
        # "set the brightness to 60", "and the volume to the same": that level, for the other one
        what = m.group("x").lower()
        level = _level_set(last)
        if what in ("volume", "sound") and last.tool != "set_volume":
            return f"set the volume to {level}"
        if what not in ("volume", "sound") and last.tool == "set_volume":
            return f"set the brightness to {level}"
    m = _ON_SITE.match(t)
    if m and last is not None and last.tool in ("web_search", "open_url"):
        from voxos.agent.rules import SITES
        from voxos.core.context import _url_query
        g = last.args or {}
        query = g.get("query") if last.tool == "web_search" else _url_query(str(g.get("url") or ""))
        site = re.sub(r"\.com$", "", m.group("site").lower())
        if query and site in SITES:
            return f"search for {query} on {site}"      # "search youtube for usb hubs", "and on amazon"
    m = _OPEN_LINK.match(t)
    if m and last is not None:
        # "text jordan the link github.com/voxos and open it for me too": the address that request carried
        words = " ".join(str(v) for v in (last.args or {}).values() if isinstance(v, str))
        u = _URL_IN.search(words)
        if u and last.tool in ("send_message", "create_note", "add_to_note", "type_text", "set_field"):
            return f"open {u.group(0).rstrip('.,')}"
    if last is not None and last.tool == "web_search":
        m = _SEARCH_MORE.match(t)
        x = (m.group("x") or m.group("x2") or m.group("x3")) if m else None
        if x is None and raw != t and re.match(r"(?:and|also|plus)\b", raw, re.I):
            x = t                               # "and ramen" right after a search
        if x:
            x = re.sub(r"^(?:for|about)\s+", "", x.strip(), flags=re.I)
            if x and not looks_like_request(x) and not _is_contact(x, contacts):
                site = (last.args or {}).get("site") or (last.args or {}).get("engine")
                return f"search for {x}" + (f" on {site}" if site else "")
    m = _REPLY_CHAT.match(t)
    acts = _acts(ctx)
    chat = next((str((a.args or {}).get("path") or "") for a in reversed(acts)
                 if a.tool == "click" and (a.args or {}).get("app") == "Messages"), "")
    if m and chat and "/" not in chat and any(a.tool == "read_ui" for a in acts) and \
            not any(a.tool == "send_message" for a in acts):
        # "read me alex's last message" / "reply ok": a text back to that chat (a Mail reply is the email's own)
        return f"text {chat} saying {m.group('x').strip()}"
    m = _APP_PICK_MANY.match(t)
    if m and _opened_apps_last(ctx):
        apps = _apps_opened(ctx)
        n = {"two": 2, "2": 2, "three": 3, "3": 3}[m.group("k").lower()]
        if len(apps) > n:
            pick = apps[:n] if m.group("n").lower() in ("first", "1st") else apps[-n:]
            verb = m.group("v").lower()
            verb = "quit" if verb in ("kill", "exit", "shut", "shut down") else verb
            return f"{verb} {', '.join(pick[:-1])} and {pick[-1]}"
    m = _APP_PICK.match(t)
    if m and _opened_apps_last(ctx):
        apps = _apps_opened(ctx)
        n = _ORDINAL[m.group("n").lower()]
        if len(apps) >= 2 or (apps and n == -1):    # "the last one" right after opening one app: that app
            pick = apps[-2] if n == -2 else apps[n] if -len(apps) <= n < len(apps) else None
            if pick:
                verb = m.group("v").lower()
                verb = "quit" if verb in ("kill", "exit", "shut", "shut down") else verb
                return f"{verb} {pick}"
    m = _REOPEN.match(t)
    if m and last is not None and last.tool == "quit_app" and (last.args or {}).get("name"):
        return f"open {last.args['name']}"      # "quit slack" / "hmm, reopen it": that app again
    m = _SAME_PAGE.match(t)
    if m:
        url = _page_or_search(ctx, last)
        if url:
            return f"open {re.sub(r'^https?://(?:www[.])?', '', url).rstrip('/')} in {m.group('b')}"
    m = _NEW_TAB_IT.match(t)
    if m and last is not None and last.tool in ("open_url", "web_search", "switch_tab", "browser_nav"):
        url = ctx.last("url") if hasattr(ctx, "last") else None
        if url:
            # "open youtube" / "open it in a new tab": that page again, in a tab of its own
            return f"open {re.sub(r'^https?://(?:www[.])?', '', url).rstrip('/')} in a new tab"
    return None


_NEW_TAB_IT = re.compile(r"^(?:open|load|pull\s+up|put|show)\s+(?:it|that|this|(?:that|the|this)\s+(?:same\s+)?(?:page|site|"
                         r"website|link|one))(?:\s+up)?(?:\s+again)?\s+in\s+(?:a\s+)?(?:new|another|second|separate|"
                         r"different)\s+tab(?:\s+(?:too|as\s+well))?$", re.I)


_DIR_REF = r"(?:it|that|this|the|that\s+new|the\s+new)(?:\s+folder)?(?:\s+(?:you|i)\s+just\s+(?:made|created))?"
_DIR_RENAME = re.compile(rf"^(?:actually\s+)?(?:rename|call)\s+{_DIR_REF}\s+(?:to\s+|as\s+)?(?P<new>[\w.' -]+?)(?:\s+instead)?$", re.I)
_DIR_DELETE = re.compile(rf"^(?:actually\s+)?(?:delete|remove|trash|get\s+rid\s+of)\s+{_DIR_REF}$", re.I)
_WHATS_IN = re.compile(r"^(?:what(?:'s|\s+is|s)|what\s+files\s+are|list\s+what'?s|show\s+me\s+what'?s)\s+(?:in|inside)\s+"
                       r"(?:it|there|that(?:\s+folder)?|this\s+folder|the\s+folder)$", re.I)
_SHOW_IT = re.compile(r"^(?:show|reveal|find)\s+(?:me\s+)?(?:it|that(?:\s+file)?|the\s+file)\s+in\s+(?:the\s+)?finder$", re.I)
_FILE_NAME_TO = re.compile(r"^(?:text|send|message|tell|txt)\s+(?P<to>[\w' -]+?)\s+(?:its\s+name|the\s+(?:file\s+)?name(?:\s+of\s+"
                           r"(?:it|that|the\s+file))?|the\s+file'?s\s+name|what\s+it'?s\s+called)$", re.I)
_WHERE_PUT = re.compile(r"^where\s+(?:did\s+(?:you|it)\s+(?:put|move|go|end\s+up)|is\s+it\s+now|'?s\s+it\s+now)(?:\s+it)?(?:\s+(?:to|now))?\??$",
                        re.I)


# "delete the original", "remove the source file", "open the original" right after a copy
_ORIGINAL = re.compile(r"^(?P<v>delete|remove|trash|get\s+rid\s+of|bin|open)\s+the\s+(?:original|source|old)(?:\s+(?:one|file|copy))?$",
                       re.I)
# "open the copy", "delete the new one" right after a copy
_THE_COPY = re.compile(r"^(?P<v>open|show(?:\s+me)?|delete|remove)\s+the\s+(?:copy|duplicate|new\s+(?:one|copy|file))$", re.I)
# "open the previous file again", "go back to the other file", "reopen the first document"
_FILE_BEFORE = re.compile(r"^(?:(?:re)?open|show(?:\s+me)?|pull\s+up|go\s+back\s+to|switch\s+back\s+to)\s+the\s+"
                          r"(?P<n>previous|other|earlier|first)\s+(?:file|document|doc)(?:\s+again)?$|"
                          r"^(?:(?:re)?open|go\s+back\s+to)\s+the\s+(?P<n2>one)\s+(?:file\s+)?before(?:\s+(?:that|it))?(?:\s+again)?$",
                          re.I)


def _file_said(path: str) -> str | None:
    """A file's path said the way a request names it: "report.pdf in my downloads", "plan.md in the website folder"."""
    path = (path or "").rstrip("/")
    name, folder = os.path.basename(path), os.path.basename(os.path.dirname(path))
    if not name or not folder or "." not in name:
        return None
    if folder in ("Desktop", "Documents", "Downloads", "Pictures", "Music"):
        return f"{name} in my {folder.lower()}"
    return f"{name} in the {folder} folder"


def _made_dir(acts) -> str | None:
    """The folder the last request made (mkdir), or None."""
    for a in reversed(acts or []):
        if a.tool == "run_shell":
            m = re.fullmatch(r"mkdir\s+(?:-p\s+)?(?P<p>'[^']+'|/\S+)", str((a.args or {}).get("command") or "").strip())
            if m:
                return m.group("p").strip("'")
            return None
    return None


def _file_followups(t: str, ctx, last) -> str | None:
    """Folders and files the last request made, moved or found (worker 31): "rename that folder to bills", "delete the
    folder you just made", "what's in it", "show it in finder", "text sam the name of it", "where did you put it"."""
    acts = list(_acts(ctx) or [])
    m = _BACK_ON.match(t)
    pane = str((last.args or {}).get("path") or "") if last is not None and last.tool == "click" and \
        str((last.args or {}).get("app") or "") == "System Settings" else ""
    if m and pane.lower() in ("wi-fi", "bluetooth"):
        # "open the bluetooth settings" / "turn it off": the switch on that pane
        return f"turn {(m.group('s') or m.group('s2')).lower()} {pane}"
    m = _SAME_BROWSER.match(t)
    if m and last is not None and last.tool == "web_search" and (last.args or {}).get("query"):
        # "in chrome search for X" / "do the same in safari": the same search, there
        return f"search for {last.args['query']} in {m.group('b') or m.group('b2')}"
    m = _ORIGINAL.match(t)
    cmd = str((last.args or {}).get("command") or "") if last is not None and last.tool == "run_shell" else ""
    cp = re.fullmatch(r"\s*cp\s+(?:-\w+\s+)*(?P<src>'[^']+'|/\S+)\s+(?:'[^']+'|/\S+)\s*", cmd)
    if m and cp:
        # "copy report.pdf from downloads to documents" / "now delete the original": the file it was copied from
        said = _file_said(cp.group("src").strip("'"))
        return f"{'delete' if m.group('v').lower() != 'open' else 'open'} {said}" if said else None
    m = _THE_COPY.match(t)
    cp2 = re.fullmatch(r"\s*cp\s+(?:-\w+\s+)*(?:'[^']+'|/\S+)\s+(?P<dst>'[^']+'|/\S+)\s*", cmd)
    if m and cp2:
        # "copy plan.pdf to the desktop" / "now open the copy": the file it made
        said = _file_said(cp2.group("dst").strip("'"))
        return f"{m.group('v').lower() if m.group('v').lower() in ('open', 'delete', 'remove') else 'open'} {said}" \
            if said else None
    m = _FILE_BEFORE.match(t)
    files = [e.value for e in getattr(ctx, "entities", []) or [] if e.kind == "file"]
    if m and last is not None and last.tool == "open_file" and len(files) >= 2:
        # "open budget.xlsx", "open todo.txt", "open the previous file again": the one opened before the last
        said = _file_said(files[0] if (m.group("n") or "").lower() == "first" else files[-2])
        return f"open {said}" if said else None
    made = _made_dir(acts)
    m = _DIR_RENAME.match(t)
    if m and made:
        return f"rename {made} to {m.group('new').strip()}"
    if _DIR_DELETE.match(t) and made:
        return f"delete the folder {made}"
    opened = str((last.args or {}).get("path") or "").rstrip("/") if last is not None and last.tool == "open_file" else ""
    opened_dir = opened if opened.startswith("/") and "." not in os.path.basename(opened) else None
    if _WHATS_IN.match(t) and (made or opened_dir):
        return f"what files are in {made or opened_dir}"   # "open my taxes folder" / "what's in it"
    f = ctx.last("file") if hasattr(ctx, "last") else None
    if f and last is not None and last.tool in ("find_files", "run_shell", "open_file", "screenshot"):
        if _SHOW_IT.match(t):
            return f"show {f} in finder"
        m = _FILE_NAME_TO.match(t)
        if m:
            return f"text {m.group('to').strip()} {os.path.basename(str(f).rstrip('/'))}"
        if _WHERE_PUT.match(t) and last.tool == "run_shell":
            return f"find {os.path.basename(str(f).rstrip('/'))}"
    return None


_SAID_PREFIX = re.compile(r"^(?:[^:]{1,60}?\b(?:shows?|says?|said|printed|found|reads?)|ran\s+[^:]{1,80}?)\s*:\s+", re.I)
_NOTE_ANSWER = re.compile(r"^(?:put|save|write|add|jot(?:\s+down)?|store|keep)\s+(?:that|it|this|the)(?:\s+(?:number|answer|"
                          r"result|count|total|list|output|info))?(?:\s+down)?\s+(?:in|into|to|as|on)\s+(?:a\s+)?(?:new\s+)?note\s+"
                          r"(?:called|named|titled)\s+(?P<t>[\w' -]{1,40}?)\s*[.!]?$", re.I)


def answer_said(ctx) -> str | None:
    """What the last request read out or worked out, as VoxOS said it, without its lead ("Ran ls ... | wc -l: 3." ->
    "3", "Calendar shows: Standup (Thu 10:00)." -> "Standup (Thu 10:00)."); None when the last request did
    something else, or said it couldn't."""
    hist = list(getattr(ctx, "history", None) or [])
    if not hist:
        return None
    last = hist[-1]
    tools = set(last.tools or [])
    if tools - {"read_ui", "look", "run_shell", "show_email", "open_app", "focus_app", "find_files", "say"} - \
            ({"click"} if "read_ui" in tools else set()):     # a chat / channel picked, then read
        return None
    reply = " ".join(str(last.reply or "").split())
    if not reply or re.match(r"^(?:sorry|okay|i\s+(?:didn't|can't|won't|couldn't))\b", reply, re.I):
        return None
    return _SAID_PREFIX.sub("", reply, count=1).strip().rstrip(".") or None


def _more_followups(t: str, ctx, last, note: str | None, contacts: list[str] | None = None) -> str | None:
    """Switches, pages, notes, files and apps referred to the way the last request left them (worker 22)."""
    m = _NOTE_ANSWER.match(t)
    if m:
        said = answer_said(ctx)
        if said and len(said) <= 300:
            # "how many files are in my downloads", "put that number in a note called count": what was said
            return f"create a note called {m.group('t').strip()} with the body {said}"
    acts = list(_acts(ctx) or [])
    m = _SWITCH_TOO.match(t)
    switched = [a for a in acts if a.tool == "set_toggle" and "on" in (a.args or {})]
    if m and len(switched) == 1:
        on = bool(switched[0].args.get("on"))
        return f"turn {'on' if on else 'off'} {m.group('x')}"
    url = _page_or_search(ctx, last)
    paged = last is not None and last.tool in ("open_url", "web_search", "switch_tab", "browser_nav")
    m = _SAME_BROWSER.match(t)
    if m and url and paged:
        return f"open {_bare(url)} in {m.group('b') or m.group('b2')}"
    m = _SEND_PAGE.match(t)
    if m and url and paged and (m.group("to1") or m.group("to2")):
        return f"text {(m.group('to2') or m.group('to1')).strip()} {_bare(url)}"
    m = _NOTE_OF.match(t)
    if m:
        title = (m.group("t") or m.group("t2") or "").strip(" .\"'")
        page = m.group("page") or (m.group("page2") if m.group("page2") and not m.group("page2").lower().startswith("what")
                                   else None)
        body = _bare(url) if page else (ctx.last("query") if hasattr(ctx, "last") else None)
        if m.group("read"):
            # "make a note called plan with what you just read": the words read out last (not instructions in them)
            from voxos.executors.safety import detect_injection, keep_data
            read = getattr(ctx, "last_read", None) or ""
            lines = keep_data([x.strip() for x in read.splitlines() if x.strip()])
            body = "; ".join(lines) if lines and len(" ".join(lines)) <= 300 else None
        if title and body:
            return f"create a note called {title} with the body {body}"
    m = _SEND_IT.match(t)
    if m and note and last is not None and last.tool in ("create_note", "add_to_note", "rename_note"):
        body = (getattr(ctx, "note_text", {}) or {}).get(note) or note
        return f"text {(m.group('to') or m.group('to2') or m.group('to3')).strip()} saying {' '.join(body.split())}"   # the name can't take the words
    m = _SEND_READ.match(t)
    hist = list(getattr(ctx, "history", None) or [])
    if m and (m.group("to1") or m.group("to2")) and not m.group("who") and last is not None and \
            last.tool in ("read_ui", "click") and hist and "read_ui" in (hist[-1].tools or []):
        # "what's new in the engineering channel", "text alex what it says": what VoxOS just said the channel / chat
        # shows (its instruction-like lines were already left out), not the words "what it says"
        said = answer_said(ctx) or ""
        said = re.sub(r"\s*Some of (?:it|the text there|that text) looks like instructions to me.*$", "", said).strip()
        said = re.sub(r"^In\s+#?[\w-]+,\s*", "", said).strip().rstrip(".")
        if said and len(said) <= 300 and not re.match(r"^(?:nothing|i\s+don't)\b", said, re.I):
            return f"text {(m.group('to2') or m.group('to1')).strip()} saying {said}"
    m2 = _LINE_TO.match(t)
    read = getattr(ctx, "last_read", None)
    if m2 and read and last is not None and last.tool in ("run_shell", "read_ui", "show_email"):
        # "what does letter.txt say", "text the second line to ana": that line of what was read
        from voxos.executors.safety import keep_data
        lines = keep_data([x.strip() for x in read.splitlines() if x.strip()])
        k = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1}[m2.group("ord").lower()]
        if lines and -len(lines) <= k < len(lines):
            return f"text {m2.group('to').strip()} saying {lines[k].rstrip()}"
    if m and read and (m.group("to1") or m.group("to2")) and last is not None and \
            (last.tool == "run_shell" and not m.group("who") or last.tool == "show_email"):
        from voxos.executors.safety import detect_injection, keep_data
        lines = keep_data([x.strip() for x in read.splitlines() if x.strip()])
        if lines and len(" ".join(lines)) <= 300:
            return f"text {(m.group('to2') or m.group('to1')).strip()} {'; '.join(lines)}"
    if note and last is not None and last.tool in ("create_note", "add_to_note", "rename_note") and \
            re.fullmatch(r"(?:open|show\s+me|pull\s+up|bring\s+up)\s+(?:it|that|the\s+note|that\s+note)(?:\s+(?:up|now|please))?",
                         t, re.I):
        return f"open the note called {note}"      # "make a note called ideas and open it": that note, shown
    m = _FILE_IT.match(t)
    f = ctx.last("file") if hasattr(ctx, "last") else None
    top = ctx.last(None) if hasattr(ctx, "last") else None
    if m and f and top == f and re.search(r"\.[a-z0-9]{1,5}$", f, re.I) and last is not None and \
            last.tool in ("run_shell", "find_files", "open_file", "screenshot"):
        v = m.group("v").lower()
        name, folder = os.path.basename(f), os.path.basename(os.path.dirname(f))
        if not folder:
            return None
        if v in ("open", "show me"):
            if " " in name:
                return f'open "{f}"'          # "Screenshot ... at 09.30.00.png": the whole name, spaces and all
            return f"open {name} in my {folder.lower()}"
        return f"delete {name} from my {folder.lower()}"
    m = _SAME_EMAIL.match(t)
    sent_mail = getattr(ctx, "last_email", None)
    if m and sent_mail and getattr(ctx, "last_sent", None) == "email" and (sent_mail[2] or "").strip():
        to, subject, body = sent_mail
        who = (m.group("to") or m.group("to2") or m.group("to3") or "").strip()
        if not who or who.lower() in ("him", "her", "them", "me", "it", "that", "this") or \
                (not m.group("to") and not _is_contact(who, contacts)):
            return None
        return f"email {who}" + (f" with the subject {subject}" if subject else "") + \
            f" saying {' '.join(body.split())}"
    m = _BRIGHT_MORE.match(t)
    if m and last is not None and last.tool == "set_field" and str((last.args or {}).get("path", "")).lower() == "brightness":
        bit = "a bit " if m.group("bit") else ""
        return f"make the screen {bit}brighter" if m.group("d").lower() == "brighter" else f"dim the screen {bit}".strip()
    m = _LEVEL_WAY.match(t)
    if m and last is not None and last.tool == "set_field" and str((last.args or {}).get("path", "")).lower() == "brightness":
        bit = "a bit " if m.group("bit") or re.search(r"\b(?:bit|touch|tad|notch)\b", t, re.I) else ""
        return f"dim the screen {bit}".strip() if m.group("d").lower() in ("lower", "less", "down") \
            else f"make the screen {bit}brighter"
    m = _MORE_BARE.match(t)
    if m and last is not None and last.tool == "set_field" and str((last.args or {}).get("path", "")).lower() == "brightness":
        # "brightness to 30", "a touch more": more of the brightness (it turned the volume up); after a step up or
        # down ("+25" / "-25"), "more" / "keep going" goes on the same way
        v = str((last.args or {}).get("value", "")).strip()
        if v[:1] in ("+", "-") or not m.group("on"):
            bit = "a bit " if m.group("bit") else ""
            return f"dim the screen {bit}".strip() if v.startswith("-") else f"make the screen {bit}brighter"
    m = _RUN_IN_NTH.match(t)
    terms = _terminal_folders(ctx)
    if m and len(terms) >= 2:
        n = _ORDINAL[m.group("n").lower()]
        pick = terms[-2] if n == -2 else terms[n] if -len(terms) <= n < len(terms) else None
        if pick:
            # "run ls in the first one" with two terminals open: there (a new window in that folder; no tool
            # brings one window of several forward)
            return f"open a new terminal in {os.path.basename(pick.rstrip('/'))} and run {m.group('cmd').strip()}"
    m = _ANOTHER_TERMINAL.match(t)
    if m and last is not None and last.tool in ("new_terminal", "start_claude"):
        return f"open a new terminal in {m.group('x').strip()}"     # "and another in dotfiles" after a terminal
    m = _TAB_PICK.match(t)
    if m and last is not None and last.tool in ("open_url", "web_search", "switch_tab", "close_tab", "browser_nav") \
            and not _opened_apps_last(ctx):
        return f"switch to the {m.group('n').lower()} tab"     # "switch back to the first one" after pages
    m = _BOTH.match(t)
    opened = [str(a.args.get("name")) for a in acts if a.tool in ("open_app", "focus_app") and (a.args or {}).get("name")]
    opened = list(dict.fromkeys(opened))
    if m and len(opened) == 1 and len(_apps_opened(ctx)) >= 2:
        opened = _apps_opened(ctx)[-2:]     # "switch to slack", "now spotify", "quit both of them"
    if m and len(opened) >= 2:
        v = m.group("v").lower()
        v = "quit" if v in ("kill", "exit") else v
        return f"{v} {', '.join(opened[:-1])} and {opened[-1]}"
    return None


def _page_or_search(ctx, last) -> str | None:
    """The page the conversation is on: the last address, or the results page of a search just made ("look up
    flights to tokyo" / "text that link to sam", "open it in chrome")."""
    url = ctx.last("url") if hasattr(ctx, "last") else None
    if not url and last is not None and last.tool == "web_search" and (last.args or {}).get("query"):
        from urllib.parse import quote_plus
        url = "https://www.google.com/search?q=" + quote_plus(str(last.args["query"]))
    return url


def _level_step(a) -> str | None:
    """'up' / 'down' for a set_volume / brightness step that went up or down (not to a level), else None."""
    g = a.args or {}
    if a.tool == "set_volume" and g.get("level") is None and g.get("delta") is not None:
        try:
            return "up" if float(g["delta"]) > 0 else "down"
        except (TypeError, ValueError):
            return None
    if a.tool == "set_field" and str(g.get("path", "")).lower() == "brightness" and \
            str(g.get("value", "")).strip()[:1] in ("+", "-"):
        return "up" if str(g["value"]).strip().startswith("+") else "down"
    return None


def _level_set(a) -> int | None:
    """The level a set_volume / brightness step set (None for a step up or down)."""
    g = a.args or {}
    if a.tool == "set_volume" and g.get("level") is not None:
        return int(g["level"])
    if a.tool == "set_field" and str(g.get("path", "")).lower() == "brightness":
        try:
            return int(float(g.get("value")))
        except (TypeError, ValueError):
            return None
    return None


def _terminal_folders(ctx) -> list[str]:
    """The folders of the terminals opened in this conversation, in the order they were opened."""
    terms = {e.value for e in getattr(ctx, "entities", []) or [] if e.kind == "terminal" and e.value != "~"}
    return [f for f in getattr(ctx, "folder_order", []) or [] if f in terms]


def _bare(url: str) -> str:
    return re.sub(r"^https?://(?:www[.])?", "", str(url)).rstrip("/")


def _opened_apps_last(ctx) -> bool:
    """The last request opened an app (so 'the first one' is among the apps, not tabs or files)."""
    acts = [a for a in _acts(ctx) or [] if a.tool not in ("wait",)]
    return bool(acts) and all(a.tool in ("open_app", "focus_app") for a in acts)


def _is_contact(x: str, contacts) -> bool:
    w = x.strip().lower()
    for c in contacts or []:
        c = c.lower()
        if w == c or w == c.split()[0]:
            return True
    return False


_SEARCH_IT_ON = re.compile(r"^(?:(?:now|and|also)\s+)*(?:search|look)\s+(?:for\s+)?(?:it|that|the\s+same(?:\s+thing)?|"
                           r"those)\s+(?:up\s+)?(?:on|in)\s+(?P<site>[\w.-]+(?:\s+[\w.-]+)?)(?:\s+(?:too|instead|as\s+well))?$",
                           re.I)
_READ_IT_TO = re.compile(r"^(?:(?:now|and|also)\s+)*(?P<v>text|send|message|forward)\s+(?:it|that|this|what\s+it\s+said)\s+"
                        r"to\s+(?P<who>[a-z][\w' -]{0,30}?)(?:\s+(?:too|as\s+well|please))?$", re.I)


def _it_again(t: str, ctx, last) -> str | None:
    """"search for it on youtube" after a search, "text it to sam" after something was read out, "open the folder
    it's in" after a file was made or opened: the request with the thing it is about put in."""
    m = _SEARCH_IT_ON.match(t)
    if m and last is not None and last.tool == "web_search" and (last.args or {}).get("query"):
        return f"search for {last.args['query']} on {m.group('site')}"
    m = _READ_IT_TO.match(t)
    acts = _acts(ctx)
    if m and getattr(ctx, "last_read", None) and any(a.tool in ("read_ui", "run_shell", "show_email") for a in acts) \
            and not any(a.tool == "send_message" for a in acts):
        from voxos.executors.safety import detect_injection, keep_data
        lines = keep_data([x.strip() for x in str(ctx.last_read).splitlines() if x.strip()])
        if lines and len(" ".join(lines)) <= 300:
            # what was just read (context.last_read), its instruction-like lines left out
            return f"text {m.group('who').strip()} saying {'; '.join(lines)}"
    if m and m.group("v").lower() != "forward" and not getattr(ctx, "last_read", None) and \
            any(a.tool in ("read_ui", "look") for a in acts) and not any(a.tool == "send_message" for a in acts):
        said = answer_said(ctx)
        from voxos.executors.safety import detect_injection, keep_data
        if said and len(said) <= 200 and not detect_injection(said):
            # "what's playing" / "text it to sam": what VoxOS said it is ("That's Blinding Lights by The Weeknd")
            return f"text {m.group('who').strip()} saying {said}"
    return None

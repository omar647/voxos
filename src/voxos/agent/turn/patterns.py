"""Regular expressions and word lists the agent's parts read requests with. (Those only one part uses live in that
part's module.)"""

from __future__ import annotations

import re


_SHELL_WORDS = re.compile(r"\b(?:printf|echo|cat|cd|ls|mkdir|touch|n|e|git|open|sudo)\b|\\n", re.I)


_ROLE_WORDS = {"mom", "mum", "mother", "dad", "father", "sis", "sister", "bro", "brother", "grandma", "grandpa", "wife",
               "husband", "boss", "babe", "honey", "the", "everyone", "group", "family", "team"}


_NOT_NAMES = {"him", "her", "them", "it", "me", "myself", "everyone", "everybody", "someone", "the", "my", "a", "an",
              "back", "this", "that", "us", "all"}


# "show / print / cat ... in a (new) terminal": something the user wants to see in a Terminal window
_SHOW_IN_TERMINAL = re.compile(r"\b(?:show|display|print|cat|read)\b[^,.;]*?\bin\s+(?:a|the|new|another)?\s*"
                               r"(?:new\s+)?(?:terminal|shell)\b", re.I)


# an email address or a web address, said as one thing (jane@example.com, example.com/contact)
_COMPOUND = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:/[\w./?=&%-]*)?", re.I)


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


_PLACE_WORDS = frozenset("terminal folder project repo code app main desktop documents downloads src the a".split())


_MESSAGE_VERB = re.compile(r"\b(?:text|txt|message|imessage|tell|ask|let|send|remind|wish|say)\b", re.I)


# words in a note / text that stand for what was read ("what she wants", "the items from it"), not words to write
_READ_REF = re.compile(
    r"(?:what|whatever|everything)\s+(?:she|he|they|it|the\s+\w+)\s+(?:wants?|asks?\s+for|asked\s+(?:me\s+)?for|"
    r"asked\s+(?:me\s+)?to\s+(?:get|buy|grab|pick\s+up|bring)|needs?|says?|said|listed|mentioned|requested|wrote)|(?:the|all\s+the)\s+(?:ingredients|items|things|steps|list|details|info|information|"
    r"stuff|groceries|names|dates|times|numbers|summary|gist)(?:\s+(?:from|in|on)\s+(?:it|there|the\s+\w+)|\s+(?:she|he|"
    r"they)\s+(?:listed|mentioned|wants?|needs?|asked\s+for))?", re.I)


# worker 72 (D88 bug fix): a message's words that name something on a page, an email, a note ... rather than say it:
# "the address on this page", "what time the doors open according to this page", "the details" right after a read.
# Sent as said they told the person nothing ("the address on this page" went to yuna); the planner reads it and
# writes the message instead
_NAMES_ON_PAGE = re.compile(
    r"(?:(?:the|its|their|his|her)\s+(?:[\w'-]+\s+){0,2}?(?:address|addresses|time|times|date|dates|price|prices|link|"
    r"location|number|phone(?:\s+number)?|hours|details|info|information|summary|gist|name|names|directions|code|"
    r"password|total|amount)|(?:what|when|where|how\s+(?:much|many|long|far))\s+.+?)\s+(?:on|in|from|according\s+to|"
    r"at|off)\s+(?:this|that|the|my)\s+(?:web\s*)?(?:page|site|website|article|e-?mail|note|message|text|screen|calendar|"
    r"invite|post|tab|file|pdf|document|doc|flyer|poster|listing|ad)[.!?]*", re.I)


# a message that is an indirect question about something read: "when my next meeting is", "what the error says",
# "where the party is", "how much it costs" (subject before the verb, so not a question to them: D3)
# "check the weather and text sam if it's going to rain": what is sent depends on what the first part finds
_EMBEDDED_Q = re.compile(r"^(?:if|whether)\s+(?:it(?:'s|\s+is|\s+will|'ll)?|there(?:'s|\s+is|\s+are)?)\s+(?:going\s+to|gonna|"
                         r"rain|snow|be|any|a\b|cold|hot|sunny)\b.*$|^(?:when|what(?:\s+time)?|where|who|how\s+(?:much|many|long|far)|which\s+\w+)\s+(?:my|the|our|his|her|"
                         r"their|it|its|this|that)\b.*?\b(?:is|are|was|were|says?|said|starts?|ends?|costs?|will\s+be)[.!]*$",
                         re.I)


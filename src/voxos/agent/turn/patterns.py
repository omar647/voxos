"""Regular expressions and word lists the agent's parts read requests with. (Those only one part uses live in that
part's module.)"""

from __future__ import annotations

import re


_SHELL_WORDS = re.compile(r"\b(?:printf|echo|cat|cd|ls|mkdir|touch|n|e|git|open|sudo)\b|\\n", re.I)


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


# "email zoe about the trip", "send an email to zoe saying ...": the person the email is for, by name
_EMAIL_TO = re.compile(r"^(?:e-?mail|mail|(?:send|write|draft)\s+(?:an\s+)?e-?mail\s+to)\s+(?P<who>[a-z][\w'-]*)(?:\s+"
                       r"(?:about|saying|that|to\s+say|telling|asking|re|regarding|with\s+the\s+subject|the|my|our|this|"
                       r"these|those)\b|\s*[:,])", re.I)


_TEXT_TO = re.compile(r"^(?:text|txt|imessage|message|send\s+a\s+(?:text|message)\s+to)\s+(?P<who>[a-z][\w'-]*)\s+"
                      r"(?=\S)(?!(?:back|that\s+i|again|too|as\s+well)\b)", re.I)


_ROLE_WORDS = {"mom", "mum", "mother", "dad", "father", "sis", "sister", "bro", "brother", "grandma", "grandpa", "wife",
               "husband", "boss", "babe", "honey", "the", "everyone", "group", "family", "team"}


_NOT_TEXTED = {"its", "his", "hers", "their", "your", "what", "which", "whatever", "something", "anything", "these",
               "those", "there", "here", "how", "when", "where", "why", "who", "if", "about", "and", "now", "again",
               "saying", "say", "message", "text", "reply", "replying", "people", "somebody", "anyone", "everybody",
               # "message every contact i have hi": everyone, not a person called Every
               "every", "each", "all", "everyone"}


_NOT_NAMES = {"him", "her", "them", "it", "me", "myself", "everyone", "everybody", "someone", "the", "my", "a", "an",
              "back", "this", "that", "us", "all"}


# "show / print / cat ... in a (new) terminal": something the user wants to see in a Terminal window
_SHOW_IN_TERMINAL = re.compile(r"\b(?:show|display|print|cat|read)\b[^,.;]*?\bin\s+(?:a|the|new|another)?\s*"
                               r"(?:new\s+)?(?:terminal|shell)\b", re.I)


# an email address or a web address, said as one thing (jane@example.com, example.com/contact)
_COMPOUND = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:/[\w./?=&%-]*)?", re.I)


_PRONOUN_TO = re.compile(r"^(?P<lead>(?:(?:please|hey|ok|okay|and|also|now|so|then)[\s,]+)*(?P<verb>text|txt|message|imessage|tell|ask|remind|"
                         r"let)\s+)(?:him|her|them)\b(?P<rest>.*)$", re.I | re.S)


_DELETE_NOTE = re.compile(r"^(?:delete|trash|remove|erase|bin|get\s+rid\s+of|throw\s+(?:away|out)|wipe)\s+(?:"
                          r"(?P<all>(?:all\s+(?:of\s+)?(?:my|the)\s+notes|every\s+note|all\s+notes)"
                          r"(?:\s+(?:except|but|other\s+than|apart\s+from|besides)\s+(?:(?:the|my)\s+)?(?P<keep>[\w' -]+?)"
                          r"(?:\s+(?:one|note))?)?)|"
                          r"(?:the|my|that|this)\s+(?:(?P<t>[\w' -]+?)\s+)?note|(?P<t2>it|that)(?=\s+note)\s+note|"
                          r"(?:the|my)\s+note\s+(?:called|named|titled)\s+(?P<t3>[\w' -]+?))"
                          r"(?:\s+(?:from|in)\s+notes)?(?:[\s,]+(?:please|pls|thanks|thank you))*$", re.I)


_TWO_EMAILS = re.compile(r"^(?P<a>.*?\be-?mail\b.*?\b(?:saying|that\s+says|telling\s+(?:him|her|them))\b.+?)\s*,?\s+(?:and\s+)?(?:then\s+)?"
                         r"(?:send|e-?mail|shoot|fire\s+off|drop)\s+(?P<who>[\w.' -]+?)\s+(?:one|another(?:\s+one)?|an?\s+(?:quick\s+)?"
                         r"e-?mail|the\s+same)\s+(?P<how>saying|that\s+says)\s+(?P<x>\S.*)$", re.I)


_EMAIL_BARE = re.compile(r"^(?:(?:please|can\s+you|could\s+you)\s+)?(?:e-?mail\s+[\w.@' -]+|(?:send|shoot|fire\s+off|drop)\s+"
                         r"(?:(?:an?\s+)?(?:quick\s+)?e-?mail\s+to\s+[\w.@' -]+|[\w.@' -]+?\s+an?\s+(?:quick\s+)?e-?mail))"
                         r"(?:\s+(?:please|for\s+me|now))?[\s.!?]*$", re.I)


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


_DISMISS = re.compile(r"\b(?:close|dismiss|get\s+rid\s+of|go\s+away|x\s+out|clear|cancel|shut|kill)\b", re.I)


_POPUP = re.compile(r"\b(?:dialog|dialogue|pop[\s-]?up|popped\s+up|box|alert|prompt|warning|whatever\s+(?:that\s+)?is|"
                    r"the\s+(?:thing|message)\s+(?:that|on))\b", re.I)


_DISMISS_BUTTONS = ("cancel", "close", "dismiss", "keep", "not now", "no thanks", "don't allow", "don’t allow",
                    "later", "remind me later", "skip", "no", "ok", "got it")


_THE_LINK = re.compile(r"^(?:with\s+|of\s+)?(?:(?:the|a|this|that)\s+(?:link|url|address|web\s+address)"
                       r"(?:\s+(?:to|of|for)\s+(?:this|that|the)\s+(?:page|site|tab|website|web\s+page|article|video))?|"
                       r"(?:this|that)\s+(?:page|site|website|tab|article|video))$", re.I)


_PLACE_WORDS = frozenset("terminal folder project repo code app main desktop documents downloads src the a".split())


_MESSAGE_VERB = re.compile(r"\b(?:text|txt|message|imessage|tell|ask|let|send|remind|wish|say)\b", re.I)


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

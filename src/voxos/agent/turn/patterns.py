"""Regular expressions and word lists the agent's parts read requests with. (Those only one part uses live in that
part's module.)"""

from __future__ import annotations

import re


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


# a note's clause that stops where its words should start ("make a note saying", "a note that says")
_SAYING_END = re.compile(r"\bnote\s+(?:saying|that\s+says|which\s+says|to\s+say|reading)\s*:?$", re.I)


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


_SLOTLESS = frozenset({"volume_up", "volume_down", "mute", "media_play", "media_pause", "media_next", "media_previous",
                       "new_tab", "close_window", "screenshot"})


_OPEN_AND = re.compile(r"^(?P<head>(?:go to|open|launch|pull up|switch to)\s+\S.*?)\s*,?\s+(?:and then|and|then)\s+"
                       r"(?P<tail>\w.*)$", re.I)


_GO_TO = re.compile(r"\b(?:(?:go|head|navigate|hop|jump|take\s+me|bring\s+me)\s+(?:over\s+)?to|visit)\s+"
                    r"(?:the\s+)?(?P<what>[\w.-]+(?:\s+[\w.-]+){0,2})", re.I)


_NEW_TAB = re.compile(r"\bnew\s+(?:browser\s+)?tab\b|\banother\s+tab\b|\bnew\s+window\b", re.I)


# "show / print / cat ... in a (new) terminal": something the user wants to see in a Terminal window
_SHOW_IN_TERMINAL = re.compile(r"\b(?:show|display|print|cat|read)\b[^,.;]*?\bin\s+(?:a|the|new|another)?\s*"
                               r"(?:new\s+)?(?:terminal|shell)\b", re.I)


_ONE_OF = re.compile(r"\btabs?\b|\b(?:first|second|third|fourth|fifth|last|other|next|previous|1st|2nd|3rd)\s+one\b|"
                     r"\bone of\b", re.I)


_PICK = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|then|please|just|yes|yeah|yep)[\s,]+)*(?P<v>open|show(?:\s+me)?|pull up|"
                   r"delete|remove|trash|get\s+rid\s+of)\s+"
                   r"(?:the\s+)?(?P<n>first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th|top|bottom)"
                   r"(?:\s+(?:one|file|result|match))?(?:\s+(?:of\s+them|from\s+(?:the|that)\s+list|on\s+(?:the|that)\s+"
                   r"list|in\s+(?:the|that)\s+list))?(?:\s+please)?[.!]*$", re.I)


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


_NOT_RUNNING = re.compile(r"(?:^|: )(?P<app>[^:]+?) is not running; open it first")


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

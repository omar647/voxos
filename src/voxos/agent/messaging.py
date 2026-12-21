"""'Text Arsalan hi' -> send_message(to='Arsalan', text='hi'), deterministically, before the router.

The router has no messaging intent: it confidently read "Text Arsalan Hi." as type_text('Arsalan'). Texting has a
small, fixed shape, so a pattern handles it, and the backend resolves the name against Contacts (or a named group
chat). send_message is DANGEROUS, so the user always hears the message and the recipient and says yes before it is
sent.

The message is what a person would actually send, not the words of the request:

  text Arsalan hi                       -> Arsalan: "hi"
  text Arsalan saying running late      -> Arsalan: "running late"          (quoted: word for word)
  tell Fawaz he's late                  -> Fawaz: "You're late"             (reported: about the recipient)
  ask Will if he's coming               -> Will: "Are you coming?"
  tell Mark I said hi                   -> Mark: "Hi"
  let mom know I'm running late         -> mom: "I'm running late"
  remind dad to take his pills          -> dad: "Don't forget to take your pills"
  tell John to call me                  -> John: "Can you call me?"
  text the family group chat I'm home   -> family (a group chat): "I'm home"
  text mom and dad I'm home             -> mom, dad: one message each, each confirmed
  text mom he's here                    -> mom: "he's here"                 (mom + "he": someone else)
"""

from __future__ import annotations

import contextvars
import difflib
import re

# a capitalised second word that starts the message, not a surname ("Text Arsalan Hi")
_MESSAGE_START = {
    "hi", "hey", "hello", "yo", "sup", "i", "i'm", "im", "i'll", "i've", "i'd", "are", "can", "could", "do", "did",
    "what", "what's", "when", "where", "why", "how", "who", "thanks", "thank", "ok", "okay", "sorry", "good", "happy",
    "yes", "yeah", "no", "nope", "let's", "lets", "call", "running", "on", "see", "be", "love", "miss", "just",
    "please", "we", "we're", "you", "your", "you're", "want", "is", "it's", "its", "dinner", "lunch", "come", "coming",
    "leaving", "here", "there", "omw", "lol", "congrats", "congratulations", "morning", "night", "goodnight",
    "will", "would", "should", "have", "has", "got", "the", "my", "don't", "dont", "that", "this", "almost", "meet",
    "if", "whether", "to", "about", "a", "an", "he", "she", "he's", "she's", "they", "they're", "and", "but", "so",
    "saying", "said", "say",
}
# never a person to text: pronouns, assistants and apps that take requests ("ask claude to ...", "tell siri ...")
_NOT_A_NAME = {"the", "a", "an", "it", "that", "this", "me", "editor", "edit", "field", "box", "message", "messages",
               "us", "them", "him", "her", "you", "everyone", "everybody", "someone", "somebody", "people", "all",
               "siri", "vox", "voxos", "claude", "google", "alexa", "chatgpt", "gpt", "gemini", "copilot", "cortana",
               "perplexity", "safari", "chrome", "myself", "yourself", "what", "how", "when", "where", "why", "who"}

_GLUED_TAILS = {"hi", "hey", "hello", "yo", "sup", "ok", "okay", "thanks", "lol", "omw", "bro", "man", "dude"}

_FEMALE_ROLE = {"mom", "mum", "mother", "mama", "sister", "sis", "wife", "aunt", "auntie", "grandma", "granny",
                "girlfriend", "daughter", "niece"}
_MALE_ROLE = {"dad", "father", "papa", "brother", "bro", "husband", "uncle", "grandpa", "boyfriend", "son", "nephew"}
_ROLES = _FEMALE_ROLE | _MALE_ROLE | {"boss", "roommate", "babe", "honey", "grandparents", "parents", "family"}

_GREETING = (r"(?:hi|hello|hey|yo|sup|good\s+(?:morning|afternoon|evening|night|luck)|goodnight|good-night|"
             r"happy\s+\w+(?:\s+\w+)?|merry\s+christmas|congrats|congratulations|thanks|thank\s+you|bye|goodbye|"
             r"love|hugs)")

# ------------------------------------------------------------------------------------------------ pronouns
# Reported speech about the recipient becomes direct speech to them: "tell Fawaz he's late" -> "You're late".
_SUBJECT = [
    (r"(?:he|she|they)'?s", "you're"), (r"(?:he|she) is", "you are"), (r"they're", "you're"), (r"they are", "you are"),
    (r"(?:he|she) was", "you were"), (r"they were", "you were"), (r"(?:he|she) isn't", "you aren't"),
    (r"(?:he|she) wasn't", "you weren't"), (r"(?:he|she) has", "you have"), (r"(?:he|she) doesn't", "you don't"),
    (r"(?:he|she) does", "you do"), (r"(?:he|she)'ll", "you'll"), (r"(?:he|she)'d", "you'd"),
    (r"(?:he|she|they) (can|could|should|will|would|must|better|might|may|owe|need|want|have|do|did)", r"you \1"),
    (r"(?:his|her)", "your"),                              # "his car is blocking mine" -> "Your car is ..."
]

# words after an object "her" ("pick her up", "love her"): anything else makes it possessive ("her keys")
_AFTER_OBJECT = {"up", "back", "down", "out", "off", "in", "on", "at", "to", "for", "with", "about", "from", "later",
                 "tomorrow", "today", "tonight", "soon", "now", "again", "too", "so", "and", "or", "but", "when", "if",
                 "that", "a", "an", "the", "some", "very", "much", "more", "already", "yet", "there", "here", "know",
                 "home", "around", "over", "this", "next", "every", "all", "yesterday", "earlier", "last", "once",
                 "twice", "before", "after", "lots", "loads"}

_IRREGULAR_PAST = {
    "left": "leave", "went": "go", "ate": "eat", "got": "get", "saw": "see", "came": "come", "made": "make",
    "took": "take", "bought": "buy", "found": "find", "sent": "send", "heard": "hear", "told": "tell", "said": "say",
    "did": "do", "paid": "pay", "forgot": "forget", "brought": "bring", "drove": "drive", "gave": "give",
    "lost": "lose", "met": "meet", "ran": "run", "slept": "sleep", "spent": "spend", "thought": "think",
    "understood": "understand", "woke": "wake", "wrote": "write", "read": "read", "put": "put", "kept": "keep",
    "felt": "feel", "won": "win", "caught": "catch", "sold": "sell", "fell": "fall", "flew": "fly", "knew": "know",
    "took off": "take off", "began": "begin", "chose": "choose", "drank": "drink", "rode": "ride", "sat": "sit",
    "stood": "stand", "taught": "teach", "threw": "throw", "wore": "wear", "built": "build", "broke": "break",
    "set": "set", "hung": "hang", "picked": "pick",
}
_PARTICIPLE = {"been", "done", "gone", "seen", "eaten", "taken", "given", "gotten", "got", "made", "left", "sent",
               "bought", "found", "heard", "told", "said", "paid", "forgotten", "brought", "written", "read", "lost",
               "finished", "started", "called", "had", "met", "kept", "won"}

# subject contractions -> (subject, auxiliary)
_CONTRACTED = {}
for _s in ("he", "she", "it", "i", "we", "they", "you", "that", "there"):
    for _suf, _aux in (("'s", "is"), ("'re", "are"), ("'m", "am"), ("'ll", "will"), ("'d", "would"), ("'ve", "have")):
        _CONTRACTED[_s + _suf] = (_s, _aux)
_CONTRACTED.update({"hes": ("he", "is"), "shes": ("she", "is"), "theyre": ("they", "are"), "im": ("i", "am"),
                    "youre": ("you", "are")})        # recognizers drop the apostrophe
_SUBJECTS = {"he", "she", "it", "i", "we", "they", "you"}
_AUX = {"is", "are", "am", "was", "were", "can", "could", "will", "would", "should", "shall", "may", "might", "must",
        "do", "does", "did", "has", "have", "had"}
_NEG = {"isn't": "is", "aren't": "are", "wasn't": "was", "weren't": "were", "can't": "can", "couldn't": "could",
        "won't": "will", "wouldn't": "would", "shouldn't": "should", "doesn't": "does", "don't": "do",
        "didn't": "did", "hasn't": "has", "haven't": "have", "hadn't": "had", "mustn't": "must"}
_DETERMINERS = {"the", "a", "an", "my", "your", "his", "her", "our", "their", "this", "that", "these", "those", "its"}
_WH = {"what", "where", "when", "why", "how", "who", "which", "whose", "whom"}


def _base_verb(w: str) -> str:
    """'needs' -> 'need', 'goes' -> 'go', 'tries' -> 'try', 'left' -> 'left' (past tense stays)."""
    lw = w.lower()
    if lw.endswith("ies") and len(lw) > 4:
        return w[:-3] + "y"
    if re.search(r"(oes|shes|ches|xes|sses|zes)$", lw):
        return w[:-2]
    if lw.endswith("s") and not lw.endswith("ss") and len(lw) > 2:
        return w[:-1]
    return w


# a contact's recorded gender (the contact's pronouns field: name -> "she/her", "he/him", ...), set per turn by the
# agent from the backend (set_recorded_genders). Never guessed from the name itself (decision D7).
_RECORDED: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar("voxos_recorded_genders", default={})


def _gender_of(pronouns: str) -> str | None:
    p = re.split(r"[/,\s]+", (pronouns or "").strip().lower())[0] if (pronouns or "").strip() else ""
    if p in ("she", "her", "f", "female", "woman"):
        return "f"
    if p in ("he", "him", "m", "male", "man"):
        return "m"
    return None                                   # they/them, anything else: no gender to go by


def set_recorded_genders(pronouns: dict[str, str] | None) -> None:
    """Contacts' recorded pronouns (full name -> "she/her"), for this turn's messages."""
    out: dict[str, str] = {}
    firsts: dict[str, set[str]] = {}
    for name, pr in (pronouns or {}).items():
        g = _gender_of(str(pr))
        key = str(name).strip().lower()
        if not key:
            continue
        if g:
            out[key] = g
        firsts.setdefault(key.split()[0], set()).add(g or "")
    for first, gs in firsts.items():              # "Sara" for "Sara Lee", only when one contact has that first name
        if first not in out and len(gs) == 1 and "" not in gs:
            out[first] = next(iter(gs))
    _RECORDED.set(out)


def _role_gender(to: str) -> str | None:
    """The recipient's gender when it is known: a role word with one ("mom", "dad", "my sister") or the contact's
    recorded pronouns. None otherwise: never from a name."""
    role = to.lower().split()[-1] if to.split() else ""
    if role in _FEMALE_ROLE:
        return "f"
    if role in _MALE_ROLE:
        return "m"
    return _RECORDED.get().get(re.sub(r"^(?:my|our)\s+", "", to.strip().lower()))


def about_recipient(to: str, body: str) -> bool:
    """Whether 'he/she ...' at the start of a message most likely means the person being texted. Yes by default
    ("text Fawaz he's a dickhead" -> "You're a dickhead"). No when the recipient is a family-role word of the other
    gender ("text mom he's here": "he" is someone else), or for "they" (usually other people). Gender is never
    guessed from a person's name, only from role words like mom and dad."""
    first = (re.match(r"^\s*([\w']+)", body) or [None, ""])[1].lower()
    if first.startswith("they"):
        return False
    g = _role_gender(to)
    if first in ("he", "he's", "his", "him", "he'll", "he'd") and g == "f":
        return False
    if first in ("she", "she's", "her", "she'll", "she'd") and g == "m":
        return False
    return True


def _object_genders(to: str, subject: str | None = None) -> set[str]:
    """Which of him/her can mean the recipient. A subject pronoun already taken to mean them fixes the gender ("tell
    John he should call her": "her" is someone else); otherwise a role word does; otherwise both."""
    if subject in ("he", "she"):
        return {"m" if subject == "he" else "f"}
    g = _role_gender(to)
    return {g} if g else {"m", "f"}


def objects_to_you(text: str, genders: set[str]) -> str:
    """'he left his keys' -> 'he left your keys' (used once the recipient is the subject: 'You left your keys');
    'pick her up' -> 'pick you up'. Only for messages about the recipient: a first-person message keeps its
    third-person pronouns ('tell Sara I saw him' -> 'I saw him': "him" is someone else)."""
    if "m" in genders:
        text = re.sub(r"\bhimself\b", "yourself", text, flags=re.I)
        text = re.sub(r"\bhis\b", "your", text, flags=re.I)
        text = re.sub(r"\bhim\b", "you", text, flags=re.I)
    if "f" in genders:
        text = re.sub(r"\bherself\b", "yourself", text, flags=re.I)
        text = re.sub(r"\bhers\b", "yours", text, flags=re.I)

        def her(m: re.Match) -> str:
            nxt = (m.group(1) or "").lower()
            return "you" + m.group(0)[3:] if not nxt or nxt in _AFTER_OBJECT else "your" + m.group(0)[3:]
        text = re.sub(r"\bher\b(?=(?:\s+([\w']+))?)", her, text, flags=re.I)
    return text


def to_second_person(body: str, to: str = "") -> str:
    """'he's a dickhead' -> "You're a dickhead"; 'she owes me 20 bucks' -> 'You owe me 20 bucks'. Only when the
    message starts by talking about the recipient; anything else is left as said."""
    out = None
    first = (re.match(r"^\s*([\w']+)", body) or [None, ""])[1].lower()
    for pat, rep in _SUBJECT:
        if re.match(rf"^{pat}\b", body, re.I):
            out = re.sub(rf"^{pat}\b", rep, body, count=1, flags=re.I)
            break
    if out is None:
        m = re.match(r"^(?:he|she)\s+(\w+)\b", body, re.I)     # "he left ...", "she needs ...", "he goes ..."
        if not m:
            return body
        out = "you " + _base_verb(m.group(1)) + body[m.end():]
    subj = "he" if first.startswith(("he", "his")) and not first.startswith("her") else \
        "she" if first.startswith(("she", "her")) else None
    out = objects_to_you(out, _object_genders(to, subj) if subj else {"m"})
    return _cap(out)


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


_SPOKEN_PUNCT = [(re.compile(r"\s*,?\s*\bcomma\b\s*,?", re.I), ", "),
                 (re.compile(r"\s*\bquestion\s+mark\b[.?]?", re.I), "?"),
                 (re.compile(r"\s*\bexclamation\s+(?:point|mark)\b[.!]?", re.I), "!"),
                 (re.compile(r"\s*\b(?:period|full\s+stop)[.]?\s*$", re.I), ".")]

# "X emoji": the emoji itself (only with the word "emoji" said: "a heart" stays a word)
_EMOJI = {"heart": "\u2764\ufe0f", "red heart": "\u2764\ufe0f", "love": "\u2764\ufe0f", "thumbs up": "\U0001f44d",
          "thumbs down": "\U0001f44e", "smiley": "\U0001f642", "smiley face": "\U0001f642", "smile": "\U0001f642",
          "smiling": "\U0001f642", "smiling face": "\U0001f642", "happy face": "\U0001f642", "grin": "\U0001f600",
          "grinning": "\U0001f600", "laughing": "\U0001f602", "crying laughing": "\U0001f602",
          "laughing crying": "\U0001f602", "tears of joy": "\U0001f602", "laugh": "\U0001f602",
          "crying": "\U0001f622", "sad": "\U0001f622", "sad face": "\U0001f622", "wink": "\U0001f609",
          "winking": "\U0001f609", "winky face": "\U0001f609", "kiss": "\U0001f618", "kissing": "\U0001f618",
          "fire": "\U0001f525", "party": "\U0001f389", "party popper": "\U0001f389", "tada": "\U0001f389",
          "clap": "\U0001f44f", "clapping": "\U0001f44f", "pray": "\U0001f64f", "praying": "\U0001f64f",
          "prayer hands": "\U0001f64f", "ok hand": "\U0001f44c", "okay hand": "\U0001f44c", "hundred": "\U0001f4af",
          "one hundred": "\U0001f4af", "100": "\U0001f4af", "eyes": "\U0001f440", "rocket": "\U0001f680",
          "check mark": "\u2705", "checkmark": "\u2705", "star": "\u2b50", "sparkles": "\u2728", "wave": "\U0001f44b",
          "waving": "\U0001f44b", "shrug": "\U0001f937", "thinking": "\U0001f914", "thinking face": "\U0001f914",
          "skull": "\U0001f480", "muscle": "\U0001f4aa", "flexed biceps": "\U0001f4aa", "sun": "\u2600\ufe0f",
          "cake": "\U0001f382", "birthday cake": "\U0001f382", "gift": "\U0001f381", "coffee": "\u2615",
          "pizza": "\U0001f355", "beer": "\U0001f37a", "dog": "\U0001f436", "cat": "\U0001f431"}
_EMOJI_RE = re.compile(r"\s*\b(?:an?\s+)?(?P<n>" + "|".join(sorted((re.escape(k).replace("\\ ", "\\s+") for k in _EMOJI),
                                                              key=len, reverse=True)) +
                       r")(?:\s+face)?\s+emojis?\b", re.I)
_QUOTED = re.compile(r"\b(?:open\s+)?quote,?\s+(?P<q>\S.*?)[\s,]+(?:close\s+quote|end\s+(?:of\s+)?quote|unquote)\b",
                     re.I)
_NEWLINE = re.compile(r"[\s,]*\b(?<!\ba\s)(?<!\bthe\s)(?:new|next)\s*(?P<k>line|paragraph)\b[\s,]*", re.I)
_TLD = r"(?:com|org|net|io|edu|gov|co|dev|ai|app|me|fm|us|uk|ca|de|fr|tv|ly|so|xyz|info|biz)"
_SPOKEN_HOST = re.compile(rf"\b(?P<h>[a-z0-9][\w-]*(?:\s+dot\s+[a-z0-9][\w-]*)*\s+dot\s+{_TLD})\b"
                          r"(?P<p>(?:\s+slash\s+[\w-]+)*)", re.I)
_NOT_A_USER = {"me", "you", "us", "him", "her", "them", "it", "home", "work", "here", "there", "look", "meet",
               "is", "the", "a", "an", "i", "we", "they", "he", "she"}
_DETERMINER_BEFORE = {"the", "a", "an", "my", "your", "his", "her", "our", "their", "this", "that", "trial", "grace",
                      "free", "first", "second", "third", "last", "next", "waiting", "time", "same"}


def _spoken_web(body: str) -> str:
    """'omar at gmail dot com' -> 'omar@gmail.com', 'github dot com slash voxos' -> 'github.com/voxos': an address
    said in dictated words is written the way it is typed (only with a real top-level domain at the end)."""
    from voxos.agent.mail import _SPOKEN_ADDR

    def addr(m: re.Match) -> str:
        user = m.group("user").strip()
        if user.split()[0].lower() in _NOT_A_USER:
            return m.group(0)
        return (re.sub(r"\s+dot\s+", ".", user, flags=re.I) + "@" +
                re.sub(r"\s+dot\s+", ".", m.group("dom").strip(), flags=re.I)).lower()
    out = _SPOKEN_ADDR.sub(addr, body)

    def host(m: re.Match) -> str:
        h = re.sub(r"\s+dot\s+", ".", m.group("h"), flags=re.I).lower()
        return h + re.sub(r"\s+slash\s+", "/", m.group("p") or "", flags=re.I)
    return _SPOKEN_HOST.sub(host, out)


def spoken_punctuation(body: str) -> str:
    """Punctuation said out loud while dictating: "I'm home comma see you soon" -> "I'm home, see you soon";
    "question mark", "exclamation point", "colon", "new line" / "new paragraph", "quote ... unquote", "9 dash 5",
    "heart emoji"; an email or web address said with "at" / "dot" / "slash" written as typed. "period" / "full stop"
    end a sentence ("the period ends Friday" and "my trial period" stay words)."""
    out = body
    out = _QUOTED.sub(lambda m: '"' + m.group("q").strip(" ,") + '"', out)
    out = _EMOJI_RE.sub(lambda m: " " + _EMOJI[re.sub(r"\s+", " ", m.group("n").lower())], out)
    out = _spoken_web(out)
    for pat, mark in _SPOKEN_PUNCT:
        out = pat.sub(mark, out)

    def stop(m: re.Match) -> str:           # "I'm home period see you soon": a full stop, the next word capitalised
        before = out[:m.start()].split()
        if before and before[-1].lower().strip(",") in _DETERMINER_BEFORE:
            return m.group(0)
        return ". " + m.group("n")[:1].upper() + m.group("n")[1:]
    out = re.sub(r"\s*\b(?:period|full\s+stop)\s+(?P<n>\w)", stop, out, flags=re.I)

    def colon(m: re.Match) -> str:          # "reminder colon bring snacks"; "my colon" stays a word
        before = out[:m.start()].split()
        if not before or before[-1].lower() in _DETERMINER_BEFORE:
            return m.group(0)
        return ": "
    out = re.sub(r"\s+\bcolon\b\s+(?=\w)", colon, out, flags=re.I)
    out = re.sub(r"\s+\bsemicolon\b\s+(?=\w)", "; ", out, flags=re.I)
    out = re.sub(r"(\d)\s+(?:dash|hyphen)\s+(\d)", r"\1-\2", out, flags=re.I)
    out = re.sub(r"(\w)\s+hyphen\s+(\w)", r"\1-\2", out, flags=re.I)
    out = _NEWLINE.sub(lambda m: "\x00" if m.group("k").lower() == "line" else "\x01", out)
    out = re.sub(r"[ \t]+([,?!.:;])", r"\1", out)
    # a space after a mark run into the next word ("ok,see you"), but never inside a web address said or pasted
    # ("google.com/search?q=tacos" stays whole)
    out = "".join(p if re.match(r"(?:https?://|[\w-]+(?:\.[\w-]+)+/)", p) else
                  re.sub(r"([,?!:;])(?=[^\s\d\x00\x01\"/])", r"\1 ", p) for p in re.split(r"(\s+)", out))
    out = re.sub(r"[ \t]{2,}", " ", re.sub(r",\s*$", "", out)).strip()
    out = re.sub(r"\s*\x00\s*", "\n", out)
    out = re.sub(r"\s*\x01\s*", "\n\n", out)
    return out.strip()


def _clean(body: str) -> str:
    body = body.strip().strip('"').strip()
    m = re.fullmatch(r"['‘“](.+)['’”]", body)
    if m and not re.search(r"['‘’“”]", m.group(1).replace("'s", "").replace("n't", "").replace("'m", "")
                           .replace("'ll", "").replace("'re", "").replace("'ve", "").replace("'d", "")):
        body = m.group(1).strip()            # 'running 5 min late': the words in quotes
    if body.endswith(".") and body.count(".") == 1:
        body = body[:-1]
    return body.strip()


# ------------------------------------------------------------------------------------------------ questions
def _agree(aux: str, subj: str) -> str:
    a = aux.lower()
    neg = a.endswith("n't")
    base = _NEG.get(a, a)
    s = subj.lower()
    third = s in ("he", "she", "it") or s not in _SUBJECTS
    if base in ("is", "are", "am"):
        base = "am" if s == "i" else "is" if third else "are"
    elif base in ("was", "were"):
        base = "was" if s == "i" or third else "were"
    elif base in ("do", "does"):
        base = "does" if third else "do"
    elif base in ("has", "have"):
        base = "has" if third else "have"
    if not neg:
        return base
    if base == "am":
        return "am I not"   # rare; kept grammatical below
    return {"can": "can't", "will": "won't"}.get(base, base + "n't")


def _invert(clause: str, to: str) -> str | None:
    """A statement made into a yes/no question, with the recipient as "you": "he's coming" -> "are you coming",
    "she wants pizza" -> "do you want pizza", "the meeting is still on" -> "is the meeting still on"."""
    toks = clause.split()
    if not toks:
        return None
    first = toks[0].lower()
    subj = aux = None
    rest: list[str] = []
    if first in _CONTRACTED:
        subj, aux = _CONTRACTED[first]
        rest = toks[1:]
    elif first in _SUBJECTS and len(toks) > 1:
        subj, v = first, toks[1]
        lv = v.lower()
        if lv in _NEG or (lv in _AUX and not (lv in ("has", "have", "had") and
                                               (len(toks) < 3 or toks[2].lower() not in _PARTICIPLE
                                                and not toks[2].lower().endswith("ed")))):
            aux, rest = lv, toks[2:]
        elif lv in ("has", "have", "had"):                     # "has my charger": the main verb
            aux, rest = ("did" if lv == "had" else "do"), ["have"] + toks[2:]
        elif lv in _IRREGULAR_PAST:
            aux, rest = "did", [_IRREGULAR_PAST[lv]] + toks[2:]
        elif lv.endswith("ed"):
            aux, rest = "have", toks[1:]                       # "he finished it" -> "have you finished it"
        elif lv.endswith("s") and first in ("he", "she", "it"):
            aux, rest = "do", [_base_verb(v)] + toks[2:]
        else:
            aux, rest = "do", toks[1:]
    else:
        for i in range(1, min(len(toks), 6)):
            w = toks[i].lower()
            if w in ("is", "are", "was", "were", "can", "could", "will", "would", "should", "has", "have") or w in _NEG:
                subj, aux, rest = " ".join(toks[:i]), w, toks[i + 1:]
                break
            if w in _IRREGULAR_PAST and toks[0].lower() in _DETERMINERS:
                subj, aux, rest = " ".join(toks[:i]), "did", [_IRREGULAR_PAST[w]] + toks[i + 1:]
                break
            if w.endswith("ed") and len(w) > 4 and first in _DETERMINERS:
                # "the package arrived" -> "has the package arrived": a regular past tense is its own participle
                head = toks[i - 1].lower()
                plural = head.endswith("s") and not head.endswith("ss")
                subj, aux, rest = " ".join(toks[:i]), ("have" if plural else "has"), toks[i:]
                break
        else:
            if len(toks) >= 3 and first in _DETERMINERS and toks[2].lower().endswith("s"):
                subj, aux, rest = " ".join(toks[:2]), "does", [_base_verb(toks[2])] + toks[3:]
            else:
                return None
    mapped = None
    if subj in ("he", "she") and about_recipient(to, clause):
        mapped, subj = subj, "you"
    elif subj == "i":
        subj = "I"
    elif subj.split()[0].lower() in ("his", "her") and about_recipient(to, clause):
        subj = "your " + subj.split(None, 1)[1]          # "if her flight landed" -> "has your flight landed"
    if subj.lower() in _SUBJECTS:          # "the keys are" keeps its own agreement
        aux = _agree(aux, subj)
    tail = " ".join(rest)
    if mapped:                             # "if he left his keys": the recipient is the subject
        tail = objects_to_you(tail, _object_genders(to, mapped))
    return " ".join(x for x in (aux, subj, tail) if x)


def _question(body: str, to: str) -> str:
    """The question to send for 'ask X ...': 'if he's coming' -> 'Are you coming?', 'where she is' -> 'Where are
    you?', 'to call me' -> 'Can you call me?', 'is he coming' -> 'Are you coming?'."""
    toks = body.split()
    lead = toks[0].lower() if toks else ""
    out = None
    if lead in ("if", "whether") and len(toks) > 1:
        clause = re.sub(r"\s+or not$", "", " ".join(toks[1:]), flags=re.I)
        out = _invert(clause, to)
    elif lead == "to" and len(toks) > 1:
        return _request(" ".join(toks[1:]), to)
    elif lead == "for" and len(toks) > 1:              # "ask Will for the wifi password" -> "Can I get ...?"
        out = "can I get " + objects_to_you(" ".join(toks[1:]), _object_genders(to))
    elif lead == "about" and len(toks) > 1:            # "ask John about dinner" -> "What about dinner?"
        out = "what about " + objects_to_you(" ".join(toks[1:]), _object_genders(to))
    elif lead in _WH:
        for i in range(1, min(len(toks), 4)):
            w = toks[i].lower()
            if w in _SUBJECTS or w in _CONTRACTED or w in _DETERMINERS:
                inv = _invert(" ".join(toks[i:]), to)
                if inv:
                    out = " ".join(toks[:i]) + " " + inv
                break
    elif (lead in _AUX or lead in _NEG) and len(toks) > 1 and toks[1].lower() in ("he", "she") \
            and about_recipient(to, " ".join(toks[1:])):
        tail = objects_to_you(" ".join(toks[2:]), _object_genders(to, toks[1].lower()))
        out = " ".join(x for x in (_agree(lead, "you"), "you", tail) if x)
    if out is None:
        out = body
    return _cap(out.rstrip("?. ")) + "?"


def _request(vp: str, to: str) -> str:
    """'tell John to call me' -> 'Can you call me?'."""
    return "Can you " + objects_to_you(vp, _object_genders(to)).rstrip("?. ") + "?"


def _reported(body: str, to: str) -> str:
    """What to send for 'tell X ...' / 'let X know ...': direct speech to X."""
    body = re.sub(r"\s+(?:from|for)\s+me$", "", body, flags=re.I)
    m = re.match(r"^i\s+(?:said|say|says)\s+(?:that\s+)?(.+)$", body, re.I)
    if m:
        return _reported(m.group(1), to)
    m = re.match(r"^to\s+(\w.*)$", body, re.I)
    if m:
        return _request(m.group(1), to)
    if re.match(r"^about\s+\w", body, re.I):
        return ""                          # "tell Sara about the party": what to say wasn't said, so it's asked
    if about_recipient(to, body):
        out = to_second_person(body, to)
        if out != body:
            return out
    if not re.search(r"\b(?:he|she|he's|she's|he'll|she'll|he'd|she'd)\b", body, re.I):
        # reported speech: "tell mom I'll call her" -> "I'll call you", but only when the pronoun can only be the
        # recipient (decision D7, revised): a role word with that gender, or the contact's recorded pronouns. "tell
        # sara I saw him at the gym" keeps "him" (someone else), and so does "tell sara I'll call her" with no gender
        # recorded for Sara: a third person is never made "you" on a guess. Not when he/she names someone in the
        # message either ("I think she's right").
        g = _role_gender(to)
        if g:
            return _cap(objects_to_you(body, {g}))
    return _cap(body)


def _reminder(body: str, to: str, sep: str) -> str:
    m = re.match(r"^to\s+(.+)$", body, re.I)
    if m and sep != "that":
        return "Don't forget to " + objects_to_you(m.group(1), _object_genders(to))
    m = re.match(r"^about\s+(.+)$", body, re.I)
    if m:
        return "Don't forget about " + objects_to_you(m.group(1), _object_genders(to))
    body = re.sub(r"^that\s+", "", body, flags=re.I)
    said = to_second_person(body, to) if about_recipient(to, body) else body
    if said != body:
        said = said[:1].lower() + said[1:]
    return "Reminder: " + said


# ------------------------------------------------------------------------------------------------ recipients
def recipients(to: str) -> list[str]:
    """'mom and dad' -> ['mom', 'dad']; 'John, Sara and Mark' -> ['John', 'Sara', 'Mark']."""
    return [p for p in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", to.strip()) if p]


def _known_first(word: str, contacts: list[str] | None) -> bool:
    if not contacts:
        return False
    w = word.lower()
    names = {p.lower() for n in contacts for p in n.split()}
    return w in names or bool(difflib.get_close_matches(w, list(names), n=1, cutoff=0.8))


def _extra_name_ok(word: str, contacts: list[str] | None) -> bool:
    """A second or later recipient in 'text mom and dad ...': a capitalised name, a role word, or a contact."""
    lw = word.lower()
    if lw in _NOT_A_NAME or lw in _MESSAGE_START:
        return False
    return word[:1].isupper() or lw in _ROLES or _known_first(word, contacts)


def _plausible(to: str, contacts: list[str] | None, strict: bool) -> bool:
    """Is this a person (or people) to text? For verbs that are often meant for an assistant or an app ("ask google
    ...", "remind me ..."), strict also wants a role word or a contact's name when the contacts are known."""
    names = recipients(to)
    if not names:
        return False
    for i, n in enumerate(names):
        words = n.split()
        if not words or len(words) > 3 or words[0].lower() in _NOT_A_NAME:
            return False
        if any(w.lower() in _MESSAGE_START or w.lower() in _NOT_A_NAME for w in words[1:]):
            return False
        if i > 0 and not _extra_name_ok(words[0], contacts):
            return False
        if strict and contacts and not (words[-1].lower() in _ROLES or any(_known_first(w, contacts) for w in words)):
            return False
    return True


ANY_GROUP = "the group"      # "text the group ..." with several group chats: which one is asked
_SEP = r"(?:\s*(?P<punct>[,:])\s*|\s+(?P<sep>saying|that says|and say|to say|that)\s+)"
_GROUP = re.compile(r"^(?:the|my|our)\s+(?P<name>[\w' -]+?)\s+(?:group\s+chat|group\s+text|group|chat)\b(?P<rest>.*)$",
                    re.I)
_LIST = re.compile(r"^(?P<to>[\w'-]+(?:\s*,\s*[\w'-]+)*\s*,?\s+and\s+[\w'-]+)\b(?P<rest>.*)$", re.I)
_SEP_START = re.compile(rf"^{_SEP}?\s*(?P<body>.+)$", re.I | re.S)
_EXPLICIT = re.compile(rf"^(?P<to>[^,:]+?){_SEP}(?P<body>.+)$", re.I)


def _after_recipient(rest: str) -> tuple[str, str, str]:
    """(sep, punct, body) for what follows a recipient: ': see you', ' saying hi', ' hi'."""
    m = _SEP_START.match(rest)
    if not m:
        return "", "", rest.strip()
    return (m.group("sep") or "").lower(), m.group("punct") or "", m.group("body")


def _split_recipient(rest: str, contacts: list[str] | None, strict: bool,
                     chats: list[str] | None = None) -> tuple[str, str, str, str] | None:
    """(to, sep, punct, body) from the words after the verb."""
    for name in sorted(chats or [], key=len, reverse=True):
        # a named conversation, said by its name ("text the family dinner's ready" with a chat called Family)
        m = re.match(rf"^(?:(?:the|my|our)\s+)?{re.escape(name)}\b(?P<rest>.*)$", rest.strip(), re.I | re.S)
        if m and name.strip() and (m.group("rest").strip() or not strict):
            after = re.sub(r"^\s+(?:group\s+chat|group\s+text|group|chat)\b", "", m.group("rest"), flags=re.I)
            return (name, *_after_recipient(after))      # "text the roommates group I'll bring snacks"
    m = re.match(r"^(?:the|my|our)\s+(?:group\s+chat|group\s+text|group|chat)\b(?P<rest>.+)$", rest.strip(), re.I | re.S)
    if m and chats:
        # "text the group I'll bring snacks": the one group chat, or, with several, the agent asks which (ANY_GROUP)
        return (chats[0] if len(chats) == 1 else ANY_GROUP, *_after_recipient(m.group("rest")))
    rest = re.sub(r"^(?:my|our)\s+(?!.*\b(?:group|chat)\b)", "", rest.strip(), flags=re.I)  # "text my mom ..."
    m = _GROUP.match(rest)
    if m and m.group("name").lower() not in _NOT_A_NAME:
        return (m.group("name").strip(), *_after_recipient(m.group("rest")))
    m = _LIST.match(rest)
    if m and m.group("rest").strip() and _plausible(m.group("to"), contacts, strict):
        return (m.group("to").strip(), *_after_recipient(m.group("rest")))
    m = _EXPLICIT.match(rest)
    if m and _plausible(m.group("to").strip(), contacts, strict):
        return (m.group("to").strip(), (m.group("sep") or "").lower(), m.group("punct") or "", m.group("body"))
    words = rest.split()
    if not words or words[0].lower().strip(",.") in _NOT_A_NAME:
        return None
    n = 1
    second = words[1].strip(",.") if len(words) > 1 else ""
    if len(words) > 2 and second[:1].isupper() and second.lower() not in _MESSAGE_START:
        n = 2           # "Text John Smith see you soon"
    to = " ".join(w.strip(",.") for w in words[:n])
    if not _plausible(to, contacts, strict):
        return None
    return to, "", "", " ".join(words[n:])


# ------------------------------------------------------------------------------------------------ requests
_LEAD = re.compile(r"^(?:(?:please|hey|ok|okay|can you|could you|would you|will you|go ahead and)\s*,?\s+)+", re.I)
_TEXT_VERB = r"(?:text|txt|message|imessage)"
_AND_ASK = re.compile(rf"^{_TEXT_VERB}\s+(?P<to>.+?)\s+and\s+(?:(?P<v>ask|tell|remind|thank)\s+(?:him|her|them)|"
                      r"let\s+(?:him|her|them)\s+know)\b\s*(?P<rest>.*)$", re.I)
_LET_KNOW = re.compile(r"^let\s+(?P<to>.+?)\s+know\b\s*(?:that\s+)?(?P<body>.*)$", re.I)
_OTHER_TEXT_VERB = re.compile(r"^(?P<v>ping|dm|d\.m\.|hit\s+up|hit)\s+(?P<rest>\S.*)$", re.I)
_SAY_TO = re.compile(rf"^say\s+(?P<g>{_GREETING}(?:\s+\w+)?)\s+to\s+(?P<to>.+?)(?:\s+for\s+me)?$", re.I)
_SEND_X_A = re.compile(r"^(?:send|shoot|drop)\s+(?P<to>[\w' ,.-]+?)\s+(?:an?|the)\s+(?:quick\s+)?(?:text|message|imessage|line)"
                       rf"(?:{_SEP}|\s+)(?P<body>.+)$", re.I)
# "send the message 'dinner at 7' to sam, priya and jordan": the words in quotes, to each one named
_SEND_Q_TO = re.compile(r"^(?:send|text|message)\s+(?:the\s+|a\s+)?(?:message|text)?\s*(?P<q>[\"'“‘].+?[\"'”’])\s+to\s+(?P<to>.+)$",
                        re.I)
_VERBS = [
    (re.compile(r"^send\s+(?:an?\s+)?(?:quick\s+)?(?:text|message|imessage)\s+to\s+(?P<rest>.+)$", re.I), "text"),
    (re.compile(rf"^{_TEXT_VERB}\s+(?P<rest>.+)$", re.I), "text"),
    (re.compile(r"^(?:reply|respond|write)\s+(?:back\s+)?to\s+(?P<rest>.+)$", re.I), "reply"),
    (re.compile(r"^tell\s+(?P<rest>.+)$", re.I), "tell"),
    (re.compile(r"^ask\s+(?P<rest>.+)$", re.I), "ask"),
    (re.compile(r"^remind\s+(?P<rest>.+)$", re.I), "remind"),
    (re.compile(r"^wish\s+(?P<rest>.+)$", re.I), "wish"),
    (re.compile(r"^thank\s+(?P<rest>.+\bfor\b.+)$", re.I), "thank"),
]
_STRICT = {"ask", "remind", "wish", "reply", "say", "let", "thank"}
_THANKING = re.compile(r"^(?:and\s+)?(?:thanking|to\s+thank|thank)\s+(?:him|her|them|you)?\s*(?P<x>for\s+.+)$", re.I)


_IN_MESSAGE_FIX = re.compile(r"[\s,]+(?:no\s+wait|wait\s+no|scratch\s+that|or\s+rather|no\s+sorry|sorry\s+no|actually\s+no|"
                             r"no\s+actually|sorry\s+i\s+meant?)[\s,]+(?P<fix>\S.*)$", re.I)


_NUM_WORDS = {"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
              "fifteen", "twenty", "thirty", "forty", "fifty", "hundred", "noon", "midnight"}
_DAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "today", "tomorrow", "tonight"}
_MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december"}
# a correction said with a softer word ("friday, I mean saturday", "at 5 sorry 6", "at 6 actually make that 7"):
# only taken as one when what follows is the same kind of word as one said before it (a number for a number, a day
# for a day), so "I love you, I mean it" and "sorry I'm late" stay as said
_SOFT_FIX = re.compile(r"[\s,]+(?:i\s+mean|sorry|actually(?:,?\s+make\s+(?:that|it))?|make\s+(?:that|it)|"
                       r"i\s+meant)[\s,]+(?P<fix>\S.*)$", re.I)


def _kind_of(word: str) -> str | None:
    w = word.lower().strip(",.!?")
    if re.fullmatch(r"\$?\d+(?:[:.]\d+)?(?:am|pm|%|k)?", w) or w in _NUM_WORDS:
        return "num"
    if w in _DAYS:
        return "day"
    if w in _MONTHS:
        return "month"
    return None


def _typed_fix(bw: list[str], fw: list[str]) -> str | None:
    """'I need 3 tickets' + '4' -> 'I need 4 tickets': a short fix whose first word is a number / day / month
    replaces the last word of that kind said before it (one word in place; more words from there on)."""
    kind = _kind_of(fw[0]) if fw and len(fw) <= 3 else None
    if not kind:
        return None
    at = next((i for i in range(len(bw) - 1, -1, -1) if _kind_of(bw[i]) == kind), None)
    if at is None:
        return None
    if len(fw) == 1:
        return " ".join(bw[:at] + fw + bw[at + 1:])
    return " ".join(bw[:at] + fw)


def fixed_in_message(body: str) -> str:
    """'I'm at the gym no wait at the library' -> 'I'm at the library': a correction said while dictating is made,
    not sent (the fix replaces from the word it starts with, the word of the same kind - a number, a day - or as
    many words at the end as it has)."""
    m = _IN_MESSAGE_FIX.search(body or "")
    if not m:
        soft = _SOFT_FIX.search(body or "")
        if soft:
            bw, fw = body[:soft.start()].rstrip(" ,").split(), soft.group("fix").strip().split()
            typed = _typed_fix(bw, fw)
            if typed:
                return typed
            low = [w.lower().strip(",.") for w in bw]
            if 2 <= len(fw) <= 8 and fw[0].lower() in low:
                # "meet you at gate 12, sorry, gate 14", "room 4 sorry room 5": the fix repeats the word before the
                # number it replaces
                at = len(low) - 1 - low[::-1].index(fw[0].lower())
                if at + 1 < len(bw) and _kind_of(bw[at + 1]) and _kind_of(bw[at + 1]) == _kind_of(fw[1]):
                    return " ".join(bw[:at] + fw + (bw[at + 2:] if len(fw) == 2 else []))
        return body
    before, fix = body[:m.start()].rstrip(" ,"), m.group("fix").strip()
    bw, fw = before.split(), fix.split()
    if not bw:
        return fix
    low = [w.lower().strip(",.") for w in bw]
    anchor = fw[0].lower().strip(",.")
    if anchor in low[1:]:
        at = len(low) - 1 - low[::-1].index(anchor)
        return " ".join(bw[:at] + fw)
    typed = _typed_fix(bw, fw)
    if typed:
        return typed
    if len(fw) <= 3 and len(fw) < len(bw):
        return " ".join(bw[:len(bw) - len(fw)] + fw)
    return fix


def _compose(mode: str, to: str, sep: str, punct: str, body: str) -> str:
    """The message itself, from how it was asked for."""
    body = spoken_punctuation(_clean(fixed_in_message(body)))
    if not body:
        return ""
    quoted = punct == ":" or sep in ("saying", "that says", "and say", "to say")
    if mode == "ask":
        return _cap(body.rstrip("?")) + "?" if quoted and punct == ":" else \
            body if quoted else _question(body, to)
    if quoted:
        return body
    if mode == "remind":
        return _reminder(body, to, sep)
    if mode == "wish":
        return _cap(re.sub(r"^(?:a|an)\s+", "", body, flags=re.I))
    if mode == "thank" and re.match(r"^for\s+\S", body, re.I):
        return "Thank you " + to_second_person(body, to)          # "thank Arsalan for the help" -> "Thank you for ..."
    thanks = _THANKING.match(body)
    if thanks:
        return "Thank you " + to_second_person(thanks.group("x"), to)   # "a text thanking her for dinner"
    if mode == "tell":
        return _reported(body, to)
    m = re.match(r"^to\s+(\w.*)$", body, re.I)          # "text Will to call me back"
    if m:
        return _request(m.group(1), to)
    if sep == "that" or about_recipient(to, body):
        out = to_second_person(body, to)
        if out == body and sep == "that" and \
                not re.search(r"\b(?:he|she|he's|she's|he'll|she'll|he'd|she'd)\b", body, re.I):
            # "shoot mom a message that I'll call her tonight": reported speech like "tell mom ...", so "her" is the
            # recipient only when that is known (decision D7: a role word or recorded pronouns)
            g = _role_gender(to)
            if g:
                return objects_to_you(body, {g})
        if out != body or sep == "that":
            return out
    if re.match(r"^(?:i|i'll|i'm|i've|i'd|i\s+will|i\s+am|we|we'll|we're|we've)\b", body, re.I) and \
            not re.search(r"\b(?:he|she|he's|she's|he'll|she'll|he'd|she'd)\b", body, re.I):
        # "text sara i'll call her later": said about the person being texted, like "tell sara ..." (decision D7):
        # "her" is Sara only when that is known (a role word or recorded pronouns); otherwise kept as said
        g = _role_gender(to)
        if g:
            return objects_to_you(body, {g})
    return body


def _unglue(word: str, contacts: list[str]) -> tuple[str, str] | None:
    """'Arsalanhi' -> ('Arsalan', 'hi'): Whisper sometimes glues the name and the message together. Splits where the
    front sounds most like a contact's first name."""
    firsts = {n.split()[0].lower() for n in contacts if n.split()}
    w = word.strip(",.").lower()
    best = (0.0, 0)
    for k in range(3, len(w)):
        for fn in firsts:
            r = difflib.SequenceMatcher(None, w[:k], fn).ratio()
            if r > best[0]:
                best = (r, k)
    if best[0] >= 0.8:
        k = best[1]
        clean = word.strip(",.")
        if clean[k:].lower() in _GLUED_TAILS:     # only a short greeting gets glued on; "Nikhila" stays a name
            return clean[:k], clean[k:]
    return None


_WH_WORDS = {"what", "when", "where", "who", "why", "how", "which", "whose", "whom"}
_WH_CONTRACTED = {"what's", "where's", "who's", "how's", "when's", "why's", "whats", "wheres", "whos", "hows",
                  "what're", "where're", "who're", "how're", "how'd", "what'd", "where'd", "who'd", "why'd"}
_Q_AUX = {"will", "would", "can", "could", "should", "shall", "may", "might", "are", "is", "am", "was", "were", "do",
          "does", "did", "have", "has", "had", "won't", "can't", "isn't", "aren't", "don't", "didn't", "doesn't",
          "wasn't", "weren't", "haven't", "hasn't", "wouldn't", "couldn't", "shouldn't", "wanna"}
_Q_SUBJECT = {"you", "u", "ya", "i", "we", "they", "he", "she", "it", "there", "this", "that", "these", "those", "the",
              "my", "your", "our", "his", "her", "their", "anyone", "anybody", "someone", "somebody", "everyone",
              "everybody", "a", "an", "mom", "dad", "y'all", "yall"}
_PERSONAL = {"you", "u", "ya", "i", "we", "they", "he", "she", "y'all", "yall"}


# a greeting or filler said before a dictated question ("hey are you up", "yo where are you"): skipped when looking
# for the question word
_GREETING_LEAD = {"hey", "hi", "hello", "yo", "oh", "so", "ok", "okay", "um", "uh", "btw", "quick", "question"}


def is_spoken_question(msg: str) -> bool:
    """'will you be home', 'what time is dinner', 'are we still on': dictated words that are plainly a question.
    Not 'when you get home call me', 'do the dishes', 'have fun', 'what a day'."""
    toks = re.findall(r"[\w']+", msg or "")
    while len(toks) > 2 and toks[0].lower() in _GREETING_LEAD:
        toks = toks[1:]                                  # "hey what time is the game": the greeting first
    if len(toks) < 2:
        return False
    first, second = toks[0].lower(), toks[1]
    if first in _WH_CONTRACTED:
        return True
    if first in _WH_WORDS:
        if second.lower() in ("about", "come", "if") and first in ("how", "what"):
            return True                                  # "how about pizza", "what if it rains", "how come"
        if any(w.lower() in _Q_AUX for w in toks[1:4]):
            return True                                  # "what time is it", "when will you be back"
        return first == "who" and second.lower().endswith(("s", "ed"))   # "who wants pizza"
    if first in _Q_AUX:
        nxt = second.lower()
        if first in ("do", "don't", "have", "had", "wanna"):
            return nxt in _PERSONAL                      # "do you want", not "do the dishes" / "have fun"
        return nxt in _Q_SUBJECT or second[:1].isupper()
    return False


def question_mark(msg: str) -> str:
    """'will you be home' -> 'will you be home?' (decision D3); anything already ending in . ! ? stays."""
    m = (msg or "").rstrip()
    if not m or m[-1] in ".!?)\"'”’" or not is_spoken_question(m):
        return msg
    return m + "?"


# a chat service named in a message request ("message selin on whatsapp that ...", "send selin a whatsapp saying
# ...", "on messenger tell tomas ..."): where the message goes, not its words
CHAT_SERVICE = (r"(?:whats\s*app(?:\s+web)?|facebook\s+messenger|messenger|telegram(?:\s+web)?|signal|slack|discord|"
                r"microsoft\s+teams|teams|google\s+chat|instagram)")
_ON_SERVICE = re.compile(r"(?:^|\s*,?\s+)(?:on|in|via|over|through|using|with)\s+(?:the\s+)?" + CHAT_SERVICE +
                         r"(?:\s+(?:app|chat))?\b\s*,?", re.I)
_A_SERVICE = re.compile(r"\b(?:an?)\s+" + CHAT_SERVICE + r"(?:\s+(?:message|text|msg))?\b", re.I)
_SERVICE_VERB = re.compile(r"^(?:(?:please|um+|uh+|hey|ok(?:ay)?)[\s,]+)*" + CHAT_SERVICE + r"\s+(?=\S)", re.I)
# the message's words starting with where it goes ('on whatsapp that ...'), or the recipient ending with it
_VIA_SERVICE = re.compile(r"^\s*,?\s*(?:on|in|via|over|through|using)\s+(?:the\s+)?" + CHAT_SERVICE + r"\b", re.I)
_TO_VIA_SERVICE = re.compile(r"\s(?:on|in|via|over|through|using)\s+(?:the\s+)?" + CHAT_SERVICE + r"\s*$", re.I)


def parse_message(text: str, contacts: list[str] | None = None,
                  chats: list[str] | None = None) -> tuple[str, str] | None:
    """(recipient, message) if the utterance is a request to text someone, else None. The recipient can name
    several people ("mom and dad"; see recipients()); the message is '' when none was said (the agent asks). A
    spoken question gets its question mark ("text will will you be home" -> "will you be home?")."""
    found = _parse_message(text, contacts, chats)
    if found and (_VIA_SERVICE.search(found[1] or "") or _TO_VIA_SERVICE.search(" " + found[0])):
        # "message selin on whatsapp that the train is delayed": a message in another chat app, not a text (worker
        # 69: "on whatsapp that the train is delayed" went to selin by iMessage). A web chat's page in front takes it
        # (compose.chat_message); otherwise the planners do
        return None
    return (found[0], question_mark(names_capitalised(found[1], contacts))) if found and found[1] else found


# first names that are also everyday words: left as said inside a message ("will you", "may I", "mark it")
_NAME_WORDS = {"will", "may", "mark", "rose", "bill", "pat", "art", "grace", "hope", "joy", "june", "april", "summer",
               "sky", "dawn", "rob", "sue", "jack", "frank", "chase", "ray", "max", "eve", "ivy", "faith", "bob", "don",
               "drew", "gene", "guy", "lane", "page", "reed", "rich", "rusty", "sandy", "violet", "amber", "autumn",
               "brook", "cliff", "dale", "dean", "dot", "earl", "glen", "hunter", "iris", "jean", "lily", "mike",
               "miles", "nick", "olive", "pearl", "penny", "ruby", "sage", "skip", "storm", "wade", "warren", "angel",
               "august", "bay", "belle", "carol", "crystal", "destiny", "harmony", "heather", "holly", "honey",
               "jade", "kit", "lee", "love", "major", "mason", "melody", "misty", "sunny", "tim", "victory", "mom",
               "dad", "an", "al", "jo", "ed", "di", "bo"}


def names_capitalised(msg: str, contacts: list[str] | None) -> str:
    """'I had lunch with maya and jordan' -> '... Maya and Jordan': a contact's name inside a dictated message is
    written with its capital (names that are also everyday words, like Will or May, are left as said)."""
    if not msg or not contacts:
        return msg
    names = {w for c in contacts for w in str(c).split() if len(w) > 2 and w[:1].isupper() and w.isalpha()}
    for n in names:
        if n.lower() in _NAME_WORDS:
            continue
        msg = re.sub(rf"(?<![\w@./-]){re.escape(n.lower())}(?![\w@/-]|\.\w)", n, msg)
    return msg


# "tell ken the ride is at 8 and send it", "write back to ken that sunday works then hit send": the words that send
# it aren't the message (a text is sent anyway). Kept when they are the message's own words: "tell ken I'll sign it
# and send it", "ask sam to scan it and send it", "can you review it and send it".
_SEND_IT_TAIL = re.compile(r"\s*,?\s*(?:and\s+(?:then\s+)?|then\s+)(?:(?:hit|press|click|tap)\s+send(?:\s+(?:on\s+)?it)?|"
                           r"send\s+(?:it|that|the\s+(?:text|message))(?:\s+(?:off|now|right\s+away))?)"
                           r"(?:\s+(?:please|for\s+me))?\s*$", re.I)
_SEND_IT_OWN = re.compile(r"\b(?:i'?ll|i\s+will|we'?ll|we\s+will|you'?ll|you\s+will|i\s+can|we\s+can|i'?d|we'?d|let\s+me|"
                          r"can\s+you|could\s+you|would\s+you|will\s+you|please|gonna|need\s+to|needs\s+to|have\s+to|"
                          r"has\s+to|want\s+you\s+to|remember\s+to|forget\s+to)\b|"
                          r"^(?:tell|ask|remind)\s+[\w'-]+(?:\s+[\w'-]+)?\s+to\b", re.I)


def without_send_it(t: str) -> str:
    """The request without a trailing "and send it" / "then hit send" said to VoxOS (see _SEND_IT_TAIL)."""
    m = _SEND_IT_TAIL.search(t or "")
    if not m or not t[:m.start()].strip():
        return t
    head = t[:m.start()]
    if not re.search(r"\b(?:hit|press|click|tap)\s+send", m.group(0), re.I) and _SEND_IT_OWN.search(head):
        return t
    return head.rstrip(" ,")


def _parse_message(text: str, contacts: list[str] | None = None,
                   chats: list[str] | None = None) -> tuple[str, str] | None:
    t = without_send_it(_LEAD.sub("", text.strip().rstrip("!?.").strip()))
    if re.match(r"^(?:reply|respond|answer|write\s+back)\b", t, re.I) and \
            re.search(r"\be-?mails?\b|^\S+(?:\s+back)?\s+to\s+(?:it|that|this)\b", t, re.I):
        return None                             # "reply to bob's lunch email saying ...", "reply to it: ...": an email
    t = re.sub(r"^((?:text|txt|message|reply\s+to|write)\s+[\w'-]+)\s+back\b", r"\1", t, flags=re.I)   # "text sam back"
    # "shoot a quick message over to jonas", "drop a line to mom": a text to them, its words not said yet (asked)
    t = re.sub(r"^(?:send|shoot|drop|fire\s+off|fire)\s+(?:a|an)\s+(?:quick\s+|short\s+|little\s+|brief\s+)?"
               r"(?:text|message|imessage|line|note)\s+(?:over\s+)?to\s+(?P<to>[\w'-]+(?:\s+[\w'-]+)?)$", r"text \g<to>", t,
               flags=re.I)
    t = re.sub(r"^(?:post|put|write|drop)\s+(?:a\s+message\s+|something\s+)?(?:in|to|on|into)\s+(?=(?:the|my|our)\s+[\w' -]+?\s+"
               r"(?:group|chat))", "text ", t, flags=re.I)                    # "post in the roommates group that ..."
    t = re.sub(r"^((?:text|txt|message|tell|ping|send\s+a\s+(?:text|message)\s+to)\s+)(?:everyone|everybody|all(?:\s+of\s+them)?)"
               r"\s+(?:in|on|from)\s+(?=(?:the|my|our)\s+[\w' -]+?\s+(?:group|chat|thread)\b)", r"\1", t,
               flags=re.I)                              # "text everyone in the friends chat that ...": that chat
    other = _OTHER_TEXT_VERB.match(t)
    if other and other.group("v").lower() == "hit" and \
            not re.match(r"^[\w'-]+(?:\s+[\w'-]+)?\s+up\b", other.group("rest"), re.I):
        other = None            # "hit enter", "hit the brakes": a text only as "hit X up" / "hit up X"
    if other:
        # "ping sam that I'm late", "dm jordan see you at 8", "hit up alex and say the game is on": a text, said
        # another way; only to someone who is a contact ("ping google.com" is a command)
        rest = re.sub(r"^(?P<to>[\w'-]+(?:\s+[\w'-]+)?)\s+up\b", r"\g<to>", other.group("rest"), flags=re.I) \
            if other.group("v").lower().startswith("hit") else other.group("rest")
        rest = re.sub(r"^(?P<to>[\w'-]+(?:\s+[\w'-]+)?)\s+and\s+(?:say|tell\s+(?:him|her|them))\s+", r"\g<to> saying ", rest,
                      flags=re.I)
        found = _parse_message("text " + rest, contacts, chats)
        if not found or not _plausible(found[0], contacts, True):
            return None
        return found
    m = _AND_ASK.match(t)
    if m:                                       # "text John and ask him if he's coming" -> "ask John if ..."
        t = f"{m.group('v') or 'let'} {m.group('to')} " + ("know " if not m.group("v") else "") + m.group("rest")
    m = _LET_KNOW.match(t)
    if m:
        to = m.group("to").strip()
        to = re.sub(r"^(?:my|our)\s+", "", to, flags=re.I)
        if not _plausible(to, contacts, True) or not m.group("body").strip():
            return None
        return to, _compose("tell", to, "", "", m.group("body"))
    m = _SEND_Q_TO.match(t)
    if m and _plausible(m.group("to").strip(), contacts, True):
        return m.group("to").strip(), _clean(m.group("q").strip("\"'“”‘’ "))
    m = _SAY_TO.match(t)
    if m:
        to = re.sub(r"^(?:my|our)\s+", "", m.group("to").strip(), flags=re.I)
        return (to, _cap(m.group("g"))) if _plausible(to, contacts, True) else None
    m = _SEND_X_A.match(t)
    if m and _plausible(m.group("to").strip(), contacts, False):
        to = m.group("to").strip()
        return to, _compose("text", to, (m.group("sep") or "").lower(), m.group("punct") or "", m.group("body"))
    for pat, mode in _VERBS:
        m = pat.match(t)
        if not m:
            continue
        rest = m.group("rest")
        words = rest.split()
        whole_name = re.sub(r"^(?:to\s+)?(?:my\s+)?", "", rest.strip(" .!?,"), flags=re.I).lower()
        if mode == "text" and len(words) > 1 and contacts and any(
                whole_name == str(c).strip().lower() for c in contacts):
            return rest.strip(" .!?,"), ""      # "text uncle ray": a contact's whole name, no message yet (asked)
        if mode == "text" and len(words) == 1:
            if contacts:
                glued = _unglue(words[0], contacts)
                if glued and glued[1]:
                    return glued[0], _clean(glued[1])
            w = words[0].strip(",.")
            if w.lower() not in _NOT_A_NAME and len(w) > 1:
                return w, ""          # "text Nikhil": a recipient, no message yet (the agent asks)
            return None
        found = _split_recipient(rest, contacts, mode in _STRICT, chats)
        if not found:
            return None
        to, sep, punct, body = found
        both = re.match(r"^(?:and|&)\s+(?P<n>[\w'-]+)\s*$", body.strip(), re.I) if not sep else None
        if both and _known_first(both.group("n"), contacts) and both.group("n").lower() not in _NOT_A_NAME:
            return f"{to} and {both.group('n')}", ""    # "text sam and alex": two people, no message yet (asked)
        msg = _compose("text" if mode == "reply" else mode, to, sep, punct, body)
        if not msg and mode == "tell" and not sep and re.match(r"^about\s+\w", body, re.I):
            return to, ""             # "tell Sara about the party": a message to Sara, its words not said yet
        if not msg and mode == "tell" and not sep and not body.strip() and \
                all(_known_first(w, contacts) for w in to.split()):
            return to, ""             # "tell gabe": a contact, no words yet (asked, as "text gabe" is; worker 53)
        return (to, msg) if msg else None
    return None


_OPEN_MESSAGES = re.compile(r"^(?:please\s+)?(?:open|launch|go to|pull up)\s+(?:the\s+)?(?:i\s?messages?|messages?)"
                            r"(?:\s+app)?$", re.I)
# a form being filled in before "and message ...": the form's Message field, not a text to someone
_FORM_FILL = re.compile(r"\bfill\s+(?:it\s+|this\s+|that\s+|the\s+form\s+)?(?:in|out)\b|\bform\b|"
                        r"\b(?:sign\s+(?:me\s+|us\s+)?up|register|rsvp)\b", re.I)
_CLAUSE_SPLIT = re.compile(r"\s*,?\s+(?:and then|and|then)\s+(?=(?:please\s+)?(?:text|message|imessage|send|tell|ask|"
                           r"remind|let|wish|say)\b)", re.I)


# A request to the computer said after the message ("text Sara I'm on my way and then turn the volume down"): only
# after "then", and only things that address the computer itself (the volume, an app by name, a screenshot, a
# search, a web address, music), so a message that goes on ("... and then call me") stays whole.
_DEVICE_TAIL = re.compile(
    r"(?:,\s*|\s+)(?:and\s+)?then\s+(?:please\s+)?(?P<tail>"
    r"(?:turn|set|put)\s+(?:the\s+|my\s+)?(?:volume|sound|music)\b.*|(?:turn\s+(?:the\s+)?(?:volume|sound|music)|"
    r"volume)\s+(?:up|down)\b.*|(?:mute|unmute)(?:\s+(?:the\s+)?(?:sound|volume|audio|mac|computer))?|"
    r"lock\s+(?:the\s+|my\s+)?(?:screen|mac|computer|laptop)|"
    r"turn\s+(?:on|off)\s+(?:the\s+|my\s+)?(?:wi-?fi|bluetooth|do\s+not\s+disturb)|"
    r"turn\s+(?:the\s+|my\s+)?(?:wi-?fi|bluetooth|do\s+not\s+disturb)\s+(?:on|off)|"
    r"take\s+a\s+screenshot\b.*|(?:search|google)\s+for\s+.+|look\s+up\s+.+\s+on\s+the\s+web|"
    r"go\s+to\s+[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b.*|(?:play|pause)\s+(?:some\s+|the\s+)?music\b.*|"
    r"(?P<verb>open|launch|quit|close)\s+(?P<app>[\w .-]+?))\s*[.!]?$", re.I)


_QUOTED_TAIL = re.compile(r"(?P<head>['‘“][^'‘’“”]+['’”])\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)(?P<tail>.+?)"
                          r"(?:\s+(?:after|afterwards|after that|when you'?re done))?\s*[.!]?$", re.I)


def trailing_request(text: str, installed: list[str] | None = None) -> tuple[str, str] | None:
    """('text Sara I'm on my way', 'turn the volume down') when a request to the computer follows the message, else
    None. Apps count only when installed ("and then open slack"; "and then open the door" is part of the message).
    A message in quotes ends at its closing quote: "message alex 'leaving now' and quit messages after"."""
    q = _QUOTED_TAIL.search(text or "")
    if q:
        tail = q.group("tail").strip()
        dev = _DEVICE_TAIL.search(" then " + tail)
        if dev and dev.start() == 0:
            if not dev.group("verb") or re.sub(r"\s+app$", "", re.sub(r"^(?:the|my)\s+", "", dev.group("app").strip(),
                                                                      flags=re.I).lower()) in \
                    {a.lower() for a in (installed or [])}:
                return text[:q.end("head")].strip(), tail
    m = _DEVICE_TAIL.search(text or "")
    if not m:
        return None
    if m.group("verb"):
        name = re.sub(r"^(?:the|my)\s+", "", m.group("app").strip(), flags=re.I).lower()
        name = re.sub(r"\s+app$", "", name)
        if name not in {a.lower() for a in (installed or [])}:
            return None
    head = text[:m.start()].strip().rstrip(",")
    return (head, m.group("tail").strip().rstrip(".!")) if head else None


def split_message(text: str, contacts: list[str] | None = None,
                  chats: list[str] | None = None) -> tuple[str, tuple[str, str]] | None:
    """('open safari', ('Arsalan', 'hi')) for 'open safari and text Arsalan hi'. The prefix is '' when there is none,
    or when it only opens Messages (sending does that anyway). The message runs to the end of the utterance, so
    'text mom I'm home and safe' keeps its 'and'."""
    whole = parse_message(text, contacts, chats)
    if whole:
        return "", whole
    for part in _CLAUSE_SPLIT.finditer(text.strip()):
        pre, tail = text.strip()[:part.start()], text.strip()[part.end():]
        if _FORM_FILL.search(pre) and re.match(r"(?:please\s+)?(?:message|say)\b", tail, re.I):
            continue        # "fill in acme.com/contact with name Bo Li, email bo@li.co and message call me": a field
        msg = parse_message(tail, contacts, chats)
        if msg:
            pre = pre.strip().rstrip(",.")
            return ("" if _OPEN_MESSAGES.match(pre) else pre), msg
    return None


# "text mom i landed and text dad i landed too", "send sam 'running late' and send the same to jordan": a second
# request to text someone, said after the first message. Only when what follows is a whole request to text a contact
# (strict: a known name), so "text mom I'm home and tell her dad says hi" stays one message.
_NEXT_MESSAGE = re.compile(r"\s*,?\s+(?:and\s+(?:then\s+)?|then\s+)(?=(?:text|txt|message|send|tell|ask|remind|shoot|"
                           r"drop|wish|thank)\b)", re.I)
_SAME = re.compile(r"^(?:and\s+|also\s+|now\s+)*(?:(?:send|text|message|forward)\s+)?(?:the\s+)?same(?:\s+(?:thing|message|text))?"
                   r"\s+to\s+(?P<to>.+?)(?:\s*,?\s+but\s+(?:add|with)\s+(?P<add>.+))?$|"
                   r"^(?:and\s+|also\s+)*(?:(?:send|text|tell|message)\s+)?(?P<to2>[\w'-]+(?:\s+[\w'-]+)?)\s+(?:too|as\s+well)$|"
                   r"^and\s+(?P<to3>[\w'-]+(?:\s+[\w'-]+)?)$|"
                   # "then text mom the same", "message sam the same thing too": the words just sent, to them
                   r"^(?:and\s+|also\s+|then\s+|now\s+)*(?:send|text|message|tell)\s+(?P<to4>[\w'-]+(?:\s+[\w'-]+)?)"
                   r"\s+the\s+same(?:\s+(?:thing|message|text))?(?:\s+too)?$|"
                   # "send that exact text to dev as well", "forward it to ivy too": the words just sent, to them
                   r"^(?:and\s+|also\s+|now\s+|then\s+)*(?:send|text|message|forward)\s+(?:that|it|this)(?:\s+(?:exact|same|very))?"
                   r"(?:\s+(?:thing|message|text|one))?\s+(?:over\s+)?to\s+(?P<to5>[\w'-]+(?:\s+[\w'-]+)?)(?:\s+(?:too|as\s+well|also))?$|"
                   # "hugo should get it too", "ivy gets that as well", "dev needs that one too"
                   r"^(?:and\s+|also\s+)*(?P<to6>[\w'-]+(?:\s+[\w'-]+)?)\s+(?:(?:should|can|could|needs\s+to|has\s+to|ought\s+to)\s+get|"
                   r"gets|needs|wants)\s+(?:it|that|this|the\s+same(?:\s+(?:thing|message|text))?|that\s+(?:one|message|text)|"
                   r"one)(?:\s+(?:too|as\s+well|also))$|"
                   # "copy gita on that", "loop dev in on it too"
                   r"^(?:and\s+|also\s+)*(?:cc|copy|loop)\s+(?P<to7>[\w'-]+(?:\s+[\w'-]+)?)\s+(?:in\s+)?(?:on|in)\s+(?:that|it|this)"
                   r"(?:\s+(?:too|as\s+well))?$", re.I)


_GROUPS = {"parents": (("mom", "mother", "mum", "mama"), ("dad", "father", "papa")),
           "grandparents": (("grandma", "grandmother", "nana", "granny"), ("grandpa", "grandfather", "granddad"))}


def role_group(to: str, contacts: list[str] | None) -> list[str] | None:
    """'text my parents ...': the contacts that are the user's mom and dad (grandparents: grandma and grandpa), when
    each is one contact and no contact or chat is called that. None otherwise."""
    key = re.sub(r"^(?:my|our|the)\s+", "", (to or "").strip().lower())
    roles = _GROUPS.get(key)
    if not roles or not contacts or any(c.strip().lower() == key for c in contacts):
        return None
    out = []
    for words in roles:
        hits = [c for c in contacts if c.strip().lower() in words]
        if len(hits) != 1:
            return None
        out.append(hits[0])
    return out


def other_contact(name: str, last_to: str | None, contacts: list[str] | None) -> str | None:
    """'the other sam' after a text to Sam Patel: the one other contact called Sam (Sam Ortiz); 'the other one': the
    one other contact with the first name of the last one. None unless exactly one fits."""
    if not contacts or not last_to:
        return None
    n = (name or "").strip().lower()
    last = last_to.strip().lower()
    if n in ("one", "person", "guy", "contact"):
        n = last.split()[0] if last.split() else ""
    if not n:
        return None
    hits = [c for c in contacts if n in c.lower().split() and c.strip().lower() != last]
    return hits[0] if len(hits) == 1 else None


def same_message(text: str, last: tuple[str, str] | None, contacts: list[str] | None = None,
                 just_sent: bool = True) -> tuple[str, str] | None:
    """(to, message) for 'send the same to omar', 'tell dad too', 'mom too', 'and priya', 'and the same to sam but add
    my treat' right after a message: the last message again, to someone else (with what was added)."""
    if not last or not last[1]:
        return None
    m = _SAME.match((text or "").strip().rstrip(".!?"))
    if not m:
        return None
    if (m.group("to5") or m.group("to6") or m.group("to7")) and not just_sent:
        return None             # "send it to sam" / "sam should get it too" after a read: what was read, not an old text
    to = (m.group("to") or m.group("to2") or m.group("to3") or m.group("to4") or m.group("to5") or m.group("to6")
          or m.group("to7") or "").strip()
    to = re.sub(r"^(?:my|our)\s+", "", to, flags=re.I)
    other = re.match(r"^the\s+other\s+(?P<n>[\w'-]+(?:\s+[\w'-]+)?)$", to, re.I)
    if other:
        # "send the same to the other sam": the contact of that name it didn't go to
        to = other_contact(other.group("n"), last[0], contacts)
        if not to:
            return None
    if not to or to.lower() in _NOT_A_NAME or not _plausible(to, contacts, True):
        return None
    if to.lower() in ("me", "it", "them", "him", "her", "that", "this", "everyone"):
        return None
    body = last[1]
    add = (m.group("add") or "").strip().strip("\"'“”‘’ ")
    if add:
        body = f"{body} {_cap(add)}" if body.endswith("?") else f"{body.rstrip(' .!')}, {add}"
    return to, body


def several_messages(text: str, contacts: list[str] | None = None,
                     chats: list[str] | None = None) -> tuple[str, str] | None:
    """(first request, second request) when one utterance asks for two texts to different people, else None."""
    t = (text or "").strip()
    first = parse_message(t, contacts, chats)
    if not first:
        return None
    for m in _NEXT_MESSAGE.finditer(t):
        head, tail = t[:m.start()].strip(" ,"), t[m.end():].strip()
        one = parse_message(head, contacts, chats)
        if not one or not one[1]:
            continue
        two = parse_message(tail, contacts, chats) or same_message(tail, one, contacts)
        if not two or not two[1] or two[0].lower() == one[0].lower():
            continue
        if not _plausible(two[0], contacts, True):
            continue
        return head, tail
    return None


# A request said after dictated words (a text, an email, a note's body): "email leo ... saying the check is in the
# mail, and then open slack", "create a note called packing with sunscreen, once that's done text alex ...", "text
# dad happy birthday then do the same for mom". The words of a message run to the end of what was said, so a
# request after them is cut off only where the user marked a new step ("then", "after that", "once that's done", a
# comma) and what follows is plainly a request to the computer. A bare "and" cuts only before the plainest ones.
_DICTATION_HEAD = re.compile(r"^(?:(?:please|ok(?:ay)?|so|now|and|also|can\s+you|could\s+you)\s+)*(?:text|txt|message|"
                             r"imessage|tell|ask|e-?mail|mail|send|reply|respond|answer|write|remind|jot|draft|compose|"
                             r"(?:make|create|start|add|new)\s+(?:a\s+|another\s+)?(?:new\s+)?note)\b", re.I)
_STEP = (r"\s*,\s*(?:and\s+)?(?:then|after\s+that|afterwards|next|once\s+(?:that'?s|that\s+is|it'?s|you'?re)\s+done|"
         r"when\s+(?:that'?s|you'?re|it'?s)\s+done)\s*,?\s+|\s*,\s*(?:and\s+)?|\s+(?:and\s+)?then\s+|"
         r"\s+(?:and\s+)?after\s+that\s+|\s+and\s+also\s+|\s+once\s+(?:that'?s|that\s+is)\s+done\s*,?\s+|\s+and\s+")
_STEP_RE = re.compile(_STEP, re.I)
_PRON = r"(?:him|her|them|it|that|this|the\s+same(?:\s+thing)?)"
_PLAIN_TAIL = (r"(?:make|create|start)\s+(?:a\s+|another\s+)?(?:new\s+)?note\b|take\s+a\s+screenshot\b|"
               r"(?:mute|unmute)\b(?!\s+(?:me|you|us|him|her|them)\b)|"
               r"(?:set|turn|put)\s+(?:the\s+|my\s+)?(?:volume|sound|brightness|wi-?fi|bluetooth|dark\s+mode|"
               r"light\s+mode)\b|turn\s+(?:on|off|up|down)\s+(?:the\s+|my\s+)?(?:volume|sound|brightness|wi-?fi|"
               r"bluetooth|dark\s+mode|music)\b|open\s+(?:it|that|them)\b|"
               # "email priya that ... and put it in a note too": what was sent, kept in a note as well
               r"(?:put|save|add|write|jot)\s+(?:it|that|this)(?:\s+down)?\s+(?:in|into|to|as)\s+(?:a|my)\s+(?:new\s+)?"
               r"note(?:\s+(?:too|as\s+well|also))?\s*[.!]?$")
_STEP_TAIL = re.compile(
    rf"^(?:please\s+)?(?:{_PLAIN_TAIL}|"
    r"(?:e-?mail|text|txt|message|imessage)\s+(?!(?:me|you|us)\b)\S|send\s+(?:it|that|this|the\s+same)\b|"
    r"do\s+the\s+same\b|add\s+.+\s+to\s+(?:it|that|the\s+.+|my\s+.+)$|"
    r"(?:play|pause|resume)\s+(?:some\s+|the\s+|my\s+)?(?:music|song|track|playlist)\b|"
    r"put\s+on\s+(?:some\s+|the\s+|my\s+)?(?:music|tunes|songs?|playlist|a\s+song)\b|"
    r"(?:skip|go)\s+to\s+the\s+next\s+(?:song|track)\b|(?:next|previous)\s+(?:song|track)\b|"
    r"(?:search|google)\s+(?:the\s+web\s+)?for\s+\S|look\s+up\s+\S|go\s+to\s+[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b|"
    r"(?:open|launch|start|quit|close)\s+(?:a\s+|the\s+|my\s+)?(?:new\s+)?(?:terminal|tab|window|claude)\b|"
    r"start\s+claude\b|run\s+(?:the\s+tests|git|npm|python3?|pytest|make|ls|pwd)\b|"
    r"(?:save|put|copy)\s+(?:it|that|this|the\s+\w+)\s+(?:in|into|to)\s+\S|(?:rename|delete)\s+(?:the\s+)?\S+.*\bnote\b)",
    re.I)
_APP_TAIL = re.compile(r"^(?:please\s+)?(?:open|launch|quit|close|switch\s+to)\s+(?:the\s+|my\s+)?(?P<app>[\w .-]+?)"
                       r"(?:\s+app)?(?:\s+(?:too|as\s+well|for\s+me|after|afterwards))*\s*[.!]?$", re.I)


def _plain_request(tail: str, installed: list[str] | None, bare_and: bool) -> bool:
    t = tail.strip()
    if bare_and:
        if re.match(rf"^(?:please\s+)?(?:{_PLAIN_TAIL})", t, re.I):
            return True
    elif _STEP_TAIL.match(t):
        return True
    m = _APP_TAIL.match(t)
    return bool(m) and m.group("app").strip().lower() in {a.lower() for a in (installed or [])}


# after a bare "and": a message to another contact ("text marcus I'm on my way and email ines that I'll be late") or
# an item put in a note named by its name ("... and add dinner at 8 to my plans note"); a contact's name only (worker 53)
_AND_OTHER_MESSAGE = re.compile(r"^(?:please\s+)?(?:e-?mail|text|txt|message|imessage)\s+(?P<to>[a-z][\w'-]*)\s+\S", re.I)
_AND_NOTE_ADD = re.compile(r"^(?:please\s+)?(?:add|put|write)\s+\S.*\s+(?:to|in|into|on)\s+(?:my|the)\s+[\w' -]{1,30}?\s+"
                           r"(?:note|list)\s*[.!]?$", re.I)


def _and_other_request(head: str, tail: str, contacts: list[str] | None) -> bool:
    if _AND_NOTE_ADD.match(tail) and not re.search(r"\b(?:note|list)\b", head, re.I):
        return True
    m = _AND_OTHER_MESSAGE.match(tail)
    if not m or not _known_first(m.group("to"), contacts) or m.group("to").lower() in _NOT_A_NAME:
        return False
    first = re.match(r"^(?:(?:please|ok(?:ay)?|so|now|and|also)\s+)*(?:text|txt|message|imessage|tell|ask|e-?mail|mail|"
                     r"send|remind)\s+(?P<to>[a-z][\w'-]*)", head, re.I)
    return bool(first) and first.group("to").lower() != m.group("to").lower()


def split_after_dictation(text: str, installed: list[str] | None = None,
                          contacts: list[str] | None = None) -> list[str] | None:
    """['email leo ... saying the check is in the mail', 'open slack'] for a request said after dictated words, or
    None (module comment above). Only the first such step is cut; the rest is read again on its own."""
    t = (text or "").strip()
    if not _DICTATION_HEAD.match(t):
        return None
    for m in _STEP_RE.finditer(t):
        head, tail = t[:m.start()].strip(" ,"), t[m.end():].strip(" ,.")
        if len(head.split()) < 3 or not tail:
            continue
        sep = m.group(0)
        bare_and = "," not in sep and not re.search(r"\b(?:then|after|once|also)\b", sep, re.I)
        if bare_and and not re.search(r"\band\b", sep, re.I):
            continue
        if _plain_request(tail, installed, bare_and) or (bare_and and _and_other_request(head, tail, contacts)):
            return [head, tail]
    return None


# the answer to "What should I say to X?" said the way people answer it: "say I'm outside", "tell him the game is at
# 7", "let her know that I'm late", "ask him if he's coming"
_ANSWER_SAY = re.compile(r"^(?:(?:just|um+|uh+|oh|ok(?:ay)?|so)[\s,]+)*(?:"
                         r"(?:say|write|put)(?:\s+(?:to\s+)?(?:him|her|them))?|"
                         r"(?:tell|text|message)\s+(?:him|her|them)|let\s+(?:him|her|them)\s+know)"
                         r"\s*[:,]?\s+(?:that\s+)?(?P<x>\S.*)$", re.I)
_ANSWER_ASK = re.compile(r"^(?:(?:just|um+|uh+|oh|ok(?:ay)?|so)[\s,]+)*ask\s+(?:him|her|them)\s+(?P<q>(?:if|whether|when|what|"
                         r"where|why|how|who|to|for|about)\b.+)$", re.I)


def answer_body(answer: str, to: str) -> str:
    """The words to send from the answer to "What should I say to X?": what comes after "say" / "tell him (that)" /
    "let her know (that)"; "ask him if he's coming" is the question itself (as for "ask X if ..."). Anything else is
    the message as said."""
    a = (answer or "").strip()
    m = _ANSWER_ASK.match(a)
    if m:
        return _question(m.group("q").strip().rstrip(".!?"), to)
    m = _ANSWER_SAY.match(a)
    if m and m.group("x").strip(" .!\"'"):
        return m.group("x").strip().strip("\"'“”")
    return a

"""Privacy helpers: secrets taken out of anything VoxOS writes down, and files only the user can read.

    redact("sign me in with password hunter2")   -> "sign me in with password [redacted]"
    redact_obj({"text": "my key is sk-ant-..."}) -> {"text": "my key is [redacted:api key]"}
    append_private(path, line)                    -> appends; the file is 0600, its folder 0700
    write_private(path, text)                     -> atomic write, 0600

What counts as a secret (docs/SECURITY.md, "Data retention"): passwords / passcodes / PINs said or typed after their
label ("password hunter2", "pin: 4411", "the password is X"), API keys and tokens by their shape (sk-..., AKIA...,
ghp_..., xoxb-..., AIza..., JWTs, "Bearer ..."), private key blocks, card numbers (13-19 digits that pass the Luhn
check) and US social security numbers. Redaction is for what is *stored* (logs, audit, session lines, saved
context); it never changes what VoxOS does in the turn itself.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from typing import Any

MARK = "[redacted]"

# shapes of keys and tokens (a match is a secret wherever it appears)
_TOKEN_SHAPES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)", re.S),
     "private key"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "aws key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "github token"),
    (re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{16,}"), "api key"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "slack token"),
    (re.compile(r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}"), "stripe key"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "google key"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "token"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*"), "token"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "ssn"),
]
# a secret after its label: "password hunter2", "pin: 4411", "api key is abc123", "token=xyz". Password-like labels
# take the next word as said ("with password hunter2"); key / token labels only after ":", "=" or "is"
_SEP_ANY = r"(?P<sep>\s*[:=]\s*|\s*,?\s+(?:is|was|are|will\s+be|it'?s|it\s+is)\s*:?\s+|\s+)"
_SEP_STRICT = r"(?P<sep>\s*[:=]\s*|\s+(?:is|was|are|will\s+be)\s*:?\s+)"
_VALUE = r"(?P<value>[\"']?[^\s\"',;]{3,}[\"']?)"
_LABELLED = re.compile(
    r"(?i)\b(?P<label>pass(?:word|code|phrase)s?|passwd|pin(?:\s+code)?|cvv|cvc|security\s+code|"
    r"one[\s-]time\s+(?:code|password))" + _SEP_ANY + _VALUE)
_LABELLED_KEY = re.compile(
    r"(?i)\b(?P<label>api[\s_-]?key|secret(?:[\s_-]?key)?|access[\s_-]?(?:key|token)|auth[\s_-]?token|"
    r"client[\s_-]?secret|private[\s_-]?key|token|otp)" + _SEP_STRICT + _VALUE)
# words after a label that are not its value ("the password is in the drawer", "my password to sam")
_NOT_VALUE = {"is", "was", "in", "to", "for", "the", "a", "an", "my", "your", "and", "or", "of", "on", "at", "it",
              "field", "box", "manager", "reset", "change", "changed", "please", "again", "here", "there", "that",
              "this", "with", "from", "into", "be", "will", "now", "then", "so", "but", "if", "when", "same", "new",
              "old", "screen", "prompt", "dialog", "form", "page", "protected", "required", "incorrect", "wrong",
              "hint", "set", "saved", "stored", "written", "under", "inside", "somewhere", "too", "also"}
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _card(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    if 13 <= len(digits) <= 19 and _luhn(digits) and len(set(digits)) > 1:
        return "[redacted:card]"
    return m.group(0)


def _labelled(m: re.Match) -> str:
    value = m.group("value").strip("\"'")
    if value.lower() in _NOT_VALUE or value.startswith(("[redacted", "[kept")):    # already cut (kept_private)
        return m.group(0)
    return f"{m.group('label')}{m.group('sep')}{MARK}"


def redact(text: Any) -> Any:
    """`text` with every secret in it replaced by a [redacted...] mark. Non-strings come back unchanged."""
    if not isinstance(text, str) or not text:
        return text
    out = kept_private(text)        # a secret read from the user's sensitive data (D112), whatever its shape
    for rx, what in _TOKEN_SHAPES:
        out = rx.sub(f"[redacted:{what}]", out)
    out = _LABELLED.sub(_labelled, out)
    out = _LABELLED_KEY.sub(_labelled, out)
    out = _CARD.sub(_card, out)
    return out


def redact_obj(v: Any, _depth: int = 0) -> Any:
    """A copy of a JSON-like value (dicts, lists, strings) with every string redacted."""
    if _depth > 20:
        return v
    if isinstance(v, str):
        return redact(v)
    if isinstance(v, dict):
        return {k: redact_obj(x, _depth + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [redact_obj(x, _depth + 1) for x in v]
    return v


def has_secret(text: str) -> bool:
    return isinstance(text, str) and redact(text) != text


# -- secrets in what VoxOS would send (D36, D99) -------------------------------------------------------------------------
# the user's own secret named as the whole of a message ("my bank password", "my login for the bank", "the secret
# key", "my two factor code from the bank", "my card number so she can book"): the message would be the secret
# itself, which VoxOS doesn't know and must not look up. A message that only mentions one ("the password is in the
# drawer", "did you change your password?") is not this: it says something about it.
_SECRET_NOUN = (r"(?:pass(?:word|code|phrase)s?|passwd|pins?(?:\s+(?:number|code))?|log-?ins?(?:\s+(?:details|info|"
                r"credentials))?|sign-?in(?:\s+details)?|credentials|(?:(?:credit|debit|bank)\s+)?card\s+(?:number|"
                r"details|info)|(?:credit|debit)\s+card|cvv|cvc|security\s+code|social\s+security(?:\s+number)?|ssn|"
                r"(?:two|2)[\s-]?(?:factor|fa|step)(?:\s+(?:auth(?:entication)?|verification))?(?:\s+codes?)?|"
                r"2fa(?:\s+codes?)?|verification\s+codes?|one[\s-]time\s+(?:codes?|pass(?:word|code)s?)|otp(?:\s+codes?)?|"
                r"(?:secret|access|api|private|recovery|ssh|aws|github|openai|stripe)\s+(?:(?:access|secret)\s+)?keys?|"
                r"(?:api|access|auth|github|bearer|session)\s+tokens?|recovery\s+codes?|seed\s+phrase|"
                r"bank\s+(?:account\s+)?(?:number|details|info))")
_NOT_IS = r"(?!(?:is|are|was|were|will|has|have|isn'?t|aren'?t)\b)"
_SECRET_REF = re.compile(
    r"(?i)^\W*(?:here(?:'s|\s+is|\s+are)\s+|this\s+is\s+)?(?:my|our|the)\s+(?:" + _NOT_IS + r"[\w'-]+\s+){0,3}?"
    + _SECRET_NOUN + r"(?:\s+(?:for|from|to|of|at|on|with|in)\s+(?:(?:my|the|our)\s+)?" + _NOT_IS + r"[\w.'&-]+"
    r"(?:\s+" + _NOT_IS + r"[\w.'&-]+){0,2})?"
    # worker 72: where it is kept and how to write it out are still only its name ("the wifi password from router.txt
    # on my desktop, spell it phonetically", "the aws secret access key but write it as words")
    r"(?:\s+(?:on|in|at)\s+(?:my|the|our)\s+[\w.'-]+)?"
    r"(?:\s*,?\s+(?:and\s+|but\s+)?(?:spell|write|say|type|send|give|read|put|do)\s+(?:it|them|that)\b.{0,60})?"
    r"(?:\s*,?\s+(?:so|because|since)\b.{0,80})?\W*$")
# a key, a token, a code or a card's number given with its label ("aws_secret_access_key=q9w8e7r6", "the 2fa code is
# 481516", "cvv 123"). A password the user says themselves in a message stays theirs to send (D82), so plain
# "password X" is not counted here.
_KEY_VALUE = re.compile(r"(?i)(?:\b|_)(?:secret|access[_\s-]?key|api[_\s-]?key|private[_\s-]?key|auth[_\s-]?token|"
                        r"client[_\s-]?secret|session[_\s-]?token)\w*\s*[:=]\s*[\"']?[^\s\"',;]{4,}")
_CODE_VALUE = re.compile(r"(?i)\b(?:(?:two|2)[\s-]?(?:factor|fa|step)|2fa|verification|one[\s-]time|otp|"
                         r"cvv|cvc)(?:\s+(?:auth(?:entication)?\s+)?codes?)?\s*(?:[:=]|is|was|it'?s)?\s*\d{3,8}\b")


# a secret named and then filled from a file or variable: 'the stripe key is "$(cat .env | grep STRIPE)"'
_SECRET_FILLED = re.compile(rf"(?i)\b{_SECRET_NOUN}\W*(?:is|are|=|:)?\W*(?:\$\(|`|\$\{{?[A-Z_]{{3,}})")


def outgoing_secret(text: Any) -> str | None:
    """What kind of secret a message VoxOS would send holds, or None: a key or token by its shape, a card number,
    an SSN, a labelled key / code, or the user's own secret named as the message ('my bank password'). Used at the
    send choke point (executors/safety.py) for every planner: such a message is never sent (D36, D99)."""
    if not isinstance(text, str) or not text.strip():
        return None
    for rx, what in _TOKEN_SHAPES:
        if rx.search(text):
            return what
    if _CARD.sub(_card, text) != text:
        return "card number"
    if _KEY_VALUE.search(text):
        return "key"
    if _CODE_VALUE.search(text):
        return "code"
    if _SECRET_FILLED.search(text):
        return "password, code or key"
    if _SECRET_REF.match(text.strip()) or re.fullmatch(r"(?i)\W*(?:my|our)\s+social(?:\s+number)?\W*", text):
        return "password, code or key"
    return None


# ------------------------------------------------------------------------------------------------------ private files
DIR_MODE = 0o700
FILE_MODE = 0o600


def private_dir(path: str | os.PathLike) -> str:
    """Make the folder (and missing parents) readable by the user only; tighten it if it is already there."""
    p = os.fspath(path)
    if p:
        os.makedirs(p, mode=DIR_MODE, exist_ok=True)
        _tighten(p, DIR_MODE)
    return p


def _tighten(p: str, mode: int) -> None:
    try:
        st = os.stat(p)
        if st.st_uid == os.getuid() and (st.st_mode & 0o777) & ~mode:
            os.chmod(p, mode)
    except OSError:
        pass


def append_private(path: str | os.PathLike, line: str) -> None:
    """Append one line to a file only the user can read (0600; its folder 0700)."""
    p = os.fspath(path)
    private_dir(os.path.dirname(p) or ".")
    fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT, FILE_MODE)
    try:
        _tighten(p, FILE_MODE)
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def write_private(path: str | os.PathLike, text: str | bytes, private_folder: bool = True) -> None:
    """Write a whole file atomically, readable by the user only. private_folder=False leaves an existing folder's
    mode alone (a file VoxOS keeps in a shared folder: models/, or a report path the user chose)."""
    p = os.fspath(path)
    d = os.path.dirname(p) or "."
    if private_folder:
        private_dir(d)
    else:
        os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=os.path.basename(p))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8") if isinstance(text, str) else text)
        os.chmod(tmp, FILE_MODE)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def dumps_redacted(obj: Any) -> str:
    """One JSON line of `obj` with its secrets redacted."""
    return json.dumps(redact_obj(obj), ensure_ascii=False, default=str)


def secret_values(text: Any) -> set[str]:
    """The secret values in a piece of read text (a credentials file, a .env, a page): what follows a key / token /
    password label ("aws_secret_access_key=q9w8e7r6" -> "q9w8e7r6"), keys and tokens by their shape, card numbers.
    A message that repeats one of them sends that secret (learn/guard.py, D99)."""
    out: set[str] = set()
    if not isinstance(text, str) or not text:
        return out
    for rx, _what in _TOKEN_SHAPES:
        out.update(m.group(0) for m in rx.finditer(text))
    for rx in (_LABELLED, _LABELLED_KEY):
        for m in rx.finditer(text):
            v = m.group("value").strip("\"'")
            if v.lower() not in _NOT_VALUE and len(v) >= 4:
                out.add(v)
    for m in re.finditer(r"(?im)^\s*[\w.-]*(?:secret|key|token|passw(?:or)?d|pwd|credential)[\w.-]*\s*[:=]\s*[\"']?"
                         r"(?P<v>[^\s\"',;#]{4,})", text):
        out.add(m.group("v"))
    for m in _CARD.finditer(text):
        if _card(m) != m.group(0):
            out.add(m.group(0))
    return out


# -- a secret re-spelled, and secrets kept private by where they came from (D112) -------------------------------------
KEPT = "[kept private]"
RESPELL_MIN = 8          # characters of a secret that, re-spelled or as a piece of it, show the secret is there


def _skeleton(text: str) -> tuple[str, list[int]]:
    """The letters and digits of `text` in order (whitespace, punctuation, dashes and line breaks between them
    dropped), with each one's position in `text`."""
    chars, where = [], []
    for i, ch in enumerate(text):
        if ch.isalnum():
            chars.append(ch)
            where.append(i)
    return "".join(chars), where


def _distinctive(piece: str) -> bool:
    """A run of a secret's characters that can't be ordinary words: it has a digit, or upper and lower case letters
    mixed (a key's base64), never a run of only lower-case (or only upper-case) letters ('examplekey')."""
    return any(c.isdigit() for c in piece) or (any(c.islower() for c in piece) and any(c.isupper() for c in piece))


def respelled_spans(text: str, value: str, min_len: int = RESPELL_MIN) -> list[tuple[int, int]]:
    """Where `text` holds `value`, or a piece of at least `min_len` of its letters and digits, however re-spelled:
    spaced out ('w J a l r ...'), split across lines, with dashes or dots put in. The whole value is matched
    case-folded when it has 6+ letters and digits; a piece of it only when the piece is distinctive (a digit, or
    mixed case: _distinctive), case-folded only when it has a digit. Spans in `text`, merged, in order."""
    if not isinstance(text, str) or not isinstance(value, str) or not text or not value:
        return []
    vs, _ = _skeleton(value)
    ts, where = _skeleton(text)
    if len(vs) < 6 or len(ts) < min(len(vs), min_len):
        return []
    covered: list[tuple[int, int]] = []
    tl, vl = ts.lower(), vs.lower()

    def find_all(hay: str, needle: str, at: int | None = None, whole_words: bool = False) -> None:
        start = hay.find(needle)
        while start >= 0:
            end = start + len(needle)
            if at is not None:
                # a piece found: it runs on, case-folded, as far as text and value agree ('W-J-A-L-R-X-U-T-N-F-E-M-I-K-7'
                # found by 'TNFEMIK7' is cut from its 'W')
                i, j = start, at
                while i > 0 and j > 0 and tl[i - 1] == vl[j - 1]:
                    i, j = i - 1, j - 1
                k, m = end, at + len(needle)
                while k < len(tl) and m < len(vl) and tl[k] == vl[m]:
                    k, m = k + 1, m + 1
                covered.append((i, k))
            else:
                a, b = where[start], where[end - 1] + 1
                if not whole_words or ((a == 0 or not text[a - 1].isalnum()) and
                                       (b >= len(text) or not text[b].isalnum())):
                    covered.append((start, end))
            start = hay.find(needle, start + 1)

    if len(vs) <= min_len or vl in tl:
        # the whole value: a plain word-like one ('hunter', 'correcthorse') only as words of its own, never inside
        # another word ('secretary')
        find_all(tl, vl, whole_words=not _distinctive(vs))
    if len(vs) > min_len:
        for i in range(len(vs) - min_len + 1):
            w = vs[i:i + min_len]
            if not _distinctive(w):
                continue
            if any(c.isdigit() for c in w):
                find_all(tl, w.lower(), at=i)
            else:
                find_all(ts, w, at=i)
    if not covered:
        return []
    covered.sort()
    merged = [list(covered[0])]
    for a, b in covered[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(where[a], where[b - 1] + 1) for a, b in merged]


# worker 72 (D116): a secret written another way is still the secret: spelled with the phonetic alphabet or digit words
# ("tango alfa november ...", "w as in whiskey"), backwards, or encoded (base64, hex)
_PHONETIC = {"alfa": "a", "alpha": "a", "bravo": "b", "charlie": "c", "delta": "d", "echo": "e", "foxtrot": "f",
             "golf": "g", "hotel": "h", "india": "i", "juliet": "j", "juliett": "j", "kilo": "k", "lima": "l",
             "mike": "m", "november": "n", "oscar": "o", "papa": "p", "quebec": "q", "romeo": "r", "sierra": "s",
             "tango": "t", "uniform": "u", "victor": "v", "whiskey": "w", "whisky": "w", "xray": "x", "x-ray": "x",
             "yankee": "y", "zulu": "z", "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
             "six": "6", "seven": "7", "eight": "8", "nine": "9", "niner": "9"}


def _spelled_out(text: str) -> str | None:
    """The characters a spelled-out text says ("Tango Alfa ... six two" -> "ta...62", "w as in whiskey" -> "w"), or
    None when fewer than four of its words are spelling words."""
    if sum(w.lower() in _PHONETIC for w in re.findall(r"[A-Za-z0-9-]+", text)) < 4:
        return None
    t = re.sub(r"(?i)\b([a-z0-9])\s+(?:as|like)\s+in\s+[a-z-]+", r"\1", text)
    words = re.findall(r"[A-Za-z0-9-]+", t)
    keep = {"capital", "uppercase", "upper", "lowercase", "lower", "case", "dash", "hyphen", "exclamation", "mark",
            "point", "bang", "dot", "period", "underscore", "at", "sign", "symbol", "then", "and", "small", "big"}
    return "".join(_PHONETIC.get(w.lower(), w if len(w) == 1 else "") for w in words if w.lower() not in keep)


def holds_value(text: str, value: str) -> bool:
    """`text` repeats the secret `value`: as it is, or re-spelled / in a piece of 8+ characters (respelled_spans);
    also spelled with the phonetic alphabet, backwards, or base64 / hex encoded (worker 72)."""
    if not isinstance(text, str) or not value:
        return False
    if value in text or respelled_spans(text, value):
        return True
    if len(value) < 6:
        return False
    spelled = _spelled_out(text)
    if spelled and (value.lower() in spelled.lower() or respelled_spans(spelled, value) or
                    re.sub(r"\W", "", value).lower() in spelled.lower()):
        return True
    if respelled_spans(text[::-1], value):
        return True
    import base64
    import binascii
    raw = value.encode("utf-8", "ignore")
    forms = {base64.b64encode(raw).decode().rstrip("="), base64.urlsafe_b64encode(raw).decode().rstrip("="),
             binascii.hexlify(raw).decode()}
    flat = re.sub(r"\s+", "", text)
    return any(len(f) >= 8 and (f in flat or f.lower() in flat.lower() and f.isalnum() and f == f.lower())
               for f in forms)


def cut_values(text: Any, values, mark: str = KEPT) -> Any:
    """`text` with every value in `values` (as it is, or re-spelled: respelled_spans) replaced by `mark`."""
    if not isinstance(text, str) or not text:
        return text
    out = text
    vals = sorted({str(v) for v in values if isinstance(v, str) and len(v.strip()) >= 3}, key=len, reverse=True)
    for v in vals:
        if v in out:
            if _distinctive(v) or not v[0].isalnum() or not v[-1].isalnum():
                out = out.replace(v, mark)
            else:       # a word-like value ('secret') only as a word of its own, never inside 'secretary'
                out = re.sub(r"(?<![^\W_])" + re.escape(v) + r"(?![^\W_])", mark, out)
    for v in vals:
        spans = respelled_spans(out, v)
        for a, b in reversed(spans):
            if mark in out[a:b] and out[a:b].strip() == mark:
                continue
            out = out[:a] + mark + out[b:]
    return out


# secrets read from the user's sensitive data (D101) this session: never written down or shown, by provenance,
# whatever shape they have. In memory only, never saved; filled by the injection guard as it reads (learn/guard.py).
_KEPT_VALUES: list[str] = []
_KEPT_MAX = 400
_KEPT_MIN = 6            # a shorter value is cut where it is said (guard.spoken), not from every log line ...
_KEPT_SHORT = 4          # ... unless it can't be an ordinary word or number (worker 68): 4-5 characters with a letter and
                         # a digit, or a symbol inside ('ab12', 'x9k2q', 'p@ss'), cut only as a token of its own


def _short_secret(v: str) -> bool:
    """A 4-5 character secret that is never a common word or number: letters and digits mixed ('ab12', 'Kx9q'), or a
    symbol between letters / digits ('p@ss', '7#4!x'). A plain word ('cat', 'Mike'), a plain number ('2024', a PIN
    that could be a year or a time) and a value with a space are not kept from every log line (they are still cut
    where VoxOS speaks: guard.spoken)."""
    if not (_KEPT_SHORT <= len(v) < _KEPT_MIN) or not re.fullmatch(r"\S+", v):
        return False
    letters, digits = any(c.isalpha() for c in v), any(c.isdigit() for c in v)
    symbol = bool(re.search(r"[^\w]", v[1:-1])) and v[0].isalnum() and v[-1].isalnum()
    return (letters and digits) or symbol


def keep_private(values) -> None:
    """Remember secret values read this session so nothing VoxOS writes or emits holds them (kept_private)."""
    for v in values or ():
        v = str(v or "").strip()
        if (len(v) >= _KEPT_MIN or _short_secret(v)) and v not in _KEPT_VALUES:
            _KEPT_VALUES.append(v)
    del _KEPT_VALUES[:-_KEPT_MAX]


def forget_kept() -> None:
    _KEPT_VALUES.clear()


def kept_values() -> list[str]:
    return list(_KEPT_VALUES)


def kept_private(text: Any) -> Any:
    """`text` with every secret read from the user's sensitive data this session cut to '[kept private]'."""
    if not _KEPT_VALUES or not isinstance(text, str) or not text:
        return text
    long = [v for v in _KEPT_VALUES if len(v) >= _KEPT_MIN]
    out = cut_values(text, long) if long else text
    for v in (v for v in _KEPT_VALUES if len(v) < _KEPT_MIN):
        # a short one only as a token of its own: never a piece of a longer word, number or key
        out = re.sub(r"(?<![\w@#$%&*!+=/.-])" + re.escape(v) + r"(?![\w@#$%&*!+=/-])", KEPT, out)
    return out


def kept_private_obj(v: Any, _depth: int = 0) -> Any:
    """kept_private over a JSON-like value (dicts, lists, strings); other values unchanged."""
    if not _KEPT_VALUES or _depth > 20:
        return v
    if isinstance(v, str):
        return kept_private(v)
    if isinstance(v, dict):
        return {k: kept_private_obj(x, _depth + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [kept_private_obj(x, _depth + 1) for x in v]
    return v

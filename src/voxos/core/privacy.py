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
    if value.lower() in _NOT_VALUE or value.startswith("[redacted"):
        return m.group(0)
    return f"{m.group('label')}{m.group('sep')}{MARK}"


def redact(text: Any) -> Any:
    """`text` with every secret in it replaced by a [redacted...] mark. Non-strings come back unchanged."""
    if not isinstance(text, str) or not text:
        return text
    out = text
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

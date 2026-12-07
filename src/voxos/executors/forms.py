"""The user's words for a form, matched to the form's own field labels.

  "the full name Jane Doe, the email jane@example.com and the company Acme"   (labels Full name, Email, Company)
      -> {"Full name": "Jane Doe", "Email": "jane@example.com", "Company": "Acme"}
  "jane@example.com in the email field and hello there in the message field"
      -> {"Email": "jane@example.com", "Message": "hello there"}

Only the labels the page has are looked for, so splitting "full name Jane Doe" into a label and a value needs no
guessing; every value is a stretch of the user's words. A field the user didn't give stays empty.
"""

from __future__ import annotations

import re

_VERB = re.compile(r"^\s*(?:(?:please|and|then|also)\s+)*(?:fill\s+(?:in|out)|put|type|enter|write|add|use|set)\s+",
                   re.I)
_HEAD = re.compile(r"^(?:\s*(?:,|;|\band\b|\bthen\b|\bfield\b|\bbox\b))+\s*", re.I)
_TAIL = re.compile(r"(?:\s*(?:,|;|\band\b|\bthe\b|\bmy\b|\bwith\b|\bin\b|\binto\b))+\s*$", re.I)
_INTO = re.compile(r"\s+(?:in|into)\s+(?:the\s+|my\s+)?$", re.I)
_FIELD = re.compile(r"^\s*(?:field|box)\b", re.I)


def _label_re(label: str) -> str:
    words = re.findall(r"[a-z0-9]+", label.lower())
    return r"(?<![\w@.])" + r"[\s-]*".join(map(re.escape, words)) + r"(?![\w@])" if words else ""


def _clean(v: str) -> str:
    v = _HEAD.sub("", v)
    v = _VERB.sub("", v)
    v = re.sub(r"^\s*(?:the|my)\s+(?=\S+@)", "", v, flags=re.I)
    v = re.sub(r"^\s*(?:is|=|:|as|of|to|should be)\s+", "", v, flags=re.I)
    v = _TAIL.sub("", v)
    return v.strip(" ,;.\"'“”")


def match_fields(text: str, labels: list[str]) -> dict[str, str]:
    """{label: value} for each form label the words give a value to."""
    t = " " + (text or "").strip().rstrip(".!? ") + " "
    found: list[tuple[int, int, str]] = []
    for lab in sorted({x for x in labels if x and x.strip()}, key=len, reverse=True):
        pat = _label_re(lab)
        for m in re.finditer(pat, t, re.I) if pat else ():
            if any(m.start() < e and s < m.end() for s, e, _ in found):
                continue                       # inside a longer label ("name" in "full name")
            found.append((m.start(), m.end(), lab))
            break
    found.sort()
    out: dict[str, str] = {}
    prev_end = 0
    for i, (s, e, lab) in enumerate(found):
        nxt = found[i + 1][0] if i + 1 < len(found) else len(t)
        before, after = t[prev_end:s], t[e:nxt]
        if _FIELD.match(after) and _INTO.search(before):
            # "jane@example.com in the email field": the value comes before "in the <label> field"
            v = _clean(_INTO.sub("", before))
            prev_end = e + _FIELD.match(after).end()
        else:
            if i + 1 < len(found) and _FIELD.match(t[found[i + 1][1]:]) and _INTO.search(after):
                after = ""                     # the next value is said before its label: nothing is left here
            v = _clean(after)
            prev_end = nxt
        if v:
            out[lab] = v
    return out

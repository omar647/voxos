"""Volume and music said the way people say them, as steps (any planner).

  "crank it all the way up"                 -> set_volume level 100
  "it's way too loud" / "I can barely hear the video"   -> a step down / up
  "turn the volume up by 10"                -> set_volume delta +10 (not "set it to 10")
  "more" / "a bit more" right after a change, "half that", "put it back to what it was"  -> from the last change
  "turn the sound back on at 60"            -> unmute, then 60
  "play music at volume thirty", "start music at volume 10, it's late"   -> play, then the level
  "put on some music and make it kinda quiet"   -> play, then a step down
  "start the music" / "put on some music"   -> play
  "skip two songs" / "skip ahead three tracks"  -> next, that many times
  "play midnight city by m83", "put on clair de lune"   -> the song in the music app, clicked by its name

The levels are the same ones the rules use for "turn it up/down" (a step of 10, "a lot" 20, "a bit" 5). Anything
else is None and the planners take it.
"""

from __future__ import annotations

import re

from voxos.core.types import Action

STEP = 10
_NUM = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
        "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "twenty five": 25, "thirty": 30,
        "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
        "a hundred": 100, "one hundred": 100, "a couple": 2, "a couple of": 2}
_N = r"(?:\d{1,3}|" + "|".join(sorted((re.escape(k) for k in _NUM), key=len, reverse=True)) + \
     r"|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[\s-](?:one|two|three|four|five|six|seven|eight|nine))"
_LEAD = re.compile(r"^(?:(?:ok(?:ay)?|so|and|then|now|please|uh|um|oh|ow|yo|hey|like|can you|could you|would you|just|"
                   r"actually)[\s,]+)+", re.I)
_TRAIL = re.compile(r"(?:[\s,]+(?:please|thanks|thank you|thx|for me|now)|,\s*(?:it's|its|i'm|im|i am)\b[^,]*)+$", re.I)

_MUSIC = r"(?:(?:the|some|my)\s+)?(?:music|tunes|songs?|a song|something|playlist)"
_PLAY = rf"(?:play|start|put\s+on|turn\s+on|resume|throw\s+on)\s+{_MUSIC}"


def _num(s: str | None) -> int | None:
    if s is None:
        return None
    s = s.lower().strip().replace("-", " ")
    if s.isdigit():
        return int(s)
    if s in _NUM:
        return _NUM[s]
    parts = s.split()
    if len(parts) == 2 and parts[0] in _NUM and parts[1] in _NUM:
        return _NUM[parts[0]] + _NUM[parts[1]]
    return None


def _clean(text: str) -> str:
    t = (text or "").strip().strip(" .!?")
    t = re.sub(r"^(?:(?:ow|oh|ugh|ah)[\s,!]+)+", "", t, flags=re.I)
    t = _LEAD.sub("", t)
    return _TRAIL.sub("", t).strip(" ,.!?")


def _vol(why: str, **args) -> Action:
    return Action("set_volume", args, why=why)


def _last_change(ctx) -> tuple[int | None, int | None, int | None] | None:
    """(before, after, delta) of the latest volume change this session, or None."""
    ch = getattr(ctx, "volumes", None) or []
    return ch[-1] if ch else None


def sound_steps(text: str, ctx=None) -> list[Action] | None:
    t = _clean(text)
    why = (text or "").strip()
    if not t:
        return None
    low = t.lower()

    # -- music, with a level said with it
    m = re.fullmatch(rf"{_PLAY}(?:\s+(?:at|on)\s+(?:a\s+)?volume(?:\s+of)?\s+(?P<a>{_N})|\s+at\s+(?P<b>{_N})\s*"
                     rf"(?:percent|%)(?:\s+volume)?)?", t, re.I)
    if m:
        level = _num(m.group("a") or m.group("b"))
        steps = [Action("media", {"action": "play"}, why=why)]
        if level is not None:
            steps.append(_vol(why, level=max(0, min(100, level))))
        return steps
    m = re.fullmatch(rf"{_PLAY}\s+(?:and\s+)?(?:like\s+)?(?:make\s+it|keep\s+it|turn\s+it)\s+(?:kinda\s+|kind\s+of\s+|pretty\s+|"
                     rf"a\s+bit\s+|a\s+little\s+|really\s+|nice\s+and\s+)?(?P<w>quiet(?:er)?|soft(?:er)?|low|loud(?:er)?|"
                     rf"down|up)", t, re.I)
    if m:
        w = m.group("w").lower()
        up = w.startswith("loud") or w == "up"
        return [Action("media", {"action": "play"}, why=why), _vol(why, delta=(2 * STEP) * (1 if up else -1))]
    if re.fullmatch(r"(?:i\s+)?(?:wanna|want\s+to|would\s+like\s+to|'?d\s+like\s+to|let'?s|let\s+me)\s+(?:hear|listen\s+to)\s+"
                    r"(?:(?:the|some|my)\s+)?(?:music|tunes|songs)(?:\s+(?:now|for\s+a\s+bit))?", t, re.I):
        # "wanna hear some tunes", "i'd like to listen to some music": playback started (no song named)
        return [Action("media", {"action": "play"}, why=why)]
    m = re.fullmatch(r"skip(?:\s+(?:ahead|forward))?\s+(?P<n>" + _N + r")\s+(?:songs?|tracks?|tunes?)(?:\s+(?:ahead|forward))?|"
                     r"(?:go\s+)?(?:ahead|forward)\s+(?P<m>" + _N + r")\s+(?:songs?|tracks?)", t, re.I)
    if m:
        n = _num(m.group("n") or m.group("m"))
        if n and 1 <= n <= 10:
            return [Action("media", {"action": "next"}, why=why) for _ in range(n)]

    if re.fullmatch(r"play\s+the\s+next\s+(?:song|track|one)", t, re.I):
        # said as "play": the next song, playing (Next alone leaves a stopped player stopped)
        return [Action("media", {"action": "next"}, why=why), Action("media", {"action": "play"}, why=why)]

    # -- the volume
    m = re.fullmatch(rf"(?:(?:in|on)\s+(?:the\s+)?(?:sound|system|audio)\s+(?:settings|preferences)\s*,?\s*)?"
                     rf"(?:set|put|change|turn|adjust|move|drag)\s+(?:the\s+)?(?:output|sound|system|audio)\s+volume"
                     rf"(?:\s+(?:slider|level))?(?:\s+(?:in|on)\s+(?:the\s+)?(?:sound|system|audio)\s+(?:settings|preferences))?"
                     rf"\s+(?:down\s+|up\s+)?(?:to|at)\s+(?P<n>{_N})(?:\s*(?:percent|%))?", t, re.I)
    if m and _num(m.group("n")) is not None:
        # "set the output volume in sound settings to 25": the Mac's volume (the slider there is the same level)
        return [_vol(why, level=max(0, min(100, _num(m.group("n")))))]
    m = re.fullmatch(r"(?:turn|crank|pump|make|get)\s+(?:it|this|that|the\s+(?:music|volume|sound|song|audio))\s+(?:up\s+|down\s+)?"
                     r"(?P<i>(?:(?:really|super|very|so|extra|mega|duper|crazy|insanely|ultra)[\s,]+)+)"
                     r"(?P<w>loud|louder|quiet|quieter|soft|softer|low)", t, re.I)
    if m:
        # "turn the music up really really loud", "make it super duper loud": a bigger step for each word (D54)
        n = len(re.findall(r"\w+", m.group("i")))
        up = m.group("w").lower().startswith("loud")
        return [_vol(why, delta=STEP * (3 if n >= 2 else 2) * (1 if up else -1))]
    m = re.fullmatch(r"(?:turn|put|bring|crank|pump|set)\s+(?:the\s+)?(?:sound|audio|volume)\s+back\s+on(?:\s+(?:at|to)\s+"
                     rf"(?P<n>{_N})(?:\s*(?:percent|%))?)?|unmute(?:\s+(?:it|the\s+sound))?(?:\s+(?:and\s+)?(?:set\s+it\s+)?"
                     rf"(?:at|to)\s+(?P<k>{_N})(?:\s*(?:percent|%))?)", t, re.I)
    if m:
        level = _num(m.group("n") or m.group("k"))
        steps = [_vol(why, muted=False)]
        if level is not None:
            steps.append(_vol(why, level=max(0, min(100, level))))
        return steps
    m = re.fullmatch(r"(?:(?:turn|put|bring|crank|pump|set)\s+(?:it|the\s+(?:volume|sound|music)|that)\s+(?:all\s+the\s+way\s+|"
                     r"right\s+)(?P<d>up|down)|(?:the\s+)?(?:volume|sound)\s+(?:all\s+the\s+way\s+|right\s+)(?P<e>up|down)|"
                     r"crank\s+it(?:\s+all\s+the\s+way)?(?:\s+up)?|(?:max(?:imum)?|full)\s+(?:the\s+)?volume|"
                     r"(?:volume|sound)\s+(?:to\s+)?(?:the\s+)?max(?:imum)?|full\s+blast)", t, re.I)
    if m:
        d = (m.group("d") or m.group("e") or "up").lower()
        return [_vol(why, level=100 if d == "up" else 0)]
    m = re.fullmatch(rf"(?:turn|put|bring|move)\s+(?:it|the\s+(?:volume|sound|music)|that)\s+(?P<d>up|down)\s+(?:by\s+)?"
                     rf"(?P<n>{_N})(?:\s*(?:percent|%|points?|notches?))?|(?P<v>raise|lower|increase|decrease|drop)\s+"
                     rf"(?:the\s+)?(?:volume|sound)\s+by\s+(?P<k>{_N})(?:\s*(?:percent|%|points?))?", t, re.I)
    if m:
        n = _num(m.group("n") or m.group("k"))
        if n is not None:
            down = (m.group("d") or "").lower() == "down" or (m.group("v") or "").lower() in ("lower", "decrease", "drop")
            return [_vol(why, delta=-n if down else n)]
    # "too loud, put it back to what it was": the level before, not a step down (see the last change below)
    back_said = re.search(r"\b(?:put|set|turn|bring|change|move|return|revert|restore|reset|take)\s+(?:it|the\s+(?:volume|sound))"
                          r"\s+back\b|\b(?:what|where|how)\s+it\s+was\b", low)
    if not back_said:
        if re.search(r"\b(?:way|much|far|so|really)\s+too\s+loud\b|\bis\s+(?:deafening|blasting)\b|\bmy\s+ears\b", low):
            return [_vol(why, delta=-2 * STEP)]
        if re.search(r"\btoo\s+loud\b|\b(?:it'?s|its|that'?s|this\s+is)\s+(?:really\s+|so\s+)?loud\b", low):
            return [_vol(why, delta=-STEP)]
        if re.search(r"\b(?:can\s+barely|can\s+hardly|can't|cannot|cant)\s+hear\b|\b(?:way|much|far)\s+too\s+(?:quiet|soft)\b", low):
            return [_vol(why, delta=2 * STEP)]
        if re.search(r"\btoo\s+(?:quiet|soft)\b|\b(?:it'?s|its)\s+(?:really\s+|so\s+)?quiet\b", low):
            return [_vol(why, delta=STEP)]

    # -- "what's my volume" / "double it": the level VoxOS just said, doubled or halved (worker 53: with no change
    # before, "double it" went to the model, which held the right arrow key)
    hist = list(getattr(ctx, "history", None) or [])
    said = re.fullmatch(r"The volume is at (\d{1,3})\.", (hist[-1].reply or "").strip()) if hist else None
    m = re.fullmatch(r"(?:(?:now|make\s+it|set\s+it\s+to|try)\s+)?(?P<f>half|halve|double|twice)\s+(?:of\s+)?(?:that|it)", low)
    if said and m:
        n = int(said.group(1))
        return [_vol(why, level=n // 2 if m.group("f").startswith("hal") else min(100, n * 2))]
    # -- from the last change: "more", "half that", "put it back to what it was"
    last = _last_change(ctx)
    if last is not None:
        before, after, delta = last
        if re.fullmatch(r"(?:(?:(?:just\s+)?(?:a\s+)?(?:little\s+|tiny\s+)?(?:bit|touch|tad|smidge|notch)|a\s+little|even|some|a\s+lot|"
                        r"way|much)\s+)?more(?:\s+than\s+that)?|"
                        r"(?:keep\s+going|again|do\s+it\s+again|further|lower|higher)", low):
            if delta is None and before is not None and after is not None and after != before:
                # "set the volume to 40", "a bit more": more sound, whichever way the set went (D67); "keep going",
                # "again", "further" go on the way it went
                delta = STEP if after > before or re.search(r"\bmore\b", low) else -STEP
            if delta and low in ("lower", "higher"):
                # "lower" is down and "higher" up, whichever way the last change went (worker 53: "set the volume to
                # 60", "lower" had turned it up)
                delta = abs(delta) * (-1 if low == "lower" else 1)
            if delta:
                if re.match(r"(?:just\s+)?(?:a\s+)?(?:little\s+|tiny\s+)?(?:bit|touch|tad|smidge|notch)\b|a\s+little\b", low):
                    delta = max(1, abs(delta) // 2) * (1 if delta > 0 else -1)
                elif re.match(r"(?:a\s+lot|way|much)\b", low):
                    delta *= 2
                return [_vol(why, delta=delta)]
        m = re.fullmatch(r"(?:(?:now|make\s+it|set\s+it\s+to|try)\s+)?(?P<f>half|double|twice)\s+(?:of\s+)?(?:that|it)", low)
        if m and after is not None:
            level = after // 2 if m.group("f") == "half" else min(100, after * 2)
            return [_vol(why, level=level)]
        hist = list(getattr(ctx, "history", None) or [])
        if after is not None and hist and "set_volume" in (hist[-1].tools or []) and re.fullmatch(
                r"(?:so\s+)?(?:what(?:'s|\s+is|s)\s+(?:it|the\s+volume)\s+(?:at|set\s+to|on)|how\s+loud\s+is\s+it|where(?:'s|\s+is)\s+it|"
                r"what\s+(?:level|volume)\s+is\s+it(?:\s+(?:at|on))?)(?:\s+(?:now|right\s+now))?\s*\??", low):
            # "volume at thirty-three" / "what's it at now?": the level it was just set to
            return [Action("done", {"summary": f"The volume is at {after}."}, why=why)]
        if before is not None and re.search(r"\b(?:put|set|turn|bring|change|move|return|revert|restore|reset|take)\s+"
                                            r"(?:it|the\s+(?:volume|sound))\s+back\b(?:\s+(?:to\s+)?(?:what|where|how)"
                                            r"\s+it\s+was(?:\s+before)?)?|\bback\s+to\s+(?:what|where|how)\s+it\s+was\b|\bundo\s+that\b|"
                                            r"\b(?:return|revert|restore|reset)\s+(?:it|the\s+(?:volume|sound))\s+to\s+(?:what|where|how)\s+"
                                            r"it\s+was\b|\b(?:where|what)\s+it\s+was\s+before\b",
                                            low) and not re.search(r"\b(?:tab|page|note|file|app|mode|wi-?fi|bluetooth)\b",
                                                                   low):
            return [_vol(why, level=before)]
    return None


def song_steps(text: str, installed=None, last_app: str | None = None) -> list[Action] | None:
    """'play midnight city by m83', 'put on clair de lune (in the music app / on spotify)': open the music app and
    click the song by its name. Generic words ("play music", "play the next song", "play it") are None."""
    t = _clean(text)
    m = re.fullmatch(r"(?:play|put\s+on|throw\s+on|queue\s+up)\s+(?:the\s+song\s+)?(?P<song>[a-z0-9'][\w' .&-]*?)"
                     r"(?:\s+by\s+(?P<artist>[\w' .&-]+?))?(?:\s+(?:in|on|using|with)\s+(?:the\s+)?(?P<app>music|apple\s+music|"
                     r"spotify|itunes)(?:\s+app)?)?", t, re.I)
    if not m:
        # "put midnight city on": the song's name between "put" and "on" (not a setting or a thing switched on)
        m = re.fullmatch(r"(?:put|throw|stick)\s+(?P<song>[a-z0-9'][\w' .&-]*?)(?:\s+by\s+(?P<artist>[\w' .&-]+?))?\s+on"
                         r"(?:\s+(?:in|on|using|with)\s+(?:the\s+)?(?P<app>music|apple\s+music|spotify|itunes)(?:\s+app)?)?(?P<there>)",
                         t, re.I)
        if not m or re.search(r"\b(?:it|that|this|them|those|wi-?fi|bluetooth|dark|light|lights|mode|night|shift|focus|disturb|"
                              r"airplane|caps|hold|speaker|speakers|mute|silent|repeat|shuffle|timer|alarm|reminder|kettle|tv|"
                              r"fan|heat|heating|ac|coffee|list|notes?|calendar|hotspot|screen|captions|subtitles|volume|sound|"
                              r"record|recording|headphones|airpods|sunscreen|coat|jacket|shoes|clothes|glasses|hat|"
                              r"mask|kettle|oven|stove|water|pot|status|away|busy|vpn|location|notifications?|"
                              r"a|an|my|your|the|some|me|him|her|us)\b", m.group("song"), re.I):
            return None
    song = m.group("song").strip()
    there = re.search(r"\s+(?:on|in|with)\s+(?:it|there|that|this|that\s+app|this\s+app)$", song, re.I)
    if there:
        song = song[:there.start()]     # "open spotify" / "play midnight city on it": in that app
    if re.search(r"\band\b|\bthen\b|,", song, re.I) or re.match(r"(?:the\s+|some\s+|my\s+)?(?:music|songs?|tunes)\b", song, re.I):
        return None                      # "play music and skip two songs": more than a song's name
    if re.match(r"(?:some|a\s+bit\s+of|a\s+little)\s+\w", song, re.I) and not m.group("artist"):
        # "put on some jazz (on spotify)": a kind of music, not a song called "some jazz"; VoxOS can't pick music by
        # its kind, so the music app plays what it has (D72)
        app = "Spotify" if (m.group("app") or "").lower() == "spotify" else "Music"
        if installed and app not in installed:
            return None
        why = (text or "").strip()
        return [Action("open_app", {"name": app}, why=why), Action("wait", {"seconds": 1.0}, why="let it open"),
                Action("media", {"action": "play"}, why=why)]
    named = re.fullmatch(r"(?:the\s+)?(?P<a>spotify|apple\s+music|itunes)(?:\s+app)?", song, re.I)
    if named and not m.group("artist") and not m.group("app"):
        # "play spotify": that app opened and playing (it looked for a song called Spotify in Music)
        app = "Spotify" if named.group("a").lower() == "spotify" else "Music"
        if installed and app not in installed:
            return None
        why = (text or "").strip()
        return [Action("open_app", {"name": app}, why=why), Action("wait", {"seconds": 1.0}, why="let it open"),
                Action("media", {"action": "play"}, why=why)]
    if re.fullmatch(r"(?:(?:the|some|my|a|any|that|this)\s+)?(?:music|tunes|songs?|track|something|anything|it|that|this|"
                    r"playlist|album|radio|(?:next|previous|last|other|first|same)\s+(?:one|song|track)|"
                    r"(?:a|the)\s+(?:video|game|movie|show)|video|game|movie|again|more)(?:\s+again)?", song, re.I) or \
            re.search(r"\b(?:youtube|netflix|video|game|podcast|volume|louder|quieter|again)\b", song, re.I) or \
            len(song) < 3:
        return None
    app = (m.group("app") or "").lower()
    app = "Spotify" if app == "spotify" else "Music"
    if there and last_app in ("Spotify", "Music"):
        app = last_app
    if installed and app not in installed:
        return None
    why = (text or "").strip()
    return [Action("open_app", {"name": app}, why=why), Action("wait", {"seconds": 1.0}, why="let it open"),
            Action("click_text", {"target": song, "app": app}, why=why)]

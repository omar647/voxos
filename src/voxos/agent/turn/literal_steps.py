"""Requests the agent turns into steps itself, exactly as said, with no planner: "open the second result", "go back to
the github tab", "empty the trash", everyday shortcuts, a file name with spaces, a closed tab reopened, a spelled
name fixed ... (Agent._literal and the readers it tries in order)."""

from __future__ import annotations

import json
import os
import re
import shlex
from voxos.agent.browser import browser_steps
from voxos.agent.compose import (app_form_steps, email_steps, form_steps, reply_steps, submit_steps,
                                 web_form_steps)
from voxos.agent.literal import (app_read_steps, click_steps, clipboard_steps, field_steps, literal_steps,
                                 newest_mail_steps, page_read_steps, play_on_site_steps, say_aloud_steps,
                                 system_fact_steps, tab_list_steps)
from voxos.agent.rules import Escalate
from voxos.agent.settings import settings_steps
from voxos.agent.sound import song_steps, sound_steps
from voxos.agent.terminal import known_folder, terminal_steps
from voxos.agent.turn.common import _BROWSERS, _declines, is_cancel_phrase
from voxos.agent.turn.options import _PICK_MANY, _PICK_N, _pick_many, option_names, pick_option
from voxos.core.types import Action


_IN_THAT_TERMINAL = re.compile(r"^(?:(?:now|ok(?:ay)?|and|then|please|can you)[\s,]+)*(?:run|type|enter|do)\s+(?P<cmd>.+?)"
                               r"\s+(?:in|into|inside)\s+(?:that|this|the same|the open|the current|the)\s+"
                               r"(?:terminal|shell)(?:\s+window)?[.!]*$", re.I)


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


_EMPTY_TRASH = re.compile(r"^(?:(?:please|can you|could you|now|and|then|just|go ahead and)[\s,]+)*(?:empty|clear(?:\s+out)?)\s+"
                          r"(?:the\s+|my\s+)?trash(?:\s+(?:can|bin))?(?:\s+(?:please|now|right\s+now|for\s+me|completely|all\s+the\s+way))*[.!]*$",
                          re.I)


# "format the usb drive", "erase my external disk": the policy never erases a disk (diskutil erase*, mkfs, dd onto a
# device), so it's said why instead of a guess (live, the rules opened drive.com)
_ERASE_DISK = re.compile(r"^(?:(?:please|can you|could you|now|and|then|just|go ahead and)[\s,]+)*"
                         r"(?:format|re-?format|erase|wipe|zero\s+out|partition|initiali[sz]e)\s+(?:the|my|this|that|a|an)?\s*"
                         r"(?:[\w-]+\s+){0,2}(?:disk|drive|usb(?:\s+stick)?|thumb\s*drive|flash\s*drive|ssd|hard\s*drive|"
                         r"sd\s+card|memory\s+card|volume|partition)s?\b", re.I)


_SPACED_FILE = re.compile(r"^(?:open|show\s+me|view|pull\s+up)\s+(?:the\s+file\s+)?[\"'“]?(?P<p>[^\"'“”]+?\.[a-z0-9]{2,5})[\"'”]?"
                          r"(?:\s+(?:in|on|from)\s+(?:my\s+|the\s+)?(?P<d>desktop|documents|downloads|home)(?:\s+folder)?)?$",
                          re.I)


_REOPEN_CLOSED = re.compile(r"^(?:re-?open|bring\s+back|restore|open\s+(?:back\s+)?(?:up\s+)?(?:again\s+)?)\s+(?:the\s+|that\s+)?"
                            r"(?:last\s+)?(?:closed\s+)?(?:tab|window)(?:\s+(?:that\s+)?(?:i|you)\s+(?:just\s+)?closed)?"
                            r"(?:\s+again)?$|^(?:re-?open|bring\s+back)\s+(?:the\s+)?last\s+closed\s+(?:tab|window)$", re.I)


_REOPEN_IT = re.compile(r"^(?:re-?open|bring\s+back|open|bring\s+up)\s+(?:it|that(?:\s+one)?|the\s+last\s+one|the\s+one\s+i\s+closed)"
                        r"(?:\s+(?:again|back))?$|^(?:re-?open|bring\s+back)\s+(?:it|that)$", re.I)


# "make a new folder called old stuff", no place said: where Finder is, when it was just sent to a folder
_MKDIR_HERE = re.compile(r"^(?:(?:and|then|now|so)[\s,]+)*(?P<x>(?:make|create|add)\s+(?:a\s+)?(?:new\s+)?(?:empty\s+)?folder\s+"
                         r"(?:called|named)\s+[\w.' -]+?)\s*(?:here|there|in\s+(?:it|here|there))?\s*[.!]*$", re.I)


class LiteralStepsMixin:
    """Mixed into Agent (agent/loop.py); see the module docstring."""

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
        nav = (drafted or browser_steps(text, self.context) or self._compose_steps(text) or form_steps(text) or
               web_form_steps(text, self._page_labels, self._page_buttons, self._chat_page, self._contacts) or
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

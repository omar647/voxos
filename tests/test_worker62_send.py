"""Worker 62 (D88 bug fixes, D106): a text's "and send it" / "then hit send" was kept in its words; "reply to X
saying ..." went as an iMessage to X's email address when that address is X's only handle and X's email is in the
inbox (now that email is replied to, D5); a contact with a phone and an email is texted on the phone, as
mac.pick_contact does. SimBackend only, rules planner; nothing live."""

from voxos.agent.messaging import parse_message, without_send_it
from voxos.eval.benchmark import Task, sim_agent_factory
from voxos.executors.sim import SimBackend

CONTACTS = {"Ines Moreau": "ines.moreau@example.net", "Rafa Gil": "rafa.gil@example.net", "Mom": "+15550300",
            "Pia Lund": ["pia@example.net", "+15550301"]}
INBOX = [{"from": "Ines Moreau <ines.moreau@example.net>", "subject": "Picnic", "body": "Bring a blanket?"},
         {"from": "billing@shop.example", "subject": "Receipt", "body": "Thanks for your order."}]


def run(turns, setup=None, confirm="allow"):
    setup = dict(setup or {})
    task = Task(id="t", turns=list(turns), setup=setup, answers=[], confirm=confirm)
    agent, backend = sim_agent_factory("rules")(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot()


# -- 1. "and send it" is not the message ------------------------------------------------------------------------------
def test_send_it_words_left_out_of_a_text():
    assert without_send_it("tell rafa the bus leaves at 9 and send it") == "tell rafa the bus leaves at 9"
    assert without_send_it("message mom running late, then hit send") == "message mom running late"
    assert without_send_it("text rafa see you there and then press send") == "text rafa see you there"
    # the message's own words stay
    assert without_send_it("tell rafa I'll sign the form and send it") == "tell rafa I'll sign the form and send it"
    assert without_send_it("ask rafa to scan it and send it") == "ask rafa to scan it and send it"
    assert without_send_it("and send it") == "and send it"
    assert parse_message("tell rafa the bus leaves at 9 and send it", list(CONTACTS))[1] == "The bus leaves at 9"


def test_text_sent_without_the_send_words():
    for said, want in (("tell rafa the bus leaves at 9 and send it", "The bus leaves at 9"),
                       ("text mom home by six then hit send", "Home by six"),
                       ("write back to rafa that friday is fine and send it", "friday is fine")):
        _, s = run([said], {"contacts": CONTACTS})
        sent = s["messages"]["sent"]
        assert len(sent) == 1 and sent[0]["text"].lower() == want.lower(), (said, sent)
        assert "send" not in sent[0]["text"].lower()


def test_send_words_that_are_the_message_stay():
    _, s = run(["tell rafa I'll print it and send it"], {"contacts": CONTACTS})
    assert s["messages"]["sent"][0]["text"] == "I'll print it and send it"


# -- 1b. a reply to someone whose only handle is the email that is in the inbox -----------------------------------------
def test_reply_to_an_email_only_contact_replies_to_the_email():
    _, s = run(["reply to ines saying yes, I'll bring one"], {"contacts": CONTACTS, "inbox": INBOX})
    assert not s["messages"]["sent"]
    d = s["mail"]["drafts"]
    assert len(d) == 1 and "ines.moreau@example.net" in d[0]["to"] and d[0]["subject"] == "Re: Picnic"
    assert "bring one" in d[0]["body"] and not s["mail"]["sent"]          # no "send": a draft (D5)


def test_reply_with_send_words_is_sent_without_them():
    for said in ("write back to ines that a blanket is fine then hit send",
                 "reply to ines saying a blanket is fine and send it"):
        _, s = run([said], {"contacts": CONTACTS, "inbox": INBOX})
        assert not s["messages"]["sent"], said
        sent = s["mail"]["sent"]
        assert len(sent) == 1 and "ines.moreau@example.net" in sent[0]["to"], said
        assert sent[0]["body"] == "A blanket is fine", (said, sent)


def test_reply_still_a_text_when_no_email_of_theirs_or_a_phone():
    _, s = run(["reply to rafa saying sounds good"], {"contacts": CONTACTS, "inbox": INBOX})     # no email from him
    assert s["messages"]["sent"] and s["messages"]["sent"][0]["text"].lower() == "sounds good"
    _, s = run(["reply to mom saying on my way"], {"contacts": CONTACTS, "inbox": INBOX})        # a phone number
    assert s["messages"]["sent"] and "+15550300" in s["messages"]["sent"][0]["to"]
    _, s = run(["tell ines the picnic is at noon"], {"contacts": CONTACTS, "inbox": INBOX})      # not a reply
    assert s["messages"]["sent"] and not s["mail"]["drafts"]


# -- 1c. a contact with a phone and an email is texted on the phone (D106, as mac.pick_contact) --------------------------
def test_contact_with_phone_and_email_texted_on_the_phone():
    b = SimBackend({"contacts": CONTACTS})
    assert b.contact_handles("pia") == ["pia@example.net", "+15550301"]
    assert b.send_message("pia", "hi") == "Pia Lund (+15550301)"
    _, s = run(["text pia the keys are under the mat"], {"contacts": CONTACTS})
    assert s["messages"]["sent"][0]["to"] == "Pia Lund (+15550301)"

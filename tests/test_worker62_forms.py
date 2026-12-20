"""Worker 62 (D88 bug fix): a form's Name took "lena and my address is" when the email was announced with words
that aren't a field's label; "my email address is X" put "address is X" in Email. SimBackend only; nothing live."""

from voxos.eval.benchmark import Task, sim_agent_factory
from voxos.executors.forms import match_fields


def run(turns, setup=None, confirm="allow"):
    setup = dict(setup or {})
    task = Task(id="t", turns=list(turns), setup=setup, answers=[], confirm=confirm)
    agent, backend = sim_agent_factory("rules")(task)
    results = [agent.handle(t) for t in turns]
    return results, backend.snapshot()


# -- 4. a form's name ends where the next value is announced ------------------------------------------------------------
def test_name_value_ends_before_the_announced_email():
    got = match_fields("my name is lena and my address is lena@post.example", ["Name", "Email"])
    assert got == {"Name": "lena", "Email": "lena@post.example"}
    got = match_fields("sign me up, name lena park, contact lena@post.example", ["Full name", "Email address"])
    assert got == {"Full name": "lena park", "Email address": "lena@post.example"}
    got = match_fields("I'm Lena Park and my email address is lena@post.example", ["Name", "Email"])
    assert got == {"Name": "Lena Park", "Email": "lena@post.example"}


def test_newsletter_form_gets_the_name_and_email_said():
    setup = {"web_forms": {"letters.example/join": {"fields": ["Name", "Email"], "submit": "Subscribe"}}}
    _, s = run(["open letters.example/join and subscribe me, my name is lena and my address is lena@post.example"],
               setup)
    sub = s["forms"]["submitted"]
    assert sub and sub[0]["values"] == {"Name": "lena", "Email": "lena@post.example"}

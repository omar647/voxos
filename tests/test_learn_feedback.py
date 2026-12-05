import pytest

from voxos.learn.feedback import (STRONG_FAIL, STRONG_OK, WEAK_FAIL, WEAK_OK, Turn, is_feedback_only, judge,
                                  label_session)


def T(u, ts, *actions, ok=True):
    return Turn(u, ts, [{"tool": t, "args": a} for t, a in actions], ok)


OPEN_SPOTIFY = T("open spotify", 0, ("open_app", {"name": "Spotify"}))


@pytest.mark.parametrize("nxt,label", [
    (None, WEAK_OK),
    (T("no the other one", 3), STRONG_FAIL),
    (T("stop", 1), STRONG_FAIL),
    (T("wrong app", 5), STRONG_FAIL),
    (T("never mind", 2), STRONG_FAIL),
    (T("no", 60), WEAK_OK),                      # too late to be about this turn... and not a rephrase
    (T("quit spotify", 4, ("quit_app", {"name": "Spotify"})), WEAK_FAIL),
    (T("quit safari", 4, ("quit_app", {"name": "Safari"})), WEAK_OK),
    (T("open up spotify please", 6), WEAK_FAIL),  # rephrase
    (T("open spotify again", 6), WEAK_OK),        # deliberate repeat
    (T("thanks", 2), STRONG_OK),
    (T("perfect now play some jazz", 3), STRONG_OK),
    (T("search for h100 prices", 30), WEAK_OK),
])
def test_judge(nxt, label):
    assert judge(OPEN_SPOTIFY, nxt).label == label


def test_execution_failure_beats_everything():
    v = judge(T("open spotify", 0, ok=False), T("thanks", 1))
    assert v.label == STRONG_FAIL and v.weight == 0 and not v.ok


def test_volume_reversal_and_play_pause_undo():
    up = T("turn it up", 0, ("set_volume", {"delta": 10}))
    assert judge(up, T("turn it down", 3, ("set_volume", {"delta": -10}))).label == WEAK_FAIL
    play = T("play music", 0, ("media", {"action": "play"}))
    assert judge(play, T("pause", 2, ("media", {"action": "pause"}))).label == WEAK_FAIL


def test_label_session_weights():
    turns = [OPEN_SPOTIFY, T("open up spotify", 5), T("thanks", 8), T("open notes", 30)]
    vs = label_session(turns)
    assert [v.label for v in vs] == [WEAK_FAIL, STRONG_OK, WEAK_OK, WEAK_OK]
    assert [v.weight for v in vs] == [0.0, 1.0, 0.5, 0.5]


@pytest.mark.parametrize("u,fb", [("thanks", True), ("no", True), ("nope wrong", True),
                                  ("no open safari instead and search for cats", False), ("open notes", False)])
def test_feedback_only(u, fb):
    assert is_feedback_only(u) is fb


def test_labelled_session_log(tmp_path):
    import datetime as dt
    import json

    from voxos.agent.session_log import SessionLog
    from voxos.core.types import Action, Plan, StepResult, Transcript, TurnResult
    from voxos.learn.feedback import LabelledSessionLog

    def tr(text, *tools, ok=True):
        steps = [StepResult(Action(t, a), ok) for t, a in tools]
        return TurnResult(Transcript(text), None, [Plan([s.action for s in steps], "rules", text)], steps,
                          success=ok, total_ms=1.0)

    clock = [0.0]
    log = LabelledSessionLog(SessionLog(tmp_path, today=lambda: dt.date(2026, 12, 4)), clock=lambda: clock[0])
    log(tr("open spotify", ("open_app", {"name": "Spotify"})))
    clock[0] = 2
    log(tr("no", ok=True))                                   # reaction: judges the previous turn, not logged
    clock[0] = 30
    log(tr("open notes", ("open_app", {"name": "Notes"})))
    log.flush()
    rows = [json.loads(l) for l in (tmp_path / "2026-12-04.jsonl").read_text().splitlines()]
    assert [r["utterance"] for r in rows] == ["open spotify", "open notes"]
    assert rows[0]["success"] is False and rows[0]["feedback"]["label"] == "fail"
    assert rows[1]["success"] is True and rows[1]["feedback"]["weight"] == 0.5

"""How hard the bot is to get past: [verdict] strictness."""

from types import SimpleNamespace

import pytest

from reviewer_bot import decide
from reviewer_bot.bot import Bot
from reviewer_bot.config import ConfigError, VerdictConfig


def F(**kw):
    return {"file": "a.ts", "line": 3, "severity": "important", "summary": "Refund posts twice", **kw}


def test_advisory_and_waived_findings_dont_block():
    out = {"findings": [F(advisory=True), F(file="b.ts", waived="the thread was resolved")]}
    assert decide.decide(out, [], False).event == decide.APPROVE
    assert decide.decide({"findings": [F()]}, [], False).event == decide.REQUEST_CHANGES


def test_a_waived_previous_finding_no_longer_blocks():
    previous = [F(waived='the author answered "by design"'), F(file="b.ts")]
    out = {"findings": [], "previous_findings": [{"id": 0, "resolved": False}, {"id": 1, "resolved": False}]}
    v = decide.decide(out, previous, False)
    assert v.event == decide.REQUEST_CHANGES and len(v.blocking) == 1 and "b.ts" in v.blocking[0]


def test_should_fix_comments_are_labelled():
    v = decide.Verdict(decide.APPROVE, [])
    out = {"findings": [F(advisory=True)], "summary": "s", "tests": {}}
    p = decide.build_payload(sha="abc", output=out, verdict=v, commentable={"a.ts": {3}}, previous=[], signature="")
    assert p["comments"][0]["body"].startswith("**Should fix (doesn't block):**")


def test_waived_previous_shows_why_in_since_last_review():
    previous = [F(waived="the thread was resolved")]
    out = {"findings": [], "previous_findings": [{"id": 0, "resolved": False}], "summary": "", "tests": {}}
    v = decide.decide(out, previous, False)
    p = decide.build_payload(sha="abc", output=out, verdict=v, commentable={}, previous=previous, signature="")
    assert "💬" in p["body"] and "not blocking: the thread was resolved" in p["body"] and p["event"] == "APPROVE"


def _bot(strictness="balanced", threads=(), team=False):
    notes = []
    return SimpleNamespace(
        cfg=SimpleNamespace(
            verdict=VerdictConfig(strictness=strictness),
            learning=SimpleNamespace(enabled=team, team_memory=team),
        ),
        db=SimpleNamespace(open_findings=lambda _id: [], set_outcomes=lambda _o: None),
        gh=SimpleNamespace(review_threads=lambda _url: list(threads), login=lambda: "bot"),
        r=SimpleNamespace(note=notes.append),
        notes=notes,
    )


def _thread(f, *replies, resolved=False):
    comments = [{"body": f"**Blocking:** {f['summary']}", "author": "bot"}]
    comments += [{"body": b, "author": "dev"} for b in replies]
    return {"path": f["file"], "isResolved": resolved, "comments": comments}


def test_re_review_doesnt_add_blockers_on_untouched_files():
    out = {"findings": [F(), F(file="b.ts"), F(file="c.ts", advisory=True)]}
    assert Bot.soften_re_review(_bot(), out, ["a.ts"]) == 1
    assert "waived" not in out["findings"][0] and out["findings"][1]["waived"].startswith("on code not changed")


def test_strict_keeps_moving_the_goalposts():
    out = {"findings": [F(file="b.ts")]}
    assert Bot.soften_re_review(_bot("strict"), out, ["a.ts"]) == 0
    assert Bot.soften_re_review(_bot(), out, None) == 0  # no file hashes: can't tell


@pytest.mark.parametrize(
    ("thread", "why"),
    [
        (lambda f: _thread(f, "This is intended, the job retries it"), "the author answered"),
        (lambda f: _thread(f, resolved=True), "the thread was resolved"),
    ],
)
def test_answered_or_resolved_blockers_are_waived(thread, why):
    f = F()
    bot = _bot(threads=[thread(f)])
    assert Bot.learn_pushback(bot, {"id": 1, "repo": "o/r"}, "https://github.com/o/r/pull/1", [f]) == 1
    assert f["waived"].startswith(why)


def test_unanswered_blockers_keep_blocking_and_strict_ignores_answers():
    f, g = F(), F(file="b.ts", summary="Other")
    threads = [_thread(f, "fixed, thanks? no wait"), _thread(g, "by design", resolved=True)]
    assert Bot.learn_pushback(_bot(threads=threads), {"id": 1, "repo": "o/r"}, "u", [f]) == 0
    assert "waived" not in f
    assert Bot.learn_pushback(_bot("strict", threads=threads), {"id": 1, "repo": "o/r"}, "u", [g]) == 0


def test_strictness_is_validated(tmp_path):
    from reviewer_bot import config

    p = tmp_path / "c.toml"
    p.write_text('[verdict]\nstrictness = "chill"\n')
    with pytest.raises(ConfigError, match="strictness"):
        config.load(p)

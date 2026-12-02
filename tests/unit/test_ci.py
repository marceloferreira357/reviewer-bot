from reviewer_bot.ci import summarize
from reviewer_bot.decide import decode_state, encode_state


def run(name, status="completed", conclusion="success", id=1):
    return {"name": name, "status": status, "conclusion": conclusion, "id": id}


def test_all_green_passes():
    r = summarize([run("build"), run("lint")], [{"context": "ci/circleci: test", "state": "success"}])
    assert r.state == "passed" and r.total == 3 and r.as_tests()["status"] == "passed"


def test_any_failure_is_final_even_while_others_run():
    r = summarize([run("build", conclusion="failure"), run("e2e", status="in_progress", conclusion=None)], [])
    assert r.state == "failed" and r.failed == ["build"]
    t = r.as_tests()
    assert t["status"] == "failed" and t["suites"][0]["kind"] == "ci" and t["suites"][0]["specs"] == ["build"]


def test_running_checks_are_pending():
    r = summarize([run("build"), run("e2e", status="queued", conclusion=None)], [])
    assert r.state == "pending" and r.pending == ["e2e"] and r.as_tests()["status"] == "not_run"


def test_statuses_count_and_errors_fail():
    assert summarize([], [{"context": "jenkins", "state": "error"}]).state == "failed"
    assert summarize([], [{"context": "jenkins", "state": "pending"}]).state == "pending"


def test_reruns_keep_the_newest_and_ignored_checks_dont_count():
    r = summarize(
        [run("build", conclusion="failure", id=1), run("build", id=2), run("CodeRabbit", conclusion="failure")],
        [],
        ignore=["coderabbit*"],
    )
    assert r.state == "passed" and r.total == 1


def test_no_checks_at_all():
    assert summarize([], []).state == "none"
    assert summarize([run("CodeRabbit")], [], ignore=["*rabbit*"]).state == "none"


def test_state_round_trips_and_survives_html_comment_breakers():
    state = {"sha": "abc", "diff": "d", "verdict": "APPROVE", "findings": [{"summary": "a -- b --> c"}]}
    body = "review text\n\n" + encode_state(state)
    assert "-->" not in body.split("<!-- reviewer-bot-state:")[1][:-4]  # nothing closes the comment early
    assert decode_state(body) == state
    assert decode_state("no state here") is None

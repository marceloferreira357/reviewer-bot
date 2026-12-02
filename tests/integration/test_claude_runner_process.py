"""claude_runner against a real child process speaking stream-json."""

import json

import pytest

from integration.world import FAKES, review_output
from reviewer_bot import claude_runner
from reviewer_bot.config import ClaudeConfig

URL = "https://github.com/acme/app/pull/1"
PROMPT = f'You are reviewing GitHub pull request {URL}\n   - skill="code-review" args="high {URL}"\n'


@pytest.fixture
def state(tmp_path, monkeypatch):
    path = tmp_path / "claude.json"
    monkeypatch.setenv("FAKE_CLAUDE_STATE", str(path))

    def set_(*responses):
        path.write_text(json.dumps({"responses": {URL: list(responses)}, "calls": []}))

    return set_


def cfg(**kw):
    return ClaudeConfig(bin=str(FAKES / "fake_claude.py"), **kw)


def test_streams_activity_and_returns_structured_output(state, tmp_path):
    state({"output": review_output(), "cost": 0.42})
    seen = []
    res = claude_runner.run(cfg(), PROMPT, tmp_path, on_activity=seen.append)
    assert res.output["skills_run"] == ["code-review"]
    assert res.cost_usd == 0.42 and res.session_id == "sess-1"
    kinds = [a.kind for a in seen]
    assert kinds[:3] == ["skill", "task", "sub"] and "tool" in kinds
    bash = next(a.text for a in seen if a.kind == "tool")
    assert str(tmp_path) not in bash and "npx jest a.test.ts" in bash  # worktree path stripped


def test_crash_without_result_is_an_error(state, tmp_path):
    state({"no_result": True})
    with pytest.raises(claude_runner.ClaudeError, match="without a result"):
        claude_runner.run(cfg(), PROMPT, tmp_path)


def test_error_result_is_an_error(state, tmp_path):
    state({"is_error": True, "result": "budget exceeded"})
    with pytest.raises(claude_runner.ClaudeError, match="budget exceeded"):
        claude_runner.run(cfg(), PROMPT, tmp_path)


def test_timeout_kills_the_session(state, tmp_path):
    state({"output": review_output(), "sleep": 30})
    with pytest.raises(claude_runner.ClaudeError, match="timed out"):
        claude_runner.run(cfg(timeout_minutes=0.03), PROMPT, tmp_path)


def test_kill_all_stops_running_sessions(state, tmp_path):
    import threading
    import time

    state({"output": review_output(), "sleep": 30})

    def review():
        with pytest.raises(claude_runner.ClaudeError):
            claude_runner.run(cfg(), PROMPT, tmp_path)

    t = threading.Thread(target=review)
    t.start()
    for _ in range(100):
        if claude_runner._ACTIVE:
            break
        time.sleep(0.05)
    assert claude_runner.kill_all() == 1
    t.join(10)
    assert not t.is_alive()

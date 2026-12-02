"""CI instead of local tests, the test-mode toggle, and running as a Claude Code
routine (fresh machine, REST-only GitHub, next/submit protocol)."""

import json
import shutil
from pathlib import Path

from integration.world import review_output
from reviewer_bot import cli
from reviewer_bot.db import DB

BUG = {"file": "a.ts", "line": 1, "severity": "important", "summary": "a is wrong", "source": "code-review"}
WITH_TEST_AGENT = """
[[skills]]
name = "code-review"
args = "{effort} {target}"
required = true

[[skills]]
name = "review-agents:run-tests"
args = "{plan_file}"
only_with_test_plan = true
required = true
"""


def once(world, *flags):
    return cli.main(["--config", str(world.config_path), *flags, "once"])


def db(world):
    return DB(world.data / "reviewer-bot.sqlite3")


def set_ci(world, sha, *runs, statuses=()):
    def upd(st):
        st.setdefault("ci", {})[sha] = {
            "check_runs": [{"id": i, **r} for i, r in enumerate(runs)],
            "statuses": list(statuses),
        }

    world._edit(world.gh_state, upd)


def prompt_of(call):
    return call["argv"][call["argv"].index("-p") + 1]


# ------------------------------------------------------------------- CI mode
def test_ci_mode_waits_for_running_ci_then_posts_without_another_claude_run(world):
    world.write_config(WITH_TEST_AGENT)
    sha = world.open_pr(7)
    set_ci(world, sha, {"name": "build", "status": "in_progress", "conclusion": None})
    world.respond(7, {"output": review_output(skills=("code-review",))})

    once(world, "--tests", "ci")
    assert 'skill="review-agents:run-tests"' not in prompt_of(world.claude_calls()[0])  # nothing runs locally
    assert db(world).get(world.url(7))["status"] == "awaiting_ci"
    assert world.posted() == []

    once(world, "--tests", "ci")  # CI still running: wait (free)
    assert world.posted() == [] and len(world.claude_calls()) == 1

    set_ci(world, sha, {"name": "build", "status": "completed", "conclusion": "success"})
    once(world, "--tests", "ci")
    [post] = world.posted()
    assert post["payload"]["event"] == "APPROVE" and "CI: all 1 checks passed" in post["payload"]["body"]
    assert len(world.claude_calls()) == 1  # concluded from the stored result
    assert db(world).get(world.url(7))["status"] == "approved"


def test_ci_failure_requests_changes(world):
    sha = world.open_pr(7)
    set_ci(
        world,
        sha,
        {"name": "unit", "status": "completed", "conclusion": "failure"},
        statuses=[{"context": "lint", "state": "success"}],
    )
    world.respond(7, {"output": review_output()})
    once(world, "--tests", "ci")
    p = world.posted()[0]["payload"]
    assert p["event"] == "REQUEST_CHANGES" and "ci tests fail" in p["body"] and "unit" in p["body"]


def test_ci_that_never_finishes_posts_after_the_wait(world):
    world.config_path.write_text(world.config_path.read_text() + "\n[tests]\nci_wait_minutes = 0\n")
    sha = world.open_pr(7)
    set_ci(world, sha, {"name": "e2e", "status": "queued", "conclusion": None})
    world.respond(7, {"output": review_output()})
    once(world, "--tests", "ci")
    once(world, "--tests", "ci")
    [post] = world.posted()
    assert "posted without it" in post["payload"]["body"] and post["payload"]["event"] == "APPROVE"


def test_tests_off_runs_nothing_and_says_so(world):
    world.write_config(WITH_TEST_AGENT)
    world.open_pr(7)
    world.respond(7, {"output": review_output(skills=("code-review",))})
    once(world, "--tests", "off")
    prompt = prompt_of(world.claude_calls()[0])
    assert 'skill="review-agents:run-tests"' not in prompt and "tests are off" in prompt
    assert world.posted()[0]["payload"]["event"] == "APPROVE"


# ------------------------------------------------------- fresh machine / state
def test_a_fresh_machine_picks_up_the_bots_earlier_review_from_github(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output([BUG])})
    once(world)
    assert len(world.claude_calls()) == 1

    shutil.rmtree(world.data)  # a new laptop, or a routine's fresh VM
    once(world)
    assert len(world.claude_calls()) == 1  # no second review of the same code
    row = db(world).get(world.url(7))
    assert row["status"] == "changes_requested" and row["last_reviewed_sha"]

    world.push(7, "export const a = 5;\n")  # and it still re-reviews new code, with history
    world.respond(7, {"output": review_output(previous=[{"id": 0, "resolved": True}])})
    once(world)
    assert "a is wrong" in prompt_of(world.claude_calls()[1])
    assert world.posted()[-1]["payload"]["event"] == "APPROVE"


# ------------------------------------------------------------ REST-only proxy
def test_works_behind_a_routine_proxy_with_rest_only(world):
    world._edit(world.gh_state, lambda st: st.update(proxy=True))
    sha = world.open_pr(7, source="direct")
    world.open_pr(8, "8\n", source="rerequested")
    set_ci(world, sha, {"name": "build", "status": "completed", "conclusion": "success"})
    world.respond(7, {"output": review_output()})
    world.respond(8, {"output": review_output()})
    assert once(world, "--tests", "ci") == 0
    assert {c["url"] for c in world.claude_calls()} == {world.url(7), world.url(8)}  # incl. the re-request
    assert len(world.posted()) == 2


# ------------------------------------------------------------- routine protocol
def test_routine_next_and_submit(world, capsys):
    plugins_dir = world.tmp / "plugins"
    shutil.copytree(
        __import__("reviewer_bot.config", fromlist=["x"]).PROJECT_ROOT / "plugins" / "review-agents",
        plugins_dir / "review-agents",
    )
    world.write_config(f'\n[plugins]\npaths = ["{plugins_dir.as_posix()}"]\n')
    world.open_pr(7, files={"src/a.ts": "export const a = 2;\n"})
    base = ["--config", str(world.config_path), "--tests", "ci"]

    assert cli.main([*base, "routine", "next"]) == 0
    task = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    prompt = Path(task["prompt_file"]).read_text()
    assert "ROUTINE MODE" in prompt and "review-agents:engineering:" in prompt and "SKILL.md" in prompt
    tdir = world.data / "routine" / task["task"]
    meta = json.loads((tdir / "task.json").read_text())
    assert (world.data / "worktrees").exists() and meta["worktree"]

    (tdir / "result.json").write_text(json.dumps({"skills_run": "nope"}))  # a bad result is refused
    try:
        cli.main([*base, "routine", "submit", task["task"]])
    except ValueError as e:
        assert "skills_run" in str(e)
    assert world.posted() == []

    world.open_pr(7, files={"src/a.ts": "export const a = 2;\n"})  # (rebuilt: submit cleaned up)
    assert cli.main([*base, "routine", "next"]) == 0
    task = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    out = review_output([BUG], skills=("code-review", "review-agents:engineering"))
    result_file = json.loads((world.data / "routine" / task["task"] / "task.json").read_text())["result_file"]
    Path(result_file).write_text(json.dumps(out))
    assert cli.main([*base, "routine", "submit", task["task"]]) == 0
    assert world.posted()[0]["payload"]["event"] == "REQUEST_CHANGES"
    assert not (world.data / "routine" / task["task"]).exists()  # task and worktree cleaned up
    assert not any((world.data / "worktrees").glob("*pr7"))

    assert cli.main([*base, "routine", "next"]) == 0  # nothing left to do
    assert "NOTHING TO REVIEW" in capsys.readouterr().out


def test_local_mode_falls_back_to_ci_for_repos_not_set_up_here(world):
    """A repo with no clone of yours (or one without installed deps) uses its CI."""
    world.write_config(WITH_TEST_AGENT)
    sha = world.open_pr(7)
    set_ci(world, sha, {"name": "build", "status": "completed", "conclusion": "failure"})
    world.respond(7, {"output": review_output(skills=("code-review",))})
    import shutil as _sh

    _sh.rmtree(world.clone)  # you never cloned this repo
    once(world)  # default mode: local
    prompt = prompt_of(world.claude_calls()[0])
    assert 'skill="review-agents:run-tests"' not in prompt
    post = world.posted()[0]["payload"]
    assert post["event"] == "REQUEST_CHANGES" and "ci tests fail" in post["body"]


def test_local_mode_runs_tests_where_the_repo_is_set_up(world):
    world.write_config(WITH_TEST_AGENT)
    world.open_pr(7)
    world.respond(7, {"output": review_output(skills=("code-review", "review-agents:run-tests"))})
    once(world)  # the world's clone has node_modules
    assert 'skill="review-agents:run-tests"' in prompt_of(world.claude_calls()[0])

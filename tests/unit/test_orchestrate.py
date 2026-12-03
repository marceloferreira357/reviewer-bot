"""Python as the orchestrator: sessions, parsing, merging, verification, follow-up."""

import json
import threading
from pathlib import Path

import pytest

from reviewer_bot import orchestrate as o
from reviewer_bot.claude_runner import ClaudeError, Session
from reviewer_bot.config import ClaudeConfig


def fence(value) -> str:
    return "Here you go.\n\n```json\n" + json.dumps(value) + "\n```"


F = lambda **kw: {"file": "a.ts", "line": 10, "severity": "nit", "summary": "x", "failure_scenario": "y", **kw}


# ------------------------------------------------------------ parsing
def test_parse_result_reads_the_last_fenced_json():
    text = 'Skill "x" completed (forked execution).\n\nResult:\n```json\n[1]\n```\nthen\n```json\n[{"a": 1}]\n```'
    assert o.parse_result(text) == [{"a": 1}]


def test_parse_result_none_and_garbage():
    assert o.parse_result('Skill "x" completed (forked execution).\n\nResult:\n(none)') == []
    assert o.parse_result("I could not finish.") is None
    assert o.parse_result("") is None


def test_normalize_cleans_paths_lines_and_severity(tmp_path):
    raw = [
        F(file=f"{tmp_path}/src/a.ts", line="12", severity="critical"),
        F(file="./b.ts", line=None),
        {"file": "", "summary": "no file"},
        "junk",
    ]
    got = o.normalize(raw, "review-agents:specialists", tmp_path)
    assert [(f["file"], f["line"], f["severity"]) for f in got] == [("src/a.ts", 12, "nit"), ("b.ts", None, "nit")]
    assert got[0]["source"] == "review-agents:specialists"


def test_merge_keeps_the_most_severe_copy_of_one_problem():
    a = F(severity="nit", summary="The refund total ignores the currency of the invoice", source="specialists")
    b = F(severity="important", line=12, summary="Refund total ignores invoice currency entirely", source="code-review")
    c = F(file="b.ts", summary="Unrelated thing in another file")
    got = o.merge([a, b, c])
    assert len(got) == 2
    assert got[0]["severity"] == "important" and got[0]["source"] == "code-review"
    assert {f["file"] for f in got} == {"a.ts", "b.ts"}


def test_far_apart_lines_are_different_problems():
    a = F(line=10, summary="refund currency ignored here")
    b = F(line=200, summary="refund currency ignored here")
    assert len(o.merge([a, b])) == 2


def test_summary_is_written_in_python():
    s = o.summary([F(severity="important"), F(), F()], {"status": "passed"})
    assert s == "1 issue to fix before merging (2 smaller suggestions). Tests: passed."
    assert o.summary([], {"status": "not_run"}) == "No blocking issues found. Tests: not run."


# ------------------------------------------------------------ skill files
def _plugin(root: Path, name="review-agents", skill="specialists", model="sonnet") -> Path:
    d = root / name
    (d / ".claude-plugin").mkdir(parents=True)
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}))
    s = d / "skills" / skill
    s.mkdir(parents=True)
    s.joinpath("SKILL.md").write_text(f"---\nname: {skill}\ncontext: fork\nmodel: {model}\n---\n\n# Do the thing\n")
    return d


def test_resolve_finds_plugin_skills_and_leaves_builtins(tmp_path):
    d = _plugin(tmp_path)
    got = o.resolve([("code-review", "high t"), ("review-agents:specialists", "t"), ("nope:x", "t")], [d])
    assert [(a.name, a.skill_file is not None, a.model) for a in got] == [
        ("code-review", False, ""),
        ("review-agents:specialists", True, "sonnet"),
        ("nope:x", False, ""),
    ]
    assert got[1].body == "# Do the thing"


# ------------------------------------------------------------ the review
class FakeSessions:
    """Answers each session by what its prompt is: launcher, agent, verifier, follow-up."""

    def __init__(self, agents: dict[str, str], verdicts=None, followup=None):
        self.agents, self.verdicts, self.followup = agents, verdicts, followup
        self.calls: list[dict] = []
        self.lock = threading.Lock()

    def __call__(
        self, cfg, prompt, cwd, *, schema=None, model="", effort="", agent="", on_activity=None, lean=False, **_
    ):
        with self.lock:
            self.calls.append(
                {"prompt": prompt, "model": model, "effort": effort, "agent": agent, "schema": schema, "lean": lean}
            )
        final = {"total_cost_usd": 0.1, "session_id": f"s-{agent or 'launcher'}", "modelUsage": {}}
        if agent == "verifier":
            return Session({**final, "structured_output": self.verdicts}, {}, 1.0)
        if agent == "follow-up":
            return Session({**final, "structured_output": self.followup}, {}, 1.0)
        if agent:
            return Session({**final, "result": self.agents.get(agent, "")}, {}, 1.0)
        launched = {n: f'Skill "{n}" completed (forked execution).\n\nResult:\n{t}' for n, t in self.agents.items()}
        return Session({**final, "result": "done"}, launched, 1.0)


def job(**kw):
    base = dict(
        url="https://github.com/o/r/pull/1",
        title="t",
        author="a",
        base_ref="main",
        sha="abc",
        calls=[("code-review", "high origin/main...HEAD"), ("review-agents:specialists", "context=c t")],
    )
    return o.Job(**{**base, **kw})


def orchestrator(tmp_path, fake):
    return o.Orchestrator(ClaudeConfig(), tmp_path, [_plugin(tmp_path / "p")], session_runner=fake)


def test_python_runs_each_agent_and_merges_without_an_orchestrator_session(tmp_path):
    fake = FakeSessions(
        {
            "code-review": fence([F(severity="important", summary="Off by one in the refund loop")]),
            "review-agents:specialists": fence([F(file="b.ts", summary="[docs] stale README row")]),
        }
    )
    res = orchestrator(tmp_path, fake).run(job(no_tests_reason="docs only", strictness="strict"))
    out = res.output
    assert out["skills_run"] == ["code-review", "review-agents:specialists"]
    assert [f["source"] for f in out["findings"]] == ["code-review", "review-agents:specialists"]
    assert out["tests"] == {"status": "not_run", "details": "docs only", "suites": [], "planned": False}
    assert res.cost_usd == pytest.approx(0.2)  # one launcher + one agent; no orchestrator, no verifier
    agent_call = next(c for c in fake.calls if c["agent"] == "review-agents:specialists")
    assert agent_call["model"] == "sonnet" and agent_call["schema"] is None
    assert "# Do the thing" in agent_call["prompt"] and "Your args: context=c t" in agent_call["prompt"]
    launcher = next(c for c in fake.calls if not c["agent"])
    assert 'skill="code-review" args="high origin/main...HEAD"' in launcher["prompt"]
    assert res.session_id == "s-launcher"


def test_unparseable_agent_counts_as_not_run(tmp_path):
    fake = FakeSessions({"code-review": "I ran out of time", "review-agents:specialists": "(none)"})
    out = orchestrator(tmp_path, fake).run(job(no_tests_reason="x")).output
    assert out["skills_run"] == ["review-agents:specialists"]


def test_only_untrusted_important_findings_are_verified(tmp_path):
    fake = FakeSessions(
        {
            "code-review": fence([F(severity="important", summary="Trusted correctness bug")]),
            "review-agents:specialists": fence(
                [
                    F(file="x.ts", severity="important", summary="Specialist claim one is real"),
                    F(file="y.ts", severity="important", summary="Specialist claim two is wrong"),
                    F(file="z.ts", severity="important", summary="Specialist claim three is minor"),
                ]
            ),
        },
        verdicts={
            "verdicts": [
                {"id": 0, "verdict": "confirmed"},
                {"id": 1, "verdict": "reject"},
                {"id": 2, "verdict": "downgrade"},
            ]
        },
    )
    out = orchestrator(tmp_path, fake).run(job(no_tests_reason="x", strictness="strict")).output
    got = {f["file"]: f["severity"] for f in out["findings"]}
    assert got == {"a.ts": "important", "x.ts": "important", "z.ts": "nit"}
    verify = next(c for c in fake.calls if c["agent"] == "verifier")
    assert "Trusted correctness bug" not in verify["prompt"] and verify["effort"] == "medium"


def test_no_verifier_session_when_nothing_needs_it(tmp_path):
    fake = FakeSessions({"code-review": fence([]), "review-agents:specialists": fence([F()])})
    orchestrator(tmp_path, fake).run(job(no_tests_reason="x"))
    assert not any(c["agent"] == "verifier" for c in fake.calls)


def test_verifier_failure_is_an_error_not_a_silent_pass(tmp_path):
    fake = FakeSessions({"code-review": fence([]), "review-agents:specialists": fence([F(severity="important")])})
    with pytest.raises(ClaudeError):
        orchestrator(tmp_path, fake).run(job(no_tests_reason="x"))


def test_test_runner_json_becomes_the_tests_result(tmp_path):
    tests = {"status": "passed", "details": "ok", "suites": [{"kind": "unit", "status": "passed", "details": "ok"}]}
    fake = FakeSessions({"code-review": fence([]), "review-agents:run-tests": fence(tests)})
    p = tmp_path / "p"
    d = _plugin(p, skill="run-tests")
    out = (
        o.Orchestrator(ClaudeConfig(), tmp_path, [d], session_runner=fake)
        .run(job(calls=[("code-review", "t"), ("review-agents:run-tests", "plan.json")]))
        .output
    )
    assert out["tests"]["status"] == "passed" and out["tests"]["suites"][0]["kind"] == "unit"


def test_missing_test_runner_result_is_not_run(tmp_path):
    fake = FakeSessions({"code-review": fence([])})
    out = orchestrator(tmp_path, fake).run(job(calls=[("code-review", "t")])).output
    assert out["tests"]["status"] == "not_run"


def test_re_review_follow_up_and_no_duplicate_of_previous(tmp_path):
    previous = [F(severity="important", summary="Refund total ignores invoice currency")]
    fake = FakeSessions(
        {
            "code-review": fence([F(severity="important", summary="Refund total still ignores the invoice currency")]),
            "review-agents:specialists": fence([F(file="new.ts", summary="New nit")]),
        },
        followup={"previous_findings": [{"id": 0, "resolved": False, "note": "still there"}]},
    )
    out = orchestrator(tmp_path, fake).run(job(prev_sha="old", previous=previous, no_tests_reason="x")).output
    assert out["previous_findings"] == [{"id": 0, "resolved": False, "note": "still there"}]
    assert [f["file"] for f in out["findings"]] == ["new.ts"]
    follow = next(c for c in fake.calls if c["agent"] == "follow-up")
    assert follow["model"] == "sonnet" and "git diff old HEAD" in follow["prompt"]


def test_none_on_the_first_line_then_prose_is_no_findings():
    assert o.parse_result("(none)\n\nI found no broken callers outside the diff.\n\n- **`x`:** fine") == []


def test_cost_is_recorded_per_agent(tmp_path):
    fake = FakeSessions({"code-review": fence([]), "review-agents:specialists": fence([])})
    res = orchestrator(tmp_path, fake).run(job(no_tests_reason="x"))
    assert res.agents == {"specialists": 0.1, "code-review": 0.1}


def test_verifier_is_told_rules_need_no_incident(tmp_path):
    assert "a rule needs no incident to count" in o.BARS["strict"]["rules"]


def test_balanced_weighs_every_blocker_and_edge_cases_dont_block(tmp_path):
    fake = FakeSessions(
        {
            "code-review": fence([F(severity="important", summary="Refund posts twice on the normal path")]),
            "review-agents:specialists": fence(
                [F(file="x.ts", severity="important", summary="Two signups racing under the lock skip the ledger")]
            ),
        },
        verdicts={"verdicts": [{"id": 0, "verdict": "confirmed"}, {"id": 1, "verdict": "should_fix"}]},
    )
    out = orchestrator(tmp_path, fake).run(job(no_tests_reason="x")).output
    verify = next(c for c in fake.calls if c["agent"] == "verifier")
    assert "Refund posts twice" in verify["prompt"]  # code-review isn't exempt any more
    assert "likely to happen in normal use" in verify["prompt"]
    by_file = {f["file"]: f for f in out["findings"]}
    assert not by_file["a.ts"].get("advisory") and by_file["x.ts"]["advisory"] is True
    assert out["summary"].startswith("1 issue to fix before merging (1 worth fixing that doesn't block)")


def test_lenient_bar_names_only_serious_harm(tmp_path):
    fake = FakeSessions(
        {"code-review": fence([F(severity="important")]), "review-agents:specialists": fence([])},
        verdicts={"verdicts": [{"id": 0, "verdict": "should_fix"}]},
    )
    out = orchestrator(tmp_path, fake).run(job(no_tests_reason="x", strictness="lenient")).output
    verify = next(c for c in fake.calls if c["agent"] == "verifier")
    assert "security hole, lost or corrupted data" in verify["prompt"]
    assert out["summary"].startswith("No blocking issues found (1 worth fixing that doesn't block)")


def test_strict_ignores_should_fix(tmp_path):
    fake = FakeSessions(
        {"code-review": fence([]), "review-agents:specialists": fence([F(severity="important")])},
        verdicts={"verdicts": [{"id": 0, "verdict": "should_fix"}]},
    )
    out = orchestrator(tmp_path, fake).run(job(no_tests_reason="x", strictness="strict")).output
    assert not out["findings"][0].get("advisory")


def test_overall_test_status_is_decided_from_the_suites():
    t = {
        "status": "failed",
        "suites": [
            {"kind": "unit", "status": "passed"},
            {"kind": "integration", "status": "failed", "failures_caused_by_pr": False},
        ],
    }
    got = o.overall_tests(t)
    assert got["status"] == "passed" and got["note"] == "integration failed for reasons outside this PR"
    assert (
        o.summary([], got)
        == "No blocking issues found. Tests: passed (integration failed for reasons outside this PR)."
    )
    t["suites"][1]["failures_caused_by_pr"] = True
    assert o.overall_tests(t)["status"] == "failed"
    assert o.overall_tests({"status": "x", "suites": [{"kind": "e2e", "status": "not_run"}]})["status"] == "not_run"


def test_only_the_code_review_launcher_loads_project_settings(tmp_path):
    fake = FakeSessions(
        {"code-review": fence([]), "review-agents:specialists": fence([F(severity="important")])},
        verdicts={"verdicts": [{"id": 0, "verdict": "confirmed"}]},
    )
    orchestrator(tmp_path, fake).run(job(no_tests_reason="x"))
    lean = {c["agent"] or "launcher": c["lean"] for c in fake.calls}
    assert lean == {"launcher": False, "review-agents:specialists": True, "verifier": True}
    assert next(c for c in fake.calls if c["agent"] == "verifier")["model"] == "sonnet"

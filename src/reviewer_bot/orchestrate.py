"""Python as the orchestrator: every agent is its own `claude -p` session,
started in parallel by Python. No Claude session reads and rewrites the
agents' results, so nobody pays to merge them.

- Plugin agents (a SKILL.md we can read) run as their own session, on the
  model their frontmatter names (`model: sonnet`), with the SKILL.md as the prompt.
- Built-in skills (code-review) can only be started through the Skill tool, so
  one thin launcher session starts them and replies "done". It runs on
  [claude] model, because a forked built-in skill inherits its parent's model.
- Python parses each agent's fenced JSON, de-duplicates, and writes the summary.
- Only important findings from agents that don't verify their own work go to a
  verifier session (`verify_model`). Most reviews have none, so it never runs.
- On a re-review, a small `followup_model` session checks which previous
  findings the new commits fixed.

Agents must end with one fenced JSON array of findings, `(none)`, or (the test
runner) one JSON object of test results. That's already the contract of every
agent in plugins/review-agents and of Claude Code's code-review."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import claude_runner
from .claude_runner import SEVERITIES, Activity, ClaudeError, ClaudeResult, Session, agent_result_summary
from .config import ClaudeConfig

RANK = {s: i for i, s in enumerate(SEVERITIES)}  # important < pre_existing < nit


@dataclass
class Agent:
    name: str  # as configured: "code-review", "review-agents:specialists"
    args: str
    skill_file: Path | None = None  # None: a built-in skill, started through the Skill tool
    model: str = ""
    effort: str = ""
    body: str = ""

    @property
    def short(self) -> str:
        return self.name.split(":")[-1]


@dataclass
class Job:
    """Everything a review needs, decided in Python before any session starts."""

    url: str
    title: str
    author: str
    base_ref: str
    sha: str
    calls: list[tuple[str, str]]  # (skill name, rendered args)
    notes: str = ""  # repo instructions, voice, prompt_extra
    prev_sha: str | None = None
    previous: list[dict] = field(default_factory=list)
    no_tests_reason: str = ""
    strictness: str = "balanced"  # [verdict] strictness: what it takes to block


# ------------------------------------------------------------ skill files
def _frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    _, head, body = text.split("---", 2)
    meta = {}
    for line in head.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, body.strip()


def _plugin_name(d: Path) -> str:
    try:
        return json.loads((d / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")).get("name") or d.name
    except (OSError, ValueError):
        return d.name


def resolve(calls: list[tuple[str, str]], plugin_dirs: list[Path]) -> list[Agent]:
    """Find each plugin skill's SKILL.md; anything else is a built-in skill."""
    by_plugin = {_plugin_name(d): d for d in plugin_dirs}
    out = []
    for name, args in calls:
        agent = Agent(name, args)
        if ":" in name:
            plugin, skill = name.split(":", 1)
            f = by_plugin.get(plugin, Path("/nonexistent")) / "skills" / skill / "SKILL.md"
            if f.is_file():
                meta, body = _frontmatter(f.read_text(encoding="utf-8"))
                agent.skill_file, agent.body = f, body
                agent.model, agent.effort = meta.get("model", ""), meta.get("effort", "")
        out.append(agent)
    return out


# ------------------------------------------------------------ prompts
HEADER = """\
You are the `{agent}` agent in a review of GitHub pull request {url}
Title: {title} · author: {author} · base branch: {base_ref} · head commit: {sha}
Your working directory is a checkout of that head commit; origin/{base_ref} is fetched.
Do NOT post anything to GitHub, push, commit, or edit tracked files.
The repo's conventions are in CLAUDE.md files and .claude/rules/ (if any): they are not loaded for you,
so read the parts that matter for this diff (grep them) rather than whole files.
"""

AGENT = (
    HEADER
    + """{notes}
Follow these instructions exactly. Your args: {args}

<instructions>
{body}
</instructions>
"""
)

LAUNCHER = """\
Review GitHub pull request {url}
Your working directory is a checkout of its head commit; origin/{base_ref} is fetched.
Do NOT post anything to GitHub, push, commit, or edit tracked files.

Launch each of these with the Skill tool, with exactly these arguments, ALL IN ONE MESSAGE:
{skills}
Don't review anything yourself. When they have all returned, reply with only: done
If one of them ran here instead of as a separate agent, end with its findings as one fenced JSON
array of {{"file", "line", "severity" (important|pre_existing|nit), "summary", "failure_scenario"}}.
"""

VERIFY = (
    HEADER
    + """
Other review agents reported these findings as important. Check each one against the code in this
checkout, reading only what you need. Return a verdict per id:
- confirmed: {confirmed}
- should_fix: {should_fix}
- downgrade: real, but minor: no concrete harm (it becomes a nit).
- reject: wrong, already handled, or not caused by this PR.
{rules}
{findings}
"""
)

# What it takes to block a PR, per [verdict] strictness. Only `confirmed` blocks.
BARS = {
    "strict": {
        "confirmed": "the code really does this and it causes the stated harm.",
        "should_fix": "not used at this strictness; pick confirmed or downgrade.",
        "rules": "A finding that says the code breaks a stated team rule or convention is confirmed whenever\n"
        "the code really does what the finding says: a rule needs no incident to count.\n",
    },
    "balanced": {
        "confirmed": "real, AND likely to happen in normal use (a common input, the usual flow, realistic\n"
        "  data or traffic), AND the harm is real: wrong or lost data, money wrong, a crash, a broken page\n"
        "  or flow, a security hole. This blocks the merge, so be sure.",
        "should_fix": "real and worth fixing, but it needs an unusual sequence of events (two requests\n"
        "  racing, a retry after a partial failure, a config that is normally set, a rare input), or it is\n"
        "  hardening rather than a bug in the normal path. It is posted as a comment and doesn't block.",
        "rules": "A finding that says the code breaks a stated team rule or convention is confirmed when the\n"
        "code really does what the finding says.\n"
        "When unsure between confirmed and should_fix, pick should_fix: people still read it.\n",
    },
    "lenient": {
        "confirmed": "real, likely to happen, AND one of: a security hole, lost or corrupted data, money\n"
        "  calculated or charged wrongly, or the main flow of the feature broken for users. This blocks\n"
        "  the merge, so be sure.",
        "should_fix": "real and worth fixing, but not one of those, or only in an unusual case. It is\n"
        "  posted as a comment and doesn't block.",
        "rules": "When unsure between confirmed and should_fix, pick should_fix: people still read it.\n",
    },
}

VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "verdict": {"type": "string", "enum": ["confirmed", "should_fix", "downgrade", "reject"]},
                    "reason": {"type": "string"},
                },
                "required": ["id", "verdict"],
            },
        }
    },
    "required": ["verdicts"],
}

FOLLOWUP = (
    HEADER
    + """
This is a re-review. We reviewed commit {prev_sha} and the author has pushed since
(`git diff {prev_sha} HEAD`; if that commit is gone after a force-push, read the current code).
For each of our previous findings, decide whether the current code fixes it.

{findings}
"""
)

FOLLOWUP_SCHEMA = {
    "type": "object",
    "properties": {"previous_findings": claude_runner.REVIEW_SCHEMA["properties"]["previous_findings"]},
    "required": ["previous_findings"],
}


def _listing(findings: list[dict]) -> str:
    return "\n".join(
        f"[{i}] ({f['severity']}, from {f.get('source', '?')}) {f['file']}:{f.get('line') or '?'}\n"
        f"    {f['summary']}\n    Scenario: {f.get('failure_scenario', '')}"
        for i, f in enumerate(findings)
    )


# ------------------------------------------------------------ parsing
_FENCE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.S)


def parse_result(text: str) -> list | dict | None:
    """An agent's last fenced JSON value; [] for `(none)`; None if there's
    nothing usable (the agent then counts as not having run)."""
    body = text.split("Result:", 1)[-1].strip() if "completed (forked execution)" in text else text.strip()
    for block in reversed(_FENCE.findall(body)):
        try:
            return json.loads(block)
        except ValueError:
            continue
    low = body.lower()
    if (
        re.search(r"^\s*\(none\)\s*$", low, re.M)
        or "(none)" in low[-300:]
        or low.strip(" .") in ("none", "no findings")
    ):
        return []
    for pattern in (r"(\[\s*\{.*\}\s*\])\s*$", r"(\{.*\})\s*$"):
        m = re.search(pattern, body, re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except ValueError:
                pass
    return None


def normalize(raw: list, source: str, cwd: Path | None = None) -> list[dict]:
    out = []
    for f in raw:
        if not isinstance(f, dict) or not f.get("file") or not f.get("summary"):
            continue
        path = str(f["file"])
        if cwd is not None:
            for root in (str(cwd), str(Path(cwd).resolve())):
                path = path.replace(root + "/", "")
        path = path.removeprefix("./")
        try:
            line = int(f["line"]) if f.get("line") not in (None, "") else None
        except (TypeError, ValueError):
            line = None
        sev = f.get("severity") if f.get("severity") in RANK else "nit"
        out.append(
            {
                "file": path,
                "line": line,
                "severity": sev,
                "summary": str(f["summary"]).strip(),
                "failure_scenario": str(f.get("failure_scenario", "")).strip(),
                "source": source,
            }
        )
    return out


_WORD = re.compile(r"[a-z0-9_]{4,}")


def _words(f: dict) -> set[str]:
    return set(_WORD.findall(f["summary"].lower()))


def same_problem(a: dict, b: dict) -> bool:
    """Two agents describing one problem: same file, nearby lines, overlapping words."""
    if a["file"] != b["file"]:
        return False
    if a.get("line") and b.get("line") and abs(a["line"] - b["line"]) > 6:
        return False
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.3


def merge(findings: list[dict]) -> list[dict]:
    """Keep one copy per problem, the most severe, most important first."""
    kept: list[dict] = []
    for f in sorted(findings, key=lambda f: RANK[f["severity"]]):
        if not any(same_problem(f, k) for k in kept):
            kept.append(f)
    return kept


def overall_tests(tests: dict) -> dict:
    """The overall status, decided in Python from the suites: only a failure
    the PR caused is "failed"; one that isn't the PR's (a missing CLI, a test
    already red on the base branch) is reported, not blamed."""
    suites = tests.get("suites") or []
    if not suites:
        return tests
    caused = [x for x in suites if x.get("status") == "failed" and x.get("failures_caused_by_pr", True)]
    not_ours = [x for x in suites if x.get("status") == "failed" and x.get("failures_caused_by_pr") is False]
    if caused:
        status = "failed"
    elif any(x.get("status") in ("passed", "failed") for x in suites):
        status = "passed"
    else:
        status = "not_run"
    out = {**tests, "status": status, "failures_caused_by_pr": bool(caused)}
    if not_ours and not caused:
        out["note"] = f"{', '.join(x.get('kind', '?') for x in not_ours)} failed for reasons outside this PR"
    return out


def blocks_not(f: dict) -> bool:
    """An important finding that is posted but doesn't block: judged an edge
    case ("should fix"), or waived because the author answered it."""
    return bool(f.get("advisory") or f.get("waived"))


def summary(findings: list[dict], tests: dict) -> str:
    n = {s: sum(1 for f in findings if f["severity"] == s and not blocks_not(f)) for s in SEVERITIES}
    should = sum(1 for f in findings if f["severity"] == "important" and blocks_not(f))
    if n["important"]:
        head = f"{n['important']} issue{'s' if n['important'] != 1 else ''} to fix before merging"
    else:
        head = "No blocking issues found"
    rest = [
        f"{should} worth fixing that {'don' if should != 1 else 'doesn'}'t block" if should else "",
        f"{n['nit']} smaller suggestion{'s' if n['nit'] != 1 else ''}" if n["nit"] else "",
        f"{n['pre_existing']} pre-existing issue{'s' if n['pre_existing'] != 1 else ''} nearby"
        if n["pre_existing"]
        else "",
    ]
    rest = [r for r in rest if r]
    status = tests.get("status", "not_run").replace("_", " ")
    note = f" ({tests['note']})" if tests.get("note") else ""
    return f"{head}{' (' + ', '.join(rest) + ')' if rest else ''}. Tests: {status}{note}."


# ------------------------------------------------------------ the review
class Orchestrator:
    def __init__(
        self,
        cfg: ClaudeConfig,
        cwd: Path,
        plugin_dirs: list[Path],
        on_activity: Callable[[Activity], None] | None = None,
        session_runner=claude_runner.run_session,
    ):
        self.cfg, self.cwd, self.plugin_dirs = cfg, cwd, plugin_dirs
        self.on_activity = on_activity or (lambda a: None)
        self.session = session_runner
        self.sessions: list[Session] = []
        self.agent_costs: dict[str, float] = {}

    def _run(self, prompt: str, **kw) -> Session:
        s = self.session(self.cfg, prompt, self.cwd, on_activity=self.on_activity, **kw)
        self.sessions.append(s)
        return s

    # Each returns {agent name: raw result text}.
    def _agent(self, job: Job, a: Agent) -> dict[str, str]:
        self.on_activity(Activity("skill", f"{a.name} · {a.model or 'default model'}", a.name))
        prompt = AGENT.format(
            agent=a.short, notes=f"\nNotes:\n{job.notes}\n" if job.notes else "", args=a.args, body=a.body, **_hdr(job)
        )
        s = self._run(prompt, schema=None, model=a.model, effort=a.effort, agent=a.name, lean=True)
        self.agent_costs[a.short] = round(s.cost, 4)
        text = str(s.final.get("result") or "")
        self.on_activity(Activity("done", f"{agent_result_summary(text)} · ${s.cost:.2f}", a.name))
        return {a.name: text}

    def _launcher(self, job: Job, agents: list[Agent]) -> dict[str, str]:
        lines = "\n".join(f'   - skill="{a.name}" args="{a.args}"' for a in agents)
        s = self._run(LAUNCHER.format(url=job.url, base_ref=job.base_ref, skills=lines), schema=None)
        self.agent_costs[" + ".join(a.short for a in agents)] = round(s.cost, 4)
        out = {}
        for a in agents:
            text = s.skill_results.get(a.name, "")
            # A skill that runs inline (not forked) only says "Launching skill";
            # its findings are in the launcher's own reply.
            if not text or "Launching skill" in text[:200]:
                text = str(s.final.get("result") or "")
            out[a.name] = text
        return out

    def run(self, job: Job) -> ClaudeResult:
        started = time.monotonic()
        agents = resolve(job.calls, self.plugin_dirs)
        builtins = [a for a in agents if a.skill_file is None]
        plugin = [a for a in agents if a.skill_file is not None]

        tasks: list[Callable[[], dict[str, str]]] = [lambda a=a: self._agent(job, a) for a in plugin]
        if builtins:
            tasks.append(lambda: self._launcher(job, builtins))
        raw: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=max(1, len(tasks))) as pool:
            for result in pool.map(lambda t: t(), tasks):
                raw.update(result)

        ran: list[str] = []
        findings: list[dict] = []
        tests: dict | None = None
        for a in agents:
            parsed = parse_result(raw.get(a.name, ""))
            if parsed is None:
                continue
            ran.append(a.name)
            if isinstance(parsed, dict) and "status" in parsed:
                tests = overall_tests({"suites": [], "details": "", **parsed})
            elif isinstance(parsed, dict):
                findings += normalize(parsed.get("findings", []), a.name, self.cwd)
            else:
                findings += normalize(parsed, a.name, self.cwd)

        findings = merge(findings)
        if job.previous:
            # Re-reported old problems are tracked through previous_findings, not
            # twice; dropped before the verifier so it doesn't pay to weigh them.
            findings = [f for f in findings if not any(same_problem(f, p) for p in job.previous)]
        findings = self._verify(job, findings)
        previous_findings = self._followup(job)

        if job.no_tests_reason:
            tests = {"status": "not_run", "details": job.no_tests_reason, "suites": [], "planned": False}
        elif tests is None:
            tests = {"status": "not_run", "details": "the test runner returned no result", "suites": []}

        out = {"skills_run": ran, "summary": summary(findings, tests), "findings": findings, "tests": tests}
        if previous_findings is not None:
            out["previous_findings"] = previous_findings
        models: dict[str, float] = {}
        for s in self.sessions:
            for m, c in claude_runner.model_costs(s.final).items():
                models[m] = round(models.get(m, 0) + c, 4)
        launcher = next((s for s in self.sessions if s.skill_results), self.sessions[0] if self.sessions else None)
        return ClaudeResult(
            output=out,
            cost_usd=round(sum(s.cost for s in self.sessions), 6),
            duration_s=time.monotonic() - started,
            session_id=launcher.final.get("session_id") if launcher else None,
            models=models,
            agents=dict(self.agent_costs),
        )

    def _verify(self, job: Job, findings: list[dict]) -> list[dict]:
        # Strict trusts agents that verify their own work. Otherwise every
        # blocker is weighed: is it real AND likely enough to hold up a merge?
        strict = job.strictness == "strict"
        trusted = {t.split(":")[-1] for t in self.cfg.trusted_agents} if strict else set()
        todo = [f for f in findings if f["severity"] == "important" and f["source"].split(":")[-1] not in trusted]
        if not todo:
            return findings
        self.on_activity(Activity("skill", f"verifier · {len(todo)} important finding(s)", "verifier"))
        s = self._run(
            VERIFY.format(
                agent="verifier", findings=_listing(todo), **BARS.get(job.strictness, BARS["balanced"]), **_hdr(job)
            ),
            schema=VERIFY_SCHEMA,
            model=self.cfg.verify_model,
            effort=self.cfg.verify_effort,
            agent="verifier",
            lean=True,
        )
        self.agent_costs["verifier"] = round(s.cost, 4)
        out = s.final.get("structured_output")
        if s.final.get("is_error") or not isinstance(out, dict):
            raise ClaudeError(f"the verifier returned no verdicts ({s.final.get('subtype')})")
        verdicts = {v.get("id"): v for v in out.get("verdicts", []) if isinstance(v, dict)}
        dropped = advisory = 0
        for i, f in enumerate(todo):
            v = verdicts.get(i, {}).get("verdict", "confirmed")
            if v == "reject":
                f["severity"] = "_drop"
                dropped += 1
            elif v == "downgrade":
                f["severity"] = "nit"
            elif v == "should_fix" and not strict:
                f["advisory"] = True
                advisory += 1
        blocking = sum(1 for f in todo if f["severity"] == "important" and not f.get("advisory"))
        self.on_activity(
            Activity("done", f"{blocking} blocking · {advisory} should fix · {dropped} dropped", "verifier")
        )
        return [f for f in findings if f["severity"] != "_drop"]

    def _followup(self, job: Job) -> list[dict] | None:
        if not (job.prev_sha and job.previous):
            return None
        self.on_activity(Activity("skill", f"follow-up · {len(job.previous)} previous finding(s)", "follow-up"))
        s = self._run(
            FOLLOWUP.format(agent="follow-up", prev_sha=job.prev_sha, findings=_listing(job.previous), **_hdr(job)),
            schema=FOLLOWUP_SCHEMA,
            model=self.cfg.followup_model,
            agent="follow-up",
            lean=True,
        )
        self.agent_costs["follow-up"] = round(s.cost, 4)
        out = s.final.get("structured_output")
        if s.final.get("is_error") or not isinstance(out, dict):
            raise ClaudeError(f"the follow-up check returned nothing ({s.final.get('subtype')})")
        result = out.get("previous_findings", [])
        fixed = sum(1 for p in result if p.get("resolved"))
        self.on_activity(Activity("done", f"{fixed} of {len(job.previous)} fixed", "follow-up"))
        return result


def _hdr(job: Job) -> dict:
    return {"url": job.url, "title": job.title, "author": job.author, "base_ref": job.base_ref, "sha": job.sha}


def run(
    cfg: ClaudeConfig,
    job: Job,
    cwd: Path,
    plugin_dirs: list[Path] = (),
    on_activity: Callable[[Activity], None] | None = None,
) -> ClaudeResult:
    return Orchestrator(cfg, cwd, list(plugin_dirs), on_activity).run(job)

"""Runs one headless Claude Code session per review, streaming what it does.

The session calls the configured review skills (code-review, security-review,
plugin skills) through the Skill tool, verifies their
findings against the checkout, runs the targeted tests, and returns JSON
validated against REVIEW_SCHEMA. It never writes to GitHub: Python decides
approve vs request-changes and posts.

Why skills go through the Skill tool instead of a `/code-review` prompt: in
print mode a bare slash command runs the forked skill but drops its final
answer (result is "(none)"). Called through the Skill tool, the findings come
back to this session as a tool result.

The session is kept on disk (no --no-session-persistence, which costs no
tokens), so `reviewer-bot chat <pr>` can resume it to ask follow-up questions."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import compat
from .config import ClaudeConfig
from .testplan import KINDS

SEVERITIES = ["important", "pre_existing", "nit"]

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "skills_run": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "severity": {"type": "string", "enum": SEVERITIES},
                    "summary": {"type": "string"},
                    "failure_scenario": {"type": "string"},
                    "source": {"type": "string"},
                },
                "required": ["file", "severity", "summary", "source"],
            },
        },
        "tests": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["passed", "failed", "not_run"]},
                "commands": {"type": "array", "items": {"type": "string"}},
                "details": {"type": "string"},
                "failures_caused_by_pr": {"type": "boolean"},
                "suites": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": list(KINDS)},
                            "status": {"type": "string", "enum": ["passed", "failed", "not_run"]},
                            "specs": {"type": "array", "items": {"type": "string"}},
                            "commands": {"type": "array", "items": {"type": "string"}},
                            "details": {"type": "string"},
                            "failed_specs": {"type": "array", "items": {"type": "string"}},
                            "failures_caused_by_pr": {"type": "boolean"},
                        },
                        "required": ["kind", "status", "details"],
                    },
                },
            },
            "required": ["status", "details", "suites"],
        },
        "previous_findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "resolved": {"type": "boolean"},
                    "note": {"type": "string"},
                },
                "required": ["id", "resolved"],
            },
        },
    },
    "required": ["skills_run", "summary", "findings", "tests"],
}

# Claude may run tests and read anything, but never write to GitHub or push.
DISALLOWED = [
    "Bash(git push:*)",
    "Bash(git commit:*)",
    "Bash(gh pr review:*)",
    "Bash(gh pr merge:*)",
    "Bash(gh pr comment:*)",
    "Bash(gh pr close:*)",
    "Bash(gh pr edit:*)",
    "Bash(gh pr ready:*)",
    "Bash(gh issue:*)",
    "Bash(gh api -X:*)",
    "Bash(gh api --method:*)",
    "WebFetch",
    "WebSearch",
]

PROMPT = """\
You are the orchestrator of a review of GitHub pull request {url}
Title: {title}
Author: {author} · base branch: {base_ref} · head commit: {sha}
Your working directory is a checkout of that head commit; origin/{base_ref} is fetched too.

Do NOT post anything to GitHub, push, commit, or edit tracked files. Your only output is the structured result.

1. Launch every one of these review agents with the Skill tool, with exactly these arguments, ALL IN ONE MESSAGE so they run in parallel:
{skills}
   Don't review the code or run tests yourself; the agents do the work. Put the names of the agents that returned in skills_run.

2. Merge the findings of every agent except run-tests. Set `source` to the agent that reported each one. When two agents report the same problem, keep one copy with the higher severity. code-review and security-review verify their own findings: keep them as they are. Spot-check the important findings of the other agents against the code in this checkout and drop any that are wrong; don't re-read code for nits. Make `line` the line number in the head version of the file, and `file` the repo-relative path. Keep each summary to at most three sentences, written for the PR author. Severity is one of important | pre_existing | nit.

3. {tests_rule}
{repo_instructions}{re_review}
4. Return the structured output. summary is two or three sentences for the PR author on the overall state of the PR.
"""

TESTS_FROM_AGENT = """Tests: set `tests` to the JSON object the run-tests agent returned ({status, details, suites}), unchanged. If it returned nothing usable, set tests.status to not_run and say why."""

TESTS_NONE = """Tests: no tests were planned for this PR ({why}). Set tests.status to not_run, tests.details to "{why}" and tests.suites to []."""


RE_REVIEW = """
This is a RE-REVIEW. We reviewed commit {prev_sha} and the author has pushed since. Our previous findings were:
{previous}
For each one, add an entry to previous_findings with its id, and set resolved=true only if the current code fixes it. Focus on what changed since our last review (`git diff {prev_sha} HEAD`; if that commit is gone after a force-push, review the whole PR). Don't repeat a previous finding in `findings`; report it only through previous_findings.
"""


@dataclass
class ClaudeResult:
    output: dict
    cost_usd: float | None
    duration_s: float
    session_id: str | None = None
    # Cost per model, e.g. {"claude-opus-…": 1.2, "claude-sonnet-…": 0.3}.
    models: dict[str, float] = field(default_factory=dict)
    # Cost per agent session (Python orchestration only).
    agents: dict[str, float] = field(default_factory=dict)


def session_env(cfg: ClaudeConfig) -> dict[str, str]:
    env = dict(os.environ)
    if cfg.disable_auto_memory:
        env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    return env


def model_costs(final: dict) -> dict[str, float]:
    usage = final.get("modelUsage")
    if not isinstance(usage, dict):
        return {}
    return {m: round(float(u.get("costUSD") or 0), 4) for m, u in usage.items() if isinstance(u, dict)}


@dataclass
class Activity:
    """One line of live progress, for the terminal feed."""

    kind: str  # skill (agent started) | done (agent finished) | tool | sub | task
    text: str
    agent: str = ""  # which agent this belongs to: a skill name, or "orchestrator"


class ClaudeError(RuntimeError):
    pass


# Running sessions, so quitting the app can stop them instead of waiting.
_ACTIVE: set[subprocess.Popen] = set()
_ACTIVE_LOCK = threading.Lock()


def kill_all() -> int:
    with _ACTIVE_LOCK:
        procs = list(_ACTIVE)
    for p in procs:
        try:
            p.kill()
        except OSError:
            pass
    return len(procs)


def build_prompt(
    *,
    url: str,
    title: str,
    author: str,
    base_ref: str,
    sha: str,
    skills: list[tuple[str, str]],
    repo_instructions: str,
    prev_sha: str | None,
    previous: list[dict],
    no_tests_reason: str = "",
) -> str:
    re_review = ""
    if prev_sha and previous:
        lines = "\n".join(
            f"  [{i}] ({f['severity']}) {f['file']}:{f.get('line') or '?'} - {f['summary']}"
            for i, f in enumerate(previous)
        )
        re_review = RE_REVIEW.format(prev_sha=prev_sha, previous=lines)
    elif prev_sha:
        re_review = (
            f"\nThis is a re-review. Our previous review of commit {prev_sha} had no findings. "
            f"Focus on what changed since then (`git diff {prev_sha} HEAD`).\n"
        )
    extra = f"\nRepository notes:\n{repo_instructions}\n" if repo_instructions else ""
    skill_lines = "\n".join(f'   - skill="{n}" args="{a}"' for n, a in skills)
    tests_rule = TESTS_NONE.format(why=no_tests_reason) if no_tests_reason else TESTS_FROM_AGENT
    return PROMPT.format(
        url=url,
        title=title,
        author=author,
        base_ref=base_ref,
        sha=sha,
        skills=skill_lines,
        repo_instructions=extra,
        re_review=re_review,
        tests_rule=tests_rule,
    )


_DEFAULT = object()


def build_command(
    cfg: ClaudeConfig,
    prompt: str,
    plugin_dirs: list[Path] = (),
    *,
    schema: dict | object | None = _DEFAULT,
    model: str = "",
    effort: str = "",
    lean: bool = False,
) -> list[str]:
    """`schema` defaults to the full review schema (the single-session orchestrator);
    None asks for plain text. `model` overrides [claude] model for this session.
    `lean` (an agent Python runs itself, with [claude] lean_agents on): no
    project settings (CLAUDE.md, rules, skill list, hooks) and only the tools
    in agent_tools, which cuts each session's fixed context from ~45k tokens
    to ~7k. The agent is told to read CLAUDE.md itself when it needs it."""
    lean = lean and cfg.lean_agents
    cmd = [*compat.command(cfg.bin), "-p", prompt, "--output-format", "stream-json", "--verbose"]
    schema = REVIEW_SCHEMA if schema is _DEFAULT else schema
    if schema is not None:
        cmd += ["--json-schema", json.dumps(schema)]
    cmd += ["--permission-mode", cfg.permission_mode]
    for d in plugin_dirs:
        cmd += ["--plugin-dir", str(d)]
    if model or cfg.model:
        cmd += ["--model", model or cfg.model]
    if effort:
        cmd += ["--effort", effort]
    if cfg.fallback_model:
        cmd += ["--fallback-model", cfg.fallback_model]
    if cfg.max_budget_usd > 0:
        cmd += ["--max-budget-usd", str(cfg.max_budget_usd)]
    if lean:
        cmd += ["--setting-sources", ""]
        if cfg.agent_tools:
            cmd += ["--tools", ",".join(cfg.agent_tools)]
    elif cfg.setting_sources:
        cmd += ["--setting-sources", cfg.setting_sources]
    if cfg.strict_mcp:
        cmd += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    # Variadic flag last, so nothing after it is swallowed as a tool name.
    cmd += ["--disallowedTools", *DISALLOWED]
    return cmd


PR_URL = re.compile(r"https://github\.com/[^\s/]+/[^\s/]+/pull/(\d+)")


def _short(s: str, n: int = 90) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def describe(event: dict) -> list[Activity]:
    """Turn one stream-json event into feed lines (pure, for testing)."""
    t = event.get("type")
    if t == "system" and event.get("subtype") == "task_started":
        return [Activity("task", _short(event.get("description") or "subagent"))]
    if t != "assistant":
        return []
    nested = event.get("parent_tool_use_id") is not None
    out = []
    for c in event.get("message", {}).get("content", []):
        if c.get("type") != "tool_use":
            continue
        name, inp = c.get("name", ""), c.get("input", {}) or {}
        if name == "Skill":
            args = PR_URL.sub(r"#\1", inp.get("args", ""))
            out.append(Activity("skill", f"{inp.get('skill')} {_short(args, 60)}"))
            continue
        if name == "StructuredOutput":
            out.append(Activity("tool", "writing the verdict"))
            continue
        if name == "Bash":
            detail = inp.get("description") or inp.get("command", "")
        elif name in ("Read", "Edit", "Write"):
            detail = inp.get("file_path", "")
        elif name in ("Grep", "Glob"):
            detail = inp.get("pattern", "")
        elif name == "Agent":
            detail = inp.get("description", "")
        else:
            detail = ""
        out.append(Activity("sub" if nested else "tool", f"{name} {' '.join(str(detail).split())}".strip()))
    return out


def _relative(text: str, cwd: Path) -> str:
    """Drop the worktree prefix so feed lines show the command, not the path."""
    # Both spellings: macOS reports /var/... as /private/var/... inside the session.
    for root in sorted({str(cwd), os.path.realpath(cwd)}, key=len, reverse=True):
        for sep in ("/", "\\"):
            text = text.replace(f"cd {root} && ", "").replace(f"cd {root}; ", "")
            text = text.replace(root + sep, "")
        text = text.replace(root, ".")
    return _short(text.replace(str(Path.home()), "~"), 100)


def agent_result_summary(text: str) -> str:
    """One line for an agent that just finished: its findings or test outcome.
    Tolerant: agents don't always fence their JSON or say `(none)` the same way."""
    body = text.split("Result:", 1)[-1].strip()
    low = body.lower()
    if not body or "(none)" in low[:200] or low.startswith("none") or "no findings" in low[:200]:
        return "no findings"
    data = None
    for pattern in (r"```(?:json)?\s*(.+?)```", r"(\[\s*\{.*\}\s*\]|\[\s*\])", r"(\{.*\})"):
        m = re.search(pattern, body, re.S)
        if not m:
            continue
        try:
            data = json.loads(m.group(1))
            break
        except ValueError:
            continue
    if isinstance(data, list):
        if not data:
            return "no findings"
        important = sum(1 for f in data if isinstance(f, dict) and f.get("severity") == "important")
        return f"{len(data)} finding{'s' if len(data) != 1 else ''}" + (f" · {important} blocking" if important else "")
    if isinstance(data, dict) and "status" in data:
        suites = data.get("suites") or []
        failed = [x.get("kind", "?") for x in suites if x.get("status") == "failed"]
        return f"tests {data['status']}" + (f" · failed: {', '.join(failed)}" if failed else "")
    return "done"


class AgentTracker:
    """Maps the stream's tool-use ids to agent names, so every activity line
    says which agent it came from and finished agents report a result."""

    def __init__(self) -> None:
        self.agents: dict[str, str] = {}  # Skill tool_use id -> skill name

    def activities(self, event: dict) -> list[Activity]:
        t = event.get("type")
        parent = event.get("parent_tool_use_id")
        if t == "assistant":
            out = []
            for c in event.get("message", {}).get("content", []):
                if c.get("type") == "tool_use" and c.get("name") == "Skill" and parent is None:
                    self.agents[c.get("id", "")] = (c.get("input") or {}).get("skill", "?")
            for a in describe(event):
                if a.kind == "skill":
                    a.agent = a.text.split(" ", 1)[0]
                elif parent in self.agents:
                    a.agent = self.agents[parent]
                else:
                    a.agent = "orchestrator"
                out.append(a)
            return out
        if t == "user" and parent is None:
            out = []
            content = event.get("message", {}).get("content")
            for c in content if isinstance(content, list) else []:
                if c.get("type") == "tool_result" and c.get("tool_use_id") in self.agents:
                    name = self.agents[c["tool_use_id"]]
                    raw = c.get("content")
                    text = (
                        raw
                        if isinstance(raw, str)
                        else " ".join(x.get("text", "") for x in raw or [] if isinstance(x, dict))
                    )
                    out.append(Activity("done", agent_result_summary(text), agent=name))
            return out
        return [a for a in describe(event)]


@dataclass
class Session:
    """One finished `claude -p` session."""

    final: dict
    # Full text each Skill tool returned to this session, by skill name.
    skill_results: dict[str, str]
    duration_s: float

    @property
    def cost(self) -> float:
        return float(self.final.get("total_cost_usd") or 0)


def tool_result_text(c: dict) -> str:
    raw = c.get("content")
    return raw if isinstance(raw, str) else " ".join(x.get("text", "") for x in raw or [] if isinstance(x, dict))


def run_session(
    cfg: ClaudeConfig,
    prompt: str,
    cwd: Path,
    *,
    plugin_dirs: list[Path] = (),
    schema: dict | object | None = _DEFAULT,
    model: str = "",
    effort: str = "",
    on_activity: Callable[[Activity], None] | None = None,
    agent: str = "",
    lean: bool = False,
) -> Session:
    """Run one headless session to its result event. `agent` names every
    activity line of a session that *is* one agent (not an orchestrator)."""
    started = time.monotonic()
    skill_results: dict[str, str] = {}
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as err:
        proc = subprocess.Popen(
            build_command(cfg, prompt, plugin_dirs, schema=schema, model=model, effort=effort, lean=lean),
            cwd=cwd,
            env=session_env(cfg),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err,
            bufsize=1,
            **compat.TEXT,
        )
        timer = threading.Timer(cfg.timeout_minutes * 60, proc.kill)
        timer.start()
        with _ACTIVE_LOCK:
            _ACTIVE.add(proc)
        final: dict | None = None
        tracker = AgentTracker()
        try:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "result":
                    final = event
                    continue
                if event.get("type") == "user" and event.get("parent_tool_use_id") is None:
                    content = event.get("message", {}).get("content")
                    for c in content if isinstance(content, list) else []:
                        if c.get("type") == "tool_result" and c.get("tool_use_id") in tracker.agents:
                            skill_results[tracker.agents[c["tool_use_id"]]] = tool_result_text(c)
                acts = tracker.activities(event)
                if on_activity:
                    for a in acts:
                        name = agent if agent and a.agent in ("", "orchestrator") else a.agent
                        on_activity(Activity(a.kind, _relative(a.text, cwd), name))
            proc.wait()
        finally:
            timed_out = not timer.is_alive() and proc.returncode not in (0, None) and final is None
            timer.cancel()
            with _ACTIVE_LOCK:
                _ACTIVE.discard(proc)
        if timed_out:
            raise ClaudeError(f"claude timed out after {cfg.timeout_minutes} min")
        if final is None:
            err.seek(0)
            raise ClaudeError(f"claude exited {proc.returncode} without a result: {err.read()[-1500:]}")
    return Session(final=final, skill_results=skill_results, duration_s=time.monotonic() - started)


def run(
    cfg: ClaudeConfig,
    prompt: str,
    cwd: Path,
    plugin_dirs: list[Path] = (),
    on_activity: Callable[[Activity], None] | None = None,
) -> ClaudeResult:
    """The single-session review: one orchestrator that runs and merges every agent."""
    started = time.monotonic()
    final = run_session(cfg, prompt, cwd, plugin_dirs=plugin_dirs, on_activity=on_activity).final
    cost = final.get("total_cost_usd")
    out = final.get("structured_output")
    if final.get("is_error") or not isinstance(out, dict):
        raise ClaudeError(
            f"claude run failed ({final.get('subtype')}, cost ${cost}): {str(final.get('result'))[-1500:]}"
        )
    return ClaudeResult(
        output=out,
        cost_usd=cost,
        duration_s=time.monotonic() - started,
        session_id=final.get("session_id"),
        models=model_costs(final),
    )


def missing_required(output: dict, required: list[str]) -> list[str]:
    """Required skills the session didn't report as run. Plugin skills may come
    back with or without their `plugin:` prefix."""
    ran = {s.split(":")[-1] for s in output.get("skills_run", [])}
    return [r for r in required if r.split(":")[-1] not in ran]

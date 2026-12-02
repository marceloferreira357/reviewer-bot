"""Running reviewer-bot as a Claude Code routine (scheduled cloud task). EXPERIMENTAL.

In a routine, the routine's own Claude session is the orchestrator: it can't be
assumed to spawn nested `claude -p` sessions. So the work is split in two:

    reviewer-bot routine next     Python: find the next PR, plan tests, pick the
                                  agents, open a worktree, write the prompt.
    (the routine's Claude session runs the agents and writes a JSON result)
    reviewer-bot routine submit   Python: validate the result, apply CI and the
                                  verdict rules, post the review, clean up.

Everything deterministic stays in Python; the session only does agent work.
"""

from __future__ import annotations

import json
import secrets
import shutil
from pathlib import Path

from . import claude_runner, plugins, workspace
from .config import Config, SkillConfig

ROUTINE_ADDENDUM = """

ROUTINE MODE (you are running inside a scheduled cloud session):
- Work in this checkout of the PR: `cd {worktree}` before anything else.
- Agents named `plugin:skill` are not installed as skills here. Launch each of them as a subagent with the
  Agent tool (general-purpose); its prompt: "Read and follow {{skill file}} exactly. Your args: {{args}}.
  Work in {worktree}." The skill files:
{skill_files}
- Built-in agents (code-review, security-review) use the Skill tool as usual.
- Launch ALL of them in ONE message so they run in parallel.
- When you have the structured result (the JSON object described in step 4, matching the schema in
  {schema_file}), write it to {result_file} and then run, from {project}:
      uv run reviewer-bot routine submit {task_id}
"""


def skill_file(cfg: Config, name: str) -> Path | None:
    """SKILL.md of a plugin skill `plugin:skill`, looked up in the loaded plugins."""
    if ":" not in name:
        return None
    plugin, skill = name.split(":", 1)
    for d in cfg.plugin_dirs:
        manifest = d / ".claude-plugin" / "plugin.json"
        try:
            pname = json.loads(manifest.read_text(encoding="utf-8")).get("name", d.name)
        except (OSError, ValueError):
            pname = d.name
        if pname == plugin and (d / "skills" / skill / "SKILL.md").exists():
            return d / "skills" / skill / "SKILL.md"
    return None


def tasks_dir(cfg: Config) -> Path:
    return cfg.data_dir / "routine"


def prepare_task(bot, url: str, project: Path) -> dict | None:
    """Prepare one review for the routine session. None if the PR was skipped."""
    cfg = bot.cfg
    row = bot.db.get(url)
    bot.db.update(url, status="reviewing")
    prep = bot._prepare(row)
    if prep is None:
        return None
    pr = prep["pr"]
    path = workspace.open_worktree(cfg, cfg.gh_bin, pr.repo, pr.number, pr.head_sha, pr.base_ref)
    bot.write_context(prep, path)
    task_id = f"{pr.repo.replace('/', '__')}-pr{pr.number}-{secrets.token_hex(3)}"
    tdir = tasks_dir(cfg) / task_id
    tdir.mkdir(parents=True, exist_ok=True)
    schema_file = tdir / "schema.json"
    schema_file.write_text(json.dumps(claude_runner.REVIEW_SCHEMA, indent=1), encoding="utf-8")
    files = []
    for name, args in prep["skill_calls"]:
        f = skill_file(cfg, name)
        if f:
            files.append(f"    - {name}: {f.as_posix()}  (args: {args})")
    prompt = prep["prompt"] + ROUTINE_ADDENDUM.format(
        worktree=path.as_posix(),
        skill_files="\n".join(files) or "    (none)",
        schema_file=schema_file.as_posix(),
        result_file=(tdir / "result.json").as_posix(),
        project=project.as_posix(),
        task_id=task_id,
    )
    (tdir / "prompt.md").write_text(prompt, encoding="utf-8")
    task = {
        "id": task_id,
        "url": url,
        "repo": pr.repo,
        "number": pr.number,
        "head_sha": pr.head_sha,
        "worktree": path.as_posix(),
        "mode": prep["mode"],
        "size": prep["size"],
        "skills": [{"name": s.name, "required": s.required} for s in prep["skills"]],
        "meta": prep["meta"],
        "prompt_file": (tdir / "prompt.md").as_posix(),
        "result_file": (tdir / "result.json").as_posix(),
    }
    (tdir / "task.json").write_text(json.dumps(task), encoding="utf-8")
    return task


def validate_result(out: object) -> list[str]:
    """The essentials of REVIEW_SCHEMA, checked without a schema library."""
    problems = []
    if not isinstance(out, dict):
        return ["the result must be a JSON object"]
    for key, typ in (("skills_run", list), ("summary", str), ("findings", list), ("tests", dict)):
        if not isinstance(out.get(key), typ):
            problems.append(f"`{key}` must be a {typ.__name__}")
    for i, f in enumerate(out.get("findings") or []):
        if not isinstance(f, dict) or not {"file", "severity", "summary"} <= set(f):
            problems.append(f"findings[{i}] needs file, severity and summary")
        elif f["severity"] not in claude_runner.SEVERITIES:
            problems.append(f"findings[{i}].severity must be one of {claude_runner.SEVERITIES}")
    return problems


def complete_task(bot, task_id: str) -> dict:
    """Finish a prepared review from the session's result. Returns a summary."""
    cfg = bot.cfg
    tdir = tasks_dir(cfg) / task_id
    task = json.loads((tdir / "task.json").read_text(encoding="utf-8"))
    result_file = Path(task["result_file"])
    if not result_file.exists():
        raise FileNotFoundError(f"no result yet: write it to {result_file}")
    out = json.loads(result_file.read_text(encoding="utf-8"))
    problems = validate_result(out)
    if problems:
        raise ValueError("result rejected: " + "; ".join(problems))
    row = bot.db.get(task["url"])
    pr = bot.gh.pr(task["url"])
    try:
        if pr.head_sha != task["head_sha"]:
            bot.db.update(task["url"], status="error", last_error="the PR moved during the routine; reviewed next run")
            return {"url": task["url"], "posted": False, "reason": "PR moved; it is reviewed on the next run"}
        ctx = plugins.Context(
            cfg=cfg,
            repo=pr.repo,
            number=pr.number,
            url=pr.url,
            title=pr.title,
            author=pr.author,
            changed_files=list(task["meta"]["hashes"]),
            dry_run=cfg.dry_run,
        )
        prep = {
            "pr": pr,
            "diff": bot.diff(pr),
            "mode": task["mode"],
            "ctx": ctx,
            "meta": task["meta"],
            "skills": [SkillConfig(name=s["name"], required=s["required"]) for s in task["skills"]],
        }
        bot._complete(row, prep, out)
        after = bot.db.get(task["url"])
        return {
            "url": task["url"],
            "status": after["status"],
            "review_url": after["last_review_url"],
            "posted": not cfg.dry_run,
        }
    finally:
        workspace.close_worktree(cfg, cfg.gh_bin, task["repo"], Path(task["worktree"]))
        shutil.rmtree(tdir, ignore_errors=True)

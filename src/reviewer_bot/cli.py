"""reviewer-bot: reviews the GitHub PRs that request your review, in your place.

Run with no command to start the full-screen app (press h inside for help).
It checks GitHub now and every poll interval, and runs until you press q."""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from . import compat, ui, workspace
from . import config as config_mod
from .bot import Bot, CycleLocked, cycle_lock
from .db import DB
from .github import GitHub, parse_url


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("reviewer-bot")
    except PackageNotFoundError:
        return "dev"


def _setup_logging(cfg, verbose: bool = False) -> None:
    """The file log gets everything; the terminal belongs to the UI."""
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = logging.FileHandler(cfg.log_path, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s"))
    root.addHandler(fh)


def _bot(cfg, db=None, gh=None) -> Bot:
    return Bot(
        cfg, db or DB(cfg.db_path), gh or GitHub(cfg.gh_bin, rest_only=cfg.gh_rest_only), reporter=ui.RichReporter()
    )


def _find(db: DB, ref: str):
    """A tracked PR by URL, owner/repo#N, repo#N or #N."""
    if ref.startswith("https://"):
        return db.get(ref)
    repo, _, num = ref.rpartition("#")
    if not num.isdigit():
        return None
    hits = [
        r
        for r in db.all()
        if r["number"] == int(num) and (not repo or r["repo"] == repo or r["repo"].split("/")[-1] == repo)
    ]
    return hits[0] if len(hits) == 1 else None


def cmd_start(cfg, args) -> int:
    from . import tui  # textual loads only for the app

    return tui.run(cfg)


def cmd_once(cfg, args) -> int:
    try:
        with cycle_lock(cfg):
            _bot(cfg).cycle(force=True)
    except CycleLocked as e:
        ui.console.print(f"[yellow]{e}[/]")
        return 1
    return 0


def cmd_status(cfg, args) -> int:
    db = DB(cfg.db_path)
    if args.pr:
        row = _find(db, args.pr)
        if not row:
            ui.console.print(f"not tracked (or ambiguous): {args.pr}")
            return 1
        ui.print_review_detail(db, row)
        return 0
    ui.console.print(ui.status_table(db, limit=1000))
    ui.console.print(f"[{ui.MUTED}]Total Claude spend: ${db.total_cost():.2f}[/]")
    return 0


def cmd_retry(cfg, args) -> int:
    db = DB(cfg.db_path)
    row = _find(db, args.pr)
    if not row:
        ui.console.print(f"not tracked (or ambiguous): {args.pr}")
        return 1
    db.update(row["url"], status="error", attempts=0, last_error=None)
    ui.console.print("Queued; it is reviewed at the next check.")
    return 0


def cmd_review(cfg, args) -> int:
    """Review one PR right now, whether or not it requests your review."""
    gh = GitHub(cfg.gh_bin, rest_only=cfg.gh_rest_only)
    pr = gh.pr(args.url)
    repo, number = parse_url(args.url)
    try:
        with cycle_lock(cfg):
            bot = _bot(cfg, gh=gh)
            bot.db.add_if_new(args.url, repo, number, pr.title, pr.author)
            bot.review(args.url, force=True)
    except CycleLocked as e:
        ui.console.print(f"[yellow]{e}[/]")
        return 1
    return 0


def cmd_plan(cfg, args) -> int:
    """What a review of this PR would do and roughly cost, decided in Python
    (one `gh` call, no Claude)."""
    url = args.pr
    if not url.startswith("https://"):
        row = _find(DB(cfg.db_path), url)
        if not row:
            ui.console.print(f"not tracked (or ambiguous): {url}; pass the PR URL")
            return 1
        url = row["url"]
    from .tui import PlanScreen

    ui.console.print(PlanScreen.render_plan(_bot(cfg).preview(url)))
    return 0


def cmd_quality(cfg, args) -> int:
    """Which findings authors act on, by agent (and lens), repo and path. No tokens."""
    from rich.table import Table

    from . import learning

    db = DB(cfg.db_path)
    lc = cfg.learning
    db.backfill_outcomes()
    demoted = learning.noisy(learning.scores(db.outcome_rows()), lc.min_samples, lc.demote_below)
    skipped = learning.noisy(learning.scores(db.outcome_rows()), lc.min_samples, lc.skip_below)
    for column, title in (("key", "agent [lens]"), ("repo", "repo"), ("path", "path")):
        rows = [s for s in learning.scores(db.outcome_rows(column)) if s.decided or s.open]
        if not rows:
            continue
        t = Table(title=f"Findings authors act on, by {title}", title_justify="left")
        for c in (title, "acted on", "fixed", "pushed back", "decided", "open", ""):
            t.add_column(c, justify="right" if c not in (title, "") else "left")
        for s in rows:
            flag = "skipped" if s.key in skipped else ("collapsed" if s.key in demoted else "")
            t.add_row(
                s.key,
                f"{s.rate:.0%}" if s.decided else "–",
                str(s.acted),
                str(s.pushed_back),
                str(s.decided),
                str(s.open),
                flag,
            )
        ui.console.print(t)
    if not db.outcome_rows():
        ui.console.print("Nothing learned yet: findings are tracked once a review is posted (not in dry run).")
    ui.console.print(
        f"[dim]A score counts after {lc.min_samples} decided findings. Below {lc.demote_below:.0%}: "
        f"non-blocking findings are collapsed"
        + (f"; below {lc.skip_below:.0%}: the agent or lens is skipped" if lc.skip_below else "")
        + ". \\[learning] in config.[/]"
    )
    return 0


def cmd_memory(cfg, args) -> int:
    """Team rules learned from pushback ("by design", "won't fix"), and specs
    known to fail on the base branch. `memory forget <id>` drops a rule."""
    from rich.table import Table

    db = DB(cfg.db_path)
    if args.action == "forget":
        if args.id is None or not db.forget_rule(args.id):
            ui.console.print(f"no rule with id {args.id}")
            return 1
        ui.console.print(f"forgot rule {args.id}")
        return 0
    rules = db.rules()
    if rules:
        t = Table(title="What this team does on purpose (learned from pushback)", title_justify="left")
        for c in ("id", "repo", "area", "the bot said", "they answered", "hits"):
            t.add_column(c, overflow="fold")
        for r in rules:
            t.add_row(
                str(r["id"]), r["repo"].split("/")[-1], r["area"], r["finding"][:90], r["reason"][:70], str(r["hits"])
            )
        ui.console.print(t)
    else:
        ui.console.print(
            'No team rules yet: they are learned when someone answers a finding "by design" or "won\'t fix".'
        )
    flaky = db.conn.execute("SELECT repo, spec, seen, last_seen FROM flaky_specs ORDER BY seen DESC").fetchall()
    if flaky:
        t = Table(title="Specs that fail on the base branch too", title_justify="left")
        for c in ("repo", "spec", "seen", "known flaky"):
            t.add_column(c, overflow="fold")
        for f in flaky:
            known = "yes" if f["seen"] >= cfg.tests.flaky_after else f"after {cfg.tests.flaky_after}"
            t.add_row(f["repo"].split("/")[-1], f["spec"], str(f["seen"]), known)
        ui.console.print(t)
    return 0


def cmd_post(cfg, args) -> int:
    """Post one held (dry-run) review to GitHub, without re-running Claude and
    without switching the whole app to live. Refuses if the PR has changed
    since it was reviewed: that verdict would be about old code."""
    import json as _json

    db, gh = DB(cfg.db_path), GitHub(cfg.gh_bin, rest_only=cfg.gh_rest_only)
    row = _find(db, args.pr)
    if not row:
        ui.console.print(f"not tracked (or ambiguous): {args.pr}")
        return 1
    last = db.last_review(row["id"])
    if not last or not last["payload_json"]:
        ui.console.print("No stored review to post for that PR.")
        return 1
    if last["posted"]:
        ui.console.print(f"Already posted: {last['review_url']}")
        return 0
    head = gh.pr(row["url"]).head_sha
    if head != last["sha"]:
        ui.console.print(
            f"[yellow]The PR moved to {head[:9]} after the review of {last['sha'][:9]}; "
            "review it again instead (R in the app, or `reviewer-bot review`).[/]"
        )
        return 1
    payload = _json.loads(last["payload_json"])
    url = Bot(cfg, db, gh, reporter=ui.RichReporter())._post(row["repo"], row["number"], payload)
    db.mark_posted(last["id"], url)
    db.record_review(last["id"])
    db.update(row["url"], last_review_url=url)
    ui.console.print(f"[green]✔ posted {payload['event']} on {row['repo']}#{row['number']}[/]  {url}")
    return 0


def cmd_plugins(cfg, args) -> int:
    from rich.table import Table

    if args.action == "new":
        return _new_plugin(args)
    t = Table(border_style=ui.CLAY_DARK, header_style=f"bold {ui.CLAY}")
    for col in ("plugin", "state", "adds", "path"):
        t.add_column(col)
    for p in cfg.plugins:
        adds = []
        if p.config:
            adds.append("config: " + ", ".join(sorted(p.config)))
        if p.claude_plugin:
            skills = sorted(x.name for x in (p.path / "skills").glob("*/") if (x / "SKILL.md").exists())
            adds.append("agents: " + ", ".join(skills or ["(none)"]))
        if p.hooks:
            adds.append("hooks: " + ", ".join(p.hooks))
        state = "[red]error[/]" if p.error else ("[green]on[/]" if p.enabled else "[dim]off[/]")
        t.add_row(
            f"[bold]{p.name}[/] {p.version}\n[dim]{p.description}[/]",
            state,
            "\n".join(adds) or "—",
            str(p.path) + (f"\n[red]{p.error}[/]" if p.error else ""),
        )
    if not cfg.plugins:
        t.add_row(
            "—", "", "no plugins found", ", ".join(cfg.plugins_cfg.paths) or "plugins/, ~/.config/reviewer-bot/plugins"
        )
    ui.console.print(t)
    ui.console.print("[dim]Create one: uv run reviewer-bot plugins new <name>   ·   docs/PLUGINS.md[/]")
    return 0


def _new_plugin(args) -> int:
    import re as _re
    from importlib.resources import files

    name = args.name or ""
    if not _re.fullmatch(r"[a-z][a-z0-9-]{1,40}", name):
        ui.console.print("[red]Plugin names are lowercase letters, digits and dashes, e.g. team-checklist[/]")
        return 2
    root = (Path(args.dir).expanduser() if args.dir else config_mod.PROJECT_ROOT / "plugins") / name
    if root.exists():
        ui.console.print(f"[red]{root} already exists[/]")
        return 1
    tmpl = files("reviewer_bot") / "templates"
    (root / "skills" / name).mkdir(parents=True)
    (root / ".claude-plugin").mkdir()
    (root / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "What {name} adds to reviews."\nversion = "0.1.0"\nenabled = true\n',
        encoding="utf-8",
    )
    (root / "config.toml").write_text(
        "# Any reviewer-bot config, merged into the bot's. [[skills]] are appended.\n\n"
        f'[[skills]]\nname = "{name}:{name}"\nargs = "{{target}}"\n',
        encoding="utf-8",
    )
    (root / ".claude-plugin" / "plugin.json").write_text(
        f'{{\n  "name": "{name}",\n  "description": "reviewer-bot plugin {name}"\n}}\n', encoding="utf-8"
    )
    (root / "skills" / name / "SKILL.md").write_text(
        (tmpl / "plugin_skill.md.tmpl")
        .read_text(encoding="utf-8")
        .replace("{name}", name)
        .replace("{{", "{")
        .replace("}}", "}"),
        encoding="utf-8",
    )
    (root / "hooks.py").write_text(
        (tmpl / "plugin_hooks.py.tmpl")
        .read_text(encoding="utf-8")
        .replace("{name}", name)
        .replace("{{", "{")
        .replace("}}", "}"),
        encoding="utf-8",
    )
    ui.console.print(
        f"[green]✔ created {root}[/]\n  plugin.toml · config.toml · hooks.py · skills/{name}/SKILL.md\n"
        "Edit them, then restart the app. `uv run reviewer-bot plugins` shows what's loaded."
    )
    return 0


def cmd_routine(cfg, args) -> int:
    """EXPERIMENTAL: the two halves of a review for a Claude Code routine."""
    from . import routine

    try:
        with cycle_lock(cfg):
            bot = Bot(cfg, DB(cfg.db_path), GitHub(cfg.gh_bin, rest_only=cfg.gh_rest_only))
            if args.action == "next":
                requested = bot.discover()
                for url in bot.plan(requested):
                    task = routine.prepare_task(bot, url, config_mod.PROJECT_ROOT)
                    if task is None:
                        continue
                    print(
                        json.dumps(
                            {
                                "task": task["id"],
                                "pr": task["url"],
                                "prompt_file": task["prompt_file"],
                                "next": f"Follow {task['prompt_file']}, then: uv run reviewer-bot "
                                f"routine submit {task['id']}",
                            }
                        )
                    )
                    return 0
                print(json.dumps({"task": None, "message": "NOTHING TO REVIEW"}))
                return 0
            if not args.task:
                print("usage: reviewer-bot routine submit <task id>", file=sys.stderr)
                return 2
            print(json.dumps(routine.complete_task(bot, args.task)))
            return 0
    except CycleLocked as e:
        print(json.dumps({"error": str(e)}))
        return 1


def cmd_export(cfg, args) -> int:
    """Reviews as CSV or JSON, for reports and dashboards."""
    import csv
    from datetime import UTC, datetime, timedelta

    since = ""
    if args.days:
        since = (datetime.now(UTC) - timedelta(days=args.days)).isoformat(timespec="seconds")
    rows = []
    for r in DB(cfg.db_path).export_rows(since):
        findings = json.loads(r["findings_json"] or "[]")
        tests = json.loads(r["tests_json"] or "{}")
        rows.append(
            {
                "date": r["created_at"],
                "repo": r["repo"],
                "pr": r["number"],
                "title": r["title"],
                "author": r["author"],
                "url": r["url"],
                "commit": r["sha"],
                "kind": r["kind"],
                "verdict": r["verdict"],
                "posted": bool(r["posted"]),
                "review_url": r["review_url"] or "",
                "cost_usd": round(r["cost_usd"] or 0, 4),
                "minutes": round((r["duration_s"] or 0) / 60, 1),
                "blocking": sum(f.get("severity") == "important" for f in findings),
                "nits": sum(f.get("severity") == "nit" for f in findings),
                "tests": tests.get("status", ""),
                "agents": " ".join(json.loads(r["skills"] or "[]")),
            }
        )
    import contextlib

    target = open(args.output, "w", newline="", encoding="utf-8") if args.output else contextlib.nullcontext(sys.stdout)  # noqa: SIM115
    with target as out:
        if args.format == "json":
            json.dump(rows, out, indent=1)
            out.write("\n")
        else:
            w = csv.DictWriter(out, fieldnames=list(rows[0]) if rows else ["date"])
            w.writeheader()
            w.writerows(rows)
    if args.output:
        ui.console.print(f"[green]✔ {len(rows)} reviews → {args.output}[/]")
    return 0


def cmd_snooze(cfg, args) -> int:
    from datetime import UTC, datetime, timedelta

    db = DB(cfg.db_path)
    row = _find(db, args.pr)
    if not row:
        ui.console.print(f"not tracked (or ambiguous): {args.pr}")
        return 1
    hours = args.hours or cfg.schedule.snooze_hours
    until = (datetime.now(UTC) + timedelta(hours=hours)).isoformat(timespec="seconds")
    db.snooze(row["url"], None if args.off else until)
    ui.console.print(f"{row['repo']}#{row['number']}: " + ("snooze cleared" if args.off else f"snoozed for {hours:g}h"))
    return 0


def cmd_ignore(cfg, args) -> int:
    db = DB(cfg.db_path)
    row = _find(db, args.pr)
    if not row:
        ui.console.print(f"not tracked (or ambiguous): {args.pr}")
        return 1
    db.set_ignored(row["url"], not args.off)
    ui.console.print(
        f"{row['repo']}#{row['number']}: " + ("watched again" if args.off else "ignored (never reviewed automatically)")
    )
    return 0


def cmd_chat(cfg, args) -> int:
    """Resume the Claude session that reviewed a PR, in the same checkout."""
    db = DB(cfg.db_path)
    row = _find(db, args.pr)
    if not row:
        ui.console.print(f"not tracked (or ambiguous): {args.pr}")
        return 1
    last = db.last_review(row["id"])
    if not last or not last["session_id"]:
        ui.console.print("No Claude session recorded for that PR yet.")
        return 1
    cmd = [*compat.command(cfg.claude.bin), "--resume", last["session_id"]]
    for d in cfg.plugin_dirs:
        cmd += ["--plugin-dir", str(d)]
    ui.console.print(f"[{ui.CLAY}]✻ Resuming the review of {row['repo']}#{row['number']} @ {last['sha'][:9]}…[/]")
    # Sessions are keyed by directory: recreate the exact worktree path it ran in.
    with workspace.pr_checkout(cfg, cfg.gh_bin, row["repo"], row["number"], last["sha"], row["base_ref"]) as path:
        return subprocess.call(cmd, cwd=path)


def cmd_config(cfg, args) -> int:
    """Print the effective configuration (already validated by load)."""
    data = {
        k: asdict(getattr(cfg, k))
        for k in ("schedule", "filters", "tests", "posting", "budget", "claude", "ui", "verdict", "prompt")
    }
    data["keys"] = cfg.keys
    data["plugins"] = [
        {"name": p.name, "enabled": p.enabled, "hooks": p.hooks, "path": str(p.path), "error": p.error}
        for p in cfg.plugins
    ]
    data["skills"] = [asdict(s) for s in cfg.skills]
    data["repos"] = {k: asdict(v) for k, v in cfg.repos.items()}
    data.update(
        data_dir=str(cfg.data_dir),
        checkouts_root=str(cfg.checkouts_root),
        plugin_dirs=[str(p) for p in cfg.plugin_dirs],
        gh_bin=cfg.gh_bin,
    )
    ui.console.print_json(json.dumps(data))
    ui.console.print(f"[green]✔ config is valid[/]  ({args.config or config_mod.DEFAULT_CONFIG})")
    return 0


def cmd_doctor(cfg, args) -> int:
    return _print_doctor(args.config)


def _print_doctor(config_path) -> int:
    from rich.table import Table

    from . import doctor

    t = Table(show_header=False, box=None, padding=(0, 1))
    failed = 0
    for c in doctor.checks(config_path):
        icon = "[green]✔[/]" if c.ok else ("[yellow]![/]" if c.warn_only else "[red]✖[/]")
        failed += not c.ok and not c.warn_only
        t.add_row(icon, f"[bold]{c.name}[/]", c.detail, f"[dim]{c.fix}[/]" if not c.ok and c.fix else "")
    ui.console.print(f"[{ui.CLAY}]✻ reviewer-bot doctor[/]")
    ui.console.print(t)
    ui.console.print(
        "[green]Ready. Start the app with `uv run reviewer-bot`.[/]"
        if not failed
        else f"[red]{failed} problem(s) to fix first.[/]"
    )
    return 1 if failed else 0


def cmd_init(args) -> int:
    from . import doctor

    path, created = doctor.write_local(args.config, force=args.force)
    if created:
        ui.console.print(f"[green]✔ wrote {path}[/]  (starts in DRY RUN; edit it to taste)\n")
    else:
        ui.console.print(f"{path} already exists (use --force to overwrite).\n")
    return _print_doctor(args.config)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="reviewer-bot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--config", type=Path, default=None, help="path to config.toml")
    p.add_argument("--dry-run", action="store_true", help="review but post nothing to GitHub")
    p.add_argument("--no-animation", action="store_true", help="skip the splash animation")
    p.add_argument("--profile", default="", help="use profiles/<name>.toml and its own data folder (team/company)")
    p.add_argument(
        "--tests",
        choices=["local", "ci", "off"],
        help="where test results come from: run locally, use the PR's CI checks, or none",
    )
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging to data/reviewer-bot.log")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("start", help="start the app (default)")
    sub.add_parser("once", help="run one check and exit")
    s = sub.add_parser("status", help="tracked PRs, or one PR's last review")
    s.add_argument("pr", nargs="?", help="URL, repo#N or #N")
    r = sub.add_parser("retry", help="un-park a failed PR")
    r.add_argument("pr")
    rv = sub.add_parser("review", help="review one PR right now")
    rv.add_argument("url")
    sub.add_parser("quality", help="which findings authors act on, by agent, repo and path")
    me = sub.add_parser("memory", help="team rules learned from pushback, and known-flaky specs")
    me.add_argument("action", nargs="?", choices=["list", "forget"], default="list")
    me.add_argument("id", nargs="?", type=int)
    pl = sub.add_parser("plan", help="show what a review of a PR would run and cost, without running it")
    pl.add_argument("pr", help="URL, repo#N or #N")
    po = sub.add_parser("post", help="post one held dry-run review to GitHub (no new Claude run)")
    po.add_argument("pr", help="URL, repo#N or #N")
    pl = sub.add_parser("plugins", help="list plugins, or scaffold one: plugins new <name>")
    pl.add_argument("action", nargs="?", choices=["list", "new"], default="list")
    pl.add_argument("name", nargs="?")
    pl.add_argument("--dir", help="where to create it (default: plugins/ in this repo)")
    rt = sub.add_parser("routine", help="EXPERIMENTAL: run as a Claude Code routine (next / submit <task>)")
    rt.add_argument("action", choices=["next", "submit"])
    rt.add_argument("task", nargs="?")
    ex = sub.add_parser("export", help="reviews as CSV or JSON (reports, dashboards)")
    ex.add_argument("--format", choices=["csv", "json"], default="csv")
    ex.add_argument("--days", type=float, default=0, help="only the last N days")
    ex.add_argument("-o", "--output", help="write to a file instead of stdout")
    sn = sub.add_parser("snooze", help="no automatic review of a PR for a while (z in the app)")
    sn.add_argument("pr")
    sn.add_argument("--hours", type=float, default=0)
    sn.add_argument("--off", action="store_true", help="clear the snooze")
    ig = sub.add_parser("ignore", help="never review a PR automatically (i in the app)")
    ig.add_argument("pr")
    ig.add_argument("--off", action="store_true", help="watch it again")
    c = sub.add_parser("chat", help="resume the Claude session that reviewed a PR")
    c.add_argument("pr", help="URL, repo#N or #N")
    sub.add_parser("config", help="print and validate the configuration")
    sub.add_parser("doctor", help="check gh, claude, git, config and clones")
    i = sub.add_parser("init", help="create config.local.toml for this machine, then run doctor")
    i.add_argument("--force", action="store_true", help="overwrite an existing config.local.toml")
    p.add_argument("--version", action="version", version=f"reviewer-bot {_version()}")
    args = p.parse_args(argv)
    if args.cmd == "init":  # runs before load: there may be nothing to load yet
        return cmd_init(args)

    try:
        cfg = config_mod.load(args.config, profile=args.profile)
    except config_mod.ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if args.dry_run:
        cfg.posting.dry_run = True
    if args.no_animation:
        cfg.ui.animate_splash = False
    if args.tests:
        cfg.tests.mode = args.tests
    _setup_logging(cfg, args.verbose)
    handler = {
        None: cmd_start,
        "start": cmd_start,
        "once": cmd_once,
        "status": cmd_status,
        "retry": cmd_retry,
        "review": cmd_review,
        "plan": cmd_plan,
        "quality": cmd_quality,
        "memory": cmd_memory,
        "chat": cmd_chat,
        "config": cmd_config,
        "doctor": cmd_doctor,
        "post": cmd_post,
        "plugins": cmd_plugins,
        "routine": cmd_routine,
        "export": cmd_export,
        "snooze": cmd_snooze,
        "ignore": cmd_ignore,
    }[args.cmd]
    return handler(cfg, args)


if __name__ == "__main__":
    sys.exit(main())

# reviewer-bot

A terminal app (Textual) that reviews the GitHub PRs requesting the user's review, with Claude Code, and posts Approve or Request changes from their account. Team-shared: `config.toml` is committed; `config.local.toml` is personal and gitignored.

Read before changing things: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (layout, flow, decisions) and [CONTRIBUTING.md](CONTRIBUTING.md) (checks and rules).

## Rules

- Spend tokens only when there is something to review. Decide in Python anything that can be decided from `gh` output or the diff.
- Claude must never write to GitHub. Keep `DISALLOWED` in `claude_runner.py`; only `Bot._post` posts.
- Skills are called through the Skill tool, not as a `/slash` prompt (in `-p` mode a slash-invoked forked skill returns "(none)").
- macOS, Linux and Windows: OS-specific code goes in `compat.py`; subprocess text is UTF-8 via `compat.TEXT`.
- It's an app, not a service: no launchd, cron or systemd.
- Never run a whole-repo test suite inside a reviewed repo.

## Checks

`uv run ruff check . && uv run ruff format --check . && uv run pytest`. Every change to `decide.py`, `select_skills`, `plan()` or `config.py` needs a test.

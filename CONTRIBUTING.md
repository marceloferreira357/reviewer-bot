# Contributing

## Setup

```sh
uv sync                       # Python 3.12+, dependencies, dev tools
uv run reviewer-bot doctor    # gh, claude, git, config
```

## Checks (CI runs all of them on Linux, macOS and Windows)

```sh
uv run ruff check .           # lint
uv run ruff format --check .  # formatting (`uv run ruff format .` fixes it)
uv run pytest                 # unit + integration, ~20 s, no network, no tokens
```

| Suite | What it covers |
|---|---|
| `tests/unit` | Pure logic: verdict rules, payloads, diff parsing, skill selection, filters, config validation, DB concurrency, compat |
| `tests/integration` | The real CLI and TUI against a real git origin with `refs/pull/N/head`, real SQLite and real subprocesses. `tests/fakes/fake_gh.py` and `fake_claude.py` speak the real protocols (gh JSON, Claude stream-json) |
| `tests/live` | Opt-in, against your GitHub and Claude Code: `REVIEWER_BOT_LIVE=1 uv run pytest -m live`. Add `REVIEWER_BOT_LIVE_REVIEW=<pr url>` for one real dry-run review (~$1–2) |

Every change to `decide.py`, `select_skills`, `plan()` or `config.py` needs a
test. Behaviour that crosses a process boundary (git, gh, claude) gets an
integration test using `World` in `tests/integration/world.py`.

## Rules

- **Spend tokens only when there's something to review.** Anything that can be decided from `gh` output or the diff (filters, which skills apply, whether code changed, the verdict) is decided in Python. Don't add a Claude turn for it.
- **Claude never writes to GitHub.** Keep `DISALLOWED` intact; posting happens only in `Bot._post`.
- **Never run a whole-repo test suite** in a reviewed repo (a large monorepo can freeze the machine). Per-repo test notes go in `config.toml [repos.*]`.
- **Cross-platform.** Anything OS-specific goes in `compat.py`. Read subprocess output as UTF-8 (`compat.TEXT`). Find executables with `compat.command`.
- **No new env vars or secrets.** The bot uses your `gh` and `claude` logins.
- **It's an app, not a service.** Don't add launchd, cron or systemd units.

## Changing review behaviour

- A new convention → a house-rules agent in a plugin; keep company-specific ones in a private plugin under `~/.config/reviewer-bot/plugins/` (see [docs/SKILLS.md](docs/SKILLS.md)).
- A new skill → the plugin, plus `[[skills]]` in `config.toml`.
- Repo-specific test commands → `[repos.<name>].instructions`.

Try any of these on a real PR without posting:
`uv run reviewer-bot --dry-run review <pr url>`.

## Screenshots

The README images in `docs/images/` come from the real app. After a UI change,
regenerate them (it uses fake gh and Claude; no network, no tokens):

```sh
uv run python scripts/screenshots.py
```

## Releases

Bump `version` in `pyproject.toml` and add an entry to `CHANGELOG.md`.

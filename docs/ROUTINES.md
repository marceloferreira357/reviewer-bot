# Running as a Claude Code routine (experimental)

You can run reviewer-bot as a **scheduled cloud task** ("routine") instead of
keeping the app open on your laptop. Nothing runs locally, so it's kind to your
battery.

> **Status: experimental.** The protocol below is covered by end-to-end tests
> with fake GitHub and Claude, but it hasn't been exercised in a real routine yet.
> Facts about the cloud environment come from Claude Code's docs
> ([scheduled tasks](https://code.claude.com/docs/en/routines.md),
> [cloud environments](https://code.claude.com/docs/en/cloud-environments.md)).
> Cloud scheduled tasks are a research preview, so details may change.

## How it differs from the app

| | App (local) | Routine (cloud) |
|---|---|---|
| Who orchestrates | the bot spawns `claude -p` sessions | the routine's own Claude session |
| GitHub API | GraphQL + REST | **REST only** (the cloud proxy refuses GraphQL and `gh pr`); switches automatically |
| Tests | local, CI or off | **CI** (`--tests ci`): nothing runs in the VM |
| Memory between runs | `data/` SQLite | each run is a fresh VM: state is read back from the bot's **own GitHub reviews** (a hidden marker, `[posting] embed_state`) |
| Cadence | every 45 min | at most **hourly** (cron), or a **`pull_request` trigger** |

## The protocol

```
uv run reviewer-bot --tests ci routine next      → Python finds the next PR, plans, picks agents,
                                                    opens a worktree, writes prompt.md
(the routine session reads prompt.md, launches the agents in parallel, writes result.json)
uv run reviewer-bot --tests ci routine submit T  → Python validates, applies CI + verdict rules,
                                                    posts the review, cleans up
```

The committed skill `.claude/skills/reviewer-bot-routine/SKILL.md` walks the
session through it, so the routine's prompt can just say *"Use the
reviewer-bot-routine skill."*

## Setting one up

1. **Fork or clone** reviewer-bot into a repo the routine can use. Attach it to
   the routine, together with **every repo the bot should review** (the cloud
   GitHub proxy only serves attached repos).
2. **Setup script** (runs before each session):
   ```sh
   cd reviewer-bot && uv sync -q
   cat > config.local.toml <<'TOML'
   gh_rest_only = true
   [tests]
   mode = "ci"
   [posting]
   dry_run = true        # start here; flip to false when you trust it
   TOML
   ```
   Company-specific plugins (house rules, repo test commands) can't come from
   `~/.config` in the cloud. Keep them in a **private** fork's `plugins/` folder
   instead.
3. **Prompt:** `Use the reviewer-bot-routine skill.`
4. **Trigger:** hourly (`0 * * * *`), or a GitHub `pull_request` trigger on the
   repos you review.
5. **GitHub access:** through the Claude GitHub App or `/web-setup`. Reviews are
   posted as you.

## Open questions

These aren't covered by the docs yet; check them on your first runs:
- whether the cloud GitHub access lets `gh api` **submit PR reviews**;
- how long a single scheduled session may run;
- whether built-in skills (`code-review`, `security-review`) are available in the cloud session.

If a run waits on a permission prompt, it stalls until someone answers. Check
the run log after the first few runs.

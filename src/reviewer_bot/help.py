"""The [h] help screen's content, as Markdown. One string per tab."""

KEYS = """\
# Keyboard

Everything in reviewer-bot can be done from the keyboard.

## Anywhere

| Key | Action |
|---|---|
| `r` | **Check GitHub now** (ignores active hours) |
| `p` | Pause or resume the automatic checks |
| `m` | Switch between **DRY RUN** and **LIVE** (asks before going live) |
| `f` | Filter the PR list: all → open → needs attention → done |
| `a` | Zoom the **agents** view: every running review and its agents (press again to restore) |
| `l` | Zoom the Claude activity feed (press again to restore) |
| `t` | Switch between the dark and light Claude themes |
| `T` | Test mode: **local** (run the planned suites here) → **ci** (use the PR's CI checks; nothing runs locally) → **off** |
| `s` | Settings: the effective configuration, read-only |
| `ctrl+p` | **Command palette**: every action, searchable by name |
| `/` | **Search** the PR list (repo, number, title, author); `esc` clears |
| `d` | **Stats** dashboard: reviews per day, verdicts, this month's spend and pace, cost by model, agent, repo and PR size, findings by agent, and which findings authors act on |
| `P` | **Review plan** for the selected PR: its size tier and risk, the agents and models it would get, code-review's effort, the tests, and an estimated cost. Decided in Python, no tokens; `R` there reviews it |
| `t` | Next theme: claude · claude-light · midnight · paper · high-contrast |
| `h` / `?` | This help |
| `tab` / `shift+tab` | Move between the PR list, details and the activity feed |
| `q` | Quit (asks first if a review is running) |

## On the selected PR

| Key | Action |
|---|---|
| `↑ ↓` / `j k` | Move the selection |
| `g` / `G` | First / last PR |
| `enter` | Move focus to the details pane, to scroll the findings |
| `R` | **Review this PR now**, whether or not it requested you |
| `o` | Open the PR on GitHub |
| `v` | Open the bot's last review on GitHub |
| `c` | **Chat**: resume the Claude session that reviewed it, in the same checkout |
| `x` | Retry a PR parked as *failed* |
| `z` | **Snooze** the PR (no automatic review for `snooze_hours`); `z` again wakes it |
| `i` | **Ignore** the PR (never reviewed automatically); `i` again watches it |
| `y` | Copy the PR's **link** |
| `Y` | Copy the bot's whole **review** (verdict, findings, tests) as Markdown, ready for Slack or Linear |

## Copying with the mouse

**Drag** over any text (the details pane, a finding, the Claude activity feed,
this help) to select it, then press **`ctrl+c`** (or **`cmd+c`**) to copy. With
nothing selected, `ctrl+c` quits as usual. Copies go to the system clipboard,
so they also work in macOS Terminal. To use your terminal's own selection
instead, hold **Option** (macOS) or **Shift** (most other terminals) while dragging.

## In this help

`1`–`6` switch tabs · `esc`, `h` or `q` close it.
"""

USAGE = """\
# Using the app

## Start and stop

```sh
cd reviewer-bot
uv run reviewer-bot              # the app
uv run reviewer-bot --dry-run    # the app, posting nothing
```

It runs until you press `q`. Nothing is installed as a service. It works on
macOS, Linux and Windows (Windows Terminal is recommended).

## The screen

- **Top bar**: mode (LIVE / DRY RUN), your GitHub login, the countdown to the next check, and today's, this month's and total Claude spend.
- **Pull requests**: every PR the bot tracks, with its status and risk (◆ green low, amber medium, red high; high pulses). The selected PR's details, including why it's risky, are on the right.
- **Details**: the last review's verdict, findings, tests and cost, plus what to press next.
- **Agents**: the live view. Each running review shows its pipeline (checkout → agents → merge → verdict) and one live row per agent: `code-review`, `security`, `specialists` (or, on PRs of 3,000+ lines, `engineering`, `test-gaps`, `regression-check`…), `run-tests`, the `verifier` when one is needed, plus any agents your plugins add. Each row has a spinner or ✔/✖, time, steps, and what the agent is doing or found. `a` zooms it.
- **Claude activity**: the live feed of each skill starting, each command and each file read.

## Statuses

| Status | Meaning |
|---|---|
| ◌ pending | Found, not reviewed yet |
| ✻ reviewing | Claude is on it right now |
| ✔ approved | Our last review approved it |
| ✖ changes requested | Our last review found blockers |
| ⚠ error | The review failed; retried at the next check |
| ⚠ failed | Failed `max_attempts` times; press `x` to retry |
| ⏳ waiting for CI | The agents are done; the review posts when the PR's CI finishes (`[tests] mode = "ci"`) |
| ⊘ too large | Over `max_changed_lines` (a deleted file counts as 1 line). Re-measured every check; press `R` to review it anyway |
| – dropped | Your review request was removed before we reviewed it |
| ⇢ merged / × closed | Done; no longer watched |

## Dry run vs live

In **DRY RUN** the bot reviews and records everything but posts nothing.
Switching to **LIVE** with `m` doesn't re-run those reviews. If a PR hasn't
changed since its dry-run review, that review is posted as-is at the next
check, which costs no tokens.

## Other commands

```sh
uv run reviewer-bot once             # one check, then exit
uv run reviewer-bot status [repo#N]  # table, or one PR's findings
uv run reviewer-bot review <url>     # review one PR now
uv run reviewer-bot chat repo#N      # resume that review's Claude session
uv run reviewer-bot retry repo#N     # un-park a failed PR
uv run reviewer-bot config           # print and validate the configuration
```

## Ask Claude Code about the bot

Open `claude` in the reviewer-bot folder and ask "what did the bot review
today?" or "why did it block shop#42?". The `bot-report` skill reads the
database.
"""

CONFIG = """\
# Configuration

Everything lives in **`config.toml`** in the project folder. Press `s` to see
the values in effect. After editing, restart the app; it checks every key and
refuses to start on a typo or an out-of-range value.

## [schedule]

| Key | Default | |
|---|---|---|
| `poll_interval_minutes` | 45 | Time between automatic checks |
| `active_hours` | `""` | e.g. `"08:30-19:00"`; checks outside it are skipped. `r` still works |
| `active_days` | `[]` | e.g. `["mon","tue","wed","thu","fri"]` |
| `max_reviews_per_cycle` | 3 | Reviews started per check; the rest queue |
| `max_parallel_reviews` | 2 | Reviews running at the same time (1–8) |

## [tests]

| Key | Default | |
|---|---|---|
| `enabled` | true | Run the tests covering the change |
| `kinds` | all five | unit · integration · e2e · smoke · regression the bot may run |
| `max_spec_files_per_kind` | 5 | Spec files per kind, most relevant first |
| `output_tail_lines` | 60 | Test output Claude reads per command (saves tokens) |
| `workers` | 2 | Worker processes per test command (`--maxWorkers`, `pytest -n`) |
| `timeout_minutes` | 15 | Total time for test runs per review |
| `block_on_not_run` | false | Request changes if the tests couldn't run at all |

Worst-case CPU is `max_parallel_reviews × workers` test processes.

**Which tests a PR gets** is planned per PR from its changed files: docs-only
→ none; source → unit + regression; migrations/SQL/repositories →
integration; routes, controllers, pages → e2e; bootstrap/config/infra →
smoke; changed specs are always run. On a re-review, only files changed since
the last review count. Each repo's exact commands are in
`[repos.<name>].test_commands`, and `test_rules` adds repo-specific planning.

## [filters]

`sources`: which PRs are yours: `direct` (review requested from you by name),
`assigned` (you're an assignee), `team` (requested from a team; off by default) ·
`skip_drafts` · `repos_allow` / `repos_deny` · `authors_skip` (bots) ·
`labels_skip` (e.g. `wip`, `no-bot-review`) · `max_changed_lines` (skip huge
PRs) · `re_review_after_approval`.

## [posting]

| Key | Default | |
|---|---|---|
| `dry_run` | false | Same as `--dry-run` or `m` |
| `approve_event` | APPROVE | `COMMENT` keeps the final click for you |
| `request_changes_event` | REQUEST_CHANGES | `COMMENT` for a softer bot |
| `inline_comments` | true | Findings as line comments |
| `min_comment_severity` | nit | `important` posts only blockers |
| `signature` | … | Footer of every review |

## [budget]

`max_usd_per_review` (cap per Claude session; 0 = unlimited ∞, the default; large PRs use `max_usd_per_large_review`) · `max_usd_per_day` (0 = unlimited ∞; otherwise no new
reviews after it) · `max_attempts` (errors before a PR is parked).

## [claude]

`bin` · `model` · `fallback_model` · `first_review_effort` /
`re_review_effort` (low … max) · `timeout_minutes` · `strict_mcp` (no MCP
servers in reviews, which saves tokens) · `permission_mode`.

## [ui]

`animate_splash` · `desktop_notifications` · `show_subagent_steps` ·
`reduced_motion` (no celebrations, flashes, typewriter or count-ups).

## [repos.<name>]

`instructions` are added to the review prompt for that repo, for example
"never run the whole jest suite in this monorepo". `checkout` overrides where your clone
is. `link_node_modules` reuses its dependencies.

## [[skills]]

Each entry is a skill the review calls: `name`, `args` (`{url}` `{effort}`
`{base_ref}` `{number}`), `paths` (globs over changed files), `repos`,
`on_re_review`, `required`, `enabled`. The bot works out which skills apply
before Claude starts, so a skipped skill costs nothing.
"""

HOW = """\
# How reviews work

## A check

1. GitHub is asked for the PRs that are **yours**: review requested from you by name, or assigned to you (team-wide requests are off by default). Drafts, your own PRs, skipped authors and labels, and denied repos are filtered out.
2. Every tracked PR is refreshed. Merged and closed PRs stop being watched.
3. A PR gets a review only if it's **new** or its **code changed** since our last review. A rebase or a merge from the base branch has the same diff content, so it's skipped for free.

Steps 1–3 are plain GitHub calls and **spend no tokens**.

## A review

1. Python plans the tests (unit, integration, e2e, smoke, regression) from the changed files and picks the agents that apply. This is free.
2. A detached `git worktree` of your clone at the PR head. Your branch and working tree are never touched.
3. **Python** writes the groundwork file (callers of changed names, specs per file) and starts every agent **in parallel**, each in its own Claude session: `code-review`, `security` (sensitive paths), `specialists` (or the separate specialists on PRs of 3,000+ lines), `run-tests` (the planned suites), and any agents your plugins add. Press `a` to watch them.
4. Python merges their findings; a short **verifier** session checks important findings from Sonnet agents. Python writes the summary, decides the verdict and posts it. Claude can never write to GitHub.

## The verdict

| Situation | Verdict |
|---|---|
| Only nits or pre-existing issues | ✔ Approve, findings as comments |
| Any `important` finding | ✖ Request changes |
| An earlier blocker still unfixed | ✖ Request changes |
| A test the PR broke | ✖ Request changes |
| A test that fails on the base branch too | doesn't block |
| Tests couldn't run | doesn't block (unless `block_on_not_run`) |

## Re-reviews

When the author pushes, the bot re-reviews at `re_review_effort`, focused on
the new commits. It marks each earlier finding ✅ fixed or ❌ still open, and
flips the verdict once the blockers are gone.

## Saving tokens

No Claude call without a code change · skills chosen in Python · cheaper
re-reviews · no MCP servers · structured output · per-review, per-day and
per-check caps · failing PRs parked after `max_attempts`.
"""

TROUBLE = """\
# Troubleshooting

**"another reviewer-bot is already running a check"**
A second copy of the app (or `once`, `review`) holds the lock in `data/`. Only
one check runs at a time, on purpose.

**A PR shows ⚠ failed**
Select it and read the error in the details pane. Fix the cause, then press `x`.
The full log is in `data/reviewer-bot.log` (`-v` for debug detail).

**Tests always say "not run"**
The repo needs something the bot can't provide, such as a database, AWS
credentials or `sst bind`. Add a hint to `[repos.<name>].instructions`, or accept
it (`block_on_not_run = false`).

**The machine gets slow during reviews**
Lower `[schedule].max_parallel_reviews` or `[tests].workers`.

**GitHub errors**
Run `gh auth status`. The bot uses your `gh` login for everything.

**Claude errors**
Run `claude` once by hand to check that you're logged in. Raise
`[budget].max_usd_per_review` (or set it to 0, unlimited) if a run stops with "budget exceeded"
(`error_max_budget_usd`).

**Chat (`c`) opens a new window instead of taking over the terminal**
That's the fallback on terminals that can't suspend the app (some Windows
setups). Close that window to come back.

**Windows**
Use Windows Terminal. `node_modules` is linked with directory junctions, which
need no admin rights, and the links are removed before the worktree is deleted.
"""

CUSTOMIZE = """\
# Customize

Three layers. Use the first one that's enough.

## 1. Settings (no code)

`config.toml` (team) and `config.local.toml` (you, which wins):

```toml
[verdict]
strictness = "balanced"   # strict · balanced · lenient
blocking_severities = ["important"]
block_on_test_failures = true

[prompt]
extra_instructions = "Money correctness first."

[ui]
theme = "custom"          # claude · claude-light · custom
colors = { primary = "#4F8CFF" }

[keys]                    # remap any action
check_now = "c"
```

## 2. Plugins

```sh
uv run reviewer-bot plugins               # what's loaded
uv run reviewer-bot plugins new my-check  # scaffold one
```

A plugin folder can bring:
- **config**: any fragment, merged in; its `[[skills]]` are appended;
- **review agents**: `skills/<name>/SKILL.md`, run in parallel with the others;
- **Python hooks**: `filter_prs`, `plan_tests`, `select_skills`, `prompt_extra`, `verdict`, `before_post`, `after_review`;
- **app keys**: `actions()` returns keys that run on the selected PR.

Team plugins live in `plugins/`, yours in `~/.config/reviewer-bot/plugins/`.
A broken hook is logged and skipped; it never breaks a review.

Shipped: **review-agents** (on: the shared agents) and **team-extras** (off:
an example of every hook). Full guide: `docs/PLUGINS.md`.
"""

TABS = [
    ("Keys", KEYS),
    ("Using the app", USAGE),
    ("Configuration", CONFIG),
    ("How reviews work", HOW),
    ("Customize", CUSTOMIZE),
    ("Troubleshooting", TROUBLE),
]

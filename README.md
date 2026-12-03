<div align="center">

<img src="docs/images/splash.svg" alt="reviewer-bot splash screen" width="720">

# reviewer-bot ✻

**Pull-request reviews on autopilot, powered by a team of Claude Code agents.**

Reviews the PRs that are *yours* to review, runs the tests each PR calls for, checks for regressions,<br>
and approves or requests changes from your account. When the author pushes fixes, it reviews again.

![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-D97757?style=flat-square)
![macOS · Linux · Windows](https://img.shields.io/badge/macOS%20%C2%B7%20Linux%20%C2%B7%20Windows-supported-D97757?style=flat-square)
![Claude Code agents](https://img.shields.io/badge/Claude%20Code-parallel%20agents-D97757?style=flat-square)
![Plugins](https://img.shields.io/badge/plugins-hooks%20%C2%B7%20agents%20%C2%B7%20keys-D97757?style=flat-square)
![Tests](https://img.shields.io/badge/tests-unit%20%C2%B7%20integration%20%C2%B7%20live-5FAF73?style=flat-square)
![License: MIT](https://img.shields.io/badge/license-MIT-D97757?style=flat-square)

[Quick start](#quick-start) · [How it works](#how-it-works) · [Agents](#agents) · [Keys](#keyboard) · [Make it yours](#make-it-yours) · [Docs](#docs)

</div>

---

<img src="docs/images/main.svg" alt="reviewer-bot: PR list, live agents per review, review details with findings, and the Claude activity feed">

## ✨ What you get

<table>
<tr>
<td width="50%" valign="top">

**🤖 A team of agents per PR**<br>
Python launches the review agents **in parallel**, each in its own Claude
session: correctness, security, the specialist lenses (engineering, callers,
test gaps, performance, API contracts, docs…), a test runner, and any agents
your plugins add (your team's house rules, say). Several PRs are reviewed at
once, and you can watch every agent work live.

</td>
<td width="50%" valign="top">

**🧪 The tests each PR calls for**<br>
**Unit, integration, e2e, smoke and regression** tests, planned per PR from
what it changes, at no token cost. Docs-only PRs run nothing; a migration adds
integration; a controller adds e2e. A suite the PR broke blocks the merge.

</td>
</tr>
<tr>
<td valign="top">

**⚖️ Verdicts decided in code**<br>
Claude finds problems and Python decides. Blockers mean *Request changes*;
nits mean *Approve*, with inline comments tagged by the agent that found them.
Claude itself can never write to GitHub.

</td>
<td valign="top">

**🔁 It follows up**<br>
When the author pushes, it re-reviews only what changed since, marks each
earlier finding ✅ fixed or ❌ still open, and changes its vote once the
blockers are gone. Re-requested reviews are caught too.

</td>
</tr>
<tr>
<td valign="top">

**🔋 CI, local or off**<br>
Choose where test results come from: run the planned suites **locally**, reuse
the PR's own **CI checks** (nothing runs on your laptop, and a review waits for
CI before posting), or **off**. Press `T` to switch.

**🐘 Ready for big PRs**<br>
Up to 20,000 lines of real changes. Lockfiles, snapshots and generated code
are excluded, and whole-file deletions count as one line. Past GitHub's own
diff limit, it diffs your local clone.

</td>
<td valign="top">

**💸 Tokens only where they matter**<br>
Polling GitHub is free, and so are rebases. Python picks the agents and the
tests before Claude starts. Test logs stay inside the agent that ran them, and
re-reviews only look at the new code.

</td>
</tr>
<tr>
<td valign="top">

**⌨️ A proper terminal app**<br>
Full-screen and keyboard-driven, in Claude's colours, with animations:
verdict celebrations, a live pipeline per review, a stats strip with a 14-day
sparkline. Select any text with the mouse and copy it.

</td>
<td valign="top">

**🧩 Make it yours**<br>
Settings for verdict rules, team prompts, review **language and tone**, themes
and keys. **Profiles** give each team or company its own settings and data.
**Plugins** add review agents, Python hooks and new keys, with no fork needed.

</td>
</tr>
</table>

<a id="quick-start"></a>

## 🚀 Quick start

You need [**uv**](https://docs.astral.sh/uv/), **git**, the
[**GitHub CLI**](https://cli.github.com) (signed in with `gh auth login`)
and [**Claude Code**](https://claude.com/claude-code) (run `claude` once to
sign in). It runs on macOS, Linux and Windows. Use Windows Terminal on
Windows.

```sh
git clone <this repo> reviewer-bot && cd reviewer-bot
uv run reviewer-bot init     # writes your config.local.toml, then checks your setup
uv run reviewer-bot          # start the app (q to quit)
```

> [!TIP]
> The bot starts **live**: it posts reviews as you. Want to watch it first?
> Start it with `uv run reviewer-bot --dry-run` (or set `dry_run = true`): it
> reviews everything and posts nothing. Publish one review with
> `uv run reviewer-bot post repo#N`, or press **`m`** in the app to go live;
> reviews it already made are posted as they are, with no new Claude run.

`uv run reviewer-bot doctor` checks your machine at any time: Python, git,
your `gh` login, Claude Code, your clones folder, plugins and the data folder.

It's an app you start yourself, not a background service. It checks GitHub
when it starts and then every 45 minutes; press **`r`** to check now. Prefer
the cloud? There's an experimental [routine mode](docs/ROUTINES.md).

<a id="how-it-works"></a>

## 🧭 How it works

```mermaid
flowchart LR
    A([every 45 min<br/>or press r]) --> B[gh: PRs requested from you,<br/>re-requested, or assigned to you]
    B --> C{new PR or<br/>new code?}
    C -- no --> Z([wait · no tokens spent])
    C -- yes --> P[Python plans the tests<br/>and picks the agents]
    P --> D[throwaway worktree of<br/>your clone at the PR head]
    D --> O
    subgraph O [Python starts one Claude session per agent · PRs in parallel]
        direction TB
        S1[code-review] & S2[security] & S3[house-rules] & S4[specialists] & S6[run-tests] --> M[Python merges findings]
        M -. important finding from a Sonnet agent .-> V[verifier]
    end
    O --> F{Python decides}
    F -- blockers --> G([✖ Request changes])
    F -- nits only --> H([✔ Approve + comments])
```

| Situation | Verdict |
|---|---|
| Only nits or pre-existing issues | ✔ **Approve**, findings as inline comments |
| A blocking finding: real, and likely to hit real users | ✖ **Request changes** |
| Real, but a rare edge case or hardening | ✔ **Approve**, posted as "should fix" |
| A blocker from the last review that's still unfixed | ✖ **Request changes** |
| …that the author answered ("by design") or resolved | doesn't block |
| A new problem a re-review finds on code the author didn't touch since | doesn't block |
| A test suite the PR broke | ✖ **Request changes** |
| A test that fails on the base branch too | doesn't block |
| Tests that couldn't run (no DB, no cloud credentials) | doesn't block; the review says so |

Prefer a gentler bot? `approve_event = "COMMENT"` leaves the final click to
you, and `[verdict] strictness` (`strict` · `balanced` · `lenient`) sets
how high the bar to block is
([configuration](docs/CONFIGURATION.md)).

<a id="agents"></a>

## 🤖 The agents

<img src="docs/images/agents.svg" alt="the Agents view: a review's pipeline and each agent's live state">

Press **`a`** for the agents view. Each running review shows its pipeline
(**checkout → agents → merge → verdict**) and one live row per agent: its
state, time, steps, what it's doing right now, then what it found.

| Agent | Runs when | Looks for |
|---|---|---|
| `code-review` | always | correctness bugs (Claude Code's own review skill, on your default model) |
| `security` | auth, permissions, SQL, secrets, webhooks… change | exploitable vulnerabilities the PR introduces |
| *yours* | as you configure | e.g. your team's house rules, as a private plugin ([guide](docs/PLUGINS.md)) |
| `specialists` | PRs under 3,000 lines (first review) | all the lenses below in one Sonnet pass, instead of 5–8 agents |
| `engineering` | code changes, 3,000+ lines (first review) | compatibility, error handling, idempotency, data safety, N+1 queries, observability |
| `test-gaps` | code changes, 3,000+ lines (first review) | behaviour no test would catch |
| `run-tests` | a test plan exists | runs the planned suites and reports one result per suite |
| `regression-check` | code changes, 3,000+ lines | callers outside the diff that the change breaks |
| `performance` | code changes, 3,000+ lines (first review) | N+1s, quadratic work, unbounded reads, missing indexes, memory growth |
| `accessibility` | UI files change, 3,000+ lines | WCAG: labels, keyboard access, focus, contrast, ARIA |
| `api-contract` | routes, schemas, events change, 3,000+ lines | breaking changes for API consumers, versioning |
| `dependencies` | manifests or lockfiles change, 3,000+ lines | new or upgraded packages: need, licence, risk, pinning, lockfile drift |
| `docs-drift` | code changes, 3,000+ lines (first review) | README, docs, comments and examples the change made wrong |

Agents that don't apply to a PR never start. Each agent keeps its file reads,
grep output and test logs in its own session; Python reads only their final
JSON, merges it and writes the summary, so no Claude session pays to do that.
An important finding from a Sonnet agent goes to a short **verifier** session
on your default model before it can block a PR; most reviews don't need one.
Press **`P`** on a PR to see which agents it would get, and roughly what it
would cost, before anything runs.

### Which PRs it reviews

- **Requested from you by name**, including **re-requests** after you've already reviewed. GitHub's search misses those; the bot asks for them separately.
- **Assigned to you.**
- Requests made only to a team you're in are **off** by default (`[filters] sources`).
- Drafts, your own PRs, bots (`dependabot`, `renovate`) and labels like `wip` or `no-bot-review` are skipped.

### Which tests it runs

| The PR changes… | Planned |
|---|---|
| only docs or images | nothing |
| source code | unit + regression (the existing tests of its callers) |
| migrations, SQL, repositories, queues, events | + integration |
| routes, controllers, resolvers, pages | + e2e |
| bootstrap, `package.json`, Docker, SST, CI | + smoke |
| a spec file | that spec |

Prefer your CI? With `[tests] mode = "ci"` (or `T` in the app, or `--tests ci`),
nothing runs locally: the bot reads the PR's checks, holds a finished review
while CI is still running, and posts it, without another Claude run, once CI is
done. A red CI blocks like a failed suite. `mode = "off"` skips tests entirely.

Each repo's exact commands live in `config.toml` (`[repos.<name>].test_commands`),
so Claude never has to work out how to run a repo's tests. On a re-review,
only the files changed since the last review are planned.

<a id="keyboard"></a>

## ⌨️ Keyboard

<table>
<tr><td>

| Key | |
|---|---|
| `r` | check GitHub now |
| `R` | review the selected PR now |
| `o` · `v` | open the PR · open the bot's review |
| `c` | **chat** with the Claude session that reviewed it |
| `y` · `Y` | copy the PR link · copy the whole review as Markdown |
| `x` | retry a failed PR |

</td><td>

| Key | |
|---|---|
| `a` · `d` | **agents** view · **stats** dashboard |
| `/` · `ctrl+p` | **search** PRs · **command palette** |
| `z` · `i` | snooze · ignore the PR |
| `p` | pause or resume automatic checks |
| `m` | dry run ↔ live (asks first) |
| `f` | filter: all · open · needs attention · done |
| `T` | tests: local → ci → off |
| `l` · `t` · `s` | zoom feed · theme · settings |
| `h` | **help** · `q` quit |

</td></tr>
</table>

Use `↑↓` or `j k` to move, `g`/`G` to jump to the first or last PR, and `tab`
to cycle the panes. **Drag over any text** (details, findings, the activity
feed, help) and press `ctrl+c` or `cmd+c` to copy it. With nothing selected,
`ctrl+c` quits. Every key can be remapped (`[keys]`).

<details>
<summary><b>More screenshots</b></summary>

<br>

**Stats** (`d`): reviews per day, verdicts, cost by repo, findings by agent; the bars grow in

<img src="docs/images/dashboard.svg" alt="stats dashboard">

**A verdict lands**: confetti for Approve, a shake for Request changes, while another review's agents keep working

<img src="docs/images/celebration.svg" alt="verdict celebration">

**Help** (`h`): keys, usage, configuration, how reviews work, customizing, troubleshooting

<img src="docs/images/help.svg" alt="help screen">

**Light theme** (`t`)

<img src="docs/images/light.svg" alt="light theme">

**Going live asks first** (`m`)

<img src="docs/images/confirm.svg" alt="go live confirmation">

</details>

<a id="make-it-yours"></a>

## 🧩 Make it yours

**Settings, no code.** In `config.toml` (team) or `config.local.toml` (you):

```toml
[verdict]
strictness = "balanced"                      # strict · balanced · lenient
blocking_severities = ["important"]          # which findings request changes

[prompt]
extra_instructions = "Money correctness first: cents vs dollars, rounding, currency."

[ui]
theme = "custom"
colors = { primary = "#4F8CFF" }

[keys]
check_now = "c"
```

**Plugins** are folders that can bundle config, new **review agents**,
**Python hooks** (`filter_prs`, `plan_tests`, `select_skills`, `prompt_extra`,
`verdict`, `before_post`, `after_review`) and **keys in the app**:

```sh
uv run reviewer-bot plugins                # what's loaded and what each adds
uv run reviewer-bot plugins new my-check   # scaffold a plugin, ready to edit
```

Team plugins go in `plugins/`; personal or company-private ones in
`~/.config/reviewer-bot/plugins/`, outside the repo, which is the place for
internal conventions and repo names. Two ship with the repo:
- **`review-agents`** (on): engineering, test-gaps, run-tests and regression-check.
- **`team-extras`** (off): an example of every hook. It never auto-approves migrations, keeps a JSONL review log, and adds Slack and Linear copy keys.

A broken hook is logged and skipped; it never breaks a review.
→ **[Customising guide](docs/PLUGINS.md)**

## 🛠️ Commands

```sh
uv run reviewer-bot                    # the app  (--dry-run posts nothing)
uv run reviewer-bot init | doctor      # set up · check this machine
uv run reviewer-bot once               # one check, then exit
uv run reviewer-bot status [repo#N]    # what the bot did · one PR's findings
uv run reviewer-bot review <pr-url>    # review one PR now, whatever its size
uv run reviewer-bot post repo#N        # publish one held dry-run review
uv run reviewer-bot chat repo#N        # resume that review's Claude session
uv run reviewer-bot retry repo#N       # un-park a failed PR
uv run reviewer-bot plugins [new name] # list plugins, or scaffold one
uv run reviewer-bot snooze|ignore repo#N  # hold a PR back for a while · for good
uv run reviewer-bot export [--format json] [--days 30] [-o file]  # reviews for reports
uv run reviewer-bot --profile acme     # a team's or company's own settings and data
uv run reviewer-bot config             # print and validate the merged configuration
uv run reviewer-bot routine next|submit  # experimental: run as a Claude Code routine
```

You can also ask Claude Code about the bot: open `claude` in this folder and
ask *"what did the bot review today?"* or *"why did it block shop#42?"*.

## ⚙️ Configuration

Two files, merged: `config.toml` holds the **team** defaults and is
committed; `config.local.toml` holds **your** overrides and is gitignored.
Plugin config sits in between, and your local file always wins.

```toml
# config.local.toml
checkouts_root = "~/code"               # where your clones live

[posting]
dry_run = false                         # true, or --dry-run, to post nothing

[schedule]
active_hours = "08:30-19:00"
active_days  = ["mon", "tue", "wed", "thu", "fri"]
max_parallel_reviews = 2                 # PRs reviewed at once

[tests]
workers = 2                              # --maxWorkers per test command

[budget]
max_usd_per_day = 0                      # 0 = unlimited (∞)
```

### Cost

| Setting | Default |
|---|---|
| per review | **∞** (`max_usd_per_review = 0`): a review is never cut off half-way; set a number to cap it. Large PRs get 2 hours |
| per day | **∞** (`max_usd_per_day = 0`); set a number to cap it |
| per month | **∞** (`max_usd_per_month = 0`); set a number to cap it, shown in the top bar |
| per check | 3 reviews (`max_reviews_per_cycle`); the rest queue for the next check |

The top bar shows today's and this month's spend; `status`, `export` and the
stats dashboard (`d`) break it down by model, by agent and by PR size, with
this month's pace.

How a review stays cheap without getting worse:

- **Python orchestrates.** Python starts every agent, reads its JSON, merges
  and de-duplicates findings, writes the summary and decides the verdict. No
  Claude session is paid to coordinate (`[claude] orchestrator = "python"`).
- **Right model per agent.** `code-review` runs on your default model. Every
  other agent runs on Sonnet (`model: sonnet` in its `SKILL.md`), and only
  their important findings are re-checked, by a short verifier session.
- **Agents sized to the PR.** Every agent pays to load its own context, so a
  PR under 3,000 changed lines gets one combined `specialists` agent (all
  eight lenses in one pass) instead of eight. Bigger PRs get the separate
  specialists (`min_changed_lines` / `max_changed_lines`).
- **Python does the groundwork.** Callers of changed names and the specs for
  each changed file are found with `git grep` and handed to the agents.
- **Lean sessions.** Your personal Claude settings, hooks, plugins, MCP servers
  and auto-memory stay out of review sessions; each agent would pay for them.
- **Per-model spend** is stored with every review, so you can see where it went.

### Free insights on every PR

Worked out in Python from the diff and the bot's own history, with no tokens:

- **Risk score.** Migrations, auth, money paths, deploy config, public APIs, size, code changed without tests, and blockers found in the same areas before add up to low · medium · high (◆ in the PR list; high pulses). The queue reviews the riskiest PRs first (`order = "risk"`), and a high-risk PR always gets code-review at `high` effort, so a risky 50-line PR gets more attention than a safe 2,000-line refactor.
- **Team memory.** When someone answers a finding "by design" or "won't fix", the bot remembers it for that repo and area. The agents are told, and repeats are left out, so the same unwanted comment doesn't come back every week. `reviewer-bot memory` lists what it learned.
- **Flaky specs.** A spec seen failing on the base branch too is recorded; once it's known flaky, its failures never block and the test runner stops re-checking it.
- **Overlapping PRs.** If another open PR changes the same lines, the review says so: "#123 changes the same lines in `model.ts`".
- **Split nudge.** A PR over 1,500 lines that spans several areas gets a suggestion of how to split it.

### It learns what your team acts on

Every posted finding gets an outcome, worked out in Python from GitHub and the
bot's own database, with no tokens: **fixed** (a re-review found it resolved),
**pushed back** (someone replied "won't fix" or "false positive", or resolved
the thread and merged it unchanged) or **ignored** (the PR merged with it still
open). That gives each agent, each `specialists` lens, each repo and each path
an act-on rate:

```sh
uv run reviewer-bot quality     # or press d in the app
```

Once an agent or lens has enough history (`min_samples`), the bot acts on it:
non-blocking findings from checks your team rarely acts on are posted in a
collapsed section instead of as inline comments (`demote_below`), and, if you
opt in, a check nobody acts on stops running (`skip_below`). Blocking findings
are never quieted.

### Notifications

Set `[notify] webhook_url_env` to the **name** of an environment variable that
holds a Slack, Teams, Discord or Mattermost webhook URL. You'll get a message
when a review is posted or fails. The URL never goes in a config file.

→ **[Full reference](docs/CONFIGURATION.md)**

## 🧱 Under the hood

- **Your checkout is never touched.** Each review runs in a detached `git worktree` of your clone, with `node_modules` linked in (a junction on Windows). The link is removed before the worktree is.
- **Safe by construction.** Only Python posts to GitHub; Claude's session is blocked from `gh pr review`, `gh api -X`, `git push` and `git commit`. A review is only posted if every required agent ran. Going live asks first.
- **Fast.** One GraphQL call refreshes every watched PR, diffs are fetched concurrently, and SQLite runs in WAL mode. When GitHub rate-limits the bot, it backs off for 10 minutes.
- **Remembers across machines.** Each posted review hides what was reviewed, so a new laptop or a cloud routine picks up where the bot left off instead of paying for the same review twice.
- **Durable.** SQLite keeps every PR, verdict, finding, test result, cost and Claude session. The app re-reads it every few seconds, so what you see is always current.
- **Tested.** Unit tests, plus integration tests that drive the real CLI and the real app (keys, mouse selection, agents view) against real git repos, with fake `gh` and `claude` executables speaking the real protocols. Opt-in live tests hit your real GitHub. CI runs on Linux, macOS and Windows.

<a id="docs"></a>

## 📚 Docs

| | |
|---|---|
| [Configuration](docs/CONFIGURATION.md) | every setting, team vs personal |
| [Plugins & customising](docs/PLUGINS.md) | settings, plugins, hooks, app keys |
| [Skills](docs/SKILLS.md) | the review agents; adding one or a house rule |
| [Architecture](docs/ARCHITECTURE.md) | how it works and why |
| [Routines](docs/ROUTINES.md) | experimental: run it as a scheduled Claude Code cloud task |
| [Contributing](CONTRIBUTING.md) | dev setup, checks, conventions |
| [Changelog](CHANGELOG.md) | what changed |
| [License](LICENSE) | MIT |

<div align="center">
<br>
<sub>✻ Built with <a href="https://claude.com/claude-code">Claude Code</a> and <a href="https://textual.textualize.io">Textual</a></sub>
</div>

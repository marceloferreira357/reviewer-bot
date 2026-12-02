# Customising reviewer-bot

There are three layers. Use the first one that's enough.

| Layer | For | Where |
|---|---|---|
| **Config** | Settings: schedule, budgets, filters, tests, verdict rules, prompt, theme, keys | `config.toml` (team) · `config.local.toml` (you) |
| **Plugins** | Shareable bundles: new review agents, config, Python hooks, app keys | `plugins/<name>/` (in the repo) · `~/.config/reviewer-bot/plugins/<name>/` (private: company rules, repo names, internal conventions) |
| **Code** | Anything else | a PR to this repo ([CONTRIBUTING](../CONTRIBUTING.md)) |

## Customising without code

```toml
[verdict]
blocking_severities = ["important"]     # add "pre_existing" to block on old bugs too
block_on_test_failures = true

[prompt]
extra_instructions = "Money correctness first: cents vs dollars, rounding, currency."

[posting]
approve_event = "COMMENT"               # the bot recommends; you click approve

[ui]
theme = "custom"                        # claude · claude-light · custom
colors = { primary = "#4F8CFF", background = "#0F1115" }

[keys]                                  # remap any key by its action name
check_now = "c"
help = "f1"
```

The action names you can remap are `check_now`, `review_selected`, `open_pr`,
`open_review`, `chat`, `toggle_pause`, `toggle_mode`, `cycle_filter`, `help`,
`request_quit`, `retry`, `zoom_feed`, `zoom_agents`, `toggle_theme`,
`settings`, `copy_link`, `copy_review`, `move_down`, `move_up`, `jump_top`,
`jump_bottom` and `focus_detail`.

## Plugins

```sh
uv run reviewer-bot plugins                     # what's loaded, what each adds
uv run reviewer-bot plugins new money-check     # scaffold plugins/money-check
```

A plugin is a folder:

```
money-check/
  plugin.toml                   name, description, version, enabled
  config.toml                   any config fragment, merged into the bot's config
  .claude-plugin/plugin.json    makes the folder a Claude Code plugin…
  skills/money-check/SKILL.md   …so its review agents load into every review
  hooks.py                      Python hooks (all optional)
```

The configuration is built in this order: team `config.toml` → each enabled
plugin's `config.toml` (`[[skills]]` are **appended**, tables merge key by
key) → your `config.local.toml`, which always wins. To turn a plugin off, set
`enabled = false` in its `plugin.toml`, or add it to
`[plugins] disabled = ["name"]` in your local config.

**Shipped plugins:**
- `review-agents` (on): the engineering, test-gaps, run-tests and regression-check agents.
- `team-extras` (off): an example of every hook.

### A new review agent

`skills/<agent>/SKILL.md` with `context: fork`, plus its registration in the
plugin's `config.toml`:

```toml
[[skills]]
name = "money-check:money-check"   # plugin:skill
args = "{target}"                  # the PR as a local git range
paths = ["**/billing/**", "**/*invoice*"]
on_re_review = true
```

The agent must end with a fenced JSON array of findings (`file`, `line`,
`severity`, `summary`, `failure_scenario`), or `(none)`. It runs in parallel
with the others and shows up in the app's Agents view.

### Hooks

Define any of these in `hooks.py`. `ctx` carries `cfg`, `repo`, `number`,
`url`, `title`, `author`, `changed_files` and `dry_run`.

| Hook | When | Return |
|---|---|---|
| `filter_prs(prs, ctx)` | after discovery, before tracking | the PRs to keep |
| `plan_tests(plan, ctx)` | after test planning | the plan (`plan.add(kind, reason)`) |
| `select_skills(skills, ctx)` | after agent selection | the agents to run |
| `prompt_extra(ctx)` | building the orchestrator prompt | text to add |
| `verdict(verdict, output, ctx)` | after the bot decides | the verdict (`.event`, `.blocking`) |
| `before_post(payload, ctx)` | before posting to GitHub | the payload (`body`, `event`, `comments`) |
| `after_review(result, ctx)` | after a review is recorded | nothing (notify, export, log…) |
| `actions()` | app start | a list of `Action(key, description, run)` |

An `Action`'s `run(pr, review, app)` gets the selected PR row, its last
review (or `None`), and `app.notify(text)`, `app.copy(text, what)`,
`app.open_url(url)` and `app.dry_run`. Plugin keys appear in the footer.

**Hooks can't break the bot.** An exception in a hook is logged to
`data/reviewer-bot.log`, and the review carries on as if the hook weren't
there. A plugin whose `hooks.py` fails to import is listed with its error and
contributes no hooks. Hooks run in plugin-name order; each transforming hook
receives the previous one's result.

The hooks run your code with your permissions, so review plugins like any
other code, and don't add new secrets or environment variables.

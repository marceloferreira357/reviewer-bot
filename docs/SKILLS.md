# Review agents (skills)

**Python is the orchestrator** (`[claude] orchestrator = "python"`). It decides
which agents in `[[skills]]` apply from the PR's changed files and size, then
starts each one as its own headless Claude session, **all in parallel**:

- a plugin agent (one whose `SKILL.md` Python can read) runs with its `SKILL.md`
  as the prompt, on the `model:` its frontmatter names;
- a built-in skill (`code-review`) is started through the Skill tool by one thin
  launcher session on `[claude] model`, because a forked built-in skill runs on
  its parent's model.

Python reads each agent's final JSON, merges and de-duplicates the findings,
writes the summary and decides the verdict. An agent that doesn't apply never
starts. `orchestrator = "claude"` brings back the single orchestrator session.

| Agent | Source | Runs when |
|---|---|---|
| `code-review` | built into Claude Code | every review (required) |
| `review-agents:security` | `plugins/review-agents` | changed paths match auth, permissions, SQL, migrations, secrets, controllers, webhooks… (first review only) |
| `review-agents:specialists` | `plugins/review-agents` | code changed, under 3,000 lines: every lens below in one pass (first review only) |
| `review-agents:engineering` | `plugins/review-agents` | code files changed (first review only) |
| `review-agents:test-gaps` | `plugins/review-agents` | code files changed (first review only) |
| `review-agents:run-tests` | `plugins/review-agents` | a test plan exists (required) |
| `review-agents:regression-check` | `plugins/review-agents` | code files changed |
| `review-agents:performance` | `plugins/review-agents` | code files changed (first review only) |
| `review-agents:accessibility` | `plugins/review-agents` | UI files changed: `.tsx/.jsx/.vue/.svelte/.html/.css` (first review only) |
| `review-agents:api-contract` | `plugins/review-agents` | routes, controllers, resolvers, GraphQL/OpenAPI/proto, events, SDKs (first review only) |
| `review-agents:dependencies` | `plugins/review-agents` | manifests or lockfiles changed (first review only) |
| `review-agents:docs-drift` | `plugins/review-agents` | code or config changed (first review only) |

## `[[skills]]` keys

| Key | |
|---|---|
| `name` | Skill name; plugin skills are `plugin:skill` |
| `args` | Argument string; placeholders `{target}` (the PR as a local git range) `{url}` `{effort}` `{base_ref}` `{number}` `{plan_file}` `{context_file}` (callers and specs the bot found with git grep) |
| `paths` | Globs over changed files (`**/` also matches the repo root). Empty means any change |
| `repos` | Repo names; empty means every repo |
| `on_re_review` | Also run when re-reviewing after a push |
| `required` | The review is refused (not posted) if this agent didn't run |
| `only_with_test_plan` | Only when the PR has a test plan (the test runner) |
| `min_changed_lines` | Skip on PRs smaller than this (generated files excluded). Required skills always run |
| `max_changed_lines` | Skip on PRs larger than this (`0` = no limit). Used by `specialists`, which stands in for the separate specialists on small PRs |
| `enabled` | `false` switches it off |

## Output contract

Every agent must end with one fenced JSON array of findings, or `(none)`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "important",
  "summary": "…", "failure_scenario": "…"}]
```

`severity` is `important` (blocks: request changes), `pre_existing` or `nit`.
Python tags each finding with the agent that reported it, so the GitHub
comment shows where it came from. An agent whose answer has no parseable JSON
(and no `(none)`) counts as not run; if it's `required`, the review fails and
is retried.

Important findings from agents not in `[claude] trusted_agents` (default:
`code-review`) go to a **verifier** session (`verify_model`, `verify_effort`)
that confirms, downgrades or drops each one. A finding that a stated team rule
is broken is confirmed whenever the code really breaks it.

## Your team's house rules

The most valuable agent is usually one that knows **your** conventions: the
rules your team learned from past incidents. Those rules are company
knowledge, so put them in a **private plugin** outside this repo, in
`~/.config/reviewer-bot/plugins/<company>/`:

```sh
uv run reviewer-bot plugins new acme --dir ~/.config/reviewer-bot/plugins
```

Then write `skills/house-rules/SKILL.md`. For each rule, give where it applies,
what violates it, and **why** (the incident or PR it comes from). A rule
without its reason gets misapplied. Keep each rule specific enough that a
reviewer could point at the line that breaks it. Register the agent in the
plugin's `config.toml`:

```toml
[[skills]]
name = "acme:house-rules"
args = "{target}"
```

The same private plugin is the right place for per-repo `[repos.<name>]` test
commands and instructions.

## Adding a shared agent

1. Create `plugins/<plugin>/skills/<name>/SKILL.md` with frontmatter `name`,
   `description`, `context: fork` and `agent: general-purpose`, then the
   instructions, ending with the output contract above.
2. Register it in the plugin's `config.toml` (`[[skills]]`, as above).
3. Try it on a PR without posting: `uv run reviewer-bot --dry-run review <pr url>`.
   You can also use it in your own sessions: `claude --plugin-dir plugins/<plugin>`.

Built-in skills (`code-review`, `security-review`) need only step 2. Their
answer must end with the JSON contract above for Python to read it;
`code-review` does. `security-review` runs inside the launcher and returns free
text, so the `review-agents:security` agent replaces it by default.

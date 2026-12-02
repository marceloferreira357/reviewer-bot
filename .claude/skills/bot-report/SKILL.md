---
name: bot-report
description: Answer questions about what reviewer-bot has done, such as which PRs it reviewed, their statuses, verdicts, findings, test results and spend, by reading its SQLite database. Use when asked "what did the bot review", "why did it block PR X", "how much has it cost", or for a review report.
---

# reviewer-bot report

The bot's state is in `data/reviewer-bot.sqlite3`, relative to the project root. Query it read-only:

```sh
sqlite3 -readonly -header -column data/reviewer-bot.sqlite3 "<query>"
```

Tables:
- `prs`: one row per tracked PR. Columns: url, repo, number, title, author, base_ref, status (pending | reviewing | approved | changes_requested | error | failed | dropped | merged | closed), head_sha, last_reviewed_sha, last_review_url, attempts, last_error, created_at, updated_at (ISO 8601, UTC).
- `reviews`: one row per review run. Columns: pr_id → prs.id, sha, kind (initial | re_review), verdict (APPROVE | REQUEST_CHANGES), posted (0 = dry run), review_url, summary, findings_json (a JSON array of {file, line, severity, summary, failure_scenario, source}), tests_json ({status, details, commands}), cost_usd, duration_s, session_id, skills (JSON array), created_at.

Useful queries:
- Today's reviews: `SELECT p.repo, p.number, r.verdict, r.cost_usd, r.review_url FROM reviews r JOIN prs p ON p.id = r.pr_id WHERE r.created_at >= date('now') ORDER BY r.id;`
- Why a PR was blocked: `SELECT r.findings_json, r.tests_json FROM reviews r JOIN prs p ON p.id = r.pr_id WHERE p.number = <N> ORDER BY r.id DESC LIMIT 1;`, then show the findings whose severity is `important`.
- Spend: `SELECT ROUND(SUM(cost_usd), 2) FROM reviews;`

`uv run reviewer-bot status [repo#N]` prints the same information as a table. To dig into one review, point the user to `uv run reviewer-bot chat repo#N`, which resumes the exact Claude session that did it.

Report PRs as `repo#N` with a link. Don't write to the database. Use `uv run reviewer-bot retry repo#N` to re-queue a failed PR, and only when the user asks.

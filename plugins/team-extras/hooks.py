"""team-extras: an example reviewer-bot plugin using every kind of hook."""

import json
from datetime import UTC, datetime

from reviewer_bot.plugins import Action

MIGRATION_HINTS = ("migrations/", "prisma/", ".sql")
BILLING_HINTS = ("billing", "invoice", "payment", "commission", "refund", "stripe")


def prompt_extra(ctx):
    """Point the orchestrator at money code when the PR touches it."""
    if any(h in f.lower() for f in ctx.changed_files for h in BILLING_HINTS):
        return (
            "This PR touches billing code: treat any wrong amount, unit (cents vs dollars), rounding or "
            "currency handling as important."
        )
    return ""


def verdict(verdict, output, ctx):
    """Never auto-approve a schema migration: a human signs those off."""
    if verdict.event == "APPROVE" and any(h in f for f in ctx.changed_files for h in MIGRATION_HINTS):
        verdict.event = "REQUEST_CHANGES"
        verdict.blocking.append("schema migration: needs a human DBA sign-off (team-extras policy)")
    return verdict


def after_review(result, ctx):
    """Append every review to data/review-log.jsonl, for dashboards or audits."""
    log = ctx.cfg.data_dir / "review-log.jsonl"
    row = {k: result[k] for k in ("url", "verdict", "review_url", "cost_usd", "posted")}
    row["blocking"] = len(result["blocking"])
    row["at"] = datetime.now(UTC).isoformat(timespec="seconds")
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def actions():
    def slack(pr, review, app):
        if not pr or not review:
            app.notify("No review for this PR yet.")
            return
        icon = ":white_check_mark:" if review["verdict"] == "APPROVE" else ":x:"
        app.copy(f"{icon} <{pr['url']}|{pr['repo']}#{pr['number']}> {pr['title']}: {review['summary']}", "a Slack line")

    def linear(pr, review, app):
        if not pr or not review:
            app.notify("No review for this PR yet.")
            return
        findings = json.loads(review["findings_json"])
        lines = [
            f"**Code review** of [{pr['repo']}#{pr['number']}]({pr['url']}): "
            f"{'approved' if review['verdict'] == 'APPROVE' else 'changes requested'}",
            "",
        ]
        lines += [f"- [{f['severity']}] `{f['file']}:{f.get('line') or '?'}` {f['summary']}" for f in findings]
        app.copy("\n".join(lines), "a Linear comment")

    return [Action("ctrl+s", "Copy for Slack", slack), Action("ctrl+l", "Copy for Linear", linear)]

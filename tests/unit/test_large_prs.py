from pathlib import Path

from reviewer_bot.bot import Bot, review_target
from reviewer_bot.config import DEFAULT_IGNORE, BudgetConfig, ClaudeConfig, Config
from reviewer_bot.diffutil import changed_line_count, without_ignored
from reviewer_bot.github import GhError, diff_too_large

LOCK_DIFF = (
    "diff --git a/package-lock.json b/package-lock.json\n--- a/package-lock.json\n+++ b/package-lock.json\n"
    "@@ -1,2 +1,3 @@\n"
    + "+x\n" * 500
    + "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1,1 +1,2 @@\n-a\n+b\n+c\n"
)


def test_generated_files_dont_count():
    assert changed_line_count(LOCK_DIFF) == 503
    assert changed_line_count(LOCK_DIFF, DEFAULT_IGNORE) == 3
    assert without_ignored(["package-lock.json", "src/a.ts", "a/dist/x.js", "b.snap"], DEFAULT_IGNORE) == ["src/a.ts"]


def test_review_target_is_a_local_range_excluding_only_touched_generated_files():
    assert review_target("develop", ["src/a.ts"], DEFAULT_IGNORE) == "origin/develop...HEAD"
    t = review_target("main", ["src/a.ts", "yarn.lock"], DEFAULT_IGNORE)
    assert t == "origin/main...HEAD -- . ':(exclude,glob)**/yarn.lock'"
    assert '"' not in t  # safe inside the prompt's args="..."


def test_github_406_is_recognised():
    assert diff_too_large(GhError("HTTP 406: Sorry, the diff exceeded the maximum number of lines (20000)"))
    assert not diff_too_large(GhError("HTTP 404: Not Found"))


def test_large_prs_get_the_larger_budget_and_timeout_only():
    cfg = Config(
        data_dir=Path("."),
        checkouts_root=Path("."),
        claude=ClaudeConfig(max_budget_usd=5, timeout_minutes=60),
        budget=BudgetConfig(large_pr_lines=3000, max_usd_per_large_review=15, large_pr_timeout_minutes=120),
    )
    bot = Bot.__new__(Bot)
    bot.cfg = cfg
    assert bot.claude_for(2999) is cfg.claude
    big = bot.claude_for(3001)
    assert (big.max_budget_usd, big.timeout_minutes) == (15, 120)
    assert cfg.claude.max_budget_usd == 5  # the shared config is untouched

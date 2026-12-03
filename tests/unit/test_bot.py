"""End-to-end cycle tests with fake GitHub and fake Claude: no network, no tokens."""

import contextlib
import tempfile
import unittest
from pathlib import Path

from reviewer_bot.bot import Bot
from reviewer_bot.claude_runner import ClaudeResult
from reviewer_bot.config import Config
from reviewer_bot.db import DB
from reviewer_bot.github import GhError, PullRequest

URL = "https://github.com/acme/app/pull/7"
DIFF = "diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1,1 +1,2 @@\n ctx\n+new\n"
BUG = {"file": "a.ts", "line": 2, "severity": "important", "summary": "bug"}


class FakeGitHub:
    def __init__(self):
        self.requested = [
            {"url": URL, "repo": "acme/app", "number": 7, "title": "T", "author": "dev", "is_draft": False}
        ]
        self.head, self.state, self.diff_text = "sha1", "OPEN", DIFF
        self.posted: list[dict] = []
        self.fail_post = False

    def login(self):
        return "me"

    def review_requested(self, sources=("direct", "assigned")):
        return list(self.requested)

    def prs(self, urls):
        return {u: self.pr(u) for u in urls}

    def pr(self, url):
        return PullRequest(url, "acme/app", 7, "T", "dev", self.state, False, self.head, "develop")

    def diff(self, url):
        return self.diff_text

    def post_review(self, repo, number, payload):
        if self.fail_post:
            raise GhError("boom")
        self.posted.append(payload)
        return f"https://github.com/acme/app/pull/7#review-{len(self.posted)}"


class FakeClaude:
    def __init__(self):
        self.outputs: list[dict] = []
        self.prompts: list[str] = []

    def __call__(self, cfg, prompt, cwd, plugin_dirs=(), on_activity=None):
        self.prompts.append(prompt)
        return ClaudeResult(self.outputs.pop(0), 0.5, 1.0, session_id="sess-1")


@contextlib.contextmanager
def fake_checkout(cfg, gh_bin, repo, number, sha, base_ref):
    yield Path(".")


def result(findings=(), previous=None):
    o = {
        "skills_run": ["code-review"],
        "summary": "s",
        "findings": list(findings),
        "tests": {"status": "passed", "details": "ok"},
    }
    if previous is not None:
        o["previous_findings"] = previous
    return o


class BotCycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(data_dir=Path(self.tmp.name), checkouts_root=Path(self.tmp.name))
        cfg.tests.fallback_to_ci = False  # these fakes test local mode
        cfg.claude.orchestrator = "claude"  # FakeClaude stands in for the single-session runner
        self.db = DB(cfg.db_path)
        self.gh, self.claude = FakeGitHub(), FakeClaude()
        self.bot = Bot(cfg, self.db, self.gh, runner=self.claude, checkout=fake_checkout)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def status(self):
        return self.db.get(URL)["status"]

    def test_full_lifecycle_request_changes_then_fix_then_approve(self):
        self.claude.outputs.append(result([BUG]))
        self.bot.cycle()
        self.assertEqual(self.status(), "changes_requested")
        self.assertEqual(self.gh.posted[0]["event"], "REQUEST_CHANGES")
        self.assertEqual(self.gh.posted[0]["comments"][0]["line"], 2)

        # GitHub drops the request once we review; we keep watching from the DB.
        self.gh.requested = []
        self.bot.cycle()
        self.assertEqual(len(self.claude.prompts), 1, "no new code, so no Claude call")

        # Author pushes a fix.
        self.gh.head, self.gh.diff_text = "sha2", DIFF.replace("+new", "+fixed")
        self.claude.outputs.append(result(previous=[{"id": 0, "resolved": True}]))
        self.bot.cycle()
        self.assertEqual(self.status(), "approved")
        self.assertEqual(self.gh.posted[1]["event"], "APPROVE")
        self.assertIn("RE-REVIEW", self.claude.prompts[1])
        self.assertIn("sha1", self.claude.prompts[1])
        self.assertIn("medium", self.claude.prompts[1])

        self.gh.state = "MERGED"
        self.bot.cycle()
        self.assertEqual(self.status(), "merged")

    def test_rebase_without_content_change_skips_claude(self):
        self.claude.outputs.append(result())
        self.bot.cycle()
        self.gh.head = "sha-rebased"
        self.gh.diff_text = DIFF.replace("@@ -1,1 +1,2 @@", "@@ -9,1 +9,2 @@")
        self.bot.cycle()
        self.assertEqual(len(self.claude.prompts), 1)
        self.assertEqual(self.db.get(URL)["last_reviewed_sha"], "sha-rebased")

    def test_own_and_draft_prs_are_ignored(self):
        self.gh.requested = [
            {**self.gh.requested[0], "author": "me"},
            {**self.gh.requested[0], "url": URL + "0", "is_draft": True},
        ]
        self.bot.cycle()
        self.assertEqual(self.db.all(), [])

    def test_errors_retry_then_park_as_failed(self):
        self.gh.fail_post = True
        self.claude.outputs += [result(), result(), result()]
        for _ in range(3):
            self.bot.cycle()
        self.assertEqual(self.status(), "failed")
        self.assertEqual(self.db.get(URL)["attempts"], 3)
        self.bot.cycle()
        self.assertEqual(len(self.claude.prompts), 3, "failed PRs are not retried automatically")

    def test_missing_required_skill_is_an_error_not_a_review(self):
        o = result()
        o["skills_run"] = []
        self.claude.outputs.append(o)
        self.bot.cycle()
        self.assertEqual(self.status(), "error")
        self.assertEqual(self.gh.posted, [])
        self.assertIn("code-review", self.db.get(URL)["last_error"])

    def test_session_id_is_stored_for_chat(self):
        self.claude.outputs.append(result())
        self.bot.cycle()
        self.assertEqual(self.db.last_review(self.db.get(URL)["id"])["session_id"], "sess-1")

    def test_dry_run_records_without_posting(self):
        self.bot.cfg.posting.dry_run = True
        self.claude.outputs.append(result([BUG]))
        self.bot.cycle()
        self.assertEqual(self.gh.posted, [])
        self.assertEqual(self.status(), "changes_requested")
        self.assertEqual(self.db.last_review(self.db.get(URL)["id"])["posted"], 0)

    def test_going_live_posts_the_held_dry_run_review_without_claude(self):
        self.bot.cfg.posting.dry_run = True
        self.claude.outputs.append(result([BUG]))
        self.bot.cycle()
        self.assertEqual(self.gh.posted, [])
        self.bot.cfg.posting.dry_run = False
        self.bot.cycle()
        self.assertEqual(len(self.claude.prompts), 1, "no second Claude run")
        self.assertEqual(self.gh.posted[0]["event"], "REQUEST_CHANGES")
        self.bot.cycle()
        self.assertEqual(len(self.gh.posted), 1, "posted once only")

    def test_request_removed_before_review_drops_it(self):
        self.bot.cfg.schedule.max_reviews_per_cycle = 0
        self.bot.cycle()
        self.gh.requested = []
        self.bot.cycle()
        self.assertEqual(self.status(), "dropped")


if __name__ == "__main__":
    unittest.main()

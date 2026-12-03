"""The learning loop: what authors did with each finding, scores, and the
bot quieting what nobody acts on. All Python, no Claude."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from reviewer_bot import learning
from reviewer_bot.bot import Bot
from reviewer_bot.config import Config
from reviewer_bot.db import DB
from reviewer_bot.decide import APPROVE, Verdict, build_payload
from unit.test_bot import URL, FakeGitHub

DOCS = {"file": "a.ts", "line": 3, "severity": "nit", "summary": "[docs] README row is stale", "source": "specialists"}
BUG = {"file": "a.ts", "line": 9, "severity": "important", "summary": "Off by one", "source": "code-review"}


def test_lens_key_and_path_group():
    assert learning.lens_of(DOCS) == "docs" and learning.key_of(DOCS) == "specialists [docs]"
    assert learning.key_of(BUG) == "code-review"
    assert learning.path_group("apps/api-v2/src/x.ts") == "apps/api-v2"
    assert learning.path_group("README.md") == "(root)"


def test_outcome_on_close():
    thread = {"path": "a.ts", "isResolved": False, "comments": [{"body": "**nit:** [docs] README row is stale"}]}
    assert learning.outcome_on_close(DOCS, True, []) == "ignored"
    assert learning.outcome_on_close(DOCS, False, []) == "dropped"
    reply = {**thread, "comments": [*thread["comments"], {"body": "That's by design, won't fix", "author": "dev"}]}
    assert learning.outcome_on_close(DOCS, True, [reply]) == "pushed_back"
    assert learning.outcome_on_close(DOCS, True, [{**thread, "isResolved": True}]) == "pushed_back"
    # my own follow-up replies don't count as pushback
    mine = {**thread, "comments": [*thread["comments"], {"body": "not an issue after all", "author": "me"}]}
    assert learning.outcome_on_close(DOCS, True, [mine], me="me") == "ignored"


def test_scores_and_noisy():
    rows = [("a", "fixed")] * 2 + [("a", "ignored")] * 8 + [("b", "fixed")] * 9 + [("b", "pushed_back"), ("b", "open")]
    got = {s.key: s for s in learning.scores(rows)}
    assert (got["a"].rate, got["a"].decided) == (0.2, 10)
    assert (got["b"].acted, got["b"].pushed_back, got["b"].open) == (9, 1, 1)
    assert learning.noisy(list(got.values()), min_samples=10, below=0.3) == {"a"}
    assert learning.noisy(list(got.values()), min_samples=11, below=0.3) == set()
    assert learning.noisy(list(got.values()), min_samples=1, below=0) == set()


def test_demoted_findings_are_collapsed_and_never_blocking_ones():
    findings = [dict(DOCS), dict(BUG, source="specialists", summary="[docs] important one")]
    assert learning.demote(findings, {"specialists [docs]"}) == 1
    assert findings[0].get("demoted") and not findings[1].get("demoted")
    p = build_payload(
        sha="abc",
        output={"summary": "s", "findings": findings, "tests": {}},
        verdict=Verdict(APPROVE, []),
        commentable={"a.ts": {3, 9}},
        previous=[],
        signature="",
    )
    assert [c["line"] for c in p["comments"]] == [9]
    assert "<details><summary>1 more suggestion" in p["body"] and "README row is stale" in p["body"]


class LoopTest(unittest.TestCase):
    """Through the DB and the bot: posted → re-review fixes → merge."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(data_dir=Path(self.tmp.name), checkouts_root=Path(self.tmp.name))
        self.db = DB(self.cfg.db_path)
        self.gh = FakeGitHub()
        self.gh.review_threads = lambda url: self.threads
        self.threads = []
        self.bot = Bot(self.cfg, self.db, self.gh)
        self.db.add_if_new(URL, "acme/app", 7, "T", "dev")
        self.pr = self.db.get(URL)

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def review(self, findings, posted=True, out=None, meta=None):
        rid = self.db.add_review(
            pr_id=self.pr["id"],
            sha="s",
            kind="initial",
            verdict="REQUEST_CHANGES",
            posted=posted,
            review_url=None,
            summary="",
            findings=findings,
            tests={},
            cost_usd=1.0,
            duration_s=1,
            output={"out": out or {}, "meta": meta or {}},
        )
        if posted:
            self.db.record_review(rid)
        return rid

    def outcomes(self):
        return [r[0] for r in self.db.conn.execute("SELECT outcome FROM finding_outcomes ORDER BY id")]

    def test_fixed_carried_then_settled_at_merge(self):
        first = self.review([BUG, DOCS])
        # re-review: BUG fixed, DOCS still open → carried into the new review
        self.review(
            [DOCS],
            out={"previous_findings": [{"id": 0, "resolved": True}, {"id": 1, "resolved": False}]},
            meta={"previous_review_id": first},
        )
        self.assertEqual(self.outcomes(), ["fixed", "carried", "open"])
        comment = {"body": "**nit:** [docs] README row is stale"}
        self.threads = [{"path": "a.ts", "isResolved": True, "comments": [comment]}]
        self.bot.learn_from_close(self.pr, SimpleNamespace(url=URL, state="MERGED"))
        self.assertEqual(self.outcomes(), ["fixed", "carried", "pushed_back"])

    def test_dry_run_reviews_are_not_tracked_and_backfill_picks_up_posted_ones(self):
        self.review([BUG], posted=False)
        self.assertEqual(self.outcomes(), [])
        self.db.add_review(
            pr_id=self.pr["id"],
            sha="s",
            kind="initial",
            verdict="APPROVE",
            posted=True,
            review_url=None,
            summary="",
            findings=[DOCS],
            tests={},
            cost_usd=1.0,
            duration_s=1,
        )
        self.assertEqual(self.db.backfill_outcomes(), 1)
        self.assertEqual(self.db.backfill_outcomes(), 0)
        self.assertEqual(self.outcomes(), ["open"])

    def test_closed_prs_settle_at_the_next_check(self):
        self.review([DOCS])
        self.db.update(URL, status="closed")
        self.bot.settle_closed()
        self.assertEqual(self.outcomes(), ["dropped"])

    def test_noisy_lens_is_collapsed_and_opt_in_skip(self):
        self.cfg.learning.min_samples = 3
        for _ in range(4):
            self.review([DOCS])
        self.db.conn.execute("UPDATE finding_outcomes SET outcome = 'ignored'")
        f = [dict(DOCS), dict(BUG)]
        self.assertEqual(self.bot.quiet_findings(f), 1)
        self.assertEqual(self.bot.learned_skips(), set())  # skip_below is opt-in
        self.cfg.learning.skip_below = 0.5
        self.assertEqual(self.bot.learned_skips(), {"specialists [docs]"})
        d = self.db.dashboard()
        self.assertEqual(d["outcomes"]["ignored"], 4)
        self.assertEqual(d["acted"][0].key, "specialists [docs]")

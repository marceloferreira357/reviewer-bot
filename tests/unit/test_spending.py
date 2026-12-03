"""Cost features decided in Python: size tiers, estimates, monthly budget,
the dashboard's spending section and the review-plan preview."""

import tempfile
import unittest
from pathlib import Path

from reviewer_bot.bot import Bot, tier_of
from reviewer_bot.config import Config, SkillConfig
from reviewer_bot.db import DB
from reviewer_bot.tui import PlanScreen
from unit.test_bot import URL, FakeGitHub


class SpendingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(data_dir=Path(self.tmp.name), checkouts_root=Path(self.tmp.name))
        self.cfg.tests.fallback_to_ci = False
        self.db = DB(self.cfg.db_path)
        self.gh = FakeGitHub()
        self.bot = Bot(self.cfg, self.db, self.gh)
        self.db.add_if_new(URL, "acme/app", 7, "T", "dev")
        self.pr_id = self.db.get(URL)["id"]

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def review(self, cost, tier="small", kind="initial", models=None):
        self.db.add_review(
            pr_id=self.pr_id,
            sha="s",
            kind=kind,
            verdict="APPROVE",
            posted=False,
            review_url=None,
            summary="",
            findings=[],
            tests={},
            cost_usd=cost,
            duration_s=60,
            output={"out": {}, "meta": {"tier": tier, "models": models or {}}},
        )

    def test_tiers(self):
        got = [tier_of(n) for n in (0, 199, 200, 799, 800, 2999, 3000)]
        self.assertEqual(got, ["small", "small", "medium", "medium", "large", "large", "x-large"])

    def test_estimate_uses_your_history_once_there_is_enough(self):
        self.assertEqual(self.bot.estimate("small")[0], 1.0)  # default
        self.assertAlmostEqual(self.bot.estimate("small", re_review=True)[0], 0.4)
        for c in (0.8, 1.0, 1.2):
            self.review(c)
        cost, basis = self.bot.estimate("small")
        self.assertAlmostEqual(cost, 1.0)
        self.assertIn("your last 3 small first reviews", basis)
        self.assertIn("rough default", self.bot.estimate("small", re_review=True)[1])  # kinds don't mix

    def test_monthly_budget_stops_new_reviews(self):
        self.assertEqual(self.bot.over_budget(), "")
        self.review(5.0)
        self.cfg.budget.max_usd_per_month = 5.0
        self.assertEqual(self.bot.over_budget(), "monthly budget $5 reached")
        self.assertEqual(self.bot.run_reviews([URL]), 0)

    def test_dashboard_spending(self):
        self.review(1.0, models={"claude-opus-5-5": 0.7, "claude-sonnet-5-5": 0.3})
        self.review(3.0, tier="large", models={"claude-opus-5-5": 2.0, "claude-sonnet-5-5": 1.0})
        d = self.db.dashboard()
        self.assertAlmostEqual(d["month"], 4.0)
        self.assertGreaterEqual(d["month_projected"], 4.0)
        self.assertEqual([m for m, _ in d["cost_by_model"]], ["opus", "sonnet"])
        self.assertEqual([(t, round(a, 2), n) for t, a, n in d["avg_by_tier"]], [("small", 1.0, 1), ("large", 3.0, 1)])

    def test_preview_decides_everything_without_claude(self):
        self.cfg.skills = [
            SkillConfig("code-review", required=True),
            SkillConfig("perf", min_changed_lines=800),
            SkillConfig("docs", paths=["**/*.md"]),
        ]
        p = self.bot.preview(URL)
        self.assertEqual((p["size"], p["tier"], p["kind"]), (1, "small", "first review"))
        self.assertEqual([a[0] for a in p["agents"]], ["code-review"])
        self.assertEqual(p["estimate"], 1.0)
        text = PlanScreen.render_plan(p).plain
        self.assertIn("small PR", text)
        self.assertIn("code-review", text)
        self.assertIn("Estimated cost  ~$1.00", text)


if __name__ == "__main__":
    unittest.main()


class EffortByTierTest(unittest.TestCase):
    def test_first_review_effort_can_differ_by_size(self):
        import tempfile as tf

        from reviewer_bot import config

        with tf.TemporaryDirectory() as d:
            path = Path(d) / "config.toml"
            path.write_text('[claude]\nfirst_review_effort_by_tier = { x-large = "medium" }\n')
            cfg = config.load(path, use_local=False)
            self.assertEqual(cfg.claude.first_review_effort_by_tier, {"x-large": "medium"})
            path.write_text('[claude]\nfirst_review_effort_by_tier = { huge = "medium" }\n')
            with self.assertRaises(config.ConfigError):
                config.load(path, use_local=False)

"""Zero-token PR insights: risk score, overlapping PRs, split nudge, team
memory from pushback, and known-flaky specs."""

import json
import tempfile
import unittest
from pathlib import Path

from reviewer_bot import insights, learning, reviewcontext
from reviewer_bot.bot import Bot
from reviewer_bot.config import Config
from reviewer_bot.db import DB
from reviewer_bot.decide import APPROVE, Verdict, build_payload
from unit.test_bot import URL, FakeGitHub


def diff_of(files: dict[str, tuple[int, int]]) -> str:
    """A diff touching base lines start..start+count-1 of each file, `count` added lines."""
    out = []
    for path, (start, count) in files.items():
        out += [
            f"diff --git a/{path} b/{path}",
            f"--- a/{path}",
            f"+++ b/{path}",
            f"@@ -{start},{count} +{start},{count} @@",
        ]
        out += [f"+line {i}" for i in range(count)]
    return "\n".join(out) + "\n"


# ------------------------------------------------------------ risk
def test_risky_small_pr_outranks_a_safe_big_refactor():
    risky = insights.risk(["db/migrations/0042_add.sql", "src/billing/invoice.ts", "src/auth/guard.ts"], 50)
    safe = insights.risk(["src/ui/a.tsx", "src/ui/a.test.tsx"], 2000)
    assert risky.level == "high" and safe.level in ("low", "medium")
    assert risky.score > safe.score
    assert any("migrations" in r for r in risky.reasons) and any("money" in r for r in risky.reasons)


def test_risk_counts_missing_tests_and_past_blockers():
    base = insights.risk(["src/a.ts"], 10)
    assert "no test changed" in " ".join(base.reasons)
    with_tests = insights.risk(["src/a.ts", "src/a.spec.ts"], 10)
    assert with_tests.score == base.score - 2
    assert insights.risk(["src/a.ts"], 10, past_blockers=6).score == base.score + 2


# ------------------------------------------------------------ overlaps
def test_hunks_and_overlaps():
    a = insights.hunks(diff_of({"src/x.ts": (10, 5), "src/y.ts": (1, 1)}))
    b = insights.hunks(diff_of({"src/x.ts": (12, 2), "src/y.ts": (100, 3), "src/z.ts": (1, 1)}))
    assert a["src/x.ts"] == [(10, 14)]
    assert insights.overlaps(a, b) == {"src/x.ts": "lines", "src/y.ts": "file"}
    note = insights.conflict_note([("#12 (other)", insights.overlaps(a, b))])
    assert "#12 (other) changes the same lines in `src/x.ts`" in note
    assert insights.conflict_note([("#3", {"a.ts": "file"})]) == ""


# ------------------------------------------------------------ split
def test_split_suggestion_only_for_big_multi_area_prs():
    d = diff_of({"apps/api/a.ts": (1, 900), "apps/web/b.tsx": (1, 700), "docs/c.md": (1, 20)})
    s = insights.split_suggestion(d, [], threshold=1500)
    assert "`apps/api` (900 lines)" in s and "`apps/web` (700 lines)" in s and "docs" not in s
    assert insights.split_suggestion(d, [], threshold=5000) == ""
    assert insights.split_suggestion(diff_of({"apps/api/a.ts": (1, 2000)}), [], 1500) == ""
    assert insights.split_suggestion(d, [], 0) == ""


# ------------------------------------------------------------ team memory
F = {
    "file": "apps/api/src/x.ts",
    "line": 3,
    "severity": "nit",
    "source": "specialists",
    "summary": "[engineering] The retry loop swallows the timeout error without logging it",
}


def test_pushback_reply_and_matching_rule():
    thread = {
        "path": F["file"],
        "comments": [
            {"body": "nit: " + F["summary"], "author": "me"},
            {"body": "This is by design, the caller logs it", "author": "dev"},
        ],
    }
    assert learning.pushback_reply(F, [thread], me="me") == "This is by design, the caller logs it"
    assert learning.pushback_reply(F, [{**thread, "comments": thread["comments"][:1]}], me="me") == ""
    rules = [{"id": 1, "area": "apps/api", "finding": F["summary"], "reason": "by design"}]
    again = dict(F, summary="[engineering] Retry loop swallows timeout error, nothing is logged")
    assert learning.matching_rule(again, rules)["id"] == 1
    assert learning.matching_rule(dict(again, file="apps/web/x.ts"), rules) is None
    assert learning.matching_rule(dict(F, summary="Totally different thing here"), rules) is None
    assert 'they said: "by design"' in learning.rules_text(rules)


def test_context_file_lists_rules_and_flaky_specs(tmp_path):
    text = reviewcontext.build(tmp_path, "", [], [], rules_md="- `apps/api`: rule", flaky=["a.spec.ts"])
    assert "This team does these on purpose" in text and "- `apps/api`: rule" in text
    assert "Specs that already fail on the base branch" in text and "`a.spec.ts`" in text


def test_payload_carries_notes():
    p = build_payload(
        sha="abc",
        output={"summary": "s", "findings": [], "tests": {}},
        verdict=Verdict(APPROVE, []),
        commentable={},
        previous=[],
        signature="sig",
        notes=["**Heads-up, overlapping PRs:**\n- #2"],
    )
    assert p["body"].index("Heads-up") < p["body"].index("sig")


class BotInsightsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(data_dir=Path(self.tmp.name), checkouts_root=Path(self.tmp.name))
        self.db = DB(self.cfg.db_path)
        self.gh = FakeGitHub()
        self.threads = []
        self.gh.review_threads = lambda url: self.threads
        self.bot = Bot(self.cfg, self.db, self.gh)
        self.db.add_if_new(URL, "acme/app", 7, "T", "dev")
        self.pr = self.db.get(URL)

    def tearDown(self):
        self.db.conn.close()
        self.tmp.cleanup()

    def test_pushback_before_a_re_review_becomes_a_rule_that_drops_repeats(self):
        rid = self.db.add_review(
            pr_id=self.pr["id"],
            sha="s",
            kind="initial",
            verdict="APPROVE",
            posted=True,
            review_url=None,
            summary="",
            findings=[F],
            tests={},
            cost_usd=1,
            duration_s=1,
        )
        self.db.record_review(rid)
        self.threads = [
            {
                "path": F["file"],
                "comments": [
                    {"body": F["summary"], "author": "me"},
                    {"body": "won't fix, intentional", "author": "dev"},
                ],
            }
        ]
        self.bot.learn_pushback(self.pr, URL)
        [rule] = self.db.rules("acme/app")
        self.assertEqual((rule["area"], rule["reason"]), ("apps/api", "won't fix, intentional"))
        self.assertEqual(self.db.conn.execute("SELECT outcome FROM finding_outcomes").fetchone()[0], "pushed_back")
        out = {"findings": [dict(F), dict(F, severity="important"), dict(F, file="lib/other/z.ts")]}
        self.assertEqual(self.bot.drop_remembered("acme/app", out), 1)
        self.assertEqual([f["severity"] for f in out["findings"]], ["important", "nit"])  # blockers never dropped
        self.assertEqual(self.db.rules("acme/app")[0]["hits"], 1)

    def test_flaky_specs_stop_blocking_after_being_seen_on_base(self):
        def tests(caused):
            return {
                "tests": {
                    "status": "failed",
                    "suites": [
                        {
                            "kind": "unit",
                            "status": "failed",
                            "failed_specs": ["a.spec.ts"],
                            "failures_caused_by_pr": caused,
                        }
                    ],
                }
            }

        for _ in range(2):  # seen failing on the base branch twice
            self.bot.apply_flaky(tests(False), "acme/app")
        self.assertEqual(self.db.flaky("acme/app", 2), {"a.spec.ts": 2})
        out = tests(True)  # the runner blamed the PR this time
        self.bot.apply_flaky(out, "acme/app")
        su = out["tests"]["suites"][0]
        self.assertFalse(su["failures_caused_by_pr"])
        self.assertIn("Known flaky", su["details"])
        self.assertEqual(out["tests"]["status"], "passed")

    def test_queue_goes_riskiest_first(self):
        for n, risk in ((8, 2), (9, 11), (10, None)):
            url = f"https://github.com/acme/app/pull/{n}"
            self.db.add_if_new(url, "acme/app", n, "T", "dev")
            self.db.update(url, risk=risk)
        urls = [f"https://github.com/acme/app/pull/{n}" for n in (8, 9, 10)]
        got = self.bot.by_risk(urls)  # #10 unscored: its diff is read now (FakeGitHub: 1 line, no tests)
        self.assertEqual(got[0], urls[1])
        self.assertIsNotNone(self.db.get(urls[2])["risk"])

    def test_heads_up_names_the_overlapping_pr(self):
        other = "https://github.com/acme/app/pull/9"
        self.db.add_if_new(other, "acme/app", 9, "Other thing", "sam")
        self.db.update(other, status="pending", hunks_json=json.dumps({"a.ts": [[1, 3]]}))
        pr = self.gh.pr(URL)
        notes = self.bot.heads_up(pr, diff_of({"a.ts": (2, 1)}))
        self.assertTrue(any("#9 (Other thing) changes the same lines in `a.ts`" in n for n in notes))

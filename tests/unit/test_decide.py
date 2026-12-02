import unittest

from reviewer_bot.decide import APPROVE, REQUEST_CHANGES, build_payload, decide, payload_without_inline

PASSED = {"status": "passed", "details": "2 specs green", "commands": ["npx jest a.spec.ts"]}


def out(findings=(), tests=PASSED, previous_findings=None):
    o = {"skill_ran": True, "summary": "Looks fine.", "findings": list(findings), "tests": tests}
    if previous_findings is not None:
        o["previous_findings"] = previous_findings
    return o


NIT = {"file": "src/a.ts", "line": 11, "severity": "nit", "summary": "rename"}
BUG = {
    "file": "src/a.ts",
    "line": 12,
    "severity": "important",
    "summary": "null deref",
    "failure_scenario": "x is null",
}


class DecideTest(unittest.TestCase):
    def test_nits_only_approve(self):
        self.assertEqual(decide(out([NIT]), [], False).event, APPROVE)

    def test_pre_existing_does_not_block(self):
        f = {**NIT, "severity": "pre_existing"}
        self.assertEqual(decide(out([f]), [], False).event, APPROVE)

    def test_important_finding_requests_changes(self):
        v = decide(out([NIT, BUG]), [], False)
        self.assertEqual(v.event, REQUEST_CHANGES)
        self.assertEqual(len(v.blocking), 1)

    def test_test_failure_caused_by_pr_blocks(self):
        t = {"status": "failed", "details": "a.spec fails", "failures_caused_by_pr": True}
        self.assertEqual(decide(out(tests=t), [], False).event, REQUEST_CHANGES)

    def test_failure_also_on_base_does_not_block(self):
        t = {"status": "failed", "details": "flaky on develop too", "failures_caused_by_pr": False}
        self.assertEqual(decide(out(tests=t), [], False).event, APPROVE)

    def test_not_run_blocks_only_when_configured(self):
        t = {"status": "not_run", "details": "no db"}
        self.assertEqual(decide(out(tests=t), [], False).event, APPROVE)
        self.assertEqual(decide(out(tests=t), [], True).event, REQUEST_CHANGES)

    def test_unresolved_previous_blocker_still_blocks(self):
        prev = [BUG, NIT]
        o = out(previous_findings=[{"id": 0, "resolved": False}, {"id": 1, "resolved": False}])
        v = decide(o, prev, False)
        self.assertEqual(v.event, REQUEST_CHANGES)
        self.assertEqual(len(v.blocking), 1)  # the unresolved nit does not block

    def test_resolved_previous_blocker_approves(self):
        o = out(previous_findings=[{"id": 0, "resolved": True}])
        self.assertEqual(decide(o, [BUG], False).event, APPROVE)


class PayloadTest(unittest.TestCase):
    def test_lines_outside_the_diff_move_to_the_body(self):
        outside = {**NIT, "line": 500, "summary": "outside"}
        o = out([NIT, outside])
        p = build_payload(
            sha="abc123def456",
            output=o,
            verdict=decide(o, [], False),
            commentable={"src/a.ts": {11}},
            previous=[],
            signature="sig",
        )
        self.assertEqual([c["line"] for c in p["comments"]], [11])
        self.assertIn("outside", p["body"])
        self.assertEqual(p["event"], APPROVE)
        self.assertEqual(p["commit_id"], "abc123def456")
        self.assertTrue(p["body"].startswith("<!-- reviewer-bot -->"))
        self.assertTrue(p["body"].endswith("sig"))

    def test_re_review_lists_resolution_of_previous_findings(self):
        o = out(previous_findings=[{"id": 0, "resolved": True}])
        p = build_payload(
            sha="abc", output=o, verdict=decide(o, [BUG], False), commentable={}, previous=[BUG], signature=""
        )
        self.assertIn("✅", p["body"])
        self.assertIn("null deref", p["body"])

    def test_fallback_moves_inline_comments_into_body(self):
        o = out([NIT])
        p = build_payload(
            sha="abc", output=o, verdict=decide(o, [], False), commentable={"src/a.ts": {11}}, previous=[], signature=""
        )
        f = payload_without_inline(p)
        self.assertEqual(f["comments"], [])
        self.assertIn("src/a.ts:11", f["body"])


class PostingOptionsTest(unittest.TestCase):
    def test_soft_events_and_blockers_only(self):
        o = out([NIT, BUG])
        v = decide(o, [], False)
        p = build_payload(
            sha="abc",
            output=o,
            verdict=v,
            commentable={"src/a.ts": {11, 12}},
            previous=[],
            signature="",
            request_changes_event="COMMENT",
            min_comment_severity="important",
        )
        self.assertEqual(p["event"], "COMMENT")
        self.assertEqual([c["line"] for c in p["comments"]], [12])
        self.assertEqual(v.event, REQUEST_CHANGES)

    def test_inline_comments_off_moves_everything_to_body(self):
        o = out([NIT])
        p = build_payload(
            sha="abc",
            output=o,
            verdict=decide(o, [], False),
            commentable={"src/a.ts": {11}},
            previous=[],
            signature="",
            inline_comments=False,
        )
        self.assertEqual(p["comments"], [])
        self.assertIn("rename", p["body"])


if __name__ == "__main__":
    unittest.main()


def test_suites_block_only_on_failures_the_pr_caused():
    from reviewer_bot.decide import decide, tests_section

    t = {
        "status": "failed",
        "details": "",
        "suites": [
            {"kind": "unit", "status": "passed", "details": "ok"},
            {
                "kind": "integration",
                "status": "failed",
                "details": "flaky on develop too",
                "failures_caused_by_pr": False,
            },
            {"kind": "regression", "status": "not_run", "details": "no callers"},
        ],
    }
    assert decide({"findings": [], "tests": t}, [], False).event == "APPROVE"
    assert "| ⚠️ | integration | — | Not caused by this PR. flaky on develop too |" in tests_section(t)
    t["suites"][1]["failures_caused_by_pr"] = True
    v = decide({"findings": [], "tests": t}, [], False)
    assert v.event == "REQUEST_CHANGES" and v.blocking == ["integration tests fail: flaky on develop too"]
    table = tests_section(t)
    assert "| ❌ | integration |" in table and "| ⏭️ | regression |" in table


def test_all_suites_not_run_blocks_only_when_configured():
    from reviewer_bot.decide import decide

    t = {
        "status": "not_run",
        "details": "no DB",
        "suites": [{"kind": "integration", "status": "not_run", "details": "x"}],
    }
    assert decide({"findings": [], "tests": t}, [], False).event == "APPROVE"
    assert decide({"findings": [], "tests": t}, [], True).event == "REQUEST_CHANGES"

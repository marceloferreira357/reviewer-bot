import pytest

from reviewer_bot.claude_runner import build_prompt
from reviewer_bot.config import TestsConfig
from reviewer_bot.testplan import KINDS, plan_tests, suite_of

ALL = list(KINDS)


def kinds(files, enabled=ALL, rules=None):
    return list(plan_tests(files, enabled, rules).kinds)


def test_docs_only_pr_runs_no_tests():
    p = plan_tests(["README.md", "docs/a.png", "CHANGELOG.md"], ALL)
    assert p.empty and "docs" in p.note


def test_plain_source_change_gets_unit_and_regression():
    assert kinds(["src/billing/fees.ts"]) == ["unit", "regression"]


@pytest.mark.parametrize(
    "path, kind",
    [
        ("apps/api/prisma/migrations/2026/migration.sql", "integration"),
        ("src/bookings/booking.repository.ts", "integration"),
        ("src/events/booking-created.consumer.ts", "integration"),
        ("src/bookings/bookings.controller.ts", "e2e"),
        ("src/graphql/booking.resolver.ts", "e2e"),
        ("apps/agency-portal/pages/bookings.tsx", "e2e"),
        ("apps/api/src/main.ts", "smoke"),
        ("package.json", "smoke"),
        ("sst.config.ts", "smoke"),
    ],
)
def test_change_kind_adds_the_right_suite(path, kind):
    assert kind in kinds([path])


def test_changed_specs_are_run_in_their_own_kind():
    p = plan_tests(
        [
            "apps/e2e/tests/smoke/customer/login.smoke.spec.ts",
            "apps/api/test/bookings.e2e-spec.ts",
            "src/a.spec.ts",
        ],
        ALL,
    )
    assert p.changed_tests == {
        "smoke": ["apps/e2e/tests/smoke/customer/login.smoke.spec.ts"],
        "e2e": ["apps/api/test/bookings.e2e-spec.ts"],
        "unit": ["src/a.spec.ts"],
    }
    assert "regression" not in p.kinds  # only specs changed: no callers to protect


def test_disabled_kinds_are_dropped_with_a_reason():
    p = plan_tests(["src/x.controller.ts"], ["unit", "regression"])
    assert list(p.kinds) == ["unit", "regression"] and "e2e" in p.skipped


def test_repo_rules_add_kinds():
    rules = [{"paths": ["apps/e2e/**"], "kinds": ["e2e", "smoke"], "reason": "e2e suite changed"}]
    # A page object is e2e test code: e2e + the rule's smoke, no unit/regression of app code.
    assert kinds(["apps/e2e/page-objects/login.ts"], rules=rules) == ["e2e", "smoke"]
    assert kinds(["apps/e2e/playwright.config.ts"], rules=rules)[:2] == ["e2e", "smoke"]


def test_kind_order_is_stable():
    assert kinds(["src/x.controller.ts", "db/migrations/1.sql", "Dockerfile"]) == [
        "unit",
        "integration",
        "e2e",
        "smoke",
        "regression",
    ]


@pytest.mark.parametrize(
    "path, kind",
    [
        ("tests/smoke/a.spec.ts", "smoke"),
        ("apps/e2e/x.spec.ts", "e2e"),
        ("test/integration/a.spec.ts", "integration"),
        ("src/a.test.ts", "unit"),
    ],
)
def test_suite_of_path(path, kind):
    assert suite_of(path) == kind


def _prompt(no_tests_reason=""):
    return build_prompt(
        url="U",
        title="T",
        author="a",
        base_ref="develop",
        sha="s",
        skills=[("code-review", "x"), ("review-agents:run-tests", "/p.json")],
        repo_instructions="",
        prev_sha=None,
        previous=[],
        no_tests_reason=no_tests_reason,
    )


def test_orchestrator_launches_all_agents_in_one_message_and_takes_tests_from_run_tests():
    p = _prompt()
    assert "ALL IN ONE MESSAGE" in p and 'skill="review-agents:run-tests" args="/p.json"' in p
    assert "the run-tests agent returned ({status, details, suites})" in p
    assert "tail -n" not in p  # test-running details live in the agent, not here


def test_no_test_plan_means_no_tests_rule():
    p = _prompt("docs/assets-only change: no tests to run")
    assert "no tests were planned" in p and "suites to []" in p


def test_plan_document_carries_kinds_commands_and_limits():
    from reviewer_bot.testplan import plan_document

    plan = plan_tests(["src/a.controller.ts", "src/a.spec.ts"], ALL)
    doc = plan_document(plan, TestsConfig(), {"e2e": "npx jest -c e2e {spec}"}, "develop", "origin/develop...HEAD")
    assert set(doc["kinds"]) == {"unit", "e2e", "regression"}
    assert doc["kinds"]["e2e"]["command"] == "npx jest -c e2e {spec}"
    assert doc["kinds"]["unit"]["changed_specs"] == ["src/a.spec.ts"]
    assert doc["limits"] == {"max_spec_files_per_kind": 5, "workers": 2, "output_tail_lines": 60, "timeout_minutes": 15}
    assert doc["diff_target"] == "origin/develop...HEAD"

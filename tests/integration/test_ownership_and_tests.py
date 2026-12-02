"""Which PRs are yours, and which tests each review is told to run."""

from integration.world import review_output
from reviewer_bot import cli
from reviewer_bot.db import DB

TEAM_AGENTS = """
[[skills]]
name = "code-review"
args = "{effort} {target}"
required = true

[[skills]]
name = "review-agents:run-tests"
args = "{plan_file}"
only_with_test_plan = true
required = true
"""


def once(world, *extra):
    return cli.main(["--config", str(world.config_path), *extra, "once"])


def prompt_of(call):
    return call["argv"][call["argv"].index("-p") + 1]


def plan_of(world, n):
    import json

    return json.loads((world.data / "plans" / f"acme__app-pr{n}.json").read_text())


def test_only_prs_requested_from_you_or_assigned_to_you(world):
    world.open_pr(1, "1\n", source="direct")
    world.open_pr(2, "2\n", source="assigned")
    world.open_pr(3, "3\n", source="team")  # requested from a team you're in: not yours
    world.respond(1, {"output": review_output()})
    world.respond(2, {"output": review_output()})
    once(world)
    reviewed = {c["url"] for c in world.claude_calls()}
    assert reviewed == {world.url(1), world.url(2)}
    assert DB(world.data / "reviewer-bot.sqlite3").get(world.url(3)) is None


def test_team_requests_can_be_opted_in(world):
    world.config_path.write_text(world.config_path.read_text() + '\n[filters]\nsources = ["direct", "team"]\n')
    world.open_pr(3, "3\n", source="team")
    world.respond(3, {"output": review_output()})
    once(world)
    assert [c["url"] for c in world.claude_calls()] == [world.url(3)]


def test_each_pr_gets_the_tests_its_changes_call_for(world):
    world.write_config(TEAM_AGENTS)
    world.open_pr(
        1,
        files={
            "src/bookings/bookings.controller.ts": "export class C {}\n",
            "db/migrations/001.sql": "ALTER TABLE x ADD y INT;\n",
        },
    )
    world.open_pr(2, files={"README.md": "# docs\n"})
    world.respond(1, {"output": review_output(skills=("code-review", "review-agents:run-tests"))})
    world.respond(2, {"output": review_output()})
    once(world)
    assert set(plan_of(world, 1)["kinds"]) == {"unit", "integration", "e2e", "regression"}
    by_url = {c["url"]: prompt_of(c) for c in world.claude_calls()}
    assert 'skill="review-agents:run-tests"' in by_url[world.url(1)]  # tests run by an agent
    assert "review-agents:run-tests" not in by_url[world.url(2)]  # docs only: no test agent
    assert "no tests were planned" in by_url[world.url(2)]


def test_re_review_plans_tests_from_the_delta_only(world):
    world.open_pr(
        1,
        files={
            "src/bookings/bookings.controller.ts": "export class C {}\n",
            "src/bookings/price.ts": "export const p = 1;\n",
        },
    )
    world.respond(
        1,
        {
            "output": review_output(
                [
                    {
                        "file": "src/bookings/price.ts",
                        "line": 1,
                        "severity": "important",
                        "summary": "wrong price",
                        "source": "code-review",
                    }
                ]
            )
        },
    )
    once(world)
    assert "e2e" in plan_of(world, 1)["kinds"]

    world.push(1, files={"src/bookings/price.ts": "export const p = 2;\n"})  # fix only the unit-level file
    world.respond(1, {"output": review_output(previous=[{"id": 0, "resolved": True}])})
    once(world)
    kinds = plan_of(world, 1)["kinds"]
    assert "unit" in kinds and "e2e" not in kinds  # the controller didn't change again


def test_suite_results_reach_the_review_and_block_on_a_broken_suite(world):
    world.open_pr(1, files={"src/a.repository.ts": "export const r = 1;\n"})
    tests = {
        "status": "failed",
        "details": "integration failed",
        "suites": [
            {"kind": "unit", "status": "passed", "specs": ["src/a.repository.spec.ts"], "details": "8 passed"},
            {
                "kind": "integration",
                "status": "failed",
                "specs": ["test/a.int.spec.ts"],
                "details": "insert violates FK",
                "failures_caused_by_pr": True,
            },
            {"kind": "regression", "status": "passed", "specs": ["src/b.spec.ts"], "details": "3 passed"},
        ],
    }
    world.respond(1, {"output": review_output(tests=tests)})
    once(world)
    body = world.posted()[0]["payload"]["body"]
    assert world.posted()[0]["payload"]["event"] == "REQUEST_CHANGES"
    assert "| ❌ | integration | `test/a.int.spec.ts` | insert violates FK |" in body
    assert "integration tests fail" in body


def test_a_re_requested_review_is_picked_up(world):
    """You reviewed it by hand, the author pushed a fix and re-requested you:
    GitHub search doesn't list it, but the bot must."""
    world.open_pr(5, "5\n", source="rerequested")
    world.open_pr(6, "6\n", source="reviewed")  # you reviewed it, nobody re-requested
    world.respond(5, {"output": review_output()})
    once(world)
    assert [c["url"] for c in world.claude_calls()] == [world.url(5)]

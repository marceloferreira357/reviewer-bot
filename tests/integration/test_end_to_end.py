"""The whole bot through its CLI, with real git, real SQLite, real
subprocesses, and fake gh/claude executables."""

import json
import os
import time

from integration.world import review_output
from reviewer_bot import cli
from reviewer_bot.db import DB

BUG = {
    "file": "a.ts",
    "line": 1,
    "severity": "important",
    "summary": "a is wrong",
    "failure_scenario": "x",
    "source": "code-review",
}
NIT = {"file": "a.ts", "line": 1, "severity": "nit", "summary": "rename a", "source": "review-agents:engineering"}
OUTSIDE = {"file": "other.ts", "line": 99, "severity": "nit", "summary": "elsewhere", "source": "code-review"}


def once(world, *extra):
    return cli.main(["--config", str(world.config_path), *extra, "once"])


def db(world):
    return DB(world.data / "reviewer-bot.sqlite3")


def test_first_review_posts_request_changes_from_a_real_worktree(world):
    sha = world.open_pr(7)
    world.respond(7, {"output": review_output([BUG, NIT, OUTSIDE])})

    assert once(world) == 0

    [post] = world.posted()
    p = post["payload"]
    assert post["endpoint"] == "repos/acme/app/pulls/7/reviews"
    assert p["event"] == "REQUEST_CHANGES" and p["commit_id"] == sha
    assert [c["line"] for c in p["comments"]] == [1, 1]  # both anchored on the diff
    assert "_(engineering)_" in p["comments"][1]["body"]  # source tag
    assert "elsewhere" in p["body"]  # outside the diff → body
    assert "\n\nsig\n\n<!-- reviewer-bot-state:" in p["body"]  # signature, then the hidden state
    from reviewer_bot.decide import decode_state

    state = decode_state(p["body"])
    assert state["sha"] == sha and state["verdict"] == "REQUEST_CHANGES" and state["findings"][0]["summary"]

    [call] = world.claude_calls()
    assert call["head"] == sha  # Claude saw the PR head
    assert call["node_modules_linked"]  # deps were linked in
    assert "worktrees" in call["cwd"]
    assert not os.path.exists(call["cwd"])  # and the worktree is gone
    assert (world.clone / "WIP.txt").read_text() == "your uncommitted work\n"
    assert (world.clone / "node_modules" / "dep" / "index.js").exists()  # never deleted through the link

    row = db(world).get(world.url(7))
    assert row["status"] == "changes_requested" and row["last_reviewed_sha"] == sha
    assert row["last_review_url"].endswith("#1")


def test_author_pushes_a_fix_and_the_re_review_approves(world):
    first = world.open_pr(7)
    world.respond(7, {"output": review_output([BUG])})
    once(world)
    world.unrequest(7)  # GitHub drops the request once we've reviewed

    once(world)
    assert len(world.claude_calls()) == 1  # nothing changed → no Claude

    second = world.push(7, "export const a = 3;\n")
    world.respond(7, {"output": review_output(previous=[{"id": 0, "resolved": True}])})
    once(world)

    posts = world.posted()
    assert [p["payload"]["event"] for p in posts] == ["REQUEST_CHANGES", "APPROVE"]
    assert "✅" in posts[1]["payload"]["body"]
    prompt = world.claude_calls()[1]["argv"][world.claude_calls()[1]["argv"].index("-p") + 1]
    assert "RE-REVIEW" in prompt and first in prompt
    assert 'args="medium ' in prompt  # cheaper effort on re-review
    assert db(world).get(world.url(7))["last_reviewed_sha"] == second


def test_unresolved_blocker_keeps_requesting_changes(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output([BUG])})
    once(world)
    world.push(7, "export const a = 4;\n")
    world.respond(7, {"output": review_output(previous=[{"id": 0, "resolved": False}])})
    once(world)
    assert world.posted()[1]["payload"]["event"] == "REQUEST_CHANGES"
    assert "still open" in world.posted()[1]["payload"]["body"]


def test_merged_pr_stops_being_watched(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output()})
    once(world)
    world.set_pr(7, state="MERGED")
    once(world)
    assert db(world).get(world.url(7))["status"] == "merged"
    assert len(world.claude_calls()) == 1


def test_parallel_reviews_overlap_and_share_one_clone_safely(world):
    text = world.config_path.read_text().replace("max_parallel_reviews = 1", "max_parallel_reviews = 3")
    world.config_path.write_text(text)
    for n in (7, 8, 9):
        world.open_pr(n, f"export const a = {n};\n")
        world.respond(n, {"output": review_output(), "sleep": 1.5})

    t0 = time.monotonic()
    assert once(world) == 0
    elapsed = time.monotonic() - t0

    assert len(world.posted()) == 3
    assert {c["url"] for c in world.claude_calls()} == {world.url(n) for n in (7, 8, 9)}
    assert elapsed < 4.4, f"reviews did not overlap ({elapsed:.1f}s for 3 × 1.5s)"
    assert all(db(world).get(world.url(n))["status"] == "approved" for n in (7, 8, 9))


def test_claude_failures_retry_then_park_and_never_post(world):
    world.open_pr(7)
    world.respond(7, {"no_result": True}, {"is_error": True, "result": "boom"}, {"no_result": True})
    for _ in range(3):
        once(world)
    row = db(world).get(world.url(7))
    assert row["status"] == "failed" and row["attempts"] == 3
    assert world.posted() == []
    once(world)
    assert len(world.claude_calls()) == 3  # parked: no fourth attempt

    assert cli.main(["--config", str(world.config_path), "retry", "app#7"]) == 0
    world.respond(7, {"output": review_output()})
    once(world)
    assert db(world).get(world.url(7))["status"] == "approved"


def test_review_is_refused_when_the_required_skill_did_not_run(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output(skills=())})
    once(world)
    row = db(world).get(world.url(7))
    assert row["status"] == "error" and "code-review" in row["last_error"]
    assert world.posted() == []


def test_github_rejecting_an_inline_anchor_falls_back_to_the_body(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output([NIT])})
    world.fail_posts("422-inline")
    once(world)
    [post] = world.posted()
    assert post["payload"]["comments"] == [] and "rename a" in post["payload"]["body"]


def test_daily_budget_stops_new_reviews(world):
    text = world.config_path.read_text() + "\n[budget]\nmax_usd_per_day = 1.0\n"
    world.config_path.write_text(text)
    world.open_pr(7)
    world.open_pr(8, "export const a = 8;\n")
    world.respond(7, {"output": review_output(), "cost": 1.5})
    world.respond(8, {"output": review_output()})
    once(world)
    assert len(world.claude_calls()) == 1
    assert db(world).get(world.url(8))["status"] == "pending"


def test_huge_pr_is_skipped_without_claude(world):
    world.config_path.write_text(world.config_path.read_text() + "\n[filters]\nmax_changed_lines = 1\n")
    world.open_pr(7, "x\ny\nz\n")
    once(world)
    assert world.claude_calls() == []
    row = db(world).get(world.url(7))
    assert row["status"] == "skipped" and "max_changed_lines" in row["last_error"]


def test_filters_drafts_labels_bots_and_own_prs(world):
    world.open_pr(1, "1\n", draft=True)
    world.open_pr(2, "2\n", labels=["WIP"])
    world.open_pr(3, "3\n", author="dependabot[bot]")
    world.open_pr(4, "4\n", author="me")
    once(world)
    assert db(world).all() == [] and world.claude_calls() == []


def test_dry_run_then_live_posts_the_held_review_without_claude(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output([BUG])})
    once(world, "--dry-run")
    assert world.posted() == []
    once(world)
    once(world)
    assert len(world.posted()) == 1 and len(world.claude_calls()) == 1
    assert world.posted()[0]["payload"]["event"] == "REQUEST_CHANGES"


def test_rebase_without_content_change_is_free(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output()})
    once(world)
    world.set_pr(7, headRefOid="f" * 40)  # new head, same diff content
    once(world)
    assert len(world.claude_calls()) == 1
    assert db(world).get(world.url(7))["last_reviewed_sha"] == "f" * 40


def test_soft_posting_mode_comments_instead_of_voting(world):
    world.config_path.write_text(
        world.config_path.read_text().replace(
            "[posting]\n",
            '[posting]\napprove_event = "COMMENT"\nrequest_changes_event = "COMMENT"\n'
            'min_comment_severity = "important"\n',
        )
    )
    world.open_pr(7)
    world.respond(7, {"output": review_output([BUG, NIT])})
    once(world)
    p = world.posted()[0]["payload"]
    assert p["event"] == "COMMENT"
    assert [c["body"] for c in p["comments"]] == [c for c in [p["comments"][0]["body"]]] and len(p["comments"]) == 1
    assert db(world).get(world.url(7))["status"] == "changes_requested"  # logical verdict kept


def test_a_second_instance_is_locked_out(world):
    from reviewer_bot import compat, config

    cfg = config.load(world.config_path)
    with compat.FileLock(cfg.lock_path):
        assert once(world) == 1


def test_status_and_config_commands(world, capsys):
    world.open_pr(7)
    world.respond(7, {"output": review_output([BUG])})
    once(world)
    capsys.readouterr()
    assert cli.main(["--config", str(world.config_path), "status"]) == 0
    assert "app#7" in capsys.readouterr().out
    assert cli.main(["--config", str(world.config_path), "status", "app#7"]) == 0
    assert "a is wrong" in capsys.readouterr().out
    assert cli.main(["--config", str(world.config_path), "config"]) == 0
    assert "config is valid" in capsys.readouterr().out


def test_invalid_config_exits_2(world, capsys):
    world.config_path.write_text(world.config_path.read_text() + "\n[tests]\nworkers = 99\n")
    assert cli.main(["--config", str(world.config_path), "once"]) == 2
    assert "tests.workers" in capsys.readouterr().err


def test_big_deletion_pr_is_not_skipped(world):
    """Deleting 66 specs (2,666 lines) is not a 2,666-line review."""
    world.config_path.write_text(world.config_path.read_text() + "\n[filters]\nmax_changed_lines = 50\n")
    from integration.world import git

    git(world.author, "checkout", "-q", "main")
    (world.author / "old_specs").mkdir()
    for i in range(5):
        (world.author / "old_specs" / f"s{i}.spec.ts").write_text("".join(f"line {j}\n" for j in range(40)))
    git(world.author, "add", "-A")
    git(world.author, "commit", "-q", "-m", "specs")
    git(world.author, "push", "-q", "origin", "main")
    git(world.author, "checkout", "-q", "-B", "pr9", "main")
    git(world.author, "rm", "-q", "-r", "old_specs")
    git(world.author, "commit", "-q", "-m", "remove specs")
    git(world.author, "push", "-q", "-f", "origin", "HEAD:refs/pull/9/head")
    sha = git(world.author, "rev-parse", "HEAD")
    diff = git(world.author, "diff", "main...HEAD") + "\n"
    url = world.url(9)

    def upd(st):
        st["prs"][url] = {
            "title": "remove specs",
            "author": {"login": "dev"},
            "state": "OPEN",
            "isDraft": False,
            "headRefOid": sha,
            "baseRefName": "main",
        }
        st["diffs"][url] = diff
        st["search"].append(
            {
                "url": url,
                "number": 9,
                "title": "remove specs",
                "author": {"login": "dev"},
                "isDraft": False,
                "repository": {"nameWithOwner": world.repo},
                "labels": [],
            }
        )

    world._edit(world.gh_state, upd)
    world.respond(9, {"output": review_output()})
    once(world)
    assert db(world).get(url)["status"] == "approved"  # 200 deleted lines count as 5


def test_too_large_pr_waits_then_R_reviews_it_anyway(world):
    world.config_path.write_text(world.config_path.read_text() + "\n[filters]\nmax_changed_lines = 1\n")
    world.open_pr(7, "x\ny\nz\n")
    once(world)
    once(world)  # re-measured, still too large, no Claude
    assert world.claude_calls() == [] and db(world).get(world.url(7))["status"] == "skipped"
    world.respond(7, {"output": review_output()})
    assert cli.main(["--config", str(world.config_path), "review", world.url(7)]) == 0
    assert db(world).get(world.url(7))["status"] == "approved"


def test_a_pr_too_large_for_github_is_diffed_from_the_clone(world):
    """GitHub returns HTTP 406 past ~20,000 lines; the bot must still review it."""
    sha = world.open_pr(7, files={"src/a.ts": "export const a = 9;\n", "package-lock.json": '{"x": 1}\n'})
    world._edit(world.gh_state, lambda st: st.update(diff_too_large=[world.url(7)]))
    world.respond(7, {"output": review_output([{**BUG, "file": "src/a.ts"}])})
    assert once(world) == 0

    [call] = world.claude_calls()
    assert call["head"] == sha
    prompt = call["argv"][call["argv"].index("-p") + 1]
    target = "origin/main...HEAD -- . ':(exclude,glob)**/package-lock.json'"
    assert f'args="high {target}"' in prompt  # skills read the local range
    [post] = world.posted()
    assert post["payload"]["event"] == "REQUEST_CHANGES"
    assert [c["line"] for c in post["payload"]["comments"]] == [1]  # anchored via the clone's diff

    # The exclusion really works in git: the lockfile is not in what the skills read.
    from integration.world import git

    git(world.clone, "fetch", "-q", "origin", "pull/7/head")
    git(world.clone, "checkout", "-q", "--detach", "FETCH_HEAD")
    out = git(world.clone, "diff", "origin/main...HEAD", "--", ".", ":(exclude,glob)**/package-lock.json")
    assert "src/a.ts" in out and "package-lock.json" not in out
    git(world.clone, "checkout", "-q", "-")


def test_a_quiet_check_refreshes_all_watched_prs_in_one_github_call(world):
    for n in range(1, 7):
        world.open_pr(n, f"export const a = {n};\n")
        world.respond(n, {"output": review_output()})
    once(world)
    once(world)  # 3 reviews per check by default
    assert len(world.claude_calls()) == 6
    before = world.gh()
    once(world)  # nothing changed
    after = world.gh()
    assert after.get("graphql_batches", 0) - before.get("graphql_batches", 0) == 1
    assert after.get("pr_views", 0) == before.get("pr_views", 0)  # no per-PR `gh pr view` on a quiet check
    assert len(world.claude_calls()) == 6


def test_post_publishes_one_held_review_and_refuses_after_a_push(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output([BUG])})
    once(world, "--dry-run")
    assert world.posted() == []
    assert cli.main(["--config", str(world.config_path), "post", "app#7"]) == 0
    assert [p["payload"]["event"] for p in world.posted()] == ["REQUEST_CHANGES"]
    assert cli.main(["--config", str(world.config_path), "post", "app#7"]) == 0  # idempotent
    assert len(world.posted()) == 1

    world.open_pr(8, "export const a = 8;\n")
    world.respond(8, {"output": review_output()})
    once(world, "--dry-run")
    world.push(8, "export const a = 88;\n")  # code moved on
    assert cli.main(["--config", str(world.config_path), "post", "app#8"]) == 1
    assert len(world.posted()) == 1


def test_snooze_ignore_and_export(world, capsys):
    base = ["--config", str(world.config_path)]
    original = world.config_path.read_text()
    # Track two PRs without reviewing them: both are "too large" for a moment.
    world.config_path.write_text(original + "\n[filters]\nmax_changed_lines = 1\n")
    world.open_pr(7, "x\ny\n")
    world.open_pr(8, "p\nq\n")
    once(world)
    world.config_path.write_text(original)
    assert cli.main([*base, "snooze", "app#7"]) == 0
    assert cli.main([*base, "ignore", "app#8"]) == 0
    once(world)
    assert world.claude_calls() == []  # neither is reviewed

    assert cli.main([*base, "snooze", "app#7", "--off"]) == 0
    world.respond(7, {"output": review_output([BUG])})
    once(world)
    assert [c["url"] for c in world.claude_calls()] == [world.url(7)]  # awake: reviewed; 8 still ignored

    capsys.readouterr()
    assert cli.main([*base, "export", "--format", "json"]) == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["pr"] == 7 and row["verdict"] == "REQUEST_CHANGES" and row["blocking"] == 1
    out_file = world.tmp / "reviews.csv"
    assert cli.main([*base, "export", "-o", str(out_file)]) == 0
    assert out_file.read_text().splitlines()[0].startswith("date,repo,pr,")


def test_queue_order_newest_first(world):
    text = world.config_path.read_text()
    world.config_path.write_text(
        text.replace("[schedule]\n", '[schedule]\nmax_reviews_per_cycle = 1\norder = "newest"\n', 1)
    )
    world.open_pr(1, "1\n")
    world.open_pr(2, "2\n")
    world.respond(1, {"output": review_output()})
    world.respond(2, {"output": review_output()})
    once(world)
    assert [c["url"] for c in world.claude_calls()] == [world.url(2)]


def fenced(findings) -> str:
    return "```json\n" + json.dumps(findings) + "\n```"


def test_python_orchestrated_review_posts_from_agent_results(world, tmp_path):
    """No orchestrator session: Python launches code-review, reads its JSON
    straight from the stream, merges, writes the summary and posts."""
    world.write_config('[tests]\nmode = "off"\n', orchestrator="python")
    sha = world.open_pr(7)
    world.respond(
        7,
        {
            "agent_results": {"code-review": fenced([{k: v for k, v in BUG.items() if k != "source"}])},
            "structured": {"verifier": {"verdicts": [{"id": 0, "verdict": "confirmed"}]}},
        },
    )

    assert once(world) == 0

    [post] = world.posted()
    p = post["payload"]
    assert p["event"] == "REQUEST_CHANGES" and p["commit_id"] == sha
    assert "a is wrong" in p["comments"][0]["body"]
    assert "1 issue to fix before merging" in p["body"]  # Python's summary
    launcher, verifier = world.claude_calls()  # no orchestrator session
    assert 'skill="code-review"' in launcher["argv"][launcher["argv"].index("-p") + 1]
    assert "--json-schema" not in launcher["argv"]
    assert "--json-schema" in verifier["argv"]  # balanced: the blocker was weighed


def test_edge_case_findings_are_posted_but_approve(world, tmp_path):
    """Balanced strictness: a real but unlikely problem is "should fix", not a blocker."""
    world.write_config('[tests]\nmode = "off"\n', orchestrator="python")
    world.open_pr(7)
    world.respond(
        7,
        {
            "agent_results": {"code-review": fenced([{k: v for k, v in BUG.items() if k != "source"}])},
            "structured": {"verifier": {"verdicts": [{"id": 0, "verdict": "should_fix"}]}},
        },
    )

    assert once(world) == 0

    [post] = world.posted()
    p = post["payload"]
    assert p["event"] == "APPROVE"
    assert "Should fix (doesn't block)" in p["comments"][0]["body"]
    assert "No blocking issues found (1 worth fixing that doesn't block)" in p["body"]

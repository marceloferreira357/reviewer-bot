"""One poll cycle: sync with GitHub (no tokens), then review only what changed.

Claude runs only when:
  - a PR that requests your review has never been reviewed by the bot, or
  - a PR we reviewed has new code, meaning its diff content changed. A plain
    rebase or a merge of the base branch leaves the content hash alone and is
    skipped.
Everything else (filters, active hours, budget, size limit, which skills apply,
the verdict) is decided here in Python, before or after the Claude call.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import json
import logging
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from . import (
    ci,
    claude_runner,
    compat,
    decide,
    diffutil,
    insights,
    learning,
    notify,
    orchestrate,
    plugins,
    reviewcontext,
    testplan,
    workspace,
)
from .config import EFFORTS, Config, SkillConfig
from .db import DB
from .github import GhError, GitHub, diff_too_large, parse_url

log = logging.getLogger(__name__)


class CycleLocked(RuntimeError):
    pass


@contextmanager
def cycle_lock(cfg: Config) -> Iterator[None]:
    """A review can outlast the poll interval; never run two cycles at once,
    including from a second terminal."""
    lock = compat.FileLock(cfg.lock_path)
    try:
        lock.acquire()
    except compat.LockHeld as e:
        raise CycleLocked("another reviewer-bot is already running a check") from e
    try:
        yield
    finally:
        lock.release()


class Reporter:
    """Hooks the UIs implement. The default just logs. Called from worker
    threads when reviews run in parallel."""

    def cycle_started(self) -> None:
        log.info("checking GitHub")

    def discovered(self, url: str, title: str, author: str) -> None:
        log.info("new PR to review: %s (%s by %s)", url, title, author)

    def note(self, msg: str) -> None:
        log.info(msg)

    def review_started(
        self, url: str, title: str, sha: str, kind: str, skills: list[str], tests: list[str] | None = None
    ) -> None:
        log.info(
            "reviewing %s @ %s (%s) with %s; tests: %s",
            url,
            sha[:9],
            kind,
            ", ".join(skills),
            ", ".join(tests or []) or "none",
        )

    def activity(self, url: str, a: claude_runner.Activity) -> None:
        log.debug("claude %s: %s %s", url, a.kind, a.text)

    def review_finished(
        self,
        url: str,
        event: str,
        review_url: str | None,
        cost: float | None,
        findings: list[dict],
        blocking: list[str],
        tests: dict,
        dry_run: bool,
        body: str,
    ) -> None:
        log.info("%s%s on %s ($%s) %s", "[dry-run] " if dry_run else "", event, url, cost, review_url or "")

    def review_held(self, url: str, msg: str) -> None:
        log.info("%s: %s", url, msg)

    def review_failed(self, url: str, error: str, attempts: int, parked: bool) -> None:
        log.error("review of %s failed (attempt %d%s): %s", url, attempts, ", parked" if parked else "", error)

    def cycle_finished(self, stats: dict) -> None:
        log.info("check done: %s", stats)


# ---------------------------------------------------------------- pure rules
def _matches(path: str, pattern: str) -> bool:
    return fnmatch.fnmatch(path, pattern) or (pattern.startswith("**/") and fnmatch.fnmatch(path, pattern[3:]))


def _in(repo: str, names: list[str]) -> bool:
    return repo in names or repo.split("/")[-1] in names


def _fits_size(s: SkillConfig, lines: int) -> bool:
    return lines >= s.min_changed_lines and not (s.max_changed_lines and lines > s.max_changed_lines)


def select_skills(
    skills: list[SkillConfig],
    repo: str,
    changed: list[str],
    re_review: bool,
    has_test_plan: bool = True,
    changed_lines: int | None = None,
) -> list[SkillConfig]:
    """Which skills apply to this PR, decided in Python so skipped ones cost nothing."""
    chosen = []
    for s in skills:
        if not s.enabled:
            continue
        if s.only_with_test_plan and not has_test_plan:
            continue
        if re_review and not s.on_re_review and not s.required:
            continue
        if s.repos and not _in(repo, s.repos):
            continue
        if changed_lines is not None and not s.required and not _fits_size(s, changed_lines):
            continue
        if s.paths and not any(_matches(f, p) for f in changed for p in s.paths):
            continue
        chosen.append(s)
    return chosen


def review_target(base_ref: str, changed: list[str], ignore: list[str]) -> str:
    """What the skills diff: the PR as a local git range (no GitHub size limit),
    with generated files that this PR touches excluded so Claude never reads a
    40k-line lockfile. Only patterns that hit a changed file are added."""
    target = f"origin/{base_ref}...HEAD"
    hits = [g for g in ignore if any(_matches(f, g) for f in changed)]
    if not hits:
        return target
    specs = " ".join(f"':(exclude,glob){g}'" for g in hits)
    return f"{target} -- . {specs}"


def skip_reason(cfg: Config, me: str, pr: dict) -> str | None:
    """Why a review-requested PR is ignored, or None to track it."""
    f = cfg.filters
    if pr["author"] == me:
        return "your own PR"
    if pr["is_draft"] and f.skip_drafts:
        return "draft"
    if f.repos_allow and not _in(pr["repo"], f.repos_allow):
        return "repo not in repos_allow"
    if _in(pr["repo"], f.repos_deny):
        return "repo in repos_deny"
    if pr["author"] in f.authors_skip:
        return f"author {pr['author']} in authors_skip"
    labels = {name.lower() for name in pr.get("labels", [])}
    hit = labels & {name.lower() for name in f.labels_skip}
    if hit:
        return f"label {sorted(hit)[0]}"
    return None


def in_active_window(cfg: Config, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    s = cfg.schedule
    if s.active_days and ("mon", "tue", "wed", "thu", "fri", "sat", "sun")[now.weekday()] not in s.active_days:
        return False
    if s.active_hours:
        start, end = s.active_hours.split("-")
        hm = now.strftime("%H:%M")
        if start <= end:
            return start <= hm < end
        return hm >= start or hm < end  # overnight window, e.g. 22:00-06:00
    return True


def voice(posting) -> str:
    """Language and tone for everything the review says to the author."""
    parts = []
    if posting.language:
        parts.append(f"Write every summary and finding in {posting.language}.")
    tone = {
        "friendly": "Use a warm, encouraging tone: start by noting what's good, then explain issues kindly.",
        "concise": "Be terse: one short sentence per finding, no pleasantries.",
    }.get(posting.tone)
    if tone:
        parts.append(tone)
    return " ".join(parts)


def _minutes_since(iso: str) -> float:
    try:
        then = datetime.fromisoformat(iso)
    except ValueError:
        return 0.0
    return (datetime.now(UTC) - then).total_seconds() / 60


def spent_today(db: DB) -> float:
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return db.cost_since(midnight.astimezone(UTC).isoformat(timespec="seconds"))


def month_start() -> datetime:
    return datetime.now().astimezone().replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def spent_this_month(db: DB) -> float:
    return db.cost_since(month_start().astimezone(UTC).isoformat(timespec="seconds"))


# Size buckets for cost reporting and estimates (changed lines, generated files excluded).
TIERS = (("small", 200), ("medium", 800), ("large", 3000), ("x-large", None))


def tier_of(lines: int) -> str:
    return next(name for name, top in TIERS if top is None or lines < top)


# Used for an estimate until this machine has reviewed a few PRs of that size.
DEFAULT_ESTIMATE = {"small": 1.0, "medium": 1.6, "large": 2.6, "x-large": 3.5}


class Bot:
    def __init__(
        self,
        cfg: Config,
        db: DB,
        gh: GitHub,
        runner=claude_runner.run,
        orchestrator=orchestrate.run,
        checkout=workspace.pr_checkout,
        reporter: Reporter | None = None,
    ):
        self.cfg, self.db, self.gh = cfg, db, gh
        self.runner = runner
        self.orchestrator = orchestrator
        if cfg.learning.enabled:
            try:
                db.backfill_outcomes()
            except Exception as e:
                log.debug("learning backfill failed: %s", e)
        self.checkout = checkout
        self.r = reporter or Reporter()
        self.hooks = cfg.hooks if isinstance(cfg.hooks, plugins.Hooks) else plugins.Hooks()
        self._budget_lock = threading.Lock()

    # ------------------------------------------------------------------ sync
    def discover(self) -> set[str]:
        me = self.gh.login()
        requested = set()
        found = self.gh.review_requested(self.cfg.filters.sources)
        found = self.hooks.transform("filter_prs", found, plugins.Context(cfg=self.cfg, dry_run=self.cfg.dry_run))
        for p in found:
            reason = skip_reason(self.cfg, me, p)
            if reason:
                log.debug("ignoring %s: %s", p["url"], reason)
                continue
            requested.add(p["url"])
            if self.db.add_if_new(p["url"], p["repo"], p["number"], p["title"], p["author"]):
                self.r.discovered(p["url"], p["title"], p["author"])
                self._restore_from_github(p)
            else:
                row = self.db.get(p["url"])
                # Re-requested after the request was removed: start over. Not
                # `failed`: that PR is still requested (we never posted), so
                # resetting it here would retry it every check and burn tokens.
                if row["status"] == "dropped":
                    self.db.update(p["url"], status="pending", attempts=0, last_error=None)
        return requested

    def _restore_from_github(self, p: dict) -> None:
        """A PR this machine has never seen: if the bot already reviewed it from
        elsewhere (a routine, another laptop), pick up that state instead of
        paying for the same review again. One REST call, no tokens."""
        if not self.cfg.posting.embed_state:
            return
        try:
            review = self.gh.my_last_review(p["repo"], p["number"])
        except Exception as e:  # restoring is an optimisation; never fail discovery
            log.debug("state restore failed for %s: %s", p["url"], e)
            return
        state = decide.decode_state(review["body"]) if review else None
        if not state or not state.get("sha"):
            return
        row = self.db.get(p["url"])
        verdict = state.get("verdict", "")
        self.db.add_review(
            pr_id=row["id"],
            sha=state["sha"],
            kind="restored",
            verdict=verdict or "APPROVE",
            posted=True,
            review_url=review.get("html_url"),
            summary="(restored from the bot's earlier GitHub review)",
            findings=state.get("findings", []),
            tests={},
            cost_usd=0.0,
            duration_s=0.0,
        )
        self.db.update(
            p["url"],
            status="approved" if verdict == decide.APPROVE else "changes_requested",
            last_reviewed_sha=state["sha"],
            last_reviewed_diff_hash=state.get("diff"),
            last_file_hashes=json.dumps(state.get("files") or {}),
            last_review_url=review.get("html_url"),
        )
        self.r.note(f"{p['repo']}#{p['number']}: picked up the bot's earlier review of {state['sha'][:9]} from GitHub")

    def plan(self, requested: set[str]) -> list[str]:
        """Refresh every watched PR and return the URLs that need a review.

        One batched GraphQL query refreshes all watched PRs, and the diffs still
        needed (only for PRs whose head moved, or that were too large) are
        fetched concurrently. No Claude here."""
        todo: list[str] = []
        max_attempts = self.cfg.budget.max_attempts
        rows = self.db.watched()
        for row in rows:
            if row["status"] == "reviewing":
                # Left over from a crashed run (the lock guarantees no other run).
                self.db.update(row["url"], status="error", last_error="interrupted mid-review")
        rows = self.db.watched()
        try:
            fresh = self.gh.prs([r["url"] for r in rows]) if rows else {}
        except GhError as e:
            self.r.note(f"could not refresh PRs from GitHub: {e}")
            return []

        need_diff: list[tuple] = []  # (row, pr, why)
        now_iso = datetime.now(UTC).isoformat(timespec="seconds")
        for row in rows:
            url = row["url"]
            if row["snoozed_until"] and row["snoozed_until"] > now_iso:
                continue  # snoozed with z: not before then
            pr = fresh.get(url)
            if pr is None:
                self.r.note(f"{url} is no longer reachable; skipping it this check")
                continue
            if pr.state != "OPEN":
                self.learn_from_close(row, pr)
                self.db.update(url, status=pr.state.lower(), head_sha=pr.head_sha)
                self.r.note(f"{pr.repo}#{pr.number} is {pr.state.lower()}; no longer watching")
                continue
            self.db.update(url, title=pr.title, head_sha=pr.head_sha, base_ref=pr.base_ref)

            if row["status"] == "awaiting_ci" and pr.head_sha == row["last_reviewed_sha"]:
                # Agents done, CI wasn't: poll it (free) and post when it's finished.
                try:
                    ci_res = self.ci_result(pr)
                except GhError as e:
                    self.r.note(f"could not read CI for {url}: {e}")
                    continue
                held = self.db.last_review(row["id"])
                waited = _minutes_since(held["created_at"]) if held else 0.0
                timed_out = waited >= self.cfg.tests.ci_wait_minutes
                if ci_res.state != "pending" or timed_out:
                    try:
                        self._finalize_held(row, pr, ci_res, timed_out=ci_res.state == "pending")
                    except Exception as e:
                        log.exception("finalizing %s failed", url)
                        self.db.update(url, status="error", last_error=str(e)[:4000])
                continue
            if row["status"] == "awaiting_ci":
                # The author pushed while we waited for CI: review the new code.
                need_diff.append((row, pr, "content"))
                continue
            if row["status"] == "skipped":
                # Too large last time: re-measure (no tokens). Reviewed once it
                # fits, or when you ask for it explicitly (R).
                need_diff.append((row, pr, "size"))
                continue
            if row["last_reviewed_sha"] is None:
                if url not in requested:
                    self.db.update(url, status="dropped")
                    self.r.note(f"{pr.repo}#{pr.number}: review request removed before we reviewed it")
                elif pr.is_draft and self.cfg.filters.skip_drafts:
                    pass
                elif row["status"] == "error" and row["attempts"] >= max_attempts:
                    self.db.update(url, status="failed")
                else:
                    todo.append(url)
                continue
            if row["status"] == "error":
                if row["attempts"] >= max_attempts:
                    self.db.update(url, status="failed")
                else:
                    todo.append(url)
                continue
            if pr.head_sha == row["last_reviewed_sha"]:
                self._post_held_review(row, pr)
                continue
            if row["status"] == "approved" and not self.cfg.filters.re_review_after_approval:
                continue
            if pr.is_draft and self.cfg.filters.skip_drafts:
                continue
            need_diff.append((row, pr, "content"))  # new commits: did the change content move?

        def fetch(item):
            pr = item[1]
            try:
                return item, self.diff(pr), None
            except Exception as e:
                return item, None, e

        if need_diff:
            with ThreadPoolExecutor(max_workers=min(4, len(need_diff)), thread_name_prefix="diff") as pool:
                fetched = list(pool.map(fetch, need_diff))
        else:
            fetched = []
        for (row, pr, why), diff, err in fetched:
            url = row["url"]
            if err is not None:
                self.r.note(f"could not diff {url}: {err}")
                continue
            if why == "size":
                size = diffutil.changed_line_count(diff, self.cfg.filters.ignore_paths)
                if self._fits(size):
                    todo.append(url)
                else:
                    self.db.update(url, last_error=self._too_large(size))
                continue
            if diffutil.content_hash(diff) == row["last_reviewed_diff_hash"]:
                self.r.note(
                    f"{pr.repo}#{pr.number}: new head {pr.head_sha[:9]} is a rebase/merge "
                    "with the same changes; skipping"
                )
                self.db.update(url, last_reviewed_sha=pr.head_sha)
                continue
            self.r.note(f"{pr.repo}#{pr.number}: author pushed {pr.head_sha[:9]}; re-reviewing")
            todo.append(url)
        return todo

    # ---------------------------------------------------------------- review
    def over_budget(self) -> str:
        """Why no new review may start ("" when one may)."""
        b = self.cfg.budget
        if b.max_usd_per_day > 0 and spent_today(self.db) >= b.max_usd_per_day:
            return f"daily budget ${b.max_usd_per_day:g} reached"
        if b.max_usd_per_month > 0 and spent_this_month(self.db) >= b.max_usd_per_month:
            return f"monthly budget ${b.max_usd_per_month:g} reached"
        return ""

    # ---------------------------------------------------------------- learning
    def scores(self, column: str = "key") -> list[learning.Score]:
        return learning.scores(self.db.outcome_rows(column))

    def quiet_findings(self, findings: list[dict]) -> int:
        """Collapse non-blocking findings from agents or lenses authors rarely act on."""
        lc = self.cfg.learning
        if not lc.enabled:
            return 0
        return learning.demote(findings, learning.noisy(self.scores(), lc.min_samples, lc.demote_below))

    def learned_skips(self) -> set[str]:
        lc = self.cfg.learning
        if not lc.enabled:
            return set()
        return learning.noisy(self.scores(), lc.min_samples, lc.skip_below)

    def learn_from_close(self, row, pr) -> None:
        """A PR merged or closed: settle its still-open findings (one GraphQL
        call for the comment threads, no Claude). Never fails the check."""
        if not self.cfg.learning.enabled:
            return
        try:
            open_rows = self.db.open_findings(row["id"])
            if not open_rows:
                return
            merged = pr.state == "MERGED"
            threads = self.gh.review_threads(pr.url) if merged else []
            me = self.gh.login() if threads else ""
            outcomes = []
            for r in open_rows:
                findings = json.loads(r["findings_json"] or "[]")
                f = findings[r["idx"]] if r["idx"] < len(findings) else {}
                outcomes.append((r["id"], learning.outcome_on_close(f, merged, threads, me)))
                self._remember(pr, f, learning.pushback_reply(f, threads, me))
            self.db.set_outcomes(outcomes)
        except Exception as e:
            log.debug("learning from %s failed: %s", pr.url, e)

    def drop_remembered(self, repo: str, out: dict) -> int:
        """Drop non-blocking findings that repeat a team rule (learned pushback)."""
        if not (self.cfg.learning.enabled and self.cfg.learning.team_memory):
            return 0
        rules = self.db.rules(repo)
        if not rules:
            return 0
        kept, dropped = [], 0
        for f in out.get("findings", []):
            rule = learning.matching_rule(f, rules) if f.get("severity") != "important" else None
            if rule:
                self.db.rule_hit(rule["id"])
                dropped += 1
            else:
                kept.append(f)
        out["findings"] = kept
        return dropped

    def heads_up(self, pr, diff: str) -> list[str]:
        """Free notes for the review body: overlapping PRs, a split suggestion."""
        notes = []
        p = self.cfg.posting
        if p.conflict_warnings:
            mine = insights.hunks(diff)
            found = []
            for other in self.db.open_prs_with_hunks(pr.repo, pr.url):
                theirs = {k: [tuple(x) for x in v] for k, v in json.loads(other["hunks_json"]).items()}
                hit = insights.overlaps(mine, theirs)
                if hit:
                    found.append((f"#{other['number']} ({other['title'][:60]})", hit))
            note = insights.conflict_note(found)
            if note:
                notes.append(note)
        split = insights.split_suggestion(diff, self.cfg.filters.ignore_paths, p.split_suggestion_lines)
        if split:
            notes.append(split)
        return notes

    def _remember(self, pr, f: dict, reply: str) -> None:
        """Team memory: a "by design" / "won't fix" answer becomes a rule for
        that repo and area, so the same finding doesn't come back."""
        if not reply or not self.cfg.learning.team_memory or f.get("severity") == "important":
            return
        repo = getattr(pr, "repo", "") or parse_url(pr.url)[0]
        if self.db.add_rule(
            repo, learning.path_group(f.get("file", "")), learning.agent_of(f), f["summary"], reply, pr.url
        ):
            self.r.note(f'{repo}: learned "{reply[:60]}" for {learning.path_group(f.get("file", ""))}')

    def learn_pushback(self, row, url: str, previous: list[dict] | None = None) -> int:
        """Before a re-review: read the PR's comment threads (one GraphQL call).
        Findings answered "by design" become pushback and team rules now, not
        only at merge. Unless [verdict] strictness is strict, a previous
        blocking finding the author answered or resolved stops blocking (it is
        marked `waived`). Returns how many were waived."""
        team = self.cfg.learning.enabled and self.cfg.learning.team_memory
        soften = self.cfg.verdict.strictness != "strict"
        blockers = [f for f in previous or [] if f.get("severity") == "important" and not f.get("waived")]
        if not (team or (soften and blockers)):
            return 0
        waived = 0
        try:
            open_rows = self.db.open_findings(row["id"]) if team else []
            threads = self.gh.review_threads(url) if (open_rows or (soften and blockers)) else []
            if not threads:
                return 0
            me = self.gh.login()
            settled = []
            for r in open_rows:
                findings = json.loads(r["findings_json"] or "[]")
                f = findings[r["idx"]] if r["idx"] < len(findings) else {}
                reply = learning.pushback_reply(f, threads, me)
                if reply:
                    settled.append((r["id"], "pushed_back"))
                    self._remember(SimpleNamespace(url=url, repo=row["repo"]), f, reply)
            if settled:
                self.db.set_outcomes(settled)
            if soften:
                for f in blockers:
                    reply = learning.pushback_reply(f, threads, me)
                    if reply:
                        f["waived"] = f'the author answered "{reply[:80]}"'
                    elif learning.thread_resolved(f, threads):
                        f["waived"] = "the thread was resolved"
                    waived += bool(f.get("waived"))
        except Exception as e:
            log.debug("pushback check on %s failed: %s", url, e)
        if waived:
            self.r.note(f"{url}: {waived} earlier blocker(s) answered or resolved by the author no longer block")
        return waived

    def soften_re_review(self, out: dict, delta: list[str] | None) -> int:
        """On a re-review, don't move the goalposts: a new blocker on a file
        the author didn't touch since our last review should have been raised
        the first time, so it is posted as "should fix" instead of blocking."""
        if self.cfg.verdict.strictness == "strict" or delta is None:
            return 0
        touched = set(delta)
        n = 0
        for f in out.get("findings", []):
            if f.get("severity") == "important" and not f.get("advisory") and f.get("file") not in touched:
                f["waived"] = "on code not changed since the last review"
                n += 1
        return n

    def apply_flaky(self, out: dict, repo: str) -> None:
        """Record specs that fail on the base branch too, and stop known-flaky
        ones from blocking. Recomputes the overall test status."""
        tests = out.get("tests") or {}
        suites = tests.get("suites") or []
        if not suites:
            return
        known = self.db.flaky(repo, self.cfg.tests.flaky_after)
        for su in suites:
            failed = [str(x) for x in su.get("failed_specs") or []]
            if su.get("status") != "failed" or not failed:
                continue
            if su.get("failures_caused_by_pr") is False:
                self.db.flaky_seen(repo, failed)
            elif all(x in known for x in failed):
                su["failures_caused_by_pr"] = False
                su["details"] = (
                    f"Known flaky, fails on the base branch too: {', '.join(failed)}. {su.get('details', '')}"
                )
        out["tests"] = orchestrate.overall_tests(tests)

    def effort_for(self, size: int, re_review: bool, risk: insights.Risk) -> str:
        """code-review's effort: by kind and size tier, raised for a risky PR."""
        c = self.cfg.claude
        if re_review:
            return c.re_review_effort
        effort = c.first_review_effort_by_tier.get(tier_of(size), c.first_review_effort)
        bump = c.high_risk_effort
        if risk.level == "high" and bump and EFFORTS.index(effort) < EFFORTS.index(bump):
            return bump
        return effort

    def estimate(self, tier: str, re_review: bool = False) -> tuple[float, str]:
        """Expected cost of a review in this size tier: this machine's own
        average once it has 3 reviews like it, else a rough default."""
        kind = "re_review" if re_review else "initial"
        label = "re-reviews" if re_review else "first reviews"
        avg, n = self.db.avg_cost_for_tier(tier, kind=kind)
        if n >= 3:
            return avg, f"average of your last {n} {tier} {label}"
        default = DEFAULT_ESTIMATE[tier] * (0.4 if re_review else 1)
        return default, f"rough default for {tier} {label}"

    def preview(self, url: str) -> dict:
        """What a review of this PR would do, decided in Python for free: no
        Claude, no checkout, no files written. One `gh` call for the diff."""
        row = self.db.get(url)
        repo, _ = parse_url(url)
        pr = self.gh.pr(url)
        diff = self.diff(pr)
        ignore = self.cfg.filters.ignore_paths
        size = diffutil.changed_line_count(diff, ignore)
        changed = diffutil.without_ignored(diffutil.changed_files(diff), ignore)
        re_review = bool(row and row["last_reviewed_sha"])
        plan = testplan.plan_tests(changed, self.cfg.tests.kinds, self.cfg.repo(repo).test_rules)
        mode = self.cfg.tests.mode
        if mode == "local" and self.cfg.tests.fallback_to_ci and not plan.empty and not self.repo_ready(repo):
            mode = "ci"
        testing = mode == "local" and not plan.empty
        skills = select_skills(self.cfg.skills, repo, changed, re_review, has_test_plan=testing, changed_lines=size)
        agents = orchestrate.resolve([(s.name, "") for s in skills], self.cfg.plugin_dirs)
        default_model = self.cfg.claude.model or "your default model"
        tier = tier_of(size)
        cost, basis = self.estimate(tier, re_review)
        areas = sorted({learning.path_group(f) for f in changed})
        risk = insights.risk(changed, size, self.db.past_blockers(repo, areas))
        effort = self.effort_for(size, re_review, risk)
        return {
            "url": url,
            "title": pr.title,
            "size": size,
            "files": len(changed),
            "tier": tier,
            "kind": "re-review" if re_review else "first review",
            "agents": [(a.name, a.model or default_model, s.required) for a, s in zip(agents, skills, strict=True)],
            "tests_mode": mode,
            "test_kinds": {k: v for k, v in plan.kinds.items()} if testing else {},
            "tests_note": plan.note,
            "estimate": cost,
            "estimate_basis": basis,
            "orchestrator": self.cfg.claude.orchestrator,
            "too_large": not self._fits(size),
            "risk": risk.as_dict(),
            "effort": effort,
        }

    def review(self, url: str, force: bool = False) -> None:
        """`force` = a human asked for this review (R / `review`): no size limit."""
        row = self.db.get(url)
        self.db.update(url, status="reviewing")
        try:
            self._review(row, force=force)
        except Exception as e:  # recorded, retried next check
            attempts = row["attempts"] + 1
            parked = attempts >= self.cfg.budget.max_attempts
            self.db.update(url, status="failed" if parked else "error", attempts=attempts, last_error=str(e)[:4000])
            log.debug("review failed", exc_info=True)
            self.r.review_failed(url, str(e), attempts, parked)
            notify.send(
                self.cfg, "review_failed", {"url": url, "repo": row["repo"], "number": row["number"], "error": str(e)}
            )

    def _review(self, row, force: bool = False) -> None:
        prep = self._prepare(row, force)
        if prep is None:
            return
        url, pr, skills = row["url"], prep["pr"], prep["skills"]
        self.r.review_started(
            url, pr.title, pr.head_sha, prep["meta"]["kind"], [s.name for s in skills], prep["plan_kinds"]
        )
        with self.checkout(self.cfg, self.cfg.gh_bin, pr.repo, pr.number, pr.head_sha, pr.base_ref) as path:
            self.write_context(prep, path)
            claude = self.claude_for(prep["size"])
            on_activity = lambda a: self.r.activity(url, a)
            if claude.orchestrator == "python":
                result = self.orchestrator(
                    claude, prep["job"], path, plugin_dirs=self.cfg.plugin_dirs, on_activity=on_activity
                )
            else:
                result = self.runner(
                    claude, prep["prompt"], path, plugin_dirs=self.cfg.plugin_dirs, on_activity=on_activity
                )
        prep["meta"].update(
            cost=result.cost_usd,
            duration=result.duration_s,
            session=result.session_id,
            models=result.models,
            agent_costs=result.agents,
        )
        self._complete(row, prep, result.output)

    @staticmethod
    def write_context(prep: dict, checkout: Path) -> None:
        """Python's share of the review: callers and specs (git grep), team
        rules learned from pushback, specs known to fail on the base branch."""
        target, changed, ignore, rules_md, flaky = prep["context"]
        reviewcontext.write(target, checkout, prep["diff"], changed, ignore, rules_md, flaky)

    def _prepare(self, row, force: bool = False) -> dict | None:
        """Everything before the agents run: free, deterministic, no Claude.
        None means the PR was skipped (too large)."""
        url = row["url"]
        pr = self.gh.pr(url)
        diff = self.diff(pr)
        diff_hash = diffutil.content_hash(diff)
        ignore = self.cfg.filters.ignore_paths

        size = diffutil.changed_line_count(diff, ignore)
        if not force and not self._fits(size):
            self.db.update(url, status="skipped", last_error=self._too_large(size))
            self.r.note(
                f"{pr.repo}#{pr.number}: {size} lines to review is over the "
                f"{self.cfg.filters.max_changed_lines} limit; press R on it to review anyway"
            )
            return

        prev_sha = row["last_reviewed_sha"]
        previous: list[dict] = []
        previous_review_id = None
        if prev_sha:
            last = self.db.last_review(row["id"])
            if last:
                previous = json.loads(last["findings_json"])
                previous_review_id = last["id"]
        kind = "re_review" if prev_sha else "initial"
        c = self.cfg.claude
        effort = (
            c.re_review_effort if prev_sha else c.first_review_effort_by_tier.get(tier_of(size), c.first_review_effort)
        )

        all_changed = diffutil.changed_files(diff)
        changed = diffutil.without_ignored(all_changed, ignore)
        hashes = diffutil.file_hashes(diff)

        # Free facts first: risk, overlaps with other PRs, team memory, flaky specs.
        areas = sorted({learning.path_group(f) for f in changed})
        risk = insights.risk(changed, size, self.db.past_blockers(pr.repo, areas))
        self.db.update(
            url,
            risk=risk.score,
            risk_json=json.dumps(risk.as_dict()),
            hunks_json=json.dumps(insights.hunks(diff)),
        )
        effort = self.effort_for(size, bool(prev_sha), risk)
        if prev_sha:
            self.learn_pushback(row, pr.url, previous)
        rules = self.db.rules(pr.repo, areas) if self.cfg.learning.team_memory else []
        flaky = list(self.db.flaky(pr.repo, self.cfg.tests.flaky_after))[:20]
        # Re-reviews plan tests from what the author touched since our last
        # review, not the whole PR: a one-line unit fix doesn't re-run e2e.
        plan_files = changed
        delta = None
        if prev_sha and row["last_file_hashes"]:
            delta = diffutil.delta_files(json.loads(row["last_file_hashes"]), hashes)
            plan_files = diffutil.without_ignored(delta, ignore) or changed
        repo_cfg = self.cfg.repo(pr.repo)
        plan = testplan.plan_tests(plan_files, self.cfg.tests.kinds, repo_cfg.test_rules)
        ctx = plugins.Context(
            cfg=self.cfg,
            repo=pr.repo,
            number=pr.number,
            url=url,
            title=pr.title,
            author=pr.author,
            changed_files=changed,
            dry_run=self.cfg.dry_run,
        )
        plan = self.hooks.transform("plan_tests", plan, ctx)

        mode = self.cfg.tests.mode
        if mode == "local" and self.cfg.tests.fallback_to_ci and not plan.empty and not self.repo_ready(pr.repo):
            mode = "ci"
            self.r.note(f"{pr.repo}: not set up on this machine (no clone with dependencies); using its CI results")
        testing = mode == "local" and not plan.empty
        skills = select_skills(
            self.cfg.skills, pr.repo, changed, bool(prev_sha), has_test_plan=testing, changed_lines=size
        )
        skills = self.hooks.transform("select_skills", skills, ctx)
        skip = self.learned_skips()
        if skip:
            dropped = [s.name for s in skills if not s.required and s.name.split(":")[-1] in skip]
            skills = [s for s in skills if s.required or s.name.split(":")[-1] not in skip]
            muted_lenses = sorted(k.split("[", 1)[1].rstrip("]") for k in skip if "[" in k)
            if dropped:
                self.r.note(f"{pr.repo}#{pr.number}: skipping {', '.join(dropped)} (authors rarely act on it)")
        else:
            muted_lenses = []
        if not any(s.required for s in skills):
            raise RuntimeError("no required review skill applies to this PR")
        target = review_target(pr.base_ref, all_changed, ignore)
        # The run-tests agent reads its plan from a file outside the checkout.
        plan_file = self.cfg.data_dir / "plans" / f"{pr.repo.replace('/', '__')}-pr{pr.number}.json"
        plan_file.parent.mkdir(parents=True, exist_ok=True)
        context_file = plan_file.with_suffix(".context.md")
        plan_file.write_text(
            json.dumps(testplan.plan_document(plan, self.cfg.tests, repo_cfg.test_commands, pr.base_ref, target)),
            encoding="utf-8",
        )
        fmt = {
            "url": url,
            "effort": effort,
            "base_ref": pr.base_ref,
            "number": pr.number,
            "target": target,
            "plan_file": plan_file.as_posix(),
            # Facts Python finds in the checkout before the agents start (reviewcontext.py).
            "context_file": context_file.as_posix(),
        }
        skill_calls = [(s.name, s.args.format(**fmt)) for s in skills]
        if mode == "off":
            no_tests = "tests are off for this bot"
        elif mode == "ci":
            no_tests = "test results come from the PR's own CI checks"
        elif plan.empty:
            no_tests = plan.note or "no test kind applies to the changed files"
        else:
            no_tests = ""

        notes = "\n".join(
            x
            for x in (
                (
                    "This team rarely acts on these lenses, so skip them: "
                    + ", ".join(f"[{lens}]" for lens in muted_lenses)
                )
                if muted_lenses
                else "",
                self.cfg.prompt.extra_instructions,
                voice(self.cfg.posting),
                self.cfg.repo(pr.repo).instructions,
                self.hooks.text("prompt_extra", ctx),
            )
            if x
        )
        prompt = claude_runner.build_prompt(
            url=url,
            title=pr.title,
            author=pr.author,
            base_ref=pr.base_ref,
            sha=pr.head_sha,
            skills=skill_calls,
            repo_instructions=notes,
            prev_sha=prev_sha,
            previous=previous,
            no_tests_reason=no_tests,
        )
        job = orchestrate.Job(
            url=url,
            title=pr.title,
            author=pr.author,
            base_ref=pr.base_ref,
            sha=pr.head_sha,
            calls=skill_calls,
            notes=notes,
            prev_sha=prev_sha,
            previous=previous,
            no_tests_reason=no_tests,
            strictness=self.cfg.verdict.strictness,
        )
        return {
            "pr": pr,
            "diff": diff,
            "size": size,
            "skills": skills,
            "skill_calls": skill_calls,
            "prompt": prompt,
            "job": job,
            "ctx": ctx,
            "mode": mode,
            "plan_kinds": list(plan.kinds),
            "context": (context_file, changed, ignore, learning.rules_text(rules[:15]), flaky),
            "meta": {
                "kind": kind,
                "cost": None,
                "duration": 0.0,
                "session": None,
                "previous": previous,
                "diff_hash": diff_hash,
                "previous_review_id": previous_review_id,
                "risk": risk.as_dict(),
                "size": size,
                "tier": tier_of(size),
                "agents": len(skills),
                "hashes": hashes,
                "delta": delta,
            },
        }

    def _complete(self, row, prep: dict, out: dict) -> None:
        """Everything after the agents: required-agent check, CI, verdict, post."""
        pr, skills, meta, ctx = prep["pr"], prep["skills"], prep["meta"], prep["ctx"]
        self.apply_flaky(out, pr.repo)
        missing = claude_runner.missing_required(out, [s.name for s in skills if s.required])
        if missing:
            raise claude_runner.ClaudeError(
                f"required skill(s) did not run: {', '.join(missing)}; not posting a review without them"
            )

        if prep["mode"] == "ci":
            ci_res = self.ci_result(pr)
            if ci_res.state == "pending":
                self._hold_for_ci(row, pr, out, meta, ci_res)
                return
            out["tests"] = ci_res.as_tests()
        self._conclude(row, pr, prep["diff"], out, meta, ctx)

    # ------------------------------------------------------------------- CI
    def repo_ready(self, repo: str) -> bool:
        return workspace.repo_ready(self.cfg, repo)

    def ci_result(self, pr):
        runs, statuses = self.gh.ci(pr.repo, pr.head_sha)
        return ci.summarize(runs, statuses, self.cfg.tests.ci_ignore)

    def _hold_for_ci(self, row, pr, out: dict, meta: dict, ci_res) -> None:
        """The agents are done but CI isn't: keep the review, post it when CI
        finishes. Waiting costs no tokens (a GitHub call per check)."""
        self.db.add_review(
            pr_id=row["id"],
            sha=pr.head_sha,
            kind=meta["kind"],
            verdict="AWAITING_CI",
            posted=False,
            review_url=None,
            summary=out.get("summary", ""),
            findings=out.get("findings", []),
            tests={},
            cost_usd=meta["cost"],
            duration_s=meta["duration"],
            session_id=meta["session"],
            skills=out.get("skills_run", []),
            output={"out": out, "meta": {**meta, "cost": 0}},
        )
        self.db.update(
            row["url"],
            status="awaiting_ci",
            last_reviewed_sha=pr.head_sha,
            last_reviewed_diff_hash=meta["diff_hash"],
            last_file_hashes=json.dumps(meta["hashes"]),
            attempts=0,
            last_error=None,
        )
        self.r.review_held(row["url"], f"{ci_res.details}; the review posts when CI finishes")
        notify.send(self.cfg, "held_for_ci", {"url": row["url"], "repo": pr.repo, "number": pr.number})

    def _finalize_held(self, row, pr, ci_res, timed_out: bool) -> None:
        held = self.db.last_review(row["id"])
        stored = json.loads(held["output_json"] or "{}")
        if not stored:
            self.db.update(row["url"], status="error", last_error="held review lost its stored result")
            return
        out, meta = stored["out"], stored["meta"]
        tests = ci_res.as_tests()
        if timed_out:
            tests["status"] = "not_run"
            tests["details"] = f"{ci_res.details} after {self.cfg.tests.ci_wait_minutes:g} min; posted without it"
        out["tests"] = tests
        ctx = plugins.Context(
            cfg=self.cfg,
            repo=pr.repo,
            number=pr.number,
            url=pr.url,
            title=pr.title,
            author=pr.author,
            changed_files=list(meta["hashes"]),
            dry_run=self.cfg.dry_run,
        )
        self.r.note(f"{pr.repo}#{pr.number}: {ci_res.details}; concluding the held review")
        self._conclude(row, pr, self.diff(pr), out, meta, ctx)

    # --------------------------------------------------------------- verdict
    def _conclude(self, row, pr, diff: str, out: dict, meta: dict, ctx) -> None:
        """Decide, post (unless dry run) and record. Runs right after the agents,
        or later from a stored result when CI finishes: no second Claude run."""
        url, previous = pr.url, meta["previous"]
        v = self.cfg.verdict
        if meta["kind"] == "re_review":
            moved = self.soften_re_review(out, meta.get("delta"))
            if moved:
                self.r.note(f"{pr.repo}#{pr.number}: {moved} new blocker(s) on untouched code posted as should-fix")
        if self.cfg.claude.orchestrator == "python" and any(
            orchestrate.blocks_not(f) for f in [*out.get("findings", []), *previous]
        ):
            out["summary"] = orchestrate.summary(out.get("findings", []), out.get("tests", {}))
        verdict = decide.decide(
            out,
            previous,
            self.cfg.tests.block_on_not_run,
            blocking_severities=v.blocking_severities,
            block_on_test_failures=v.block_on_test_failures,
        )
        verdict = self.hooks.transform("verdict", verdict, out, ctx)
        p = self.cfg.posting
        # Unresolved previous findings carry into the next re-review's context.
        carried = [
            previous[x["id"]]
            for x in out.get("previous_findings", []) or []
            if not x.get("resolved") and isinstance(x.get("id"), int) and 0 <= x["id"] < len(previous)
        ]
        findings = carried + out.get("findings", [])
        state = None
        if p.embed_state:
            state = {
                "sha": pr.head_sha,
                "diff": meta["diff_hash"],
                "verdict": verdict.event,
                "files": meta["hashes"] if len(meta["hashes"]) <= 300 else {},
                "findings": [
                    {k: f.get(k) for k in ("severity", "file", "line", "summary", "source", "advisory", "waived")}
                    for f in findings
                ][:60],
            }
        remembered = self.drop_remembered(pr.repo, out)
        if remembered:
            self.r.note(f"{pr.repo}#{pr.number}: left out {remembered} finding(s) the team said are on purpose")
        quieted = self.quiet_findings(out.get("findings", []))
        if quieted:
            self.r.note(f"{pr.repo}#{pr.number}: {quieted} suggestion(s) collapsed (checks this team rarely acts on)")
        payload = decide.build_payload(
            sha=pr.head_sha,
            output=out,
            verdict=verdict,
            commentable=diffutil.commentable_lines(diff),
            previous=previous,
            signature=p.signature,
            approve_event=p.approve_event,
            request_changes_event=p.request_changes_event,
            inline_comments=p.inline_comments,
            min_comment_severity=p.min_comment_severity,
            state=state,
            notes=self.heads_up(pr, diff),
        )
        payload = self.hooks.transform("before_post", payload, ctx)

        review_url = None if self.cfg.dry_run else self._post(pr.repo, pr.number, payload)
        review_id = self.db.add_review(
            pr_id=row["id"],
            sha=pr.head_sha,
            kind=meta["kind"],
            verdict=verdict.event,
            posted=not self.cfg.dry_run,
            review_url=review_url,
            summary=out.get("summary", ""),
            findings=findings,
            tests=out.get("tests", {}),
            cost_usd=meta["cost"],
            duration_s=meta["duration"],
            session_id=meta["session"],
            skills=out.get("skills_run", []),
            payload=payload,
            output={"out": out, "meta": meta},
        )
        if not self.cfg.dry_run:
            self.db.record_review(review_id)
        elif meta.get("previous_review_id"):
            # Not posted, so not tracked; but a fix the author made still counts.
            fixed = [x["id"] for x in out.get("previous_findings") or [] if x.get("resolved")]
            self.db.mark_fixed(meta["previous_review_id"], fixed)
        self.db.update(
            url,
            status="approved" if verdict.event == decide.APPROVE else "changes_requested",
            last_reviewed_sha=pr.head_sha,
            last_reviewed_diff_hash=meta["diff_hash"],
            last_file_hashes=json.dumps(meta["hashes"]),
            last_review_url=review_url,
            attempts=0,
            last_error=None,
        )
        notify.send(
            self.cfg,
            "review_finished",
            {
                "url": url,
                "repo": pr.repo,
                "number": pr.number,
                "verdict": verdict.event,
                "blocking": list(verdict.blocking),
                "posted": not self.cfg.dry_run,
                "review_url": review_url,
            },
        )
        self.hooks.notify(
            "after_review",
            {
                "url": url,
                "repo": pr.repo,
                "number": pr.number,
                "verdict": verdict.event,
                "blocking": list(verdict.blocking),
                "findings": out.get("findings", []),
                "tests": out.get("tests", {}),
                "summary": out.get("summary", ""),
                "review_url": review_url,
                "posted": not self.cfg.dry_run,
                "cost_usd": meta["cost"],
                "payload": payload,
            },
            ctx,
        )
        self.r.review_finished(
            url,
            verdict.event,
            review_url,
            meta["cost"],
            out.get("findings", []),
            verdict.blocking,
            out.get("tests", {}),
            self.cfg.dry_run,
            payload["body"],
        )

    def diff(self, pr) -> str:
        """The PR's diff from GitHub, or from your clone when GitHub refuses it
        as too large (HTTP 406, past ~20,000 lines or 300 files)."""
        try:
            return self.gh.diff(pr.url)
        except GhError as e:
            if not diff_too_large(e):
                raise
            self.r.note(f"{pr.repo}#{pr.number}: GitHub won't serve a diff this large; using your clone")
            return workspace.local_diff(self.cfg, self.cfg.gh_bin, pr.repo, pr.number, pr.base_ref)

    def claude_for(self, size: int):
        """Large PRs get the larger budget and timeout, so they aren't cut off;
        everything else keeps the normal caps."""
        b, c = self.cfg.budget, self.cfg.claude
        if size <= b.large_pr_lines:
            return c
        return dataclasses.replace(
            c,
            max_budget_usd=b.max_usd_per_large_review,
            timeout_minutes=max(c.timeout_minutes, b.large_pr_timeout_minutes),
        )

    def _fits(self, size: int) -> bool:
        limit = self.cfg.filters.max_changed_lines
        return not limit or size <= limit

    def _too_large(self, size: int) -> str:
        return (
            f"{size} lines to review > max_changed_lines {self.cfg.filters.max_changed_lines}; "
            "press R to review it anyway"
        )

    def _post_held_review(self, row, pr) -> None:
        """A review made in dry-run mode, now running live, on a head that
        hasn't moved: post the stored review instead of paying for a new one."""
        if self.cfg.dry_run:
            return
        last = self.db.last_review(row["id"])
        if not last or last["posted"] or last["sha"] != pr.head_sha or not last["payload_json"]:
            return
        try:
            url = self._post(pr.repo, pr.number, json.loads(last["payload_json"]))
        except GhError as e:
            self.r.note(f"could not post the held review on {pr.repo}#{pr.number}: {e}")
            return
        self.db.record_review(last["id"])
        self.db.mark_posted(last["id"], url)
        self.db.update(row["url"], last_review_url=url)
        self.r.note(f"{pr.repo}#{pr.number}: posted the dry-run review ({last['verdict']}) without re-running Claude")

    def _post(self, repo: str, number: int, payload: dict) -> str:
        try:
            return self.gh.post_review(repo, number, payload)
        except GhError as e:
            if payload["comments"] and ("422" in str(e) or "Unprocessable" in str(e)):
                self.r.note(f"GitHub rejected an inline anchor ({e}); posting findings in the body")
                return self.gh.post_review(repo, number, decide.payload_without_inline(payload))
            raise

    # ----------------------------------------------------------------- cycle
    def run_reviews(self, urls: list[str]) -> int:
        """Run reviews, up to max_parallel_reviews at a time. Each one re-checks
        the daily budget before it starts. Returns how many started."""
        started = 0
        started_lock = threading.Lock()

        def one(url: str) -> None:
            nonlocal started
            with self._budget_lock:
                why = self.over_budget()
                if why:
                    self.r.note(f"{why}; {url} waits")
                    return
                with started_lock:
                    started += 1
            self.review(url)

        workers = min(self.cfg.schedule.max_parallel_reviews, max(1, len(urls)))
        if workers == 1:
            for u in urls:
                one(u)
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="review") as pool:
                list(pool.map(one, urls))
        return started

    def by_risk(self, urls: list[str]) -> list[str]:
        """Riskiest first. A PR not scored yet gets its diff read now (one gh
        call, no Claude); it will be reviewed anyway, so the call isn't wasted."""

        def score(url: str) -> int:
            row = self.db.get(url)
            if row and row["risk"] is not None:
                return row["risk"]
            try:
                pr = self.gh.pr(url)
                diff = self.diff(pr)
                ignore = self.cfg.filters.ignore_paths
                changed = diffutil.without_ignored(diffutil.changed_files(diff), ignore)
                r = insights.risk(changed, diffutil.changed_line_count(diff, ignore))
                self.db.update(
                    url, risk=r.score, risk_json=json.dumps(r.as_dict()), hunks_json=json.dumps(insights.hunks(diff))
                )
                return r.score
            except Exception:
                return 4

        if len(urls) <= 1:
            return urls
        scores = {u: score(u) for u in urls}
        return sorted(urls, key=lambda u: -scores[u])  # stable: ties keep oldest first

    def settle_closed(self) -> None:
        """PRs that merged or closed before their findings were tracked."""
        if not self.cfg.learning.enabled:
            return
        for row in self.db.closed_with_open_findings():
            state = "MERGED" if row["status"] == "merged" else "CLOSED"
            self.learn_from_close(row, SimpleNamespace(url=row["url"], state=state))

    def cycle(self, force: bool = False) -> dict:
        """One check. `force` ignores active hours (the user pressed r)."""
        t0 = time.monotonic()
        self.settle_closed()
        if not force and not in_active_window(self.cfg):
            self.r.note("outside active hours/days; skipping this check")
            stats = {
                "requested": 0,
                "reviewed": 0,
                "queued": 0,
                "watched": len(self.db.watched()),
                "seconds": 0.0,
                "skipped": "inactive",
            }
            self.r.cycle_finished(stats)
            return stats
        self.r.cycle_started()
        requested = self.discover()
        todo = self.plan(requested)
        if self.cfg.schedule.order == "newest":
            todo = list(reversed(todo))  # plan() walks PRs oldest-first
        elif self.cfg.schedule.order == "risk":
            todo = self.by_risk(todo)
        batch = todo[: self.cfg.schedule.max_reviews_per_cycle]
        reviewed = self.run_reviews(batch) if batch else 0
        stats = {
            "requested": len(requested),
            "reviewed": reviewed,
            "queued": len(todo) - reviewed,
            "watched": len(self.db.watched()),
            "seconds": round(time.monotonic() - t0, 1),
        }
        self.r.cycle_finished(stats)
        return stats

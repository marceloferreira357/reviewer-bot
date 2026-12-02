"""Reading a PR's CI results instead of running tests locally ([tests] mode = "ci").

GitHub has two kinds of results on a commit: check runs (GitHub Actions and
apps) and commit statuses (CircleCI, Jenkins, …). Both are read; checks
matching `ci_ignore` (say, a review bot's own check) don't count."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

FAILED_CONCLUSIONS = {"failure", "timed_out", "startup_failure", "action_required"}
FAILED_STATES = {"failure", "error"}


@dataclass
class CIResult:
    state: str  # passed | failed | pending | none
    total: int = 0
    failed: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)

    @property
    def details(self) -> str:
        if self.state == "none":
            return "CI: no checks on this commit"
        if self.state == "pending":
            return f"CI: {len(self.pending)} of {self.total} checks still running"
        if self.state == "failed":
            return f"CI: {len(self.failed)} of {self.total} checks failed: {', '.join(self.failed[:6])}"
        return f"CI: all {self.total} checks passed"

    def as_tests(self) -> dict:
        """The shape the review uses for test results."""
        status = {"passed": "passed", "failed": "failed"}.get(self.state, "not_run")
        return {
            "status": status,
            "details": self.details,
            "source": "ci",
            "suites": [
                {
                    "kind": "ci",
                    "status": status,
                    "specs": self.failed[:20],
                    "details": self.details,
                    "failures_caused_by_pr": True,
                }
            ],
        }


def _ignored(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in patterns)


def summarize(check_runs: list[dict], statuses: list[dict], ignore: list[str] | None = None) -> CIResult:
    ignore = ignore or []
    failed: list[str] = []
    pending: list[str] = []
    total = 0
    latest: dict[str, dict] = {}
    for run in check_runs:  # a re-run creates a new run with the same name: keep the newest
        name = run.get("name", "?")
        if name not in latest or (run.get("id") or 0) > (latest[name].get("id") or 0):
            latest[name] = run
    for name, run in latest.items():
        if _ignored(name, ignore):
            continue
        total += 1
        if run.get("status") != "completed":
            pending.append(name)
        elif run.get("conclusion") in FAILED_CONCLUSIONS:
            failed.append(name)
    for st in statuses:  # the combined-status API already keeps the latest per context
        name = st.get("context", "?")
        if _ignored(name, ignore):
            continue
        total += 1
        if st.get("state") == "pending":
            pending.append(name)
        elif st.get("state") in FAILED_STATES:
            failed.append(name)
    if total == 0:
        return CIResult("none")
    if failed:
        # A failure is final even while other checks still run: no point waiting.
        return CIResult("failed", total, failed, pending)
    if pending:
        return CIResult("pending", total, failed, pending)
    return CIResult("passed", total)

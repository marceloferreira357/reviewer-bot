"""SQLite store: one row per PR we track, one row per review we ran.

PR statuses:
  pending            discovered, not reviewed yet
  reviewing          a review is running right now
  approved           our latest review approved it
  changes_requested  our latest review requested changes
  error              the latest attempt failed; retried next cycle
  failed             errored max_attempts times; needs `reviewer-bot retry`
  skipped            filtered out at review time (too large); see last_error
  dropped            our review request was removed before we reviewed it
  merged / closed    PR is no longer open; we stop watching it
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WATCHED = ("pending", "reviewing", "approved", "changes_requested", "error", "skipped", "awaiting_ci")

SCHEMA = """
CREATE TABLE IF NOT EXISTS prs (
    id                      INTEGER PRIMARY KEY,
    url                     TEXT NOT NULL UNIQUE,
    repo                    TEXT NOT NULL,
    number                  INTEGER NOT NULL,
    title                   TEXT NOT NULL DEFAULT '',
    author                  TEXT NOT NULL DEFAULT '',
    base_ref                TEXT NOT NULL DEFAULT '',
    status                  TEXT NOT NULL DEFAULT 'pending',
    head_sha                TEXT,
    last_reviewed_sha       TEXT,
    last_reviewed_diff_hash TEXT,
    last_file_hashes        TEXT,          -- JSON {path: hash}: what a re-review diffs against
    last_review_url         TEXT,
    attempts                INTEGER NOT NULL DEFAULT 0,
    last_error              TEXT,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id            INTEGER PRIMARY KEY,
    pr_id         INTEGER NOT NULL REFERENCES prs(id),
    sha           TEXT NOT NULL,
    kind          TEXT NOT NULL,          -- initial | re_review
    verdict       TEXT NOT NULL,          -- APPROVE | REQUEST_CHANGES
    posted        INTEGER NOT NULL,       -- 0 in dry_run
    review_url    TEXT,
    summary       TEXT,
    findings_json TEXT NOT NULL,
    tests_json    TEXT NOT NULL,
    cost_usd      REAL,
    duration_s    REAL,
    session_id    TEXT,                   -- claude session, for `reviewer-bot chat`
    skills        TEXT,                   -- JSON list of skills that ran
    payload_json  TEXT,                   -- the GitHub review we posted / would post
    output_json   TEXT,                   -- the agents' merged result: a held review concludes from it
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reviews_pr ON reviews(pr_id, id);
CREATE INDEX IF NOT EXISTS prs_status ON prs(status);
CREATE INDEX IF NOT EXISTS reviews_created ON reviews(created_at);
"""


def _locked(fn):
    def wrapper(self, *a, **kw):
        with self.lock:
            return fn(self, *a, **kw)

    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    wrapper.locked = True
    return wrapper


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path | str):
        # Parallel reviews share one connection; every statement takes the lock.
        self.conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        # WAL: readers (the UI, `status`) never block the review threads' writes,
        # and NORMAL sync is safe under WAL while avoiding an fsync per commit.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(reviews)")}
        for col in ("session_id", "skills", "payload_json", "output_json"):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE reviews ADD COLUMN {col} TEXT")
        pr_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(prs)")}
        if "last_file_hashes" not in pr_cols:
            self.conn.execute("ALTER TABLE prs ADD COLUMN last_file_hashes TEXT")
        self.conn.commit()

    @_locked
    def close(self) -> None:
        self.conn.close()

    # --- prs -------------------------------------------------------------
    @_locked
    def get(self, url: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM prs WHERE url = ?", (url,)).fetchone()

    @_locked
    def add_if_new(self, url: str, repo: str, number: int, title: str, author: str) -> bool:
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO prs (url, repo, number, title, author, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (url, repo, number, title, author, now(), now()),
        )
        self.conn.commit()
        return cur.rowcount == 1

    @_locked
    def update(self, url: str, **values: Any) -> None:
        if not values:
            return
        values["updated_at"] = now()
        cols = ", ".join(f"{k} = ?" for k in values)
        self.conn.execute(f"UPDATE prs SET {cols} WHERE url = ?", (*values.values(), url))
        self.conn.commit()

    @_locked
    def watched(self) -> list[sqlite3.Row]:
        marks = ",".join("?" * len(WATCHED))
        return self.conn.execute(f"SELECT * FROM prs WHERE status IN ({marks}) ORDER BY created_at", WATCHED).fetchall()

    @_locked
    def all(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM prs ORDER BY updated_at DESC").fetchall()

    # --- reviews ---------------------------------------------------------
    @_locked
    def add_review(
        self,
        pr_id: int,
        sha: str,
        kind: str,
        verdict: str,
        posted: bool,
        review_url: str | None,
        summary: str,
        findings: list[dict],
        tests: dict,
        cost_usd: float | None,
        duration_s: float,
        session_id: str | None = None,
        skills: list[str] | None = None,
        payload: dict | None = None,
        output: dict | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO reviews (pr_id, sha, kind, verdict, posted, review_url, summary, findings_json,"
            " tests_json, cost_usd, duration_s, session_id, skills, payload_json, output_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                pr_id,
                sha,
                kind,
                verdict,
                int(posted),
                review_url,
                summary,
                json.dumps(findings),
                json.dumps(tests),
                cost_usd,
                duration_s,
                session_id,
                json.dumps(skills or []),
                json.dumps(payload) if payload else None,
                json.dumps(output) if output else None,
                now(),
            ),
        )
        self.conn.commit()

    @_locked
    def mark_posted(self, review_id: int, review_url: str) -> None:
        self.conn.execute("UPDATE reviews SET posted = 1, review_url = ? WHERE id = ?", (review_url, review_id))
        self.conn.commit()

    @_locked
    def last_review(self, pr_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM reviews WHERE pr_id = ? ORDER BY id DESC LIMIT 1", (pr_id,)).fetchone()

    @_locked
    def reviews(self, pr_id: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM reviews WHERE pr_id = ? ORDER BY id", (pr_id,)).fetchall()

    @_locked
    def overview(self) -> list[sqlite3.Row]:
        """Every PR with its total cost, in one query (the list view redraws often)."""
        return self.conn.execute(
            "SELECT p.*, COALESCE(SUM(r.cost_usd), 0) AS cost FROM prs p "
            "LEFT JOIN reviews r ON r.pr_id = p.id GROUP BY p.id ORDER BY p.updated_at DESC"
        ).fetchall()

    @_locked
    def total_cost(self) -> float:
        return self.conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM reviews").fetchone()[0]

    @_locked
    def cost_since(self, iso_utc: str) -> float:
        return self.conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM reviews WHERE created_at >= ?", (iso_utc,)
        ).fetchone()[0]

    @_locked
    def stats(self, days: int = 14) -> dict:
        """Numbers for the stats strip: verdict totals and reviews per day."""
        approved, changes = self.conn.execute(
            "SELECT COALESCE(SUM(verdict = 'APPROVE'), 0), COALESCE(SUM(verdict = 'REQUEST_CHANGES'), 0) FROM reviews"
        ).fetchone()
        per_day = dict(
            self.conn.execute(
                "SELECT substr(created_at, 1, 10), COUNT(*) FROM reviews WHERE created_at >= date('now', ?) GROUP BY 1",
                (f"-{days - 1} days",),
            ).fetchall()
        )
        from datetime import date, timedelta

        today = date.today()
        series = [per_day.get((today - timedelta(days=days - 1 - i)).isoformat(), 0) for i in range(days)]
        return {"approved": approved, "changes": changes, "today": series[-1], "series": series}

    @_locked
    def pr_cost(self, pr_id: int) -> float:
        return self.conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM reviews WHERE pr_id = ?", (pr_id,)).fetchone()[
            0
        ]

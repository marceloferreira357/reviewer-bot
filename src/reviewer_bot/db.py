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
    snoozed_until           TEXT,          -- ISO time: no automatic review before it
    ignored                 INTEGER NOT NULL DEFAULT 0,   -- 1: never reviewed automatically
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
CREATE TABLE IF NOT EXISTS finding_outcomes (   -- what authors did with each finding (learning.py)
    id          INTEGER PRIMARY KEY,
    review_id   INTEGER NOT NULL REFERENCES reviews(id),
    pr_id       INTEGER NOT NULL REFERENCES prs(id),
    repo        TEXT NOT NULL,
    idx         INTEGER NOT NULL,             -- position in the review's findings_json
    agent       TEXT NOT NULL,
    lens        TEXT NOT NULL DEFAULT '',
    severity    TEXT NOT NULL,
    file        TEXT NOT NULL,
    outcome     TEXT NOT NULL DEFAULT 'open', -- open | fixed | pushed_back | ignored | dropped
    updated_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS outcomes_finding ON finding_outcomes(review_id, idx);
CREATE TABLE IF NOT EXISTS team_rules (        -- "we do this on purpose here": learned from pushback replies
    id          INTEGER PRIMARY KEY,
    repo        TEXT NOT NULL,
    area        TEXT NOT NULL,                -- learning.path_group of the finding's file
    agent       TEXT NOT NULL,
    finding     TEXT NOT NULL,                -- what the bot said
    reason      TEXT NOT NULL,                -- what the author answered
    pr_url      TEXT,
    hits        INTEGER NOT NULL DEFAULT 0,   -- findings it has suppressed since
    created_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS team_rules_once ON team_rules(repo, area, finding);
CREATE TABLE IF NOT EXISTS flaky_specs (       -- specs seen failing on the base branch too
    repo        TEXT NOT NULL,
    spec        TEXT NOT NULL,
    seen        INTEGER NOT NULL DEFAULT 1,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (repo, spec)
);
CREATE INDEX IF NOT EXISTS outcomes_pr ON finding_outcomes(pr_id, outcome);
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
        if "snoozed_until" not in pr_cols:
            self.conn.execute("ALTER TABLE prs ADD COLUMN snoozed_until TEXT")
        if "ignored" not in pr_cols:
            self.conn.execute("ALTER TABLE prs ADD COLUMN ignored INTEGER NOT NULL DEFAULT 0")
        for col, kind in (("risk", "INTEGER"), ("risk_json", "TEXT"), ("hunks_json", "TEXT")):
            if col not in pr_cols:
                self.conn.execute(f"ALTER TABLE prs ADD COLUMN {col} {kind}")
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
        return self.conn.execute(
            f"SELECT * FROM prs WHERE status IN ({marks}) AND ignored = 0 ORDER BY created_at", WATCHED
        ).fetchall()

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
    ) -> int:
        cur = self.conn.execute(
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
        return cur.lastrowid

    # ------------------------------------------------------------ learning
    @_locked
    def record_findings(self, review_id: int, pr_id: int, repo: str, findings: list[dict]) -> None:
        from . import learning

        self.conn.executemany(
            "INSERT OR IGNORE INTO finding_outcomes (review_id, pr_id, repo, idx, agent, lens, severity, file,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    review_id,
                    pr_id,
                    repo,
                    i,
                    learning.agent_of(f),
                    learning.lens_of(f),
                    f.get("severity", "nit"),
                    f.get("file", ""),
                    now(),
                )
                for i, f in enumerate(findings)
            ],
        )
        self.conn.commit()

    @_locked
    def record_review(self, review_id: int) -> None:
        """Start tracking a posted review's findings. Findings it carried over
        from the previous review take over from the old rows (marked
        `carried`, not counted); the ones the re-review found fixed count as fixed."""
        r = self.conn.execute(
            "SELECT r.pr_id, r.findings_json, r.output_json, p.repo FROM reviews r JOIN prs p ON p.id = r.pr_id"
            " WHERE r.id = ?",
            (review_id,),
        ).fetchone()
        if not r:
            return
        stored = json.loads(r["output_json"] or "{}")
        out, meta = stored.get("out", {}), stored.get("meta", {})
        self.record_findings(review_id, r["pr_id"], r["repo"], json.loads(r["findings_json"] or "[]"))
        prev = meta.get("previous_review_id")
        if prev:
            for x in out.get("previous_findings") or []:
                if isinstance(x.get("id"), int):
                    self.conn.execute(
                        "UPDATE finding_outcomes SET outcome = ?, updated_at = ? WHERE review_id = ? AND idx = ?"
                        " AND outcome = 'open'",
                        ("fixed" if x.get("resolved") else "carried", now(), prev, x["id"]),
                    )
            self.conn.commit()

    # ------------------------------------------------------------ team memory
    @_locked
    def add_rule(self, repo: str, area: str, agent: str, finding: str, reason: str, pr_url: str = "") -> bool:
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO team_rules (repo, area, agent, finding, reason, pr_url, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (repo, area, agent, finding[:400], reason[:400], pr_url, now()),
        )
        self.conn.commit()
        return cur.rowcount > 0

    @_locked
    def rules(self, repo: str = "", areas: list[str] | None = None) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM team_rules", []
        if repo:
            q += " WHERE repo = ?"
            args.append(repo)
            if areas is not None:
                q += f" AND area IN ({','.join('?' * len(areas))})" if areas else " AND 0"
                args += areas
        return self.conn.execute(q + " ORDER BY id DESC", args).fetchall()

    @_locked
    def rule_hit(self, rule_id: int) -> None:
        self.conn.execute("UPDATE team_rules SET hits = hits + 1 WHERE id = ?", (rule_id,))
        self.conn.commit()

    @_locked
    def forget_rule(self, rule_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM team_rules WHERE id = ?", (rule_id,))
        self.conn.commit()
        return cur.rowcount > 0

    # ------------------------------------------------------------ flaky specs
    @_locked
    def flaky_seen(self, repo: str, specs: list[str]) -> None:
        self.conn.executemany(
            "INSERT INTO flaky_specs (repo, spec, last_seen) VALUES (?, ?, ?)"
            " ON CONFLICT(repo, spec) DO UPDATE SET seen = seen + 1, last_seen = excluded.last_seen",
            [(repo, s, now()) for s in specs],
        )
        self.conn.commit()

    @_locked
    def flaky(self, repo: str, min_seen: int = 1) -> dict[str, int]:
        return dict(
            self.conn.execute(
                "SELECT spec, seen FROM flaky_specs WHERE repo = ? AND seen >= ? ORDER BY seen DESC",
                (repo, min_seen),
            ).fetchall()
        )

    # ------------------------------------------------------------ risk, overlaps
    @_locked
    def past_blockers(self, repo: str, areas: list[str]) -> int:
        """Important findings authors fixed in these areas before."""
        from . import learning

        rows = self.conn.execute(
            "SELECT file FROM finding_outcomes WHERE repo = ? AND severity = 'important' AND outcome = 'fixed'",
            (repo,),
        ).fetchall()
        return sum(1 for (f,) in rows if learning.path_group(f) in areas)

    @_locked
    def open_prs_with_hunks(self, repo: str, except_url: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT url, number, title, hunks_json FROM prs WHERE repo = ? AND url != ? AND hunks_json IS NOT NULL"
            " AND status NOT IN ('merged', 'closed', 'dropped')",
            (repo, except_url),
        ).fetchall()

    @_locked
    def closed_with_open_findings(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT DISTINCT p.* FROM prs p JOIN finding_outcomes o ON o.pr_id = p.id"
            " WHERE p.status IN ('merged', 'closed') AND o.outcome = 'open'"
        ).fetchall()

    @_locked
    def backfill_outcomes(self) -> int:
        """Start tracking posted reviews from before learning existed, oldest
        first, so carried and fixed findings link up the same way."""
        ids = [
            r[0]
            for r in self.conn.execute(
                "SELECT id FROM reviews WHERE posted = 1 AND verdict IN ('APPROVE', 'REQUEST_CHANGES')"
                " AND id NOT IN (SELECT DISTINCT review_id FROM finding_outcomes) ORDER BY id"
            )
        ]
        for i in ids:
            self.record_review(i)
        return len(ids)

    @_locked
    def mark_fixed(self, review_id: int, indexes: list[int]) -> int:
        """A re-review found these findings of an earlier review resolved."""
        cur = self.conn.executemany(
            "UPDATE finding_outcomes SET outcome = 'fixed', updated_at = ? WHERE review_id = ? AND idx = ?"
            " AND outcome = 'open'",
            [(now(), review_id, i) for i in indexes],
        )
        self.conn.commit()
        return cur.rowcount

    @_locked
    def open_findings(self, pr_id: int) -> list[sqlite3.Row]:
        """Still-open findings of a PR, with the finding itself from its review."""
        return self.conn.execute(
            "SELECT o.id, o.idx, r.findings_json FROM finding_outcomes o JOIN reviews r ON r.id = o.review_id"
            " WHERE o.pr_id = ? AND o.outcome = 'open'",
            (pr_id,),
        ).fetchall()

    @_locked
    def set_outcomes(self, outcomes: list[tuple[int, str]]) -> None:
        self.conn.executemany(
            "UPDATE finding_outcomes SET outcome = ?, updated_at = ? WHERE id = ?",
            [(o, now(), i) for i, o in outcomes],
        )
        self.conn.commit()

    @_locked
    def outcome_rows(self, column: str = "key", since_iso: str = "") -> list[tuple[str, str]]:
        """(group, outcome) pairs for learning.scores. column: key (agent or
        agent [lens]) · agent · repo · path."""
        rows = self.conn.execute(
            "SELECT agent, lens, repo, file, outcome FROM finding_outcomes WHERE updated_at >= ?", (since_iso,)
        ).fetchall()
        from . import learning

        def group(r) -> str:
            if column == "agent":
                return r["agent"]
            if column == "repo":
                return r["repo"].split("/")[-1]
            if column == "path":
                return f"{r['repo'].split('/')[-1]}: {learning.path_group(r['file'])}"
            return f"{r['agent']} [{r['lens']}]" if r["lens"] else r["agent"]

        return [(group(r), r["outcome"]) for r in rows]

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
    def snooze(self, url: str, until_iso: str | None) -> None:
        self.conn.execute("UPDATE prs SET snoozed_until = ? WHERE url = ?", (until_iso, url))
        self.conn.commit()

    @_locked
    def set_ignored(self, url: str, ignored: bool) -> None:
        self.conn.execute("UPDATE prs SET ignored = ? WHERE url = ?", (int(ignored), url))
        self.conn.commit()

    @_locked
    def export_rows(self, since_iso: str = "") -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT r.created_at, p.repo, p.number, p.title, p.author, p.url, r.sha, r.kind, r.verdict, r.posted,"
            " r.review_url, r.cost_usd, r.duration_s, r.findings_json, r.tests_json, r.skills FROM reviews r"
            " JOIN prs p ON p.id = r.pr_id WHERE r.created_at >= ? AND r.verdict IN ('APPROVE', 'REQUEST_CHANGES')"
            " ORDER BY r.id",
            (since_iso,),
        ).fetchall()

    @_locked
    def dashboard(self, days: int = 14) -> dict:
        """Everything the stats screen shows, in a handful of queries."""
        from datetime import date, timedelta

        done = "verdict IN ('APPROVE', 'REQUEST_CHANGES')"
        n, approved, changes, avg_s = self.conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(verdict = 'APPROVE'), 0), COALESCE(SUM(verdict = 'REQUEST_CHANGES'), 0),"
            f" COALESCE(AVG(NULLIF(duration_s, 0)), 0) FROM reviews WHERE {done}"
        ).fetchone()
        cost = self.conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM reviews").fetchone()[0]
        counts = dict(
            self.conn.execute(
                f"SELECT substr(created_at, 1, 10), COUNT(*) FROM reviews WHERE {done} AND created_at >= date('now', ?)"
                " GROUP BY 1",
                (f"-{days - 1} days",),
            ).fetchall()
        )
        today = date.today()
        per_day = {(today - timedelta(days=days - 1 - i)).isoformat(): 0 for i in range(days)}
        for k in per_day:
            per_day[k] = counts.get(k, 0)
        by_repo = self.conn.execute(
            "SELECT p.repo, COALESCE(SUM(r.cost_usd), 0) AS c FROM reviews r JOIN prs p ON p.id = r.pr_id"
            " GROUP BY p.repo ORDER BY c DESC LIMIT 6"
        ).fetchall()
        agents: dict[str, int] = {}
        for (fj,) in self.conn.execute(f"SELECT findings_json FROM reviews WHERE {done}"):
            for f in json.loads(fj or "[]"):
                src = (f.get("source") or "unknown").split(":")[-1]
                agents[src] = agents.get(src, 0) + 1
        return {
            "reviews": n,
            "approved": approved,
            "changes": changes,
            "cost": cost,
            "avg_minutes": avg_s / 60,
            "per_day": per_day,
            "cost_by_repo": [(r.split("/")[-1], c) for r, c in by_repo],
            "by_agent": sorted(agents.items(), key=lambda kv: -kv[1])[:8],
            **self._spending(),
            **self._learning(),
        }

    def _learning(self) -> dict:
        """What authors did with the findings (called with the lock held)."""
        from . import learning

        decided = [s for s in learning.scores(self.outcome_rows()) if s.decided]
        paths = [s for s in learning.scores(self.outcome_rows("path")) if s.decided >= 3]
        return {
            "acted": sorted(decided, key=lambda s: (-s.decided, s.key))[:10],
            "noisy_paths": sorted(paths, key=lambda s: (s.rate, -s.decided))[:5],
            "outcomes": dict(
                self.conn.execute("SELECT outcome, COUNT(*) FROM finding_outcomes GROUP BY outcome").fetchall()
            ),
        }

    def _spending(self) -> dict:
        """Where the money goes: by model, by PR size, and this month's pace.
        Called with the lock held (from dashboard)."""
        from calendar import monthrange
        from datetime import UTC, datetime

        now = datetime.now().astimezone()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        month = self.conn.execute(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM reviews WHERE created_at >= ?",
            (start.astimezone(UTC).isoformat(timespec="seconds"),),
        ).fetchone()[0]
        days_in = monthrange(now.year, now.month)[1]
        elapsed = max((now - start).total_seconds() / 86400, 1.0)
        models: dict[str, float] = {}
        agents: dict[str, float] = {}
        tiers: dict[str, list[float]] = {}
        for out, cost, kind in self.conn.execute(
            "SELECT output_json, cost_usd, kind FROM reviews WHERE cost_usd > 0 ORDER BY id DESC LIMIT 500"
        ):
            try:
                meta = json.loads(out or "{}").get("meta", {})
            except ValueError:
                continue
            for m, c in (meta.get("models") or {}).items():
                name = next((k for k in ("opus", "sonnet", "haiku", "fable") if k in m), m)
                models[name] = models.get(name, 0) + float(c or 0)
            for a, c in (meta.get("agent_costs") or {}).items():
                agents[a] = agents.get(a, 0) + float(c or 0)
            if kind == "initial" and meta.get("tier"):
                tiers.setdefault(meta["tier"], []).append(float(cost))
        return {
            "month": month,
            "month_projected": month / elapsed * days_in,
            "cost_by_model": sorted(models.items(), key=lambda kv: -kv[1]),
            "cost_by_agent": sorted(agents.items(), key=lambda kv: -kv[1])[:8],
            "avg_by_tier": [
                (t, sum(tiers[t]) / len(tiers[t]), len(tiers[t]))
                for t in ("small", "medium", "large", "x-large")
                if t in tiers
            ],
        }

    @_locked
    def total_cost(self) -> float:
        return self.conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM reviews").fetchone()[0]

    @_locked
    def avg_cost_for_tier(self, tier: str, last: int = 20, kind: str = "initial") -> tuple[float, int]:
        """Average cost of the latest reviews of one kind in a size tier, and how many."""
        rows = self.conn.execute(
            "SELECT cost_usd FROM reviews WHERE kind = ? AND cost_usd > 0"
            " AND json_extract(output_json, '$.meta.tier') = ? ORDER BY id DESC LIMIT ?",
            (kind, tier, last),
        ).fetchall()
        return (sum(r[0] for r in rows) / len(rows) if rows else 0.0), len(rows)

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

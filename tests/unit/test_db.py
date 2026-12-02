import sqlite3
import threading

from reviewer_bot.db import DB


def test_concurrent_writers_do_not_corrupt_or_raise(tmp_path):
    db = DB(tmp_path / "x.sqlite3")
    urls = [f"https://github.com/a/b/pull/{i}" for i in range(40)]
    errors = []

    def work(u):
        try:
            db.add_if_new(u, "a/b", 1, "t", "dev")
            db.update(u, status="reviewing")
            pr = db.get(u)
            db.add_review(
                pr_id=pr["id"],
                sha="s",
                kind="initial",
                verdict="APPROVE",
                posted=True,
                review_url=None,
                summary="",
                findings=[],
                tests={},
                cost_usd=0.1,
                duration_s=1,
            )
            db.update(u, status="approved")
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=work, args=(u,)) for u in urls]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert len(db.all()) == 40
    assert round(db.total_cost(), 2) == 4.0


def test_old_database_is_migrated(tmp_path):
    path = tmp_path / "old.sqlite3"
    con = sqlite3.connect(path)
    con.executescript("""
    CREATE TABLE reviews (id INTEGER PRIMARY KEY, pr_id INTEGER, sha TEXT, kind TEXT, verdict TEXT,
      posted INTEGER, review_url TEXT, summary TEXT, findings_json TEXT, tests_json TEXT,
      cost_usd REAL, duration_s REAL, created_at TEXT);
    """)
    con.close()
    db = DB(path)
    cols = {r[1] for r in db.conn.execute("PRAGMA table_info(reviews)")}
    assert {"session_id", "skills", "payload_json"} <= cols


def test_every_public_method_takes_the_lock():
    """Parallel reviews share one connection; an unlocked method crashes sqlite
    intermittently (SystemError), which is how add_review was caught."""
    import inspect

    public = [n for n, f in inspect.getmembers(DB, inspect.isfunction) if not n.startswith("_")]
    assert public
    assert [n for n in public if not getattr(getattr(DB, n), "locked", False)] == []

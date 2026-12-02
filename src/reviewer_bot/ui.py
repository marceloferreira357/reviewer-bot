"""Plain rich output for the one-shot commands (once, review, status). The
full-screen app is tui.py."""

from __future__ import annotations

import json
import time
from datetime import datetime

from rich.console import Console, Group
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from .bot import Reporter
from .claude_runner import Activity
from .db import DB

# Claude's palette.
CLAY = "#D97757"
CLAY_LIGHT = "#E8A188"
CLAY_DARK = "#B85C3E"
CREAM = "#F0EEE6"
MUTED = "#8C8A80"
OK = "#5FAF73"
BAD = "#E0605A"
WARN = "#E3B341"

console = Console(highlight=False)


STATUS_STYLE = {
    "pending": (WARN, "◌ pending"),
    "reviewing": (CLAY, "✻ reviewing"),
    "approved": (OK, "✔ approved"),
    "changes_requested": (BAD, "✖ changes requested"),
    "error": (WARN, "⚠ error (will retry)"),
    "failed": (BAD, "⚠ failed (needs retry)"),
    "skipped": (MUTED, "⊘ skipped (too large)"),
    "awaiting_ci": (CLAY_LIGHT, "⏳ waiting for CI"),
    "dropped": (MUTED, "– dropped"),
    "merged": (MUTED, "⇢ merged"),
    "closed": (MUTED, "× closed"),
}


def status_table(db: DB, limit: int = 15) -> Table:
    t = Table(border_style=CLAY_DARK, header_style=f"bold {CLAY}", expand=False, pad_edge=False)
    t.add_column("PR", style=CREAM, no_wrap=True)
    t.add_column("status", no_wrap=True)
    t.add_column("title", style=MUTED, max_width=48, no_wrap=True)
    t.add_column("reviewed", style=MUTED, no_wrap=True)
    t.add_column("cost", style=MUTED, justify="right", no_wrap=True)
    rows = db.overview()
    for r in rows[:limit]:
        color, label = STATUS_STYLE.get(r["status"], (MUTED, r["status"]))
        cost = r["cost"]
        repo = r["repo"].split("/")[-1]
        t.add_row(
            f"{repo}#{r['number']}",
            Text(label, style=color),
            r["title"],
            (r["last_reviewed_sha"] or "")[:9],
            f"${cost:.2f}" if cost else "",
        )
    if not rows:
        t.add_row("—", Text("nothing tracked yet", style=MUTED), "", "", "")
    return t


def _clock() -> str:
    return datetime.now().strftime("%H:%M")


def _pr_label(url: str) -> str:
    parts = url.rstrip("/").split("/")
    return f"{parts[-3]}#{parts[-1]}" if len(parts) >= 4 else url


class RichReporter(Reporter):
    def __init__(self) -> None:
        self._status = None
        self._started = 0.0
        self._steps = 0

    def cycle_started(self) -> None:
        console.print(Rule(Text(f" {_clock()} · checking GitHub ", style=MUTED), style=CLAY_DARK))

    def discovered(self, url: str, title: str, author: str) -> None:
        console.print(
            Text.assemble(
                ("  ✚ ", f"bold {CLAY}"),
                (_pr_label(url), f"bold {CREAM}"),
                (f"  {title}", CREAM),
                (f"  by {author}", MUTED),
            )
        )

    def note(self, msg: str) -> None:
        console.print(Text(f"  · {msg}", style=MUTED))

    def review_started(self, url, title, sha, kind, skills, tests=None) -> None:
        head = Text.assemble(
            ("✻ ", f"bold {CLAY}"),
            ("Re-reviewing " if kind == "re_review" else "Reviewing ", f"bold {CREAM}"),
            (_pr_label(url), f"bold {CLAY}"),
            (f" @ {sha[:9]}", MUTED),
        )
        chips = Text("  ".join(f"✻ {s.split(':')[-1]}" for s in skills), style=CLAY_LIGHT)
        planned = Text("🧪 " + (" · ".join(tests) if tests else "no tests planned"), style=MUTED)
        console.print(Panel(Group(head, Text(title, style=CREAM), chips, planned), border_style=CLAY, padding=(0, 1)))
        self._started, self._steps = time.monotonic(), 0
        self._status = console.status(self._status_text(), spinner="dots", spinner_style=CLAY)
        self._status.start()

    def _status_text(self) -> Text:
        s = int(time.monotonic() - self._started)
        return Text(f"Claude is reviewing · {s // 60}m{s % 60:02d}s · {self._steps} steps", style=CLAY_LIGHT)

    def activity(self, url: str, a: Activity) -> None:
        self._steps += 1
        if a.kind == "skill":
            console.print(Text.assemble(("  ✻ skill ", f"bold {CLAY}"), (a.text, CLAY_LIGHT)))
        elif a.kind == "task":
            console.print(Text(f"  ⧉ {a.text}", style=CLAY_LIGHT))
        elif a.kind == "tool":
            console.print(Text(f"  › {a.text}", style=CREAM))
        else:
            console.print(Text(f"    ↳ {a.text}", style=MUTED))
        if self._status:
            self._status.update(self._status_text())

    def _stop(self) -> None:
        if self._status:
            self._status.stop()
            self._status = None

    def review_finished(self, url, event, review_url, cost, findings, blocking, tests, dry_run, body) -> None:
        self._stop()
        approved = event == "APPROVE"
        color = OK if approved else BAD
        verdict = "✔ APPROVED" if approved else "✖ CHANGES REQUESTED"
        if dry_run:
            verdict += "  (dry run, not posted)"
        counts = {s: sum(1 for f in findings if f["severity"] == s) for s in ("important", "pre_existing", "nit")}
        t_color = {"passed": OK, "failed": BAD}.get(tests.get("status"), WARN)
        elapsed = int(time.monotonic() - self._started)
        lines = [
            Text(verdict, style=f"bold {color}"),
            Text.assemble(
                ("findings  ", MUTED),
                (f"{counts['important']} blocking", BAD if counts["important"] else MUTED),
                ("  ·  ", MUTED),
                (f"{counts['nit']} nits", CREAM),
                ("  ·  ", MUTED),
                (f"{counts['pre_existing']} pre-existing", MUTED),
            ),
            Text.assemble(
                ("tests     ", MUTED),
                (tests.get("status", "not_run").replace("_", " "), t_color),
                (f"  {tests.get('details', '')[:110]}", MUTED),
            ),
            Text.assemble(
                ("cost      ", MUTED),
                (f"${cost or 0:.2f}", CREAM),
                (f"  ·  {elapsed // 60}m{elapsed % 60:02d}s", MUTED),
            ),
        ]
        for b in blocking[:5]:
            lines.append(Text(f"  ✖ {b[:160]}", style=BAD))
        if review_url:
            lines.append(Text(review_url, style=f"underline {CLAY_LIGHT}"))
        lines.append(Text(f"ask Claude about it:  reviewer-bot chat {_pr_label(url)}", style=MUTED))
        console.print(Panel(Group(*lines), border_style=color, padding=(0, 1)))

    def review_held(self, url, msg) -> None:
        self._stop()
        console.print(Text(f"  ⏳ {_pr_label(url)}: agents done · {msg}", style=CLAY_LIGHT))

    def review_failed(self, url, error, attempts, parked) -> None:
        self._stop()
        msg = "parked; run `reviewer-bot retry` to try again" if parked else "will retry next check"
        console.print(
            Panel(
                Text.assemble(
                    (f"⚠ {_pr_label(url)} review failed ", f"bold {WARN}"),
                    (f"(attempt {attempts}, {msg})\n", MUTED),
                    (error[:600], CREAM),
                ),
                border_style=WARN,
                padding=(0, 1),
            )
        )

    def cycle_finished(self, stats: dict) -> None:
        if stats["reviewed"] == 0:
            console.print(
                Text(f"  ✓ nothing new to review · {stats['watched']} PRs watched · no tokens spent", style=OK)
            )
        if stats["queued"]:
            console.print(Text(f"  · {stats['queued']} more queued for the next check", style=MUTED))


def print_review_detail(db: DB, row) -> None:
    last = db.last_review(row["id"])
    console.print(status_table(db))
    if not last:
        return
    findings = json.loads(last["findings_json"])
    console.print(
        Text(
            f"\nlast review of {row['repo']}#{row['number']}: {last['verdict']} · ${last['cost_usd'] or 0:.2f}",
            style=CLAY,
        )
    )
    for f in findings:
        color = {"important": BAD, "nit": CREAM}.get(f["severity"], MUTED)
        console.print(Text(f"  [{f['severity']}] {f['file']}:{f.get('line', '?')}  {f['summary'][:200]}", style=color))

"""reviewer-bot's full-screen terminal app (Textual). Keyboard-first: every
action has a key, listed in the footer and in the [h] help screen."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen, Screen
from textual.selection import Selection
from textual.strip import Strip
from textual.theme import Theme
from textual.widgets import DataTable, Footer, Input, Markdown, RichLog, Static, TabbedContent, TabPane

from . import claude_runner, compat, effects, workspace
from . import help as help_text
from .bot import Bot, CycleLocked, Reporter, cycle_lock, spent_this_month, spent_today
from .config import Config
from .db import DB
from .github import GitHub, rate_limited

log = logging.getLogger(__name__)

CLAY = "#D97757"
CLAY_LIGHT = "#E8A188"
CLAY_DARK = "#B85C3E"
OK = "#5FAF73"
BAD = "#E0605A"
WARN = "#E3B341"
MUTED = "#8C8A80"

CUSTOM_KEYS = (
    "primary",
    "secondary",
    "accent",
    "foreground",
    "background",
    "surface",
    "panel",
    "success",
    "warning",
    "error",
    "dark",
)

THEMES = [
    Theme(
        name="claude",
        primary=CLAY,
        secondary=CLAY_LIGHT,
        accent=CLAY_DARK,
        foreground="#F0EEE6",
        background="#1F1E1B",
        surface="#262521",
        panel="#2F2D29",
        success=OK,
        warning=WARN,
        error=BAD,
        dark=True,
    ),
    Theme(
        name="claude-light",
        primary="#C15F3C",
        secondary=CLAY,
        accent=CLAY_DARK,
        foreground="#1F1E1B",
        background="#FAF9F5",
        surface="#F0EEE6",
        panel="#E8E5DA",
        success="#3D8B50",
        warning="#B7871B",
        error="#C2412F",
        dark=False,
    ),
    Theme(
        name="midnight",
        primary="#7AA2F7",
        secondary="#BB9AF7",
        accent="#7DCFFF",
        foreground="#C0CAF5",
        background="#16161E",
        surface="#1A1B26",
        panel="#24283B",
        success="#9ECE6A",
        warning="#E0AF68",
        error="#F7768E",
        dark=True,
    ),
    Theme(
        name="paper",
        primary="#2F5D8A",
        secondary="#5B7DA3",
        accent="#8A5A2F",
        foreground="#2B2B2B",
        background="#FBF8F1",
        surface="#F3EEE2",
        panel="#E9E2D0",
        success="#3E7D3E",
        warning="#A8741A",
        error="#B03A2E",
        dark=False,
    ),
    # Accessibility: maximum contrast, no subtle tints.
    Theme(
        name="high-contrast",
        primary="#FFD400",
        secondary="#00E5FF",
        accent="#FFFFFF",
        foreground="#FFFFFF",
        background="#000000",
        surface="#000000",
        panel="#1A1A1A",
        success="#00FF66",
        warning="#FFD400",
        error="#FF4D4D",
        dark=True,
    ),
]
THEME_ORDER = ["claude", "claude-light", "midnight", "paper", "high-contrast"]

STATUS = {
    "pending": ("◌", "pending", WARN),
    "reviewing": ("✻", "reviewing", CLAY),
    "approved": ("✔", "approved", OK),
    "changes_requested": ("✖", "changes requested", BAD),
    "error": ("⚠", "error · will retry", WARN),
    "failed": ("⚠", "failed · press x", BAD),
    "skipped": ("⊘", "too large · press R", WARN),
    "awaiting_ci": ("⏳", "waiting for CI", CLAY_LIGHT),
    "ignored": ("⊗", "ignored · i to watch", MUTED),
    "snoozed": ("☾", "snoozed", MUTED),
    "dropped": ("–", "dropped", MUTED),
    "merged": ("⇢", "merged", MUTED),
    "closed": ("×", "closed", MUTED),
}

# Fixed widths; the title column takes whatever is left (fit_columns).
COLUMNS = [
    (" ", "icon", 1),
    ("PR", "pr", 18),
    ("title", "title", 30),
    ("status", "status", 19),
    ("cost", "cost", 6),
    ("age", "updated", 8),
]

FILTERS = [
    ("all", None),
    ("open", {"pending", "reviewing", "approved", "changes_requested", "error"}),
    ("needs attention", {"changes_requested", "error", "failed", "skipped"}),
    ("done", {"approved", "merged", "closed", "dropped"}),
]

ROBOT = [
    "   ╭─────────╮   ",
    "   │  ◉   ◉  │   ",
    "   │   ═══   │   ",
    "   ╰────┬────╯   ",
    "  ╭─────┴─────╮  ",
    "  │  ✻  PR  ✻ │  ",
    "  ╰───────────╯  ",
]
WORDMARK = [
    "",
    "┏━┓┏━╸╻ ╻╻┏━╸╻ ╻┏━╸┏━┓   ┏┓ ┏━┓╺┳╸",
    "┣┳┛┣╸ ┃┏┛┃┣╸ ┃╻┃┣╸ ┣┳┛   ┣┻┓┃ ┃ ┃ ",
    "╹┗╸┗━╸┗┛ ╹┗━╸┗┻┛┗━╸╹┗╸   ┗━┛┗━┛ ╹ ",
    "",
    "pull-request reviews on autopilot",
    "powered by Claude Code ✻",
]
GRADIENT = [CLAY_LIGHT, CLAY_LIGHT, CLAY, CLAY, CLAY_DARK, CLAY_DARK, CLAY_DARK]
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
PULSE = [CLAY, "#DE8466", "#E39275", "#E8A188", "#E39275", "#DE8466", CLAY, "#C96A4A", CLAY_DARK, "#C96A4A"]


SHINE = "#FFE9DF"


def logo(lines: int = 7, shimmer: float = -99, blink: bool = False) -> Text:
    """The robot + wordmark. `shimmer` is the column of a light band sweeping
    across the wordmark; `blink` closes the robot's eyes for a frame."""
    width = max(len(w) for w in WORDMARK)
    t = Text(justify="left")
    for i in range(len(ROBOT)):
        if i:
            t.append("\n")
        if i >= lines:  # keep the final size so the box doesn't jump while revealing
            t.append(" " * (len(ROBOT[0]) + 2 + width))
            continue
        robot = ROBOT[i].replace("◉", "─") if blink and i == 1 else ROBOT[i]
        t.append(robot, style=f"bold {GRADIENT[i]}")
        t.append("  ")
        word = WORDMARK[i].ljust(width)
        if i == 5:
            t.append(word)
        elif i == 6:
            t.append(word, style=f"italic {MUTED}")
        else:
            for col, ch in enumerate(word):
                d = abs(col - shimmer)
                style = f"bold {SHINE}" if d < 1.5 else f"bold {CLAY_LIGHT}" if d < 4 else f"bold {GRADIENT[i]}"
                t.append(ch, style=style)
    return t


class FeedLog(RichLog):
    """RichLog keeps its colours but gains mouse selection: Textual's RichLog
    stores pre-rendered strips and can't be selected out of the box."""

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        text = "\n".join(strip.text for strip in self.lines)
        return selection.extract(text), "\n"

    def selection_updated(self, selection: Selection | None) -> None:
        self._line_cache.clear()
        self.refresh()

    def _render_line(self, y: int, scroll_x: int, width: int) -> Strip:
        line = super()._render_line(y, scroll_x, width)
        selection = self.text_selection
        if selection is None or y >= len(self.lines):
            return line
        span = selection.get_span(y)
        if span is None:
            return line
        start, end = span
        if end == -1:
            end = self.lines[y].cell_length
        start, end = max(0, start - scroll_x), max(0, end - scroll_x)
        style = self.screen.get_component_rich_style("screen--selection")
        return Strip.join([line.crop(0, start), line.crop(start, end).apply_style(style), line.crop(end, width)])


def selectable(parts: list) -> Text:
    """One Text block instead of a rich Group, so the mouse can select (and
    ctrl+c copy) across lines: Textual can't select inside a Group."""
    out = Text()
    for i, part in enumerate(parts):
        if i:
            out.append("\n")
        out.append_text(part if isinstance(part, Text) else Text(str(part)))
    return out


def review_markdown(row, last) -> str:
    """The review as Markdown, ready to paste into Slack, Linear or a PR comment."""
    if last["payload_json"]:
        body = json.loads(last["payload_json"])["body"]
        body = re.sub(r"<!-- reviewer-bot[^>]*-->", "", body).strip()  # markers + hidden state
        comments = json.loads(last["payload_json"]).get("comments") or []
        if comments:
            body += "\n\n**Inline comments:**\n" + "\n".join(
                f"- `{c['path']}:{c['line']}` {c['body']}" for c in comments
            )
        return f"## {row['repo']}#{row['number']}: {row['title']}\n{row['url']}\n\n{body}\n"
    findings = json.loads(last["findings_json"])
    lines = [
        f"## {row['repo']}#{row['number']}: {row['title']}",
        row["url"],
        "",
        f"**{last['verdict'].replace('_', ' ').title()}**",
        "",
        last["summary"] or "",
    ]
    for f in findings:
        lines.append(f"- **{f['severity']}** `{f['file']}:{f.get('line') or '?'}`: {f['summary']}")
    return "\n".join(lines) + "\n"


def pr_label(url: str) -> str:
    parts = url.rstrip("/").split("/")
    return f"{parts[-3]}#{parts[-1]}" if len(parts) >= 4 else url


def ago(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        then = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    s = int((datetime.now(then.tzinfo) - then).total_seconds())
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit} ago"
    return "just now"


# --------------------------------------------------------------------- screens
class SplashScreen(Screen):
    """Logo build-up with a shimmer sweep, then a real startup checklist
    (config, GitHub login, Claude Code, database), then a fade out.
    Dismisses with the GitHub login (or None)."""

    BINDINGS = [Binding("escape,enter,space", "skip", show=False)]

    def __init__(self, cfg: Config, gh: GitHub, db: DB, animate: bool) -> None:
        super().__init__()
        self.cfg, self.gh, self.db, self.animate = cfg, gh, db, animate
        self.frame = 0
        self.steps = [
            ["Configuration", "wait", ""],
            ["GitHub", "wait", ""],
            ["Claude Code", "wait", ""],
            ["Database", "wait", ""],
        ]
        self.login: str | None = None
        self.done = False
        self.leaving = False

    def compose(self) -> ComposeResult:
        with Container(id="splash-box"):
            yield Static(id="splash-art")
            yield Static(id="splash-steps")
            yield Static(Text("press any key to skip", style=MUTED), id="splash-hint")

    def on_mount(self) -> None:
        self.set_interval(1 / 30, self._frame)
        self.run_checks()

    def _frame(self) -> None:
        self.frame += 1
        revealed = min(len(ROBOT), self.frame // 3 + 1) if self.animate else len(ROBOT)
        width = max(len(w) for w in WORDMARK)
        sweep = (self.frame * 1.1) % (width + 40) - 20 if self.animate else -99
        self.query_one("#splash-art", Static).update(logo(revealed, shimmer=sweep))
        self.query_one("#splash-steps", Static).update(self._steps_text())

    def _steps_text(self) -> Text:
        t = Text()
        for i, (name, state, detail) in enumerate(self.steps):
            if i:
                t.append("\n")
            if state == "wait":
                t.append("  ·  ", style=MUTED)
            elif state == "run":
                t.append(f"  {SPINNER[self.frame // 2 % len(SPINNER)]}  ", style=f"bold {CLAY}")
            elif state == "ok":
                t.append("  ✔  ", style=f"bold {OK}")
            else:
                t.append("  ✖  ", style=f"bold {BAD}")
            t.append(f"{name:<15}", style="bold" if state != "wait" else MUTED)
            t.append(detail, style=MUTED if state != "fail" else BAD)
        return t

    def _set(self, i: int, state: str, detail: str = "") -> None:
        self.steps[i][1], self.steps[i][2] = state, detail

    @work(thread=True, group="splash")
    def run_checks(self) -> None:
        pace = (lambda: time.sleep(0.18)) if self.animate else (lambda: None)
        cfg = self.cfg
        checks = [
            lambda: (
                f"{sum(s.enabled for s in cfg.skills)} skills · "
                f"{'dry run' if cfg.dry_run else 'live'} · every {cfg.schedule.poll_interval_minutes:g} min"
            ),
            lambda: f"signed in as {self._login()}",
            lambda: (
                subprocess.run(
                    [*compat.command(cfg.claude.bin), "--version"], capture_output=True, timeout=20, **compat.TEXT
                ).stdout.strip()
                or "found"
            ),
            lambda: f"{len(self.db.all())} PRs tracked · ${self.db.total_cost():.2f} spent",
        ]
        for i, check in enumerate(checks):
            self.app.call_from_thread(self._set, i, "run")
            pace()
            try:
                detail = check()
                self.app.call_from_thread(self._set, i, "ok", detail)
            except Exception as e:
                self.app.call_from_thread(self._set, i, "fail", str(e).splitlines()[0][:70] if str(e) else "failed")
        self.app.call_from_thread(self._checks_done)

    def _login(self) -> str:
        self.login = self.gh.login()
        return self.login

    def _checks_done(self) -> None:
        self.done = True
        self.set_timer(0.7 if self.animate else 0.05, self._leave)

    def _leave(self) -> None:
        if self.leaving or not self.is_current:
            return
        self.leaving = True
        box = self.query_one("#splash-box")
        if self.animate:
            box.styles.animate("opacity", value=0.0, duration=0.35, on_complete=lambda: self.dismiss(self.login))
        else:
            self.dismiss(self.login)

    def on_key(self) -> None:
        self.action_skip()

    def action_skip(self) -> None:
        self.animate = False
        if self.done:
            self._leave()


class FadeModal(ModalScreen):
    """Modal whose box fades and lifts in."""

    BOX = ""

    def on_mount(self) -> None:
        if self.BOX:
            box = self.query_one(self.BOX)
            box.styles.opacity = 0.0
            box.styles.animate("opacity", value=1.0, duration=0.18)


class HelpScreen(FadeModal):
    BOX = "#help-box"

    BINDINGS = [
        Binding("escape,h,q,question_mark", "close", "Close"),
        *[Binding(str(i + 1), f"tab({i})", show=False) for i in range(len(help_text.TABS))],
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="help-box"):
            yield Static(
                Text.assemble(
                    ("✻ ", f"bold {CLAY}"), ("reviewer-bot help", "bold"), ("   1–6 switch tabs · esc closes", MUTED)
                ),
                id="help-title",
            )
            with TabbedContent(id="help-tabs"):
                for i, (title, md) in enumerate(help_text.TABS):
                    with TabPane(f"{i + 1} {title}", id=f"help-{i}"), VerticalScroll():
                        yield Markdown(md)

    def action_tab(self, i: int) -> None:
        self.query_one(TabbedContent).active = f"help-{i}"

    def action_close(self) -> None:
        self.dismiss()


class DashboardScreen(FadeModal):
    """d: what the bot has done, with bars that grow in."""

    BOX = "#dash-box"
    BINDINGS = [Binding("escape,d,q", "close", "Close")]

    def __init__(self, db: DB, animate: bool = True, monthly_cap: float = 0.0) -> None:
        super().__init__()
        self.data = db.dashboard()
        self.monthly_cap = monthly_cap
        self.frame = 0 if animate else 99

    def compose(self) -> ComposeResult:
        with Vertical(id="dash-box"):
            yield Static(Text.assemble(("✻ ", f"bold {CLAY}"), ("Stats", "bold"), ("   esc closes", MUTED)))
            with VerticalScroll():
                yield Static(id="dash")

    def on_mount(self) -> None:
        super().on_mount()
        self.draw()
        if self.frame < 99:
            self.set_interval(0.05, self.tick, repeat=16)

    def tick(self) -> None:
        self.frame += 1
        self.draw()

    @staticmethod
    def bar(value: float, top: float, width: int, grow: float) -> str:
        cells = (value / top * width * grow) if top else 0
        full = int(cells)
        part = "▏▎▍▌▋▊▉"[int((cells - full) * 7)] if cells - full >= 1 / 7 else ""
        return "█" * full + part

    def draw(self) -> None:
        d = self.data
        grow = min(1.0, self.frame / 15) if self.frame < 99 else 1.0
        grow = 1 - (1 - grow) ** 3  # ease out
        t = Text()

        def heading(title: str) -> None:
            t.append(f"\n{title}\n", style=f"bold {CLAY}")

        n, cost = d["reviews"], d["cost"]
        t.append("  ")
        for value, label in (
            (f"{n}", "reviews"),
            (f"{d['approved']}", "approved"),
            (f"{d['changes']}", "changes requested"),
            (f"${cost:.2f}", "spent"),
            (f"${(cost / n) if n else 0:.2f}", "per review"),
            (f"{d['avg_minutes']:.1f}m", "avg time"),
        ):
            t.append(value, style=f"bold {CLAY}")
            t.append(f" {label}    ", style=MUTED)
        t.append("\n")

        heading("Reviews, last 14 days")
        top = max(d["per_day"].values() or [0]) or 1
        for day, count in d["per_day"].items():
            t.append(f"  {day[5:]}  ", style=MUTED)
            t.append(self.bar(count, top, 40, grow), style=CLAY)
            t.append(f" {count}\n" if count else "\n", style=MUTED)

        heading("Verdicts")
        total = (d["approved"] + d["changes"]) or 1
        t.append("  ")
        t.append(self.bar(d["approved"], total, 50, grow), style=OK)
        t.append(self.bar(d["changes"], total, 50, grow), style=BAD)
        t.append(f"  ✔ {d['approved']}  ✖ {d['changes']}\n", style=MUTED)

        heading("Spending")
        t.append("  this month ", style=MUTED)
        t.append(f"${d['month']:.2f}", style=f"bold {CLAY}")
        t.append("   on pace for ", style=MUTED)
        t.append(f"${d['month_projected']:.2f}", style="bold")
        cap = self.monthly_cap
        t.append(f" / ${cap:g}\n" if cap else " / ∞\n", style=MUTED)
        if d["avg_by_tier"]:
            t.append("  per first review  ", style=MUTED)
            for tier, avg, count in d["avg_by_tier"]:
                t.append(f"{tier} ", style=MUTED)
                t.append(f"${avg:.2f}", style="bold")
                t.append(f" ({count})   ", style=MUTED)
            t.append("\n")

        heading("Findings authors act on")
        oc = d["outcomes"]
        decided = sum(oc.get(k, 0) for k in ("fixed", "pushed_back", "ignored"))
        if not decided:
            t.append(
                "  learning: nothing decided yet. A finding counts once a re-review finds it fixed,\n"
                "  or its PR merges or closes.\n",
                style=MUTED,
            )
        else:
            t.append(f"  {oc.get('fixed', 0)} fixed · {oc.get('pushed_back', 0)} pushed back · ", style=MUTED)
            t.append(f"{oc.get('ignored', 0)} ignored · {oc.get('open', 0)} still open\n", style=MUTED)
            for s in d["acted"]:
                t.append(f"  {s.key[:26]:<26} ", style=MUTED)
                color = OK if s.rate >= 0.5 else (WARN if s.rate >= 0.2 else BAD)
                t.append(self.bar(s.rate, 1, 30, grow), style=color)
                t.append(f" {s.rate:.0%}", style="bold")
                t.append(f" of {s.decided}\n", style=MUTED)
            if d["noisy_paths"]:
                t.append("  noisiest paths  ", style=MUTED)
                t.append(
                    "   ".join(f"{s.key} {s.rate:.0%} of {s.decided}" for s in d["noisy_paths"][:3]) + "\n",
                    style=WARN,
                )

        for title, rows, color, fmt in (
            ("Cost by model", d["cost_by_model"], CLAY, "${:.2f}"),
            ("Cost by agent", d["cost_by_agent"], CLAY_LIGHT, "${:.2f}"),
            ("Cost by repo", d["cost_by_repo"], CLAY_LIGHT, "${:.2f}"),
            ("Findings by agent", d["by_agent"], CLAY, "{:g}"),
        ):
            heading(title)
            top = max((v for _, v in rows), default=0) or 1
            for name, value in rows or [("—", 0)]:
                t.append(f"  {name[:22]:<22} ", style=MUTED)
                t.append(self.bar(value, top, 34, grow), style=color)
                t.append(f" {fmt.format(value)}\n", style=MUTED)
        self.query_one("#dash", Static).update(t)

    def action_close(self) -> None:
        self.dismiss()


class ConfirmScreen(FadeModal):
    BOX = "#confirm-box"

    BINDINGS = [Binding("y,enter", "answer(True)", "Yes"), Binding("n,escape", "answer(False)", "No")]

    def __init__(self, title: str, body: str, danger: bool = False) -> None:
        super().__init__()
        self.title_text, self.body, self.danger = title, body, danger

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box", classes="danger" if self.danger else ""):
            yield Static(Text(self.title_text, style=f"bold {BAD if self.danger else CLAY}"))
            yield Static(self.body, id="confirm-body")
            yield Static(Text.assemble(("[y]", "bold"), (" yes    ", MUTED), ("[n]", "bold"), (" no", MUTED)))

    def action_answer(self, value: bool) -> None:
        self.dismiss(value)


RISK_ICON = "◆"
RISK_COLOR = {"high": BAD, "medium": WARN, "low": OK}


def risk_level(score) -> str:
    if score is None:
        return ""
    return "high" if score >= 7 else ("medium" if score >= 4 else "low")


def _swap_cost(line: Text, value: str) -> Text:
    """The plan's cost line with its number replaced (for the count-up)."""
    start = line.plain.index("~$")
    end = line.plain.find(" ", start)
    end = len(line.plain) if end == -1 else end
    out = line[:start]
    out.append(value, style="bold")
    out.append_text(line[end:])
    return out


class PlanScreen(FadeModal):
    """P: what a review of the selected PR would do, before any token is spent."""

    BOX = "#plan-box"
    BINDINGS = [Binding("escape,P,q", "close", "Close"), Binding("R", "review", "Review now")]

    def __init__(self, bot: Bot, url: str) -> None:
        super().__init__()
        self.bot, self.url = bot, url

    def compose(self) -> ComposeResult:
        with Vertical(id="plan-box"):
            yield Static(
                Text.assemble(
                    ("✻ ", f"bold {CLAY}"),
                    ("Review plan", "bold"),
                    ("   decided in Python · no tokens spent · R reviews now · esc closes", MUTED),
                )
            )
            with VerticalScroll():
                yield Static(Text("  reading the diff…", style=MUTED), id="plan")

    def on_mount(self) -> None:
        super().on_mount()
        self.load()

    @work(thread=True, group="plan")
    def load(self) -> None:
        self.estimate = 0.0
        try:
            plan = self.bot.preview(self.url)
            self.estimate = plan["estimate"]
            view = self.render_plan(plan)
        except Exception as e:
            view = Text(f"  couldn't plan this PR: {e}", style=BAD)
        self.app.call_from_thread(self._show, view)

    def _show(self, view: Text) -> None:
        """Lines appear one after another and the cost counts up."""
        self.view, self.shown = view, 0
        if not getattr(self.app, "motion", True):
            self.shown = 999
            self._draw()
            return
        self.set_interval(1 / 30, self._step, repeat=40)

    def _step(self) -> None:
        self.shown += 1
        self._draw()

    def _draw(self) -> None:
        lines = self.view.split("\n")
        visible = lines[: effects.reveal(len(lines), self.shown)]
        if self.estimate and self.shown < 30:
            now = effects.count_up(self.estimate, self.shown, frames=24)
            visible = [_swap_cost(ln, f"~${now:.2f}") if "~$" in ln.plain else ln for ln in visible]
        try:
            self.query_one("#plan", Static).update(Text("\n").join(visible))
        except NoMatches:
            pass

    @staticmethod
    def render_plan(p: dict) -> Text:
        t = Text()
        t.append(f"\n  {p['title']}\n", style="bold")
        t.append(f"  {p['kind']} · {p['size']} lines to review in {p['files']} files · ", style=MUTED)
        t.append(f"{p['tier']} PR\n", style=f"bold {CLAY_LIGHT}")
        r = p.get("risk")
        if r:
            t.append(f"  {RISK_ICON} {r['level']} risk ({r['score']})", style=f"bold {RISK_COLOR[r['level']]}")
            t.append(f"  {' · '.join(r['reasons'])[:150]}\n", style=MUTED)
        if p.get("effort"):
            t.append(f"  code-review effort: {p['effort']}\n", style=MUTED)
        if p["too_large"]:
            t.append("  over the size limit: only a manual review (R) runs it\n", style=WARN)
        t.append("\n  Agents\n", style=f"bold {CLAY}")
        for name, model, required in p["agents"]:
            t.append(f"    {name.split(':')[-1]:<20}", style="bold")
            t.append(f"{model:<22}", style=CLAY_LIGHT if "sonnet" in model else MUTED)
            t.append("required\n" if required else "\n", style=MUTED)
        if not p["agents"]:
            t.append("    none apply\n", style=MUTED)
        how = (
            "Python starts each agent and merges the results"
            if p["orchestrator"] == "python"
            else ("one Claude orchestrator session runs them")
        )
        t.append(f"    {how}\n", style=MUTED)
        t.append("\n  Tests\n", style=f"bold {CLAY}")
        if p["test_kinds"]:
            for kind, reasons in p["test_kinds"].items():
                t.append(f"    {kind:<12}", style="bold")
                why = reasons[-1] if reasons else ""
                t.append(f"{why[:64] + ('…' if len(why) > 64 else '')}\n", style=MUTED)
        else:
            why = {"ci": "from the PR's CI checks", "off": "tests are off"}.get(p["tests_mode"]) or (
                p["tests_note"] or "no test kind applies"
            )
            t.append(f"    none run here: {why}\n", style=MUTED)
        t.append("\n  Estimated cost  ", style=f"bold {CLAY}")
        t.append(f"~${p['estimate']:.2f}", style="bold")
        t.append(f"   {p['estimate_basis']}\n", style=MUTED)
        return t

    def action_review(self) -> None:
        self.dismiss("review")

    def action_close(self) -> None:
        self.dismiss()


class SettingsScreen(FadeModal):
    BOX = "#settings-box"

    BINDINGS = [Binding("escape,s,q", "close", "Close")]

    def __init__(self, cfg: Config, plugin_actions_desc: list[str] | None = None) -> None:
        super().__init__()
        self.cfg = cfg
        self.plugin_actions_desc = plugin_actions_desc or []

    def compose(self) -> ComposeResult:
        with Vertical(id="settings-box"):
            yield Static(
                Text.assemble(
                    ("✻ ", f"bold {CLAY}"),
                    ("Settings", "bold"),
                    ("  read-only · edit config.toml and restart · esc closes", MUTED),
                )
            )
            with VerticalScroll():
                yield Static(self._settings_view())

    def _settings_view(self) -> Group:
        parts = []
        for name in ("schedule", "filters", "tests", "posting", "budget", "claude", "ui", "verdict", "prompt"):
            t = Table.grid(padding=(0, 2))
            t.add_column(style=MUTED, min_width=26)
            t.add_column()
            for k, v in asdict(getattr(self.cfg, name)).items():
                t.add_row(k, Text(json.dumps(v) if not isinstance(v, str) else repr(v)))
            parts += [Text(f"[{name}]", style=f"bold {CLAY}"), t, Text("")]
        sk = Table.grid(padding=(0, 2))
        sk.add_column(style=CLAY_LIGHT)
        sk.add_column(style=MUTED)
        for s in self.cfg.skills:
            when = "always" if not s.paths else f"{len(s.paths)} path globs"
            flags = ", ".join(
                f
                for f, on in (("required", s.required), ("re-reviews", s.on_re_review), ("disabled", not s.enabled))
                if on
            )
            sk.add_row(s.name, f"{when}; {flags}")
        parts += [Text("[[skills]]", style=f"bold {CLAY}"), sk, Text("")]
        pl = Table.grid(padding=(0, 2))
        pl.add_column(style=CLAY_LIGHT)
        pl.add_column()
        pl.add_column(style=MUTED)
        for p in self.cfg.plugins:
            state = (
                Text("error", style=BAD)
                if p.error
                else Text("on" if p.enabled else "off", style=OK if p.enabled else MUTED)
            )
            pl.add_row(p.name, state, ", ".join(p.hooks) or p.description[:60])
        parts += [
            Text("plugins", style=f"bold {CLAY}"),
            pl if self.cfg.plugins else Text("none", style=MUTED),
            Text(""),
        ]
        if self.plugin_actions_desc:
            parts += [Text("plugin keys: " + "  ".join(self.plugin_actions_desc), style=MUTED), Text("")]
        parts.append(Text(f"repos with notes: {', '.join(self.cfg.repos) or 'none'}", style=MUTED))
        parts.append(Text(f"data: {self.cfg.data_dir}", style=MUTED))
        return Group(*parts)

    def action_close(self) -> None:
        self.dismiss()


# -------------------------------------------------------------------- reporter
class TuiReporter(Reporter):
    """Bridges bot callbacks (worker threads) onto the UI thread."""

    def __init__(self, app: ReviewerApp) -> None:
        self.app = app

    def _ui(self, fn, *a) -> None:
        # A review thread can outlive the screen (quit mid-review): drop its
        # late callbacks instead of touching widgets that are gone.
        if self.app.quitting or not self.app.is_running:
            return
        try:
            self.app.call_from_thread(self._safe, fn, *a)
        except RuntimeError:  # already on the UI thread, or the loop is closing
            if threading.current_thread() is threading.main_thread():
                self._safe(fn, *a)

    def _safe(self, fn, *a) -> None:
        if self.app.quitting:
            return
        try:
            fn(*a)
        except NoMatches:
            pass

    def cycle_started(self) -> None:
        self._ui(self.app.feed_line, "", Text("checking GitHub…", style=MUTED))

    def discovered(self, url, title, author) -> None:
        self._ui(
            self.app.feed_line,
            url,
            Text.assemble(("✚ new PR ", f"bold {CLAY}"), (title, ""), (f"  by {author}", MUTED)),
        )
        self._ui(self.app.refresh_prs)

    def note(self, msg) -> None:
        if any(k in msg for k in ("learned ", "collapsed", "on purpose", "known flaky")):
            line = Text("🧠 ", style=f"bold {CLAY}")
            line.append(msg, style=f"italic {CLAY_LIGHT}")
            self._ui(self.app.feed_line, "", line)
            return
        self._ui(self.app.feed_line, "", Text(msg, style=MUTED))

    def review_started(self, url, title, sha, kind, skills, tests=None) -> None:
        self._ui(self.app.review_started, url, kind, sha, skills, tests or [])

    def activity(self, url, a) -> None:
        self._ui(self.app.review_activity, url, a)

    def review_finished(self, url, event, review_url, cost, findings, blocking, tests, dry_run, body) -> None:
        self._ui(self.app.review_finished, url, event, review_url, cost, findings, blocking, tests, dry_run)

    def review_failed(self, url, error, attempts, parked) -> None:
        self._ui(self.app.review_failed, url, error, attempts, parked)

    def review_held(self, url, msg) -> None:
        self._ui(self.app.review_held, url, msg)

    def cycle_finished(self, stats) -> None:
        self._ui(self.app.cycle_finished, stats)


# ------------------------------------------------------------------------- app
class ReviewerApp(App):
    TITLE = "reviewer-bot"
    # Absolute: plugin key bindings use a subclass, which must find it too.
    CSS_PATH = str(Path(__file__).with_name("tui.tcss"))
    BINDINGS = [
        Binding("r", "check_now", "Check now", id="check_now"),
        Binding("R", "review_selected", "Review PR", id="review_selected"),
        Binding("o", "open_pr", "Open", id="open_pr"),
        Binding("c", "chat", "Chat", id="chat"),
        Binding("p", "toggle_pause", "Pause", id="toggle_pause"),
        Binding("m", "toggle_mode", "Mode", id="toggle_mode"),
        Binding("f", "cycle_filter", "Filter", id="cycle_filter"),
        Binding("h,question_mark", "help", "Help", id="help"),
        Binding("q", "request_quit", "Quit", id="request_quit"),
        Binding("v", "open_review", "Open review", show=False, id="open_review"),
        Binding("x", "retry", "Retry", show=False, id="retry"),
        Binding("l", "zoom_feed", "Zoom feed", show=False, id="zoom_feed"),
        Binding("a", "zoom_agents", "Agents", show=False, id="zoom_agents"),
        Binding("t", "toggle_theme", "Theme", show=False, id="toggle_theme"),
        Binding("T", "cycle_tests", "Tests", show=False, id="cycle_tests"),
        Binding("slash", "search", "Search", show=False, id="search"),
        Binding("escape", "escape", show=False, id="escape"),
        Binding("z", "snooze", "Snooze", show=False, id="snooze"),
        Binding("i", "ignore", "Ignore", show=False, id="ignore"),
        Binding("d", "dashboard", "Dashboard", show=False, id="dashboard"),
        Binding("P", "plan", "Plan", show=False, id="plan"),
        Binding("s", "settings", "Settings", show=False, id="settings"),
        Binding("j", "move(1)", show=False, id="move_down"),
        Binding("k", "move(-1)", show=False, id="move_up"),
        Binding("g", "jump(0)", show=False, id="jump_top"),
        Binding("G", "jump(-1)", show=False, id="jump_bottom"),
        Binding("enter", "focus_detail", show=False, id="focus_detail"),
        # Copies the mouse selection when there is one; otherwise quits.
        Binding("ctrl+c,super+c", "copy_or_quit", show=False, priority=True, id="copy_or_quit"),
        Binding("y", "copy_link", "Copy link", show=False, id="copy_link"),
        Binding("Y", "copy_review", "Copy review", show=False, id="copy_review"),
    ]

    def __init__(self, cfg: Config, db: DB, gh: GitHub) -> None:
        super().__init__()
        self.cfg, self.db, self.gh = cfg, db, gh
        self.bot = Bot(cfg, db, gh, reporter=TuiReporter(self))
        self.plugin_actions: list = []
        self.query_text = ""
        self.login = "…"
        self.paused = False
        self.checking = False
        self.next_check = time.monotonic()
        self.filter_i = 0
        self.active: dict[str, dict] = {}
        self.tick = 0  # 1 per second
        self.frame = 0  # 10 per second, for animations
        self.quitting = False
        self.cost_today = 0.0
        self.cost_month = 0.0
        self.cost_total = 0.0
        self.last_detail_url: str | None = None
        self.motion = not cfg.ui.reduced_motion
        self.flash: dict[str, tuple[int, str]] = {}  # url -> (start frame, color)
        self.high_risk: dict[str, str] = {}  # url -> its PR label, for the pulsing badge
        self.typing: dict[str, int] = {}  # url -> start frame of the summary typewriter
        self.celebration: dict | None = None
        self.stats_data = {"approved": 0, "changes": 0, "today": 0, "series": []}
        self.stats_frame = 0
        self.detail_plain = ""  # what the details pane shows, as text (tests, debugging)

    # ---------------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Static(id="topbar")
        yield Static(id="stats")
        with Horizontal(id="body"):
            with Vertical(id="left"):
                yield Input(placeholder="🔎 search PRs: repo, number, title, author…  (esc clears)", id="search")
                yield DataTable(id="prs", cursor_type="row", zebra_stripes=True)
                yield Static(id="running")
            with VerticalScroll(id="detail-scroll"):
                yield Static(id="detail")
        yield FeedLog(id="feed", wrap=True, markup=False, max_lines=3000, min_width=40)
        yield Footer()
        yield Static(id="celebrate")

    def on_mount(self) -> None:
        for t in THEMES:
            self.register_theme(t)
        if self.cfg.ui.theme == "custom":
            base = {k: v for k, v in vars(THEMES[0]).items() if k in CUSTOM_KEYS}
            self.register_theme(Theme(name="custom", **{**base, **self.cfg.ui.colors}))
        self.theme = self.cfg.ui.theme
        if self.cfg.keys:
            self.set_keymap(dict(self.cfg.keys))
        table = self.query_one("#prs", DataTable)
        for label, key, width in COLUMNS:
            table.add_column(label, key=key, width=width)
        table.border_title = "Pull requests"
        self.query_one("#detail-scroll").border_title = "Details"
        self.query_one("#feed", RichLog).border_title = "Claude activity"
        self.query_one("#running", Static).border_title = "Agents"
        self.refresh_prs()
        self.render_topbar()
        self.render_running()
        self.feed_line(
            "", Text.assemble(("✻ ", f"bold {CLAY}"), ("reviewer-bot started. ", "bold"), ("Press h for help.", MUTED))
        )
        self.refresh_costs()
        self.refresh_stats()
        self.query_one("#celebrate", Static).display = False
        self.set_interval(0.1, self.on_frame)
        table.focus()
        self.push_screen(SplashScreen(self.cfg, self.gh, self.db, self.cfg.ui.animate_splash), self.after_splash)

    def after_splash(self, login: str | None) -> None:
        if login:
            self.login = login
            self.start_check(force=True)
        else:
            self.login = "not signed in"
            self.notify(
                "gh isn't logged in, so no checks will run. Run `gh auth login`, then press r.",
                severity="error",
                timeout=15,
            )
        body = self.query_one("#body")
        body.styles.opacity = 0.0
        body.styles.animate("opacity", value=1.0, duration=0.4)

    def refresh_costs(self) -> None:
        self.cost_today = spent_today(self.db)
        self.cost_month = spent_this_month(self.db)
        self.cost_total = self.db.total_cost()

    def refresh_stats(self, recount: bool = False) -> None:
        self.stats_data = self.db.stats()
        if recount:
            self.stats_frame = 0

    def render_stats(self) -> None:
        d = self.stats_data
        f = self.stats_frame if self.motion else 99

        def n(v: float) -> str:
            return str(round(effects.count_up(v, f)))

        t = Text(" ")
        t.append("✔ ", style=f"bold {OK}")
        t.append(n(d["approved"]), style="bold")
        t.append(" approved   ", style=MUTED)
        t.append("✖ ", style=f"bold {BAD}")
        t.append(n(d["changes"]), style="bold")
        t.append(" changes requested   ", style=MUTED)
        t.append("✻ ", style=f"bold {CLAY}")
        t.append(n(d["today"]), style="bold")
        t.append(" reviews today   ", style=MUTED)
        t.append("last 14 days ", style=MUTED)
        t.append(effects.sparkline(d["series"]) or "▁" * 14, style=f"bold {CLAY}")
        t.append(f"   ${effects.count_up(self.cost_total, f):.2f} spent", style=MUTED)
        self.query_one("#stats", Static).update(t)

    # ----------------------------------------------------------- celebrations
    def celebrate(self, ok: bool, label: str, sub: str) -> None:
        if not self.motion:
            return
        self.celebration = {
            "frame": 0,
            "ok": ok,
            "label": label,
            "sub": sub,
            "confetti": effects.Confetti(58, 7, n=44 if ok else 0),
        }
        w = self.query_one("#celebrate", Static)
        w.set_class(not ok, "bad")
        w.display = True
        w.styles.opacity = 0.0
        w.styles.animate("opacity", value=1.0, duration=0.18)

    def render_celebration(self) -> None:
        c = self.celebration
        if not c:
            return
        c["frame"] += 1
        w = self.query_one("#celebrate", Static)
        color = OK if c["ok"] else BAD
        grid = c["confetti"].step()
        palette = [CLAY, CLAY_LIGHT, OK, WARN]
        lines = []
        mid = len(grid) // 2
        for r, row in enumerate(grid):
            line = Text(justify="center")
            if r == mid - 1:
                line.append(effects.spaced(c["label"]), style=f"bold {color}")
            elif r == mid + 1:
                line.append(c["sub"], style=MUTED)
            else:
                for cell in row:
                    line.append(cell[0] if cell else " ", style=f"bold {palette[cell[1]]}" if cell else "")
            lines.append(line)
        w.update(Group(*lines))
        # Centred over the app, recomputed each frame so a resize keeps it centred.
        x = max(0, (self.size.width - 64) // 2)
        w.styles.offset = (x + (effects.shake(c["frame"]) if not c["ok"] else 0), 0)
        if c["frame"] == 26:
            w.styles.animate("opacity", value=0.0, duration=0.3)
        if c["frame"] >= 30:
            w.display = False
            self.celebration = None
            if c.get("then"):
                c["then"]()

    # ------------------------------------------------------------------ ticks
    def on_frame(self) -> None:
        """10 fps: animations every frame, bookkeeping once a second. A tick
        can land while the app tears its widgets down; that's not an error."""
        try:
            self._frame()
        except NoMatches:
            pass

    def _frame(self) -> None:
        self.frame += 1
        if self.frame % 10 == 0:
            self.tick += 1
            if (
                not self.paused
                and not self.checking
                and not self.quitting
                and self.login != "not signed in"
                and time.monotonic() >= self.next_check
            ):
                self.start_check(force=False)
            if self.tick % 5 == 0:
                self.refresh_costs()
                # The table always follows the database, so changes made
                # elsewhere (another terminal, a missed event) show up within 5s.
                self.refresh_prs()
            if not self.selected_url() and self.tick % 4 == 0:
                self.render_detail(blink=True)
            elif not self.selected_url() and self.tick % 4 == 1:
                self.render_detail()
        self.render_topbar()
        if self.stats_frame <= 14:
            self.stats_frame += 1
            self.render_stats()
        elif self.frame % 50 == 0:
            self.refresh_stats()
            self.render_stats()
        if self.active:
            self.render_running()
        if self.celebration:
            self.render_celebration()
        if self.flash:
            self.render_flash()
        if self.motion and self.high_risk and self.frame % 3 == 0:
            self.render_risk_pulse()
        if self.typing and self.selected_url() in self.typing:
            self.render_detail()

    def render_risk_pulse(self) -> None:
        """High-risk PRs' ◆ badge pulses gently, so they catch the eye first."""
        table = self.query_one("#prs", DataTable)
        color = effects.RISK_PULSE[(self.frame // 3) % len(effects.RISK_PULSE)]
        for url, label in self.high_risk.items():
            if url in table.rows and url not in self.flash:
                cell = Text(label, style="bold")
                cell.append(f" {RISK_ICON}", style=f"bold {color}")
                table.update_cell(url, "pr", cell)

    def render_flash(self) -> None:
        """A PR whose status just changed pulses for ~2s in the list."""
        table = self.query_one("#prs", DataTable)
        for url, (start, color) in list(self.flash.items()):
            age = self.frame - start
            row = self.db.get(url)
            label = f"{row['repo'].split('/')[-1]}#{row['number']}" if row else ""
            if age > 20 or row is None or url not in table.rows:
                self.flash.pop(url, None)
                if row is not None and url in table.rows:
                    table.update_cell(url, "pr", Text(label, style="bold"))
                continue
            on = (age // 3) % 2 == 0
            table.update_cell(url, "pr", Text(label, style=f"bold #1F1E1B on {color}" if on else f"bold {color}"))

    def render_topbar(self) -> None:
        busy = self.checking or bool(self.active)
        t = Text()
        star = PULSE[self.frame % len(PULSE)] if busy else CLAY
        t.append(" ✻ ", style=f"bold {star}")
        t.append("reviewer-bot ", style=f"bold {CLAY}")
        if self.cfg.dry_run:
            t.append(" ◐ DRY RUN ", style=f"bold #1F1E1B on {WARN}")
        else:
            # A slow "breathing" dot: the bot is live and posting as you.
            breath = "#7FCB91" if (self.frame // 8) % 2 else OK
            t.append(" ● LIVE ", style=f"bold #1F1E1B on {breath}")
        t.append(f"  {self.login}", style="bold")
        t.append("   ")
        if self.active:
            t.append(f"{effects.spin(self.frame)} reviewing {len(self.active)}", style=f"bold {CLAY}")
        elif self.checking:
            t.append(f"{effects.spin(self.frame)} checking GitHub", style=CLAY)
        elif self.paused:
            t.append("⏸ paused · p resumes", style=WARN)
        else:
            total = self.cfg.schedule.poll_interval_minutes * 60
            left = max(0.0, self.next_check - time.monotonic())
            bar_w = 14
            filled = round(bar_w * (1 - left / total)) if total else bar_w
            t.append("next check ", style=MUTED)
            t.append("━" * filled, style=CLAY)
            t.append("─" * (bar_w - filled), style=MUTED)
            t.append(f" {int(left) // 60:02d}:{int(left) % 60:02d}", style=f"bold {CLAY}")
        cap = self.cfg.budget.max_usd_per_day
        t.append("   today ", style=MUTED)
        t.append(f"${self.cost_today:.2f}", style=BAD if cap and self.cost_today >= cap else "bold")
        t.append(f" / ${cap:g}" if cap else " / ∞", style=MUTED)
        mcap = self.cfg.budget.max_usd_per_month
        t.append("   month ", style=MUTED)
        if mcap:
            ratio = self.cost_month / mcap
            tone = BAD if ratio >= 1 else (WARN if ratio >= 0.8 else CLAY)
            for ch, kind in effects.meter(ratio, self.frame if self.motion else 0):
                t.append(ch, style={"glow": f"bold {CLAY_LIGHT}", "fill": tone, "empty": MUTED}[kind])
            t.append(" ")
        t.append(f"${self.cost_month:.2f}", style=BAD if mcap and self.cost_month >= mcap else "bold")
        t.append(f" / ${mcap:g}" if mcap else "", style=MUTED)
        t.append(f"   total ${self.cost_total:.2f}", style=MUTED)
        mode = self.cfg.tests.mode
        t.append("   🧪 ", style=MUTED)
        t.append(mode, style={"local": CLAY_LIGHT, "ci": OK, "off": MUTED}.get(mode, MUTED))
        if self.filter_i:
            t.append(f"   ◆ {FILTERS[self.filter_i][0]}", style=CLAY_LIGHT)
        self.query_one("#topbar", Static).update(t)

    # -------------------------------------------------------------- PR table
    def visible_rows(self):
        allowed = FILTERS[self.filter_i][1]
        q = self.query_text.lower().strip()
        rows = []
        for r in self.db.overview():
            if allowed is not None and r["status"] not in allowed:
                continue
            hay = f"{r['repo']} #{r['number']} {r['title']} {r['author']}".lower()
            if q and not all(word in hay for word in q.split()):
                continue
            rows.append(r)
        return rows

    def row_status(self, r) -> tuple[str, str, str]:
        if r["url"] in self.active:
            return STATUS["reviewing"]
        if r["ignored"]:
            return STATUS["ignored"]
        if r["snoozed_until"] and r["snoozed_until"] > datetime.now().astimezone().isoformat(timespec="seconds"):
            until = datetime.fromisoformat(r["snoozed_until"]).astimezone().strftime("%a %H:%M")
            return ("☾", f"snoozed · {until}", MUTED)
        return STATUS.get(r["status"], ("·", r["status"], MUTED))

    def refresh_prs(self) -> None:
        table = self.query_one("#prs", DataTable)
        selected = self.selected_url()
        table.clear()
        self.high_risk = {}
        for r in self.visible_rows():
            icon, label, color = self.row_status(r)
            cost = r["cost"]
            pr_cell = Text(f"{r['repo'].split('/')[-1]}#{r['number']}", style="bold")
            level = risk_level(r["risk"])
            if level:
                pr_cell.append(f" {RISK_ICON}", style=RISK_COLOR[level])
            if level == "high":
                self.high_risk[r["url"]] = f"{r['repo'].split('/')[-1]}#{r['number']}"
            table.add_row(
                Text(icon, style=f"bold {color}"),
                pr_cell,
                Text(r["title"], overflow="ellipsis", no_wrap=True),
                Text(label, style=color),
                Text(f"${cost:.2f}" if cost else "", style=MUTED),
                Text(ago(r["updated_at"]), style=MUTED),
                key=r["url"],
            )
        q = f" · “{self.query_text}”" if self.query_text else ""
        table.border_subtitle = f"{table.row_count} shown{q} · / search · f filters"
        self.fit_columns()
        if selected and selected in table.rows:
            table.move_cursor(row=table.get_row_index(selected))
        self.render_detail()

    def on_resize(self) -> None:
        self.call_after_refresh(self.fit_columns)

    def fit_columns(self) -> None:
        """Give the title column the room left over, so the table never scrolls sideways."""
        table = self.query_one("#prs", DataTable)
        avail = table.scrollable_content_region.width
        if avail <= 0:
            return
        fixed = sum(w for _, k, w in COLUMNS if k != "title") + 2 * table.cell_padding * len(COLUMNS)
        title = max(12, avail - fixed - 1)
        col = table.columns.get("title")  # type: ignore[call-overload]
        if col and col.width != title:
            col.width = title
            table.refresh()

    def selected_url(self) -> str | None:
        table = self.query_one("#prs", DataTable)
        if not table.row_count:
            return None
        try:
            return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except Exception:
            return None

    @on(DataTable.RowHighlighted, "#prs")
    def _row_moved(self) -> None:
        url = self.selected_url()
        self.render_detail()
        if url != self.last_detail_url:
            # A quick fade so the eye registers the new selection.
            d = self.query_one("#detail", Static)
            d.styles.opacity = 0.35
            d.styles.animate("opacity", value=1.0, duration=0.15)
            self.query_one("#detail-scroll").scroll_home(animate=False)
            self.last_detail_url = url

    def render_detail(self, blink: bool = False) -> None:
        detail = self.query_one("#detail", Static)
        url = self.selected_url()
        row = self.db.get(url) if url else None
        if not row:
            robot = Text("\n".join(ROBOT), style=f"bold {CLAY}")
            if blink:
                robot = Text("\n".join(r.replace("◉", "─") for r in ROBOT), style=f"bold {CLAY}")
            parts = [
                Text(""),
                robot,
                Text(""),
                Text("Nothing here yet.", style="bold"),
                Text(
                    "PRs requested from you, or assigned to you, show up after a check.\n",
                    style=MUTED,
                ),
                Text.assemble(
                    ("Getting started\n", f"bold {CLAY}"),
                    ("  r ", "bold"),
                    ("check GitHub now\n", MUTED),
                    ("  m ", "bold"),
                    ("dry run ↔ live\n", MUTED),
                    ("  T ", "bold"),
                    ("tests: local · ci · off\n", MUTED),
                    ("  ctrl+p ", "bold"),
                    ("every command, searchable\n", MUTED),
                    ("  h ", "bold"),
                    ("help", MUTED),
                ),
            ]
            self.detail_plain = "\n".join(t.plain for t in parts)
            detail.update(selectable(parts))
            return
        icon, label, color = STATUS.get(row["status"], ("·", row["status"], MUTED))
        parts: list = [
            Text(row["title"], style="bold"),
            Text.assemble(
                (f"{row['repo']}#{row['number']}", CLAY),
                (f"  by {row['author']}", MUTED),
                (f"  → {row['base_ref']}" if row["base_ref"] else "", MUTED),
            ),
            Text(f"{icon} {label}", style=f"bold {color}"),
        ]
        risk = json.loads(row["risk_json"]) if row["risk_json"] else None
        if risk:
            parts.append(
                Text.assemble(
                    ("risk         ", MUTED),
                    (f"{RISK_ICON} {risk['level']} ({risk['score']})", f"bold {RISK_COLOR[risk['level']]}"),
                    (f"  {' · '.join(risk['reasons'])[:200]}", MUTED),
                )
            )
        if row["last_error"]:
            parts += [Text(""), Text(f"⚠ {row['last_error'][:600]}", style=WARN)]
        last = self.db.last_review(row["id"])
        if last:
            findings = json.loads(last["findings_json"])
            tests = json.loads(last["tests_json"] or "{}")
            verdict_ok = last["verdict"] == "APPROVE"
            parts += [
                Text(""),
                Text.assemble(
                    ("last review  ", MUTED),
                    ("✔ approve" if verdict_ok else "✖ request changes", f"bold {OK if verdict_ok else BAD}"),
                    ("" if last["posted"] else "  (dry run, not posted)", WARN),
                    (f"  · {ago(last['created_at'])}", MUTED),
                ),
                Text.assemble(
                    ("commit       ", MUTED),
                    (last["sha"][:9], ""),
                    (f"   ${last['cost_usd'] or 0:.2f} · {int(last['duration_s'] or 0) // 60}m", MUTED),
                ),
                Text.assemble(
                    ("skills       ", MUTED),
                    (", ".join(s.split(":")[-1] for s in json.loads(last["skills"] or "[]")), CLAY_LIGHT),
                ),
                *self._cost_lines(last),
                Text.assemble(
                    ("tests        ", MUTED),
                    (
                        tests.get("status", "not_run").replace("_", " "),
                        {"passed": OK, "failed": BAD}.get(tests.get("status"), WARN),
                    ),
                    (f"  {tests.get('details', '')[:300]}", MUTED),
                ),
            ]
            for su in tests.get("suites") or []:
                icon = {"passed": ("✔", OK), "failed": ("✖", BAD)}.get(su.get("status"), ("–", MUTED))
                specs = len(su.get("specs") or [])
                parts.append(
                    Text.assemble(
                        (f"  {icon[0]} ", icon[1]),
                        (f"{su['kind']:<12}", "bold" if su.get("status") != "not_run" else MUTED),
                        (f"{specs} spec{'s' if specs != 1 else ''}  " if specs else "", MUTED),
                        (su.get("details", "")[:160], MUTED),
                        overflow="ellipsis",
                    )
                )
            if last["summary"]:
                summary = last["summary"]
                start = self.typing.get(url)
                if start is not None:
                    shown = (self.frame - start) * 6
                    if shown >= len(summary):
                        self.typing.pop(url, None)
                    else:
                        summary = summary[:shown] + "▌"
                parts += [Text(""), Text(summary)]
            if findings:
                parts += [Text(""), Text(f"Findings ({len(findings)})", style=f"bold {CLAY}")]
                order = {"important": 0, "pre_existing": 1, "nit": 2}
                for f in sorted(findings, key=lambda f: order.get(f["severity"], 3)):
                    sev_color = {"important": BAD, "nit": MUTED}.get(f["severity"], WARN)
                    where = f"{f['file']}:{f.get('line') or '?'}"
                    src = (f.get("source") or "").split(":")[-1]
                    parts.append(
                        Text.assemble(
                            ("● " if f["severity"] == "important" else "○ ", sev_color),
                            (f"{f['severity']}", f"bold {sev_color}"),
                            (f"  {where}", CLAY_LIGHT),
                            (f"  [{src}]" if src else "", MUTED),
                        )
                    )
                    parts.append(Text(f"  {f['summary']}"))
            else:
                parts += [Text(""), Text("No findings.", style=OK)]
        else:
            parts += [Text(""), Text("Not reviewed yet.", style=MUTED)]
        keys = "o open PR · R review now · y copy link · h help"
        if last and last["review_url"]:
            keys = (
                "o open PR · v open review · "
                + ("c chat · " if last["session_id"] else "")
                + "R review again · y copy link · Y copy review"
            )
        if row["status"] == "failed":
            keys = "x retry · " + keys
        history = [
            h for h in self.db.reviews(row["id"]) if h["verdict"] in ("APPROVE", "REQUEST_CHANGES", "AWAITING_CI")
        ]
        if len(history) > 1 or (history and history[0]["kind"] == "restored"):
            parts += [Text(""), Text(f"History ({len(history)})", style=f"bold {CLAY}")]
            for h in reversed(history[-8:]):
                icon = {"APPROVE": ("✔", OK), "REQUEST_CHANGES": ("✖", BAD)}.get(h["verdict"], ("⏳", CLAY_LIGHT))
                kind = {"re_review": "re-review", "restored": "from GitHub"}.get(h["kind"], "review")
                parts.append(
                    Text.assemble(
                        (f"  {icon[0]} ", f"bold {icon[1]}"),
                        (f"{h['sha'][:7]}  ", ""),
                        (f"{kind:<11}", MUTED),
                        (f"{ago(h['created_at']):<10}", MUTED),
                        (f"${h['cost_usd'] or 0:.2f}", MUTED),
                        ("" if h["posted"] else "  dry run", WARN),
                    )
                )
        if row["snoozed_until"] or row["ignored"]:
            parts += [Text(""), Text("i: watch again" if row["ignored"] else "z: wake up now", style=MUTED)]
        parts += [Text(""), Text(keys + " · z snooze · i ignore", style=MUTED)]
        self.detail_plain = "\n".join(t.plain for t in parts if isinstance(t, Text))
        detail.update(selectable(parts))

    # ------------------------------------------------------------- activity
    def feed_line(self, url: str, body: Text) -> None:
        line = Text(datetime.now().strftime("%H:%M:%S "), style=MUTED)
        if url:
            line.append(f"{pr_label(url).split('/')[-1]} ", style=f"bold {CLAY}")
        line.append_text(body)
        self.query_one("#feed", RichLog).write(line)

    def review_started(self, url: str, kind: str, sha: str, skills: list[str], tests: list[str] = ()) -> None:
        self.active[url] = {
            "t0": time.monotonic(),
            "steps": 0,
            "last": "checking out the PR",
            "kind": kind,
            "stage": "checkout",
            "agents": {},
        }
        chips = "  ".join(f"✻ {s.split(':')[-1]}" for s in skills)
        self.feed_line(
            url,
            Text.assemble(
                ("▶ " + ("re-review" if kind == "re_review" else "review"), f"bold {CLAY}"),
                (f" @ {sha[:9]}  ", MUTED),
                (chips, CLAY_LIGHT),
            ),
        )
        self.feed_line(
            url,
            Text.assemble(
                ("🧪 tests planned: ", MUTED),
                (" · ".join(tests) if tests else "none (no test kind applies)", CLAY_LIGHT if tests else MUTED),
            ),
        )
        self.refresh_prs()
        self.render_running()

    def review_activity(self, url: str, a: claude_runner.Activity) -> None:
        st = self.active.get(url)
        name = (a.agent or "orchestrator").split(":")[-1]
        if st:
            st["steps"] += 1
            st["last"] = a.text
            ag = st["agents"].setdefault(
                name,
                {"t0": time.monotonic(), "steps": 0, "last": "starting", "done": False, "result": "", "t_end": 0.0},
            )
            if a.kind == "done":
                ag.update(done=True, result=a.text, t_end=time.monotonic())
            else:
                ag["steps"] += 1
                ag["last"] = "starting" if a.kind == "skill" else a.text
            workers = {k: v for k, v in st["agents"].items() if k != "orchestrator"}
            running = sum(1 for v in workers.values() if not v["done"])
            st["stage"] = effects.stage_for(a.kind, a.text, st["stage"], running, len(workers))
        if a.kind == "done":
            bad = "blocking" in a.text or "failed" in a.text
            self.feed_line(
                url,
                Text.assemble(
                    ("✖ " if bad else "✔ ", f"bold {BAD if bad else OK}"),
                    (f"{name} ", "bold"),
                    (a.text, BAD if bad else OK),
                ),
            )
            return
        if a.kind == "sub" and not self.cfg.ui.show_subagent_steps:
            return
        style = {"skill": f"bold {CLAY}", "task": CLAY_LIGHT, "tool": "", "sub": MUTED}.get(a.kind, "")
        text = a.text.replace(url, "#" + url.rsplit("/", 1)[-1]) if url else a.text
        tag = f"[{name}] " if a.kind in ("sub", "tool") and name != "orchestrator" else ""
        prefix = {"skill": "▶ agent ", "task": "⧉ ", "tool": "› " + tag, "sub": "   ↳ " + tag}.get(a.kind, "")
        self.feed_line(url, Text(prefix + text, style=style, overflow="ellipsis", no_wrap=a.kind != "skill"))

    def render_running(self) -> None:
        """The orchestrator view: each running review, its pipeline, and one
        live row per agent (name, state, time, steps, what it's doing or found)."""
        w = self.query_one("#running", Static)
        if not self.active:
            w.update(Text("idle", style=MUTED))
            w.display = False
            return
        w.display = True
        now = time.monotonic()
        n_agents = sum(len([k for k in st["agents"] if k != "orchestrator"]) for st in self.active.values())
        plural = "s" if len(self.active) != 1 else ""
        w.border_title = f"Agents · {len(self.active)} review{plural} · {n_agents} agents"
        rows: list[Text] = []
        for i, (url, st) in enumerate(self.active.items()):
            s = int(now - st["t0"])
            head = Text(overflow="ellipsis", no_wrap=True)
            head.append(effects.spin(self.frame, i * 3) + " ", style=f"bold {CLAY}")
            head.append(pr_label(url).split("/")[-1], style="bold")
            head.append(f"  {s // 60}m{s % 60:02d}s · {st['steps']} steps  ", style=MUTED)
            cur = effects.STAGES.index(st["stage"])
            for j, stage in enumerate(effects.STAGES):
                if j:
                    head.append(" ━ " if j <= cur else " ─ ", style=CLAY if j <= cur else MUTED)
                if j < cur:
                    head.append(f"✔ {stage}", style=OK)
                elif j == cur:
                    head.append(f"{effects.spin(self.frame)} {stage}", style=f"bold {CLAY}")
                else:
                    head.append(f"○ {stage}", style=MUTED)
            head.append("  ")
            for ch, lit in effects.bar(self.frame + i * 5, 10):
                head.append(ch, style=CLAY if lit else MUTED)
            rows.append(head)
            agents = sorted(st["agents"].items(), key=lambda kv: (kv[0] == "orchestrator", kv[1]["t0"]))
            for k, (name, ag) in enumerate(agents):
                el = int((ag["t_end"] or now) - ag["t0"])
                bad = ag["done"] and ("blocking" in ag["result"] or "failed" in ag["result"])
                line = Text("   ", overflow="ellipsis", no_wrap=True)
                if ag["done"]:
                    line.append("✖ " if bad else "✔ ", style=f"bold {BAD if bad else OK}")
                else:
                    line.append(effects.spin(self.frame, k * 2) + " ", style=f"bold {CLAY}")
                line.append(f"{name:<18}", style=MUTED if ag["done"] else "bold")
                line.append(f"{el // 60}m{el % 60:02d}s ", style=MUTED)
                line.append(f"{ag['steps']:>3} steps  ", style=MUTED)
                if ag["done"]:
                    line.append(ag["result"], style=BAD if bad else OK)
                else:
                    line.append(ag["last"][:70], style=CLAY_LIGHT)
                rows.append(line)
        w.update(Group(*rows))

    def review_finished(self, url, event, review_url, cost, findings, blocking, tests, dry_run) -> None:
        self.active.pop(url, None)
        ok = event == "APPROVE"
        n_block = sum(1 for f in findings if f["severity"] == "important")
        self.feed_line(
            url,
            Text.assemble(
                ("✔ APPROVED" if ok else "✖ CHANGES REQUESTED", f"bold {OK if ok else BAD}"),
                ("  (dry run)" if dry_run else "", WARN),
                (
                    f"  {n_block} blocking · {len(findings) - n_block} other · tests {tests.get('status', '?')}"
                    f" · ${cost or 0:.2f}",
                    MUTED,
                ),
            ),
        )
        for b in blocking[:3]:
            self.feed_line(url, Text(f"   ✖ {b[:200]}", style=BAD))
        self.refresh_costs()
        self.refresh_stats(recount=self.motion)
        if self.motion:
            self.flash[url] = (self.frame, OK if ok else BAD)
            self.typing[url] = self.frame
        sub = f"{pr_label(url)} · {n_block} blocking · ${cost or 0:.2f}" + ("  (dry run)" if dry_run else "")
        self.celebrate(ok, "APPROVED" if ok else "CHANGES REQUESTED", sub)
        msg = f"{pr_label(url)}: {'approved' if ok else 'changes requested'}" + (" (dry run)" if dry_run else "")
        self.notify(msg, title="Review done", severity="information" if ok else "warning", timeout=8)
        if self.cfg.ui.desktop_notifications:
            threading.Thread(target=compat.notify, args=("reviewer-bot", msg), daemon=True).start()
        self.refresh_prs()
        self.render_running()

    def review_held(self, url: str, msg: str) -> None:
        self.active.pop(url, None)
        self.feed_line(url, Text(f"⏳ agents done · {msg}", style=CLAY_LIGHT))
        self.refresh_prs()
        self.render_running()

    def review_failed(self, url, error, attempts, parked) -> None:
        self.active.pop(url, None)
        self.feed_line(
            url,
            Text(
                f"⚠ review failed (attempt {attempts}"
                f"{', parked: press x to retry' if parked else ', retried next check'}): {error[:300]}",
                style=WARN,
            ),
        )
        self.notify(f"{pr_label(url)}: {error[:120]}", title="Review failed", severity="error", timeout=10)
        self.refresh_prs()
        self.render_running()

    def cycle_finished(self, stats: dict) -> None:
        if stats.get("skipped") == "inactive":
            return
        if stats["reviewed"] == 0:
            self.feed_line("", Text(f"✓ nothing new · {stats['watched']} watched · no tokens spent", style=OK))
        if stats["queued"]:
            self.feed_line("", Text(f"· {stats['queued']} queued for the next check", style=MUTED))
        self.refresh_prs()

    # ---------------------------------------------------------------- workers
    def back_off(self, minutes: int) -> None:
        """GitHub rate-limited us: wait instead of retrying straight into it."""
        self.next_check = time.monotonic() + minutes * 60
        self.feed_line("", Text(f"⏸ GitHub rate limit; backing off for {minutes} minutes (r overrides)", style=WARN))
        self.notify(f"GitHub rate limit: next check in {minutes} min.", severity="warning", timeout=8)

    def start_check(self, force: bool) -> None:
        if self.checking:
            self.notify("A check is already running.", timeout=3)
            return
        self.checking = True
        self.next_check = time.monotonic() + self.cfg.schedule.poll_interval_minutes * 60
        self.run_check(force)

    @work(thread=True, group="check", exclusive=False)
    def run_check(self, force: bool) -> None:
        try:
            with cycle_lock(self.cfg):
                self.bot.cycle(force=force)
        except CycleLocked as e:
            self.call_from_thread(self.feed_line, "", Text(f"· {e}; trying again at the next check", style=WARN))
        except Exception as e:
            log.exception("check failed")
            if rate_limited(e):
                self.call_from_thread(self.back_off, 10)
            else:
                self.call_from_thread(self.feed_line, "", Text(f"⚠ check failed: {e}", style=BAD))
        finally:
            self.call_from_thread(setattr, self, "checking", False)
            self.call_from_thread(self.refresh_prs)

    @work(thread=True, group="check")
    def run_single_review(self, url: str) -> None:
        try:
            with cycle_lock(self.cfg):
                self.bot.review(url, force=True)
        except CycleLocked as e:
            self.call_from_thread(self.notify, str(e), severity="warning")
        finally:
            self.call_from_thread(setattr, self, "checking", False)
            self.call_from_thread(self.refresh_prs)

    # ---------------------------------------------------------------- actions
    def action_check_now(self) -> None:
        self.start_check(force=True)

    def action_review_selected(self) -> None:
        url = self.selected_url()
        if not url:
            self.notify("Select a PR first.", timeout=3)
            return
        if self.checking:
            self.notify("Wait for the current check to finish.", timeout=3)
            return

        def go(ok: bool | None) -> None:
            if ok:
                self.checking = True
                self.run_single_review(url)

        if self.cfg.dry_run:
            go(True)
        else:
            self.push_screen(
                ConfirmScreen(f"Review {pr_label(url)} now?", "The verdict is posted to GitHub from your account."), go
            )

    def copy(self, text: str, what: str) -> None:
        """Copy to the clipboard: OSC 52 (iTerm2, kitty, Windows Terminal, SSH)
        and the system clipboard (Terminal.app ignores OSC 52)."""
        self.copy_to_clipboard(text)
        ok = compat.copy_text(text)
        n = len(text)
        self.notify(
            f"Copied {what} ({n} character{'s' if n != 1 else ''})" if ok or n else "Nothing to copy",
            title="📋 Clipboard",
            timeout=3,
        )

    def action_copy_or_quit(self) -> None:
        selected = self.screen.get_selected_text()
        if selected:
            self.copy(selected, "the selection")
            self.screen.clear_selection()
            return
        self.action_request_quit()

    def action_copy_link(self) -> None:
        url = self.selected_url()
        if not url:
            self.notify("Select a PR first.", timeout=3)
            return
        row = self.db.get(url)
        last = self.db.last_review(row["id"]) if row else None
        self.copy(url, "the PR link")
        if last and last["review_url"]:
            self.notify("Press Y to copy the whole review.", timeout=3)

    def action_copy_review(self) -> None:
        url = self.selected_url()
        row = self.db.get(url) if url else None
        last = self.db.last_review(row["id"]) if row else None
        if not last:
            self.notify("No review for this PR yet.", timeout=3)
            return
        self.copy(review_markdown(row, last), "the review")

    def action_open_pr(self) -> None:
        url = self.selected_url()
        if url:
            compat.open_url(url)

    def action_open_review(self) -> None:
        url = self.selected_url()
        row = self.db.get(url) if url else None
        if row and row["last_review_url"]:
            compat.open_url(row["last_review_url"])
        else:
            self.notify("No posted review for this PR yet.", timeout=3)

    def action_retry(self) -> None:
        url = self.selected_url()
        row = self.db.get(url) if url else None
        if not row or row["status"] not in ("failed", "error", "skipped"):
            self.notify("Only failed, error or skipped PRs can be retried.", timeout=3)
            return
        self.db.update(url, status="error", attempts=0, last_error=None)
        self.refresh_prs()
        self.notify(f"{pr_label(url)} queued for the next check (r checks now).", timeout=4)

    def action_toggle_pause(self) -> None:
        self.paused = not self.paused
        if not self.paused:
            self.next_check = min(self.next_check, time.monotonic() + 5)
        self.notify("Automatic checks paused." if self.paused else "Automatic checks resumed.", timeout=3)
        self.render_topbar()

    def action_toggle_mode(self) -> None:
        if not self.cfg.dry_run:
            self.cfg.posting.dry_run = True
            self.notify("DRY RUN: reviews are recorded, nothing is posted.", timeout=4)
            self.render_topbar()
            return

        def go(ok: bool | None) -> None:
            if ok:
                self.cfg.posting.dry_run = False
                self.notify("LIVE: reviews are posted to GitHub as you.", severity="warning", timeout=5)
                self.render_topbar()

        self.push_screen(
            ConfirmScreen(
                "Go LIVE?",
                "From now on the bot approves and requests changes on GitHub from your account.\n"
                "Dry-run reviews of PRs that haven't changed are posted at the next check.",
                danger=True,
            ),
            go,
        )

    def action_cycle_filter(self) -> None:
        self.filter_i = (self.filter_i + 1) % len(FILTERS)
        self.refresh_prs()
        self.render_topbar()

    def action_zoom_agents(self) -> None:
        self.screen.toggle_class("agents-zoom")

    def action_zoom_feed(self) -> None:
        self.screen.toggle_class("feed-zoom")

    # ---------------------------------------------------------------- search
    def action_search(self) -> None:
        box = self.query_one("#search", Input)
        box.add_class("visible")
        box.focus()

    @on(Input.Changed, "#search")
    def _search_changed(self, event: Input.Changed) -> None:
        self.query_text = event.value
        self.refresh_prs()

    @on(Input.Submitted, "#search")
    def _search_done(self) -> None:
        self.query_one("#prs", DataTable).focus()

    def action_escape(self) -> None:
        box = self.query_one("#search", Input)
        if box.has_class("visible") or self.query_text:
            box.value = ""
            self.query_text = ""
            box.remove_class("visible")
            self.query_one("#prs", DataTable).focus()
            self.refresh_prs()
        elif self.screen.has_class("feed-zoom") or self.screen.has_class("agents-zoom"):
            self.screen.remove_class("feed-zoom", "agents-zoom")

    # ------------------------------------------------------- snooze / ignore
    def action_snooze(self) -> None:
        from datetime import UTC, timedelta

        url = self.selected_url()
        row = self.db.get(url) if url else None
        if not row:
            return
        now = datetime.now(UTC)
        if row["snoozed_until"] and row["snoozed_until"] > now.isoformat(timespec="seconds"):
            self.db.snooze(url, None)
            self.notify(f"{pr_label(url)}: awake again; reviewed at the next check.", timeout=3)
        else:
            hours = self.cfg.schedule.snooze_hours
            self.db.snooze(url, (now + timedelta(hours=hours)).isoformat(timespec="seconds"))
            self.notify(f"{pr_label(url)}: snoozed for {hours:g}h. z again wakes it.", title="☾ Snoozed", timeout=4)
        self.refresh_prs()

    def action_ignore(self) -> None:
        url = self.selected_url()
        row = self.db.get(url) if url else None
        if not row:
            return
        self.db.set_ignored(url, not row["ignored"])
        self.notify(
            f"{pr_label(url)}: "
            + ("watched again." if row["ignored"] else "ignored: never reviewed automatically. i again undoes it."),
            timeout=4,
        )
        self.refresh_prs()

    @staticmethod
    def _cost_lines(review) -> list[Text]:
        """Where a review's money went: per agent session (Python orchestration)
        and per model."""
        try:
            meta = json.loads(review["output_json"] or "{}").get("meta", {})
        except (ValueError, IndexError, KeyError):
            return []
        out = []
        agents = meta.get("agent_costs") or {}
        if agents:
            line = Text("cost         ", style=MUTED)
            for i, (name, c) in enumerate(sorted(agents.items(), key=lambda kv: -kv[1])):
                line.append(("  " if i else "") + name, style=CLAY_LIGHT)
                line.append(f" ${c:.2f}", style=MUTED)
            out.append(line)
        models = meta.get("models") or {}
        if models:
            line = Text("models       ", style=MUTED)
            for i, (m, c) in enumerate(sorted(models.items(), key=lambda kv: -kv[1])):
                short = next((k for k in ("opus", "sonnet", "haiku", "fable") if k in m), m)
                line.append(("  " if i else "") + short, style=CLAY_LIGHT)
                line.append(f" ${c:.2f}", style=MUTED)
            if meta.get("tier"):
                line.append(f"   · {meta['tier']} PR, {meta.get('size', '?')} lines", style=MUTED)
            out.append(line)
        return out

    def action_dashboard(self) -> None:
        self.push_screen(DashboardScreen(self.db, animate=self.motion, monthly_cap=self.cfg.budget.max_usd_per_month))

    def action_plan(self) -> None:
        url = self.selected_url()
        if not url:
            self.notify("Select a PR first.", timeout=3)
            return

        def after(choice: str | None) -> None:
            if choice == "review":
                self.action_review_selected()

        self.push_screen(PlanScreen(self.bot, url), after)

    def action_cycle_tests(self) -> None:
        """local → ci → off: e.g. ci on battery (nothing runs locally)."""
        order = ["local", "ci", "off"]
        t = self.cfg.tests
        t.mode = order[(order.index(t.mode) + 1) % len(order)] if t.mode in order else "local"
        what = {
            "local": "run the planned suites on this machine",
            "ci": "use each PR's CI checks; nothing runs locally",
            "off": "no tests",
        }[t.mode]
        self.notify(f"Tests: {t.mode} ({what}). Applies to the next review.", title="🧪 Test mode", timeout=5)
        self.render_topbar()

    def action_toggle_theme(self) -> None:
        order = THEME_ORDER + (["custom"] if self.cfg.ui.theme == "custom" else [])
        self.theme = order[(order.index(self.theme) + 1) % len(order)] if self.theme in order else "claude"
        self.notify(f"Theme: {self.theme}", timeout=2)

    # ------------------------------------------------------------ plugin keys
    def action_plugin_action(self, index: int) -> None:
        action = self.plugin_actions[index]
        url = self.selected_url()
        row = self.db.get(url) if url else None
        last = self.db.last_review(row["id"]) if row else None
        try:
            action.run(row, last, PluginAPI(self))
        except Exception as e:
            log.exception("plugin %s action %s failed", action.plugin, action.key)
            self.notify(f"{action.plugin}: {e}", title="Plugin action failed", severity="error", timeout=8)

    def action_settings(self) -> None:
        self.push_screen(SettingsScreen(self.cfg, [f"{a.key} {a.description}" for a in self.plugin_actions]))

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_move(self, delta: int) -> None:
        t = self.query_one("#prs", DataTable)
        if t.row_count:
            t.move_cursor(row=max(0, min(t.row_count - 1, t.cursor_row + delta)))

    def action_jump(self, where: int) -> None:
        t = self.query_one("#prs", DataTable)
        if t.row_count:
            t.move_cursor(row=0 if where == 0 else t.row_count - 1)

    def action_focus_detail(self) -> None:
        self.query_one("#detail-scroll").focus()

    def action_chat(self) -> None:
        url = self.selected_url()
        row = self.db.get(url) if url else None
        last = self.db.last_review(row["id"]) if row else None
        if not last or not last["session_id"]:
            self.notify("No Claude session recorded for this PR yet.", timeout=3)
            return
        if url in self.active:
            self.notify("That PR is being reviewed right now.", timeout=3)
            return
        cmd = [*compat.command(self.cfg.claude.bin), "--resume", last["session_id"]]
        for d in self.cfg.plugin_dirs:
            cmd += ["--plugin-dir", str(d)]
        try:
            with self.suspend():
                print(f"\n✻ Resuming the review of {pr_label(url)} @ {last['sha'][:9]} — exit Claude to come back.\n")
                with workspace.pr_checkout(
                    self.cfg, self.cfg.gh_bin, row["repo"], row["number"], last["sha"], row["base_ref"]
                ) as path:
                    subprocess.call(cmd, cwd=path)
        except SuspendNotSupported:
            self.chat_in_new_window(cmd, row, last)
        self.refresh()

    @work(thread=True, group="chat")
    def chat_in_new_window(self, cmd, row, last) -> None:
        """Terminals that can't suspend (some Windows setups): a new console."""
        self.call_from_thread(self.notify, "Chat opened in a new window; close it to clean up.", timeout=6)
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        with workspace.pr_checkout(
            self.cfg, self.cfg.gh_bin, row["repo"], row["number"], last["sha"], row["base_ref"]
        ) as path:
            subprocess.Popen(cmd, cwd=path, creationflags=flags).wait()

    def on_unmount(self) -> None:
        self.quitting = True

    def goodbye(self) -> None:
        """A little sign-off, then the app exits."""
        if not self.motion:
            self.exit()
            return
        self.celebration = {
            "frame": 0,
            "ok": True,
            "label": "SEE YOU",
            "sub": "✻ reviewer-bot · back when you are",
            "confetti": effects.Confetti(58, 7, n=16),
            "then": self.exit,
        }
        w = self.query_one("#celebrate", Static)
        w.set_class(False, "bad")
        w.display = True
        w.styles.opacity = 1.0

    def action_request_quit(self) -> None:
        if not self.active:
            self.quitting = True
            self.goodbye()
            return

        def go(ok: bool | None) -> None:
            if ok:
                self.quitting = True
                claude_runner.kill_all()
                self.exit()

        self.push_screen(
            ConfirmScreen(
                "Quit while reviewing?",
                f"{len(self.active)} review(s) are running. They are stopped and retried at the next start.",
                danger=True,
            ),
            go,
        )


class ReviewerCommands(Provider):
    """Every action in the command palette (ctrl+p), searchable by name."""

    COMMANDS = [
        ("Check GitHub now", "check_now", "r"),
        ("Review the selected PR now", "review_selected", "R"),
        ("Open the PR on GitHub", "open_pr", "o"),
        ("Open the bot's review", "open_review", "v"),
        ("Chat with the review's Claude session", "chat", "c"),
        ("Copy the PR link", "copy_link", "y"),
        ("Copy the review as Markdown", "copy_review", "Y"),
        ("Search PRs", "search", "/"),
        ("Snooze / wake the selected PR", "snooze", "z"),
        ("Ignore / watch the selected PR", "ignore", "i"),
        ("Retry a failed PR", "retry", "x"),
        ("Pause or resume automatic checks", "toggle_pause", "p"),
        ("Dry run ↔ live", "toggle_mode", "m"),
        ("Tests: local → ci → off", "cycle_tests", "T"),
        ("Filter: all · open · needs attention · done", "cycle_filter", "f"),
        ("Stats dashboard", "dashboard", "d"),
        ("Agents view", "zoom_agents", "a"),
        ("Zoom the activity feed", "zoom_feed", "l"),
        ("Next theme", "toggle_theme", "t"),
        ("Settings", "settings", "s"),
        ("Help", "help", "h"),
        ("Quit", "request_quit", "q"),
    ]

    def _run(self, action: str):
        return lambda: self.app.call_later(self.app.run_action, action)

    async def discover(self) -> Hits:
        for title, action, key in self.COMMANDS:
            yield DiscoveryHit(f"{title}  [{key}]", self._run(action), help=f"key: {key}")
        for i, a in enumerate(getattr(self.app, "plugin_actions", [])):
            yield DiscoveryHit(
                f"{a.description}  [{a.key}]", self._run(f"plugin_action({i})"), help=f"plugin: {a.plugin}"
            )

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        entries = [(f"{t}  [{k}]", a, f"key: {k}") for t, a, k in self.COMMANDS]
        entries += [
            (f"{a.description}  [{a.key}]", f"plugin_action({i})", f"plugin: {a.plugin}")
            for i, a in enumerate(getattr(self.app, "plugin_actions", []))
        ]
        for title, action, help_ in entries:
            score = matcher.match(title)
            if score > 0:
                yield Hit(score, matcher.highlight(title), self._run(action), help=help_)


ReviewerApp.COMMANDS = App.COMMANDS | {ReviewerCommands}


class PluginAPI:
    """What a plugin action can do in the app."""

    def __init__(self, app: ReviewerApp):
        self._app = app

    def notify(self, text: str, severity: str = "information") -> None:
        self._app.notify(text, severity=severity, timeout=6)

    def copy(self, text: str, what: str = "text") -> None:
        self._app.copy(text, what)

    def open_url(self, url: str) -> None:
        compat.open_url(url)

    @property
    def dry_run(self) -> bool:
        return self._app.cfg.dry_run


def make_app(cfg: Config, db: DB, gh: GitHub) -> ReviewerApp:
    """The app, plus a key binding for every plugin action. Textual reads
    BINDINGS from the class, so plugin keys get a small subclass."""
    actions = cfg.hooks.actions() if cfg.hooks is not None and hasattr(cfg.hooks, "actions") else []
    if not actions:
        app = ReviewerApp(cfg, db, gh)
        app.plugin_actions = []
        return app
    extra = [
        Binding(a.key, f"plugin_action({i})", a.description, id=f"plugin_{a.plugin}_{i}") for i, a in enumerate(actions)
    ]
    cls = type(
        "ReviewerAppWithPlugins", (ReviewerApp,), {"BINDINGS": [*ReviewerApp.BINDINGS, *extra], "__module__": __name__}
    )
    app = cls(cfg, db, gh)
    app.plugin_actions = actions
    return app


def run(cfg: Config) -> int:
    make_app(cfg, DB(cfg.db_path), GitHub(cfg.gh_bin, rest_only=cfg.gh_rest_only)).run()
    return 0

"""Regenerate the README screenshots (docs/images/*.svg) from the real app,
driven headlessly with sample PRs, fake gh and fake Claude. No network, no tokens.

    uv run python scripts/screenshots.py
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from integration.world import World, review_output  # noqa: E402
from reviewer_bot import claude_runner, config  # noqa: E402
from reviewer_bot.db import DB  # noqa: E402
from reviewer_bot.github import GitHub  # noqa: E402
from reviewer_bot.tui import SplashScreen, make_app  # noqa: E402

OUT = ROOT / "docs" / "images"
SIZE = (150, 44)

BUG = {
    "file": "a.ts",
    "line": 1,
    "severity": "important",
    "source": "code-review",
    "summary": "`computeCommission` now returns cents, but the invoice writer still divides by 100, "
    "so every commission is invoiced at 1% of its value.",
    "failure_scenario": "A $1,200 commission is invoiced as $12.",
}
RULE = {
    "file": "a.ts",
    "line": 2,
    "severity": "nit",
    "source": "acme:house-rules",
    "summary": "With the feature flag off, the two writes now run in a different order; keep the old behaviour.",
}
GAP = {
    "file": "a.ts",
    "line": 3,
    "severity": "nit",
    "source": "review-agents:test-gaps",
    "summary": "No test covers a refund larger than the original charge.",
}


class _Env:
    def setenv(self, k: str, v: str) -> None:
        os.environ[k] = v


async def shoot() -> None:
    # Never pick up the developer's own plugins or settings: screenshots are
    # published, and private plugins (company rules, repo names) must not leak.
    home = Path(tempfile.mkdtemp())
    os.environ["HOME"] = str(home)
    os.environ["USERPROFILE"] = str(home)
    w = World(Path(tempfile.mkdtemp()), _Env(), repo="acme/shop")
    w.open_pr(41, "x1\n", title="chore(e2e): remove the deprecated guest-checkout specs", author="kai")
    w.open_pr(42, "x2\n", title="feat(billing): store commission in cents end to end", author="sam")
    w.open_pr(43, "x3\n", title="fix(api): skip dunning emails when the mail key is missing", author="lee")
    w.respond(41, {"output": review_output([RULE]), "cost": 0.84})
    w.respond(
        42,
        {
            "cost": 1.92,
            "output": review_output(
                [BUG, RULE, GAP],
                skills=("code-review", "acme:house-rules", "review-agents:test-gaps"),
                tests={"status": "passed", "details": "commission.spec.ts and invoice.spec.ts: 41 passed"},
            ),
        },
    )
    w.respond(
        43,
        {
            "output": review_output(),
            "sleep": 120,
            "agent_delays": {
                "acme:house-rules": 1.0,
                "review-agents:regression-check": 2.0,
                "code-review": 3.0,
                "review-agents:run-tests": 300,
                "review-agents:engineering": 300,
                "review-agents:test-gaps": 300,
            },
            "agent_results": {
                "code-review": '[{"severity": "important"}, {"severity": "nit"}]',
                "review-agents:regression-check": '[{"severity": "nit"}]',
            },
        },
    )
    agents = "".join(
        f'\n[[skills]]\nname = "{n}"\nargs = "{{target}}"\n' + ("required = true\n" if n == "code-review" else "")
        for n in (
            "code-review",
            "acme:house-rules",
            "review-agents:engineering",
            "review-agents:test-gaps",
            "review-agents:regression-check",
        )
    )
    agents += '\n[[skills]]\nname = "review-agents:run-tests"\nargs = "{plan_file}"\nonly_with_test_plan = true\n'
    w.config_path.write_text(
        w.config_path.read_text().replace("max_parallel_reviews = 1", "max_parallel_reviews = 3") + agents
    )
    cfg = config.load(w.config_path)
    cfg.posting.dry_run = False
    cfg.ui.animate_splash = True
    app = make_app(cfg, DB(cfg.db_path), GitHub(cfg.gh_bin))
    app.login = "you"

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(1.2)
        app.save_screenshot(str(OUT / "splash.svg"))
        shot_celebration = False
        for _ in range(400):
            await pilot.pause(0.05)
            c = app.celebration
            if c and not c["ok"] and c["frame"] >= 10 and not shot_celebration:
                app.save_screenshot(str(OUT / "celebration.svg"))
                shot_celebration = True
            if not isinstance(app.screen, SplashScreen) and len(w.posted()) >= 2 and shot_celebration:
                break
        await pilot.pause(1.5)
        table = app.query_one("#prs")
        for i in range(table.row_count):
            table.move_cursor(row=i)
            await pilot.pause(0.3)
            if "computeCommission" in app.detail_plain:
                break
        await pilot.pause(0.6)
        app.save_screenshot(str(OUT / "main.svg"))
        # The orchestrator view, zoomed, while #43's agents are mid-review.
        for _ in range(100):
            await pilot.pause(0.1)
            st = app.active.get(w.url(43))
            if st and sum(a["done"] for a in st["agents"].values()) >= 3:
                break
        await pilot.press("a")
        await pilot.pause(0.6)
        app.save_screenshot(str(OUT / "agents.svg"))
        await pilot.press("a")
        await pilot.press("d")
        await pilot.pause(1.5)
        app.save_screenshot(str(OUT / "dashboard.svg"))
        await pilot.press("escape")
        await pilot.pause(0.3)
        await pilot.press("h")
        await pilot.pause(0.6)
        app.save_screenshot(str(OUT / "help.svg"))
        await pilot.press("escape", "t")
        await pilot.pause(0.6)
        app.save_screenshot(str(OUT / "light.svg"))
        await pilot.press("t", "m", "m")
        await pilot.pause(0.5)
        app.save_screenshot(str(OUT / "confirm.svg"))
        await pilot.press("n")
        claude_runner.kill_all()
        app.exit()


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    asyncio.run(shoot())
    print("\n".join(str(p.relative_to(ROOT)) for p in sorted(OUT.glob("*.svg"))))

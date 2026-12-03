"""The full-screen app, driven by key presses through Textual's pilot."""

import asyncio

from integration.world import review_output
from reviewer_bot import config
from reviewer_bot.db import DB
from reviewer_bot.github import GitHub
from reviewer_bot.tui import ConfirmScreen, HelpScreen, ReviewerApp, SettingsScreen, SplashScreen

BUG = {"file": "a.ts", "line": 1, "severity": "important", "summary": "a is wrong", "source": "code-review"}


def make_app(world, dry_run=True):
    cfg = config.load(world.config_path)
    cfg.posting.dry_run = dry_run
    return ReviewerApp(cfg, DB(cfg.db_path), GitHub(cfg.gh_bin))


async def wait_for(pilot, cond, timeout=20.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        await pilot.pause(0.1)
        if cond():
            return
    raise AssertionError("condition not met in time")


def run(coro):
    asyncio.run(coro)


def test_startup_checks_review_and_keyboard_navigation(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output([BUG])})
    app = make_app(world)

    async def scenario():
        async with app.run_test(size=(140, 44)) as pilot:
            # Splash runs its startup checks, then gets out of the way.
            assert isinstance(app.screen, SplashScreen)
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            assert app.login == "me"
            # The first check reviews PR 7 (dry run).
            await wait_for(
                pilot, lambda: app.db.get(world.url(7)) and app.db.get(world.url(7))["status"] == "changes_requested"
            )
            await wait_for(pilot, lambda: not app.checking)
            table = app.query_one("#prs")
            assert table.row_count == 1
            assert world.posted() == []  # dry run
            assert "a is wrong" in app.detail_plain

            # Help: h opens, number keys switch tabs, esc closes.
            await pilot.press("h")
            assert isinstance(app.screen, HelpScreen)
            await pilot.press("3")
            assert app.screen.query_one("TabbedContent").active == "help-2"
            await pilot.press("escape")
            assert not isinstance(app.screen, HelpScreen)

            # Settings opens and closes.
            await pilot.press("s")
            assert isinstance(app.screen, SettingsScreen)
            await pilot.press("escape")

            # Filter cycles; "done" hides a changes_requested PR.
            await pilot.press("f", "f", "f")
            assert table.row_count == 0
            await pilot.press("f")
            assert table.row_count == 1

            # Pause toggles.
            await pilot.press("p")
            assert app.paused
            await pilot.press("p")
            assert not app.paused

            # Going live asks first; n keeps dry run.
            await pilot.press("m")
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("n")
            assert app.cfg.dry_run
            await pilot.press("m")
            await pilot.press("y")
            assert not app.cfg.dry_run

            # Theme toggles, zoom toggles.
            await pilot.press("t")
            assert app.theme == "claude-light"
            await pilot.press("l")
            assert app.screen.has_class("feed-zoom")
            await pilot.press("l")

            # Live now: r posts the held dry-run review without a new Claude call.
            await pilot.press("r")
            await wait_for(pilot, lambda: len(world.posted()) == 1)
            assert len(world.claude_calls()) == 1

            await pilot.press("q")
        assert app.return_code in (0, None)

    run(scenario())


def test_review_selected_pr_asks_when_live(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output()}, {"output": review_output()})
    app = make_app(world, dry_run=False)

    async def scenario():
        async with app.run_test(size=(140, 44)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(pilot, lambda: len(world.posted()) == 1)
            await wait_for(pilot, lambda: not app.checking)
            await pilot.press("R")
            assert isinstance(app.screen, ConfirmScreen)
            await pilot.press("y")
            await wait_for(pilot, lambda: len(world.posted()) == 2)
            await pilot.press("q")

    run(scenario())


def test_empty_state_and_missing_gh_login(world):
    # gh missing entirely: the splash marks GitHub ✖ and the app explains what to do.
    world.config_path.write_text(world.config_path.read_text().replace("fake_gh.py", "missing_gh.py"))
    app = make_app(world)

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            assert app.login == "not signed in"
            assert "Nothing here yet" in app.detail_plain
            await pilot.press("q")

    run(scenario())


def test_quitting_mid_review_stops_claude_and_does_not_crash(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output(), "sleep": 60})
    app = make_app(world)

    async def scenario():
        async with app.run_test(size=(140, 44)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(pilot, lambda: bool(app.active))
            await pilot.press("q")
            assert isinstance(app.screen, ConfirmScreen)  # asks first: a review is running
            await pilot.press("y")
        assert app.quitting

    run(scenario())
    import time

    time.sleep(1.0)  # let the killed review thread finish its cleanup
    row = DB(config.load(world.config_path).db_path).get(world.url(7))
    assert row["status"] == "error"  # retried at next start
    assert world.posted() == []


def test_a_finished_review_celebrates_and_reduced_motion_turns_it_off(world):
    for reduced in (False, True):
        n = 20 if not reduced else 21
        world.open_pr(n, f"{n}\n")
        world.respond(n, {"output": review_output()})
        app = make_app(world)
        app.cfg.ui.reduced_motion = reduced
        app.motion = not reduced
        seen = {"celebration": False, "flash": False}

        async def scenario(app=app, n=n, seen=seen, reduced=reduced):
            async with app.run_test(size=(140, 44)) as pilot:
                await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
                for _ in range(200):
                    await pilot.pause(0.05)
                    seen["celebration"] |= app.celebration is not None
                    seen["flash"] |= bool(app.flash)
                    row = app.db.get(world.url(n))
                    if row and row["status"] == "approved" and (reduced or seen["celebration"]):
                        break
                await pilot.pause(0.3)

        run(scenario())
        assert seen["celebration"] is (not reduced)
        assert seen["flash"] is (not reduced)


def test_orchestrator_view_shows_each_agent_and_its_result(world):
    world.write_config("""
[[skills]]
name = "code-review"
args = "{effort} {target}"
required = true

[[skills]]
name = "review-agents:engineering"
args = "{target}"
""")
    world.open_pr(7)
    world.respond(
        7,
        {
            "output": review_output(skills=("code-review", "engineering")),
            "agent_sleep": 1.5,
            "agent_results": {"code-review": '```json\n[{"severity": "important"}]\n```'},
        },
    )
    app = make_app(world)
    seen = {}

    async def scenario():
        async with app.run_test(size=(150, 48)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(pilot, lambda: world.url(7) in app.active and len(app.active[world.url(7)]["agents"]) >= 2)
            st = app.active[world.url(7)]
            seen["running"] = {k: v["done"] for k, v in st["agents"].items()}
            seen["stage"] = st["stage"]
            await wait_for(pilot, lambda: all(v["done"] for k, v in st["agents"].items() if k != "orchestrator"))
            seen["results"] = {k: v["result"] for k, v in st["agents"].items() if k != "orchestrator"}
            seen["stage_after"] = st["stage"]
            await pilot.press("a")
            seen["zoom"] = app.screen.has_class("agents-zoom")

    run(scenario())
    assert seen["running"]["code-review"] is False and seen["running"]["engineering"] is False
    assert seen["stage"] == "agents" and seen["stage_after"] == "merge"
    assert seen["results"] == {"code-review": "1 finding · 1 blocking", "engineering": "no findings"}
    assert seen["zoom"]


def test_status_column_follows_the_database_even_for_changes_made_elsewhere(world):
    world.open_pr(7)
    world.respond(7, {"output": review_output()})
    app = make_app(world)

    async def scenario():
        async with app.run_test(size=(140, 44)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            table = app.query_one("#prs")
            await wait_for(
                pilot, lambda: world.url(7) in table.rows and "approved" in str(table.get_cell(world.url(7), "status"))
            )
            # Another process (say `reviewer-bot review` in a second terminal) changes it.
            other = DB(config.load(world.config_path).db_path)
            other.update(world.url(7), status="changes_requested")
            await wait_for(pilot, lambda: "changes requested" in str(table.get_cell(world.url(7), "status")), timeout=8)

    run(scenario())


def test_github_rate_limit_backs_off_instead_of_hammering(world):
    world._edit(
        world.gh_state,
        lambda st: st.update(
            search_error="gh: HTTP 403: You have exceeded a secondary rate limit. Please wait a few minutes"
        ),
    )
    app = make_app(world)

    async def scenario():
        import time as _t

        async with app.run_test(size=(140, 44)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(pilot, lambda: app.next_check - _t.monotonic() > 8 * 60)
            assert not app.checking

    run(scenario())


def test_copy_selection_link_and_review(world, monkeypatch):
    from reviewer_bot import compat

    copied: list[str] = []
    monkeypatch.setattr(compat, "copy_text", lambda text: copied.append(text) or True)
    world.open_pr(7)
    BUG2 = {"file": "a.ts", "line": 1, "severity": "important", "summary": "a is wrong", "source": "code-review"}
    world.respond(7, {"output": review_output([BUG2])})
    app = make_app(world)

    async def scenario():
        async with app.run_test(size=(140, 44)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(
                pilot,
                lambda: (
                    app.db.get(world.url(7)) and app.db.get(world.url(7))["status"] != "pending" and not app.checking
                ),
            )
            await pilot.press("y")
            await pilot.press("Y")
            # A mouse selection is copied by ctrl+c instead of quitting.
            monkeypatch.setattr(app.screen, "get_selected_text", lambda: "a is wrong")
            await pilot.press("ctrl+c")
            assert not app.quitting

    run(scenario())
    assert copied[0] == world.url(7)
    assert copied[1].startswith("## acme/app#7") and "a is wrong" in copied[1] and "<!--" not in copied[1]
    assert copied[2] == "a is wrong"


def test_agent_result_summary_is_tolerant():
    from reviewer_bot.claude_runner import agent_result_summary as s

    assert s('Result:\n[{"severity": "important"}, {"severity": "nit"}]') == "2 findings · 1 blocking"
    assert s("Result:\nNone found.") == "no findings"
    assert s("Result:\nNo findings in the touched rules.") == "no findings"
    assert s('Result:\nHere you go:\n```json\n{"status": "passed", "suites": []}\n```') == "tests passed"
    assert s("Result:\nsomething free-form") == "done"


def test_mouse_can_select_details_and_feed_text(world):
    """Real drags through Textual's pilot: the details pane and the activity feed
    must both be selectable (a rich Group or a plain RichLog silently isn't)."""
    world.open_pr(7)
    world.respond(
        7,
        {
            "output": review_output(
                [
                    {
                        "file": "a.ts",
                        "line": 1,
                        "severity": "important",
                        "summary": "computeCommission returns cents",
                        "source": "code-review",
                    }
                ]
            )
        },
    )
    app = make_app(world)
    got = {}

    async def scenario():
        async with app.run_test(size=(150, 46)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(
                pilot,
                lambda: (r := app.db.get(world.url(7))) and r["status"] == "changes_requested" and not app.checking,
            )
            await pilot.pause(0.3)
            for target in ("#detail", "#feed"):
                await pilot.mouse_down(target, offset=(0, 1))
                await pilot.hover(target, offset=(40, 4))
                await pilot.mouse_up(target, offset=(40, 4))
                await pilot.pause(0.2)
                got[target] = app.screen.get_selected_text() or ""
                app.screen.clear_selection()

    run(scenario())
    assert "acme/app#7" in got["#detail"] and "\n" in got["#detail"]
    assert "reviewer-bot started" in got["#feed"] or "checking GitHub" in got["#feed"]


def test_plugin_actions_keymap_and_custom_theme(world, monkeypatch):
    import textwrap

    from reviewer_bot import compat
    from reviewer_bot.tui import make_app as build

    copied = []
    monkeypatch.setattr(compat, "copy_text", lambda t: copied.append(t) or True)
    plug = world.tmp / "plugins" / "keys"
    plug.mkdir(parents=True)
    (plug / "plugin.toml").write_text('name = "keys"\n')
    (plug / "hooks.py").write_text(
        textwrap.dedent("""
        from reviewer_bot.plugins import Action

        def actions():
            return [Action("ctrl+e", "Export", lambda pr, review, app: app.copy(f"EXPORT {pr['number']}", "x"))]
    """)
    )
    # The world config already has a [ui] table: put the theme there; add [plugins] and [keys].
    text = world.config_path.read_text().replace(
        "[ui]\n", '[ui]\ntheme = "custom"\ncolors = { primary = "#4F8CFF" }\n', 1
    )
    plugins_dir = (world.tmp / "plugins").as_posix()
    world.config_path.write_text(text + f'\n[plugins]\npaths = ["{plugins_dir}"]\n\n[keys]\ncheck_now = "c"\n')
    world.open_pr(7)
    world.respond(7, {"output": review_output()})
    cfg = config.load(world.config_path)
    cfg.posting.dry_run = True
    app = build(cfg, DB(cfg.db_path), GitHub(cfg.gh_bin))

    async def scenario():
        async with app.run_test(size=(140, 44)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(
                pilot, lambda: (r := app.db.get(world.url(7))) and r["status"] == "approved" and not app.checking
            )
            assert app.theme == "custom"
            assert app.current_theme.primary.upper() == "#4F8CFF"
            await pilot.press("ctrl+e")
            n_before = len(world.claude_calls())
            await pilot.press("c")  # remapped check_now
            await wait_for(pilot, lambda: not app.checking)
            assert len(world.claude_calls()) == n_before  # a quiet check: nothing new

    run(scenario())
    assert copied == ["EXPORT 7"]


def test_search_snooze_ignore_dashboard_palette_and_themes(world):
    from reviewer_bot.tui import DashboardScreen, PlanScreen, ReviewerCommands

    world.open_pr(7, title="feat: checkout redesign", author="kai")
    world.open_pr(8, "8\n", title="fix: invoice rounding", author="sam")
    world.respond(7, {"output": review_output([BUG])})
    world.respond(8, {"output": review_output()})
    app = make_app(world)
    seen = {}

    async def scenario():
        async with app.run_test(size=(150, 46)) as pilot:
            await wait_for(pilot, lambda: not isinstance(app.screen, SplashScreen))
            await wait_for(
                pilot,
                lambda: (
                    all((r := app.db.get(world.url(n))) and r["status"] != "pending" for n in (7, 8))
                    and not app.checking
                ),
                timeout=30,
            )
            table = app.query_one("#prs")
            assert table.row_count == 2

            # / search, as you type
            await pilot.press("slash")
            await pilot.press(*"invoice")
            await pilot.pause(0.2)
            seen["search"] = table.row_count
            await pilot.press("escape")
            seen["cleared"] = table.row_count

            # z snooze and i ignore on the selected PR, shown in the status column
            table.focus()
            await pilot.press("z")
            await pilot.pause(0.2)
            url = app.selected_url()
            seen["snoozed"] = str(table.get_cell(url, "status"))
            await pilot.press("z")
            await pilot.press("i")
            await pilot.pause(0.2)
            seen["ignored"] = str(table.get_cell(url, "status"))
            await pilot.press("i")

            # d dashboard renders and closes
            await pilot.press("d")
            await pilot.pause(1.2)
            seen["dash"] = isinstance(app.screen, DashboardScreen)
            seen["dash_text"] = str(app.screen.query_one("#dash").render())
            await pilot.press("escape")

            # P review plan: decided in Python, no Claude call
            calls_before = len(world.claude_calls())
            await pilot.press("P")
            await wait_for(pilot, lambda: "Estimated cost" in str(app.screen.query_one("#plan").render()))
            seen["plan"] = isinstance(app.screen, PlanScreen)
            seen["plan_text"] = str(app.screen.query_one("#plan").render())
            seen["plan_calls"] = len(world.claude_calls()) - calls_before
            await pilot.press("escape")

            # themes cycle through all built-ins
            names = set()
            for _ in range(5):
                await pilot.press("t")
                names.add(app.theme)
            seen["themes"] = names

            # the command palette finds actions by name
            provider = ReviewerCommands(app.screen, None)
            hits = [h async for h in provider.search("snooze")]
            seen["palette"] = [h.text for h in hits]

    run(scenario())
    assert seen["search"] == 1 and seen["cleared"] == 2
    assert "snoozed" in seen["snoozed"] and "ignored" in seen["ignored"]
    assert seen["dash"] and "Spending" in seen["dash_text"] and "this month" in seen["dash_text"]
    assert seen["plan"] and "small PR" in seen["plan_text"] and "code-review" in seen["plan_text"]
    assert seen["plan_calls"] == 0
    assert {"claude", "claude-light", "midnight", "paper", "high-contrast"} <= seen["themes"]
    assert any("Snooze" in (t or "") for t in seen["palette"])

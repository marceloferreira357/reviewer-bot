"""Plugins through a real review: every hook fires at the right point."""

import json
import textwrap

from integration.world import review_output
from reviewer_bot import cli

HOOKS = """
import json
from reviewer_bot.plugins import Action

def filter_prs(prs, ctx):
    return [p for p in prs if "skip-me" not in p["title"]]

def plan_tests(plan, ctx):
    plan.add("smoke", "team policy: always smoke")
    return plan

def prompt_extra(ctx):
    return "TEAM-RULE: check money in cents."

def verdict(verdict, output, ctx):
    if any(f.endswith(".sql") for f in ctx.changed_files):
        verdict.event = "REQUEST_CHANGES"
        verdict.blocking.append("migration needs a human")
    return verdict

def before_post(payload, ctx):
    payload["body"] += "\\n\\n_team checklist: ✅_"
    return payload

def after_review(result, ctx):
    (ctx.cfg.data_dir / "after.jsonl").open("a").write(json.dumps({"v": result["verdict"]}) + "\\n")
"""


def setup(world):
    plug = world.tmp / "plugins" / "team"
    plug.mkdir(parents=True)
    (plug / "plugin.toml").write_text('name = "team"\nenabled = true\n')
    (plug / "hooks.py").write_text(textwrap.dedent(HOOKS))
    (plug / "config.toml").write_text('[prompt]\nextra_instructions = "GLOBAL-RULE"\n')
    world.config_path.write_text(
        world.config_path.read_text() + f'\n[plugins]\npaths = ["{(world.tmp / "plugins").as_posix()}"]\n'
    )


def once(world):
    return cli.main(["--config", str(world.config_path), "once"])


def test_every_hook_shapes_a_real_review(world):
    setup(world)
    world.open_pr(1, files={"src/a.ts": "export const a = 1;\n"})
    world.open_pr(2, files={"db/1.sql": "ALTER TABLE x;\n"})
    world.open_pr(3, "3\n", title="please skip-me")
    world.respond(1, {"output": review_output()})
    world.respond(2, {"output": review_output()})
    once(world)

    assert {c["url"] for c in world.claude_calls()} == {world.url(1), world.url(2)}  # filter_prs
    prompt = world.claude_calls()[0]["argv"][world.claude_calls()[0]["argv"].index("-p") + 1]
    assert "GLOBAL-RULE" in prompt and "TEAM-RULE" in prompt  # [prompt] + prompt_extra
    plan = json.loads((world.data / "plans" / "acme__app-pr1.json").read_text())
    assert "smoke" in plan["kinds"]  # plan_tests
    posts = {p["endpoint"]: p["payload"] for p in world.posted()}
    assert posts["repos/acme/app/pulls/1/reviews"]["event"] == "APPROVE"
    assert posts["repos/acme/app/pulls/2/reviews"]["event"] == "REQUEST_CHANGES"  # verdict hook
    assert "migration needs a human" in posts["repos/acme/app/pulls/2/reviews"]["body"]
    assert all("team checklist" in p["body"] for p in posts.values())  # before_post
    lines = (world.data / "after.jsonl").read_text().splitlines()
    assert sorted(json.loads(x)["v"] for x in lines) == ["APPROVE", "REQUEST_CHANGES"]  # after_review


def test_scaffolded_plugin_loads_and_its_agent_is_registered(world, capsys):
    world.config_path.write_text(
        world.config_path.read_text() + f'\n[plugins]\npaths = ["{(world.tmp / "plugins").as_posix()}"]\n'
    )
    assert (
        cli.main(
            ["--config", str(world.config_path), "plugins", "new", "money-check", "--dir", str(world.tmp / "plugins")]
        )
        == 0
    )
    root = world.tmp / "plugins" / "money-check"
    for f in ("plugin.toml", "config.toml", "hooks.py", ".claude-plugin/plugin.json", "skills/money-check/SKILL.md"):
        assert (root / f).exists(), f
    compile((root / "hooks.py").read_text(), "hooks.py", "exec")
    from reviewer_bot import config

    cfg = config.load(world.config_path)
    [p] = cfg.plugins
    assert p.enabled and not p.error and "actions" in p.hooks
    assert "money-check:money-check" in [s.name for s in cfg.skills]
    assert root in cfg.plugin_dirs
    assert cli.main(["--config", str(world.config_path), "plugins", "new", "Bad Name"]) == 2

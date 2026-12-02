import textwrap

import pytest

from reviewer_bot import config
from reviewer_bot.config import ConfigError


def make_plugin(base, name, *, enabled=True, cfg="", hooks="", claude=False):
    d = base / name
    d.mkdir(parents=True)
    (d / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "d"\nversion = "1"\nenabled = {str(enabled).lower()}\n'
    )
    if cfg:
        (d / "config.toml").write_text(textwrap.dedent(cfg))
    if hooks:
        (d / "hooks.py").write_text(textwrap.dedent(hooks))
    if claude:
        (d / ".claude-plugin").mkdir()
        (d / ".claude-plugin" / "plugin.json").write_text(f'{{"name": "{name}"}}')
    return d


def load(tmp_path, team="", local=""):
    (tmp_path / "config.toml").write_text(team + f'\n[plugins]\npaths = ["{(tmp_path / "plugins").as_posix()}"]\n')
    if local:
        (tmp_path / "config.local.toml").write_text(local)
    return config.load(tmp_path / "config.toml")


def test_plugin_config_fragments_merge_and_local_overrides_win(tmp_path):
    make_plugin(
        tmp_path / "plugins",
        "a",
        claude=True,
        cfg="""
        [[skills]]
        name = "a:check"
        args = "{target}"

        [schedule]
        poll_interval_minutes = 10
    """,
    )
    cfg = load(tmp_path, local="[schedule]\npoll_interval_minutes = 20\n")
    assert [s.name for s in cfg.skills] == ["code-review", "a:check"]
    assert cfg.schedule.poll_interval_minutes == 20  # personal beats plugin
    assert (tmp_path / "plugins" / "a") in cfg.plugin_dirs  # Claude plugin auto-loaded


def test_disabled_plugins_contribute_nothing(tmp_path):
    make_plugin(tmp_path / "plugins", "off", enabled=False, cfg="[schedule]\npoll_interval_minutes = 5\n")
    make_plugin(tmp_path / "plugins", "named-off", cfg="[schedule]\npoll_interval_minutes = 6\n")
    (tmp_path / "config.toml").write_text(
        f'[plugins]\npaths = ["{(tmp_path / "plugins").as_posix()}"]\ndisabled = ["named-off"]\n'
    )
    cfg = config.load(tmp_path / "config.toml")
    assert cfg.schedule.poll_interval_minutes == 45
    assert {p.name: p.enabled for p in cfg.plugins} == {"named-off": False, "off": False}


def test_a_plugin_whose_hooks_crash_on_import_is_isolated(tmp_path):
    make_plugin(tmp_path / "plugins", "broken", hooks="raise RuntimeError('boom')\n")
    cfg = load(tmp_path)
    [p] = cfg.plugins
    assert "boom" in p.error and p.module is None


def test_hook_failures_are_logged_and_skipped(tmp_path):
    make_plugin(
        tmp_path / "plugins",
        "a",
        hooks="""
        def before_post(payload, ctx):
            raise ValueError("nope")
    """,
    )
    make_plugin(
        tmp_path / "plugins",
        "b",
        hooks="""
        def before_post(payload, ctx):
            payload["body"] += " +b"
            return payload
    """,
    )
    cfg = load(tmp_path)
    out = cfg.hooks.transform("before_post", {"body": "x"}, None)
    assert out == {"body": "x +b"}


def test_static_hook_listing_for_disabled_plugins(tmp_path):
    make_plugin(tmp_path / "plugins", "off", enabled=False, hooks="def verdict(v, o, c):\n    return v\n")
    cfg = load(tmp_path)
    assert cfg.plugins[0].hooks == ["verdict"]


@pytest.mark.parametrize(
    "text, msg",
    [
        ('[verdict]\nblocking_severities = ["fatal"]\n', "blocking_severities"),
        ('[ui]\ntheme = "neon"\n', "ui.theme"),
        ('[ui]\ncolors = {glow = "#fff"}\n', "ui.colors"),
        ("[keys]\ncheck_now = 3\n", "keys"),
    ],
)
def test_customisation_settings_are_validated(tmp_path, text, msg):
    with pytest.raises(ConfigError, match=msg):
        load(tmp_path, team=text)


def test_shipped_plugins_load():
    cfg = config.load()
    names = {p.name: p for p in cfg.plugins}
    assert names["review-agents"].enabled and not names["review-agents"].error
    assert "review-agents:run-tests" in [s.name for s in cfg.skills]
    assert set(names["team-extras"].hooks) == {"prompt_extra", "verdict", "after_review", "actions"}

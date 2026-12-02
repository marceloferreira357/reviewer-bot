import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from reviewer_bot import config, notify
from reviewer_bot.bot import select_skills, voice
from reviewer_bot.config import ConfigError, PostingConfig


def load(tmp_path, text="", profile=""):
    (tmp_path / "config.toml").write_text(text)
    return config.load(tmp_path / "config.toml", profile=profile)


# ------------------------------------------------------------------ profiles
def test_profiles_layer_settings_and_get_their_own_data(tmp_path):
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "acme.toml").write_text(
        '[schedule]\npoll_interval_minutes = 15\n[posting]\nlanguage = "Portuguese"\n'
    )
    base = load(tmp_path)
    acme = load(tmp_path, profile="acme")
    assert acme.profile == "acme" and acme.schedule.poll_interval_minutes == 15
    assert acme.posting.language == "Portuguese"
    assert acme.data_dir == base.data_dir / "acme"  # separate DB, logs, worktrees


def test_missing_profile_is_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match="profile 'nope' not found"):
        load(tmp_path, profile="nope")


def test_profile_from_environment(tmp_path, monkeypatch):
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "team-b.toml").write_text("")
    monkeypatch.setenv("REVIEWER_BOT_PROFILE", "team-b")
    assert load(tmp_path).profile == "team-b"


# ------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "text, msg",
    [
        ('[posting]\ntone = "angry"\n', "tone"),
        ('[schedule]\norder = "random"\n', "order"),
        ('[notify]\nwebhook_url_env = "https://hooks.slack.com/x"\n', "NAME of an environment variable"),
        ('[notify]\nevents = ["everything"]\n', "notify.events"),
        ('[ui]\ntheme = "neon"\n', "ui.theme"),
    ],
)
def test_team_settings_are_validated(tmp_path, text, msg):
    with pytest.raises(ConfigError, match=msg):
        load(tmp_path, text)


# ----------------------------------------------------------------- voice
def test_voice_sets_language_and_tone():
    assert voice(PostingConfig()) == ""
    v = voice(PostingConfig(language="Portuguese", tone="friendly"))
    assert "in Portuguese" in v and "encouraging" in v
    assert "terse" in voice(PostingConfig(tone="concise"))


# ---------------------------------------------------------- notifications
class _Hook(BaseHTTPRequestHandler):
    got: list = []

    def do_POST(self):
        _Hook.got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def hook_url():
    server = HTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Hook.got = []
    yield f"http://127.0.0.1:{server.server_address[1]}/hook"
    server.shutdown()


def test_webhook_url_comes_from_the_environment_only(tmp_path, monkeypatch, hook_url):
    cfg = load(tmp_path, '[notify]\nwebhook_url_env = "MY_HOOK"\n')
    data = {
        "url": "https://github.com/a/b/pull/1",
        "repo": "a/b",
        "number": 1,
        "verdict": "REQUEST_CHANGES",
        "blocking": ["x"],
        "posted": True,
    }
    assert notify.send(cfg, "review_finished", data) is False  # variable unset: nothing sent
    monkeypatch.setenv("MY_HOOK", hook_url)
    assert notify.send(cfg, "review_finished", data) is True
    assert notify.send(cfg, "held_for_ci", data) is False  # not in [notify] events
    [msg] = _Hook.got
    assert msg["text"].startswith("❌ reviewer-bot requested changes on") and "a/b#1" in msg["text"]


def test_webhook_failures_never_raise(tmp_path, monkeypatch):
    cfg = load(tmp_path, '[notify]\nwebhook_url_env = "MY_HOOK"\n')
    monkeypatch.setenv("MY_HOOK", "http://127.0.0.1:9/unreachable")
    assert notify.send(cfg, "review_failed", {"url": "u", "error": "boom"}) is False


# ------------------------------------------------- path-scoped new agents
def test_new_agents_only_run_where_they_apply():
    cfg = config.load(use_local=False)
    names = lambda files: {s.name.split(":")[-1] for s in select_skills(cfg.skills, "a/b", files, False)}
    backend = names(["src/orders/service.ts"])
    assert {"performance", "docs-drift"} <= backend and "accessibility" not in backend
    assert "dependencies" not in backend and "api-contract" not in backend
    assert "accessibility" in names(["web/components/Button.tsx"])
    assert "dependencies" in names(["package.json"])
    assert "api-contract" in names(["src/orders/orders.controller.ts"])
    assert not {"performance", "docs-drift"} & {
        s.name.split(":")[-1] for s in select_skills(cfg.skills, "a/b", ["src/x.ts"], True)
    }

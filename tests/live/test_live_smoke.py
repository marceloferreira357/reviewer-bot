"""Opt-in checks against your real GitHub and Claude Code.

REVIEWER_BOT_LIVE=1 uv run pytest -m live
    read-only: gh login, the review-requested search, claude --version.
REVIEWER_BOT_LIVE_REVIEW=<pr url> uv run pytest -m live
    also runs one real review in DRY RUN (posts nothing, costs ~$1-2)."""

import os
import subprocess

import pytest

from reviewer_bot import compat, config
from reviewer_bot.github import GitHub

pytestmark = pytest.mark.live
LIVE = os.environ.get("REVIEWER_BOT_LIVE") == "1" or bool(os.environ.get("REVIEWER_BOT_LIVE_REVIEW"))
needs_live = pytest.mark.skipif(not LIVE, reason="set REVIEWER_BOT_LIVE=1")


@needs_live
def test_gh_is_logged_in_and_search_works():
    gh = GitHub(config.load().gh_bin)
    assert gh.login()
    prs = gh.review_requested()
    assert isinstance(prs, list)
    for p in prs:
        assert {"url", "repo", "number", "title", "author", "is_draft", "labels"} <= set(p)


@needs_live
def test_claude_code_is_installed():
    out = subprocess.run(
        [*compat.command(config.load().claude.bin), "--version"], capture_output=True, timeout=30, **compat.TEXT
    )
    assert out.returncode == 0 and out.stdout.strip()


@pytest.mark.skipif(not os.environ.get("REVIEWER_BOT_LIVE_REVIEW"), reason="set REVIEWER_BOT_LIVE_REVIEW=<pr url>")
def test_one_real_dry_run_review(tmp_path):
    from reviewer_bot import cli

    url = os.environ["REVIEWER_BOT_LIVE_REVIEW"]
    src = config.DEFAULT_CONFIG.read_text()
    cfg_path = tmp_path / "config.toml"
    # Same settings, but a throwaway data dir so your real history is untouched.
    root = config.PROJECT_ROOT.as_posix()
    cfg_path.write_text(
        src.replace('data_dir = "data"', f'data_dir = "{(tmp_path / "data").as_posix()}"').replace(
            'checkouts_root = "~/Developer"', f'checkouts_root = "{config.load().checkouts_root.as_posix()}"'
        )
        + f'\n[plugins]\npaths = ["{root}/plugins"]\n'
    )
    assert cli.main(["--config", str(cfg_path), "--dry-run", "review", url]) == 0
    from reviewer_bot.db import DB

    row = DB(tmp_path / "data" / "reviewer-bot.sqlite3").get(url)
    assert row["status"] in ("approved", "changes_requested"), row["last_error"]

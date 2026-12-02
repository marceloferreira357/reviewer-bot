from datetime import datetime
from pathlib import Path

import pytest

from reviewer_bot.bot import in_active_window, skip_reason
from reviewer_bot.config import Config, FiltersConfig, ScheduleConfig
from reviewer_bot.diffutil import changed_line_count


def cfg(**schedule):
    return Config(data_dir=Path("."), checkouts_root=Path("."), schedule=ScheduleConfig(**schedule))


def pr(**kw):
    base = {"url": "u", "repo": "acme/app", "author": "dev", "is_draft": False, "labels": []}
    return {**base, **kw}


@pytest.mark.parametrize(
    "override, reason",
    [
        ({"author": "me"}, "your own PR"),
        ({"is_draft": True}, "draft"),
        ({"author": "dependabot[bot]"}, "authors_skip"),
        ({"labels": ["Do-Not-Review"]}, "label"),
        ({}, None),
    ],
)
def test_skip_reason(override, reason):
    got = skip_reason(cfg(), "me", pr(**override))
    assert (got is None) if reason is None else (reason in got)


def test_repo_allow_and_deny():
    c = cfg()
    c.filters = FiltersConfig(repos_allow=["shop"])
    assert "repos_allow" in skip_reason(c, "me", pr())
    assert skip_reason(c, "me", pr(repo="acme/shop")) is None
    c.filters = FiltersConfig(repos_deny=["acme/app"])
    assert "repos_deny" in skip_reason(c, "me", pr())


def test_active_window_hours_days_and_overnight():
    mon_10 = datetime(2026, 11, 30, 10, 0)  # a Monday
    sat_10 = datetime(2026, 12, 5, 10, 0)
    assert in_active_window(cfg(), mon_10)
    assert in_active_window(cfg(active_hours="09:00-18:00"), mon_10)
    assert not in_active_window(cfg(active_hours="11:00-18:00"), mon_10)
    assert not in_active_window(cfg(active_days=["mon", "tue", "wed", "thu", "fri"]), sat_10)
    assert in_active_window(cfg(active_hours="22:00-06:00"), datetime(2026, 11, 30, 23, 30))
    assert in_active_window(cfg(active_hours="22:00-06:00"), datetime(2026, 11, 30, 5, 59))
    assert not in_active_window(cfg(active_hours="22:00-06:00"), mon_10)


def test_changed_line_count_ignores_headers():
    diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n-old\n+new\n ctx\n"
    assert changed_line_count(diff) == 2


def test_deleted_files_count_as_one_line_each():
    diff = (
        "diff --git a/old.spec.ts b/old.spec.ts\ndeleted file mode 100644\nindex 1..0\n"
        "--- a/old.spec.ts\n+++ /dev/null\n"
        "@@ -1,3 +0,0 @@\n-a\n-b\n-c\n"
        "diff --git a/x.ts b/x.ts\n--- a/x.ts\n+++ b/x.ts\n@@ -1,2 +1,2 @@\n-old\n+new\n ctx\n"
    )
    assert changed_line_count(diff) == 1 + 2

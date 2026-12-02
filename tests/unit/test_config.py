import pytest

from reviewer_bot import config
from reviewer_bot.config import ConfigError


def load(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text)
    return config.load(p)


def test_project_config_is_valid():
    cfg = config.load()
    assert cfg.schedule.poll_interval_minutes == 45
    assert next(s.name for s in cfg.skills) == "code-review"
    assert cfg.claude.max_budget_usd == cfg.budget.max_usd_per_review


def test_empty_file_gives_safe_defaults(tmp_path):
    cfg = load(tmp_path, "")
    assert cfg.schedule.max_parallel_reviews == 1
    assert cfg.tests.workers == 2 and cfg.tests.enabled
    assert cfg.posting.approve_event == "APPROVE"
    assert [s.name for s in cfg.skills] == ["code-review"]
    assert cfg.data_dir == (tmp_path / "data").resolve() and cfg.data_dir.exists()


@pytest.mark.parametrize(
    "text, message",
    [
        ("[schedule]\nmax_parallel_reviews = 0\n", "max_parallel_reviews"),
        ("[schedule]\nmax_parallel_reviews = 9\n", "max_parallel_reviews"),
        ('[schedule]\nactive_hours = "9-5"\n', "active_hours"),
        ('[schedule]\nactive_days = ["monday"]\n', "active_days"),
        ("[tests]\nworkers = 0\n", "tests.workers"),
        ('[posting]\napprove_event = "MERGE"\n', "approve_event"),
        ('[posting]\nmin_comment_severity = "all"\n', "min_comment_severity"),
        ('[claude]\nfirst_review_effort = "extreme"\n', "efforts"),
        ("[budget]\nmax_attempts = 0\n", "max_attempts"),
        ("[schedule]\npoll_minutes = 5\n", "unknown key"),
        ("pol_interval = 5\n", "unknown top-level"),
        ('[[skills]]\nname = "x"\n', "required"),
        ('[[skills]]\nname = "code-review"\nrequired = true\nargs = "{nope}"\n', "placeholder"),
        ('[[skills]]\nname = "a"\nrequired = true\n[[skills]]\nname = "a"\n', "duplicate"),
        ("[tests\n", "config.toml"),
    ],
)
def test_bad_values_fail_loudly(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load(tmp_path, text)


def test_relative_paths_resolve_against_the_config_file(tmp_path):
    cfg = load(tmp_path, 'data_dir = "d"\nplugin_dirs = ["plug"]\n')
    assert cfg.data_dir == (tmp_path / "d").resolve()
    assert cfg.plugin_dirs == [(tmp_path / "plug").resolve()]


def test_repo_lookup_by_name_or_full_name(tmp_path):
    cfg = load(tmp_path, '[repos.shop]\ninstructions = "  x  "\n')
    assert cfg.repo("acme/shop").instructions == "x"
    assert cfg.repo("acme/other").instructions == ""


@pytest.mark.parametrize(
    "text, message",
    [
        ("[filters]\nsources = []\n", "filters.sources"),
        ('[filters]\nsources = ["everyone"]\n', "filters.sources"),
        ('[tests]\nkinds = ["fuzz"]\n', "tests.kinds"),
        ('[repos.x]\ntest_commands.fuzz = "y"\n', "test_commands"),
        ('[repos.x]\ntest_rules = [{paths = ["a"]}]\n', "test_rules"),
    ],
)
def test_test_and_source_settings_are_validated(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load(tmp_path, text)


def test_team_config_defaults():
    cfg = config.load(use_local=False)
    assert cfg.filters.sources == ["direct", "assigned"]
    assert cfg.repos == {}  # company repo settings belong in a private plugin


def test_reviews_are_never_capped_by_default(tmp_path):
    from reviewer_bot.claude_runner import build_command

    cfg = load(tmp_path, "")
    assert cfg.budget.max_usd_per_review == 0 and cfg.budget.max_usd_per_large_review == 0
    assert "--max-budget-usd" not in build_command(cfg.claude, "p")
    capped = load(tmp_path, "[budget]\nmax_usd_per_review = 7\n")
    cmd = build_command(capped.claude, "p")
    assert float(cmd[cmd.index("--max-budget-usd") + 1]) == 7

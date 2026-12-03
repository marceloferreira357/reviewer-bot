"""Typed, validated configuration.

Two layers, both TOML, in the repo root:
  config.toml        team defaults, committed (skills, repo notes, budgets)
  config.local.toml  your overrides, gitignored (clone path, model, dry run…)
Tables merge key by key; a value in the local file wins. `reviewer-bot init`
writes a starter local file.

Sections: [schedule] [filters] [tests] [posting] [budget] [claude] [ui]
[repos.<name>] and [[skills]]. Every key is optional; omitted keys take the
defaults below. Unknown keys and out-of-range values fail loudly at startup."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]  # repo root (src layout)
DEFAULT_CONFIG = PROJECT_ROOT / "config.toml"
LOCAL_NAME = "config.local.toml"

EFFORTS = ("low", "medium", "high", "xhigh", "max")
SEVERITY_RANK = {"nit": 0, "pre_existing": 0, "important": 1}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


THEME_NAMES = ("claude", "claude-light", "midnight", "paper", "high-contrast", "custom")


class ConfigError(ValueError):
    pass


@dataclass
class ScheduleConfig:
    poll_interval_minutes: float = 45
    # "HH:MM-HH:MM" local time; checks outside it are skipped. "" = always.
    active_hours: str = ""
    # e.g. ["mon","tue","wed","thu","fri"]. Empty = every day.
    active_days: list[str] = field(default_factory=list)
    # Reviews started per check; the rest wait for the next check.
    max_reviews_per_cycle: int = 3
    # Reviews running at the same time (each is one Claude session + tests).
    max_parallel_reviews: int = 1
    # Which PRs are reviewed first when more are waiting than fit in a check:
    # "oldest" (fair: first come, first served) or "newest".
    # Which queued PRs go first: "risk" (riskiest first, see insights.py),
    # "oldest" or "newest".
    order: str = "risk"
    # How long `z` (snooze) hides a PR from automatic reviews.
    snooze_hours: float = 24


SOURCES = ("direct", "assigned", "team")

DEFAULT_IGNORE = [
    "**/package-lock.json",
    "**/yarn.lock",
    "**/pnpm-lock.yaml",
    "**/uv.lock",
    "**/poetry.lock",
    "**/Cargo.lock",
    "**/go.sum",
    "**/composer.lock",
    "**/Gemfile.lock",
    "**/__snapshots__/**",
    "**/*.snap",
    "**/dist/**",
    "**/build/**",
    "**/vendor/**",
    "**/*.min.js",
    "**/*.min.css",
    "**/*.map",
    "**/*.generated.*",
    "**/generated/**",
    "**/__generated__/**",
]


@dataclass
class FiltersConfig:
    # Which PRs are yours to review: "direct" (review requested from you by
    # name), "assigned" (you're an assignee), "team" (requested from a team
    # you're in). Team requests are off by default: they're everyone's.
    sources: list[str] = field(default_factory=lambda: ["direct", "assigned"])
    skip_drafts: bool = True
    # Only these repos (name or owner/name). Empty = all.
    repos_allow: list[str] = field(default_factory=list)
    repos_deny: list[str] = field(default_factory=list)
    authors_skip: list[str] = field(default_factory=lambda: ["dependabot[bot]", "renovate[bot]"])
    # A PR carrying any of these labels is left for a human.
    labels_skip: list[str] = field(default_factory=lambda: ["wip", "do-not-review", "no-bot-review"])
    # Lines to review (generated files and whole-file deletions excluded) above
    # which the bot leaves the PR for a human. 0 = no limit. `R` always reviews.
    max_changed_lines: int = 20000
    # Generated or vendored files: not counted, not planned for tests, and
    # excluded from the diff the skills read (the big saver on large PRs).
    ignore_paths: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE))
    re_review_after_approval: bool = True


@dataclass
class TestsConfig:
    __test__ = False  # not a pytest test class
    # Where test results come from:
    #   "local" run the planned suites on this machine (the run-tests agent)
    #   "ci"    use the PR's own CI checks; nothing runs locally (battery-friendly)
    #   "off"   no tests at all
    mode: str = "local"
    # CI checks that aren't tests (review bots, merge queues…), as globs.
    ci_ignore: list[str] = field(default_factory=list)
    # In "ci" mode, how long a finished review waits for running CI before
    # it's posted anyway (with the CI result marked as not finished).
    ci_wait_minutes: float = 60
    # In "local" mode, a repo that isn't set up on this machine (no clone with
    # installed dependencies) uses its PR's CI results instead of reporting
    # every test as not run.
    fallback_to_ci: bool = True
    # Deprecated alias: enabled = false is the same as mode = "off".
    enabled: bool = True
    # Kinds the bot may run. Which of them a PR actually gets is planned per PR
    # (testplan.py) from its changed files; on re-reviews, from the delta only.
    kinds: list[str] = field(default_factory=lambda: ["unit", "integration", "e2e", "smoke", "regression"])
    # Spec files per kind, most relevant first.
    max_spec_files_per_kind: int = 5
    # Test output Claude reads per command (failures + summary). Full logs are
    # the biggest token cost in a review.
    output_tail_lines: int = 60
    # Worker processes a test command may use (jest/vitest --maxWorkers, pytest -n).
    workers: int = 2
    # Wall-clock budget for all test runs in one review.
    timeout_minutes: float = 15
    # Request changes when tests could not run at all.
    block_on_not_run: bool = False
    # A spec seen failing on the base branch this many times is known flaky:
    # a failure there never blocks, and the test runner doesn't re-check it.
    flaky_after: int = 2


@dataclass
class PostingConfig:
    dry_run: bool = False
    # APPROVE, or COMMENT to leave the final approval to you.
    approve_event: str = "APPROVE"
    # REQUEST_CHANGES, or COMMENT for a softer bot.
    request_changes_event: str = "REQUEST_CHANGES"
    inline_comments: bool = True
    # "nit" posts everything; "important" posts only blockers.
    min_comment_severity: str = "nit"
    signature: str = "_Automated review by reviewer-bot (Claude Code)._"
    # Language the review is written in, e.g. "Portuguese". "" = English.
    language: str = ""
    # "neutral", "friendly" or "concise": how the summaries and comments sound.
    tone: str = "neutral"
    # Over this many changed lines, suggest how the PR could be split. 0 = never.
    split_suggestion_lines: int = 1500
    # Warn when another open PR the bot tracks changes the same lines.
    conflict_warnings: bool = True
    # Hide what was reviewed (commit, diff fingerprint, findings) in each posted
    # review, so a fresh machine or a cloud routine knows where it left off.
    embed_state: bool = True


@dataclass
class BudgetConfig:
    # Cap per Claude session (claude --max-budget-usd). 0 = unlimited (∞).
    max_usd_per_review: float = 0.0
    # A PR with more lines to review than this is "large": it gets the larger
    # budget and timeout below, so a big review isn't cut off half-way.
    large_pr_lines: int = 3000
    max_usd_per_large_review: float = 0.0
    large_pr_timeout_minutes: float = 120
    # No new reviews start once today's spend reaches this. 0 = unlimited (∞).
    max_usd_per_day: float = 0.0
    # Same, for this calendar month. 0 = unlimited (∞).
    max_usd_per_month: float = 0.0
    # Errors in a row before a PR is parked as `failed`.
    max_attempts: int = 3


@dataclass
class ClaudeConfig:
    bin: str = "claude"
    model: str = ""
    fallback_model: str = ""
    first_review_effort: str = "high"
    re_review_effort: str = "medium"
    # First-review effort per PR size tier (small, medium, large, x-large), for
    # the tiers that should differ from first_review_effort. code-review's effort
    # is most of a big PR's cost.
    # Default: x-large PRs (3,000+ lines) at medium. Measured on a 3,169-line
    # PR: code-review $2.05 → $1.41, same main blocker found.
    first_review_effort_by_tier: dict[str, str] = field(default_factory=lambda: {"x-large": "medium"})
    timeout_minutes: float = 60
    strict_mcp: bool = True
    permission_mode: str = "auto"
    # Settings Claude loads for a review. Leaving out "user" keeps your personal
    # hooks, plugins and settings out of every agent's context.
    setting_sources: str = "project,local"
    # Keep Claude's auto-memory (your personal notes) out of review sessions.
    disable_auto_memory: bool = True
    # Agents Python runs itself (specialists, security, tests, verifier,
    # follow-up…) start without project settings and with only these tools:
    # each session's fixed context drops from ~45k tokens to ~7k (a repo's
    # CLAUDE.md alone can be 20k+). They read CLAUDE.md when they need it.
    # code-review (through the launcher) still loads project settings.
    lean_agents: bool = True
    agent_tools: list[str] = field(default_factory=lambda: ["Read", "Grep", "Glob", "Bash"])
    # Who runs the agents. "python": each agent is its own session, started and
    # merged by Python (cheapest). "claude": one orchestrator session does it.
    orchestrator: str = "python"
    # Important findings from agents not listed here are checked by a verifier
    # session before they can block a PR. Empty model = `model`.
    trusted_agents: list[str] = field(default_factory=lambda: ["code-review"])
    verify_model: str = "sonnet"
    verify_effort: str = "medium"
    # A high-risk PR (migrations, auth, money…) gets at least this effort, even
    # when its size tier says less. "" = no bump.
    high_risk_effort: str = "high"
    # Re-reviews: the session that checks which previous findings were fixed.
    followup_model: str = "sonnet"
    # Filled from [budget] at load time.
    max_budget_usd: float = 0.0


@dataclass
class LearningConfig:
    """The bot learns which of its findings authors act on (learning.py)."""

    enabled: bool = True
    # Decided findings an agent or lens needs before its score is trusted.
    min_samples: int = 15
    # Non-blocking findings from an agent or lens acted on less often than this
    # are posted collapsed, not as inline comments. 0 = never.
    demote_below: float = 0.2
    # Opt-in: stop running an agent (or a `specialists` lens) acted on less
    # often than this. Required agents always run. 0 = never.
    skip_below: float = 0.0
    # Team memory: when someone answers a finding "by design" or "won't fix",
    # remember it for that repo and area, tell the agents, and drop non-blocking
    # findings that repeat it.
    team_memory: bool = True


STRICTNESS = ("strict", "balanced", "lenient")


@dataclass
class VerdictConfig:
    # Finding severities that make the bot request changes.
    blocking_severities: list[str] = field(default_factory=lambda: ["important"])
    # A test suite the PR broke requests changes.
    block_on_test_failures: bool = True
    # How high the bar to block a PR is:
    # - strict: every important finding blocks (the bot's original behaviour);
    # - balanced: only problems likely to hit real users block. Real but rare
    #   edge cases and hardening become "should fix" comments that don't block;
    #   a re-review doesn't add new blockers on code the author didn't touch since;
    #   and a finding the author answered ("by design") or resolved stops blocking;
    # - lenient: like balanced, but only security holes, data loss, money errors
    #   and a broken main flow block.
    strictness: str = "balanced"


@dataclass
class PromptConfig:
    # Added to every review's orchestrator prompt: team-wide review guidance.
    extra_instructions: str = ""


@dataclass
class NotifyConfig:
    # Name of the ENVIRONMENT VARIABLE holding a webhook URL (Slack, Teams,
    # Discord, or anything accepting JSON). The URL itself is a secret: it never
    # goes in a config file. "" = off.
    webhook_url_env: str = ""
    # "slack" sends {"text": …} (also understood by Teams/Discord/Mattermost
    # incoming webhooks); "json" sends the full event.
    format: str = "slack"
    # Which events to send: review_finished, review_failed, held_for_ci.
    events: list[str] = field(default_factory=lambda: ["review_finished", "review_failed"])


@dataclass
class PluginsConfig:
    # Folders scanned for reviewer-bot plugins. [] = plugins/ in this repo and
    # ~/.config/reviewer-bot/plugins.
    paths: list[str] = field(default_factory=list)
    # Plugin names to skip even if found.
    disabled: list[str] = field(default_factory=list)


@dataclass
class UIConfig:
    animate_splash: bool = True
    desktop_notifications: bool = True
    # Show each step inside a skill's subagent, not just the skill starts.
    show_subagent_steps: bool = True
    # Turn off celebrations, flashes, typewriter and count-ups (spinners stay).
    reduced_motion: bool = False
    # "claude", "claude-light", or "custom" (built from `colors`).
    theme: str = "claude"
    # Custom theme colours: primary, secondary, accent, foreground, background,
    # surface, panel, success, warning, error. Unset keys fall back to Claude's.
    colors: dict[str, str] = field(default_factory=dict)


@dataclass
class SkillConfig:
    """One review skill the session calls through the Skill tool.

    `args` may use {target} (the diff to review: a local git range, so there's
    no GitHub size limit and generated files are excluded), {url}, {effort},
    {base_ref}, {number}. `paths` are globs over
    the PR's changed files and `repos` are repo names; empty means "always".
    Python filters these before Claude starts, so a skill that doesn't apply
    costs nothing."""

    name: str
    args: str = "{url}"
    paths: list[str] = field(default_factory=list)
    repos: list[str] = field(default_factory=list)
    on_re_review: bool = True
    required: bool = False
    enabled: bool = True
    # Only when the PR has a test plan (the run-tests agent); args may use {plan_file}.
    # Any skill's args may use {context_file}: callers and specs Python found (reviewcontext.py).
    only_with_test_plan: bool = False
    # Skip on PRs with fewer changed lines (generated files excluded). Each agent
    # costs its own context, so narrow specialists wait for PRs big enough to need them.
    min_changed_lines: int = 0
    # Skip on PRs with more changed lines than this (0 = no limit), for an agent
    # that stands in for several on small PRs.
    max_changed_lines: int = 0


DEFAULT_SKILLS = [SkillConfig(name="code-review", args="{effort} {target}", required=True)]


@dataclass
class RepoConfig:
    instructions: str = ""
    # Override the clone location for this repo (default <checkouts_root>/<name>).
    checkout: str = ""
    link_node_modules: bool = True
    # How to run one spec of each kind here, e.g. {unit = "npx jest {spec}"}.
    # Claude uses these verbatim instead of discovering the setup (saves turns).
    test_commands: dict[str, str] = field(default_factory=dict)
    # Extra planning rules: [{paths = [globs], kinds = [...], reason = "..."}].
    test_rules: list[dict] = field(default_factory=list)


@dataclass
class Config:
    data_dir: Path
    checkouts_root: Path
    gh_bin: str = "gh"
    # Use only GitHub's REST API (no GraphQL, no `gh pr`): needed behind a cloud
    # routine's GitHub proxy. Also switches on by itself when GraphQL is refused.
    gh_rest_only: bool = False
    plugin_dirs: list[Path] = field(default_factory=list)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    filters: FiltersConfig = field(default_factory=FiltersConfig)
    tests: TestsConfig = field(default_factory=TestsConfig)
    posting: PostingConfig = field(default_factory=PostingConfig)
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    claude: ClaudeConfig = field(default_factory=ClaudeConfig)
    ui: UIConfig = field(default_factory=UIConfig)
    verdict: VerdictConfig = field(default_factory=VerdictConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    learning: LearningConfig = field(default_factory=LearningConfig)
    # Set by load(): the profile in use ("" = default).
    profile: str = ""
    prompt: PromptConfig = field(default_factory=PromptConfig)
    plugins_cfg: PluginsConfig = field(default_factory=PluginsConfig)
    # Remap keys: action name -> key, e.g. {check_now = "c", help = "f1"}.
    keys: dict[str, str] = field(default_factory=dict)
    repos: dict[str, RepoConfig] = field(default_factory=dict)
    # Filled by load(): loaded reviewer-bot plugins and their hook bus.
    plugins: list = field(default_factory=list)
    hooks: object = None
    skills: list[SkillConfig] = field(default_factory=lambda: list(DEFAULT_SKILLS))

    @property
    def dry_run(self) -> bool:
        return self.posting.dry_run

    @property
    def db_path(self) -> Path:
        return self.data_dir / "reviewer-bot.sqlite3"

    @property
    def worktrees_dir(self) -> Path:
        return self.data_dir / "worktrees"

    @property
    def clones_dir(self) -> Path:
        return self.data_dir / "repos"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "reviewer-bot.log"

    @property
    def lock_path(self) -> Path:
        return self.data_dir / "cycle.lock"

    def repo(self, full_name: str) -> RepoConfig:
        name = full_name.split("/")[-1]
        return self.repos.get(full_name) or self.repos.get(name) or RepoConfig()


def _build(cls, raw: dict, where: str):
    if not isinstance(raw, dict):
        raise ConfigError(f"[{where}] must be a table")
    known = {f.name for f in fields(cls)}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"unknown key(s) in [{where}]: {', '.join(unknown)}")
    clean = {k: v.strip() if isinstance(v, str) else v for k, v in raw.items()}
    try:
        return cls(**clean)
    except TypeError as e:
        raise ConfigError(f"[{where}]: {e}") from e


def _path(value: str, base: Path) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


HOURS = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")


def validate(cfg: Config) -> None:
    def need(ok: bool, msg: str) -> None:
        if not ok:
            raise ConfigError(msg)

    s, b, t, p, c = cfg.schedule, cfg.budget, cfg.tests, cfg.posting, cfg.claude
    need(s.poll_interval_minutes >= 1, "schedule.poll_interval_minutes must be >= 1")
    need(1 <= s.max_parallel_reviews <= 8, "schedule.max_parallel_reviews must be 1..8")
    need(s.max_reviews_per_cycle >= 1, "schedule.max_reviews_per_cycle must be >= 1")
    need(not s.active_hours or bool(HOURS.match(s.active_hours)), 'schedule.active_hours must look like "08:30-19:00"')
    need(all(d in DAYS for d in s.active_days), f"schedule.active_days must be from {DAYS}")
    need(cfg.filters.max_changed_lines >= 0, "filters.max_changed_lines must be >= 0")
    need(
        bool(cfg.filters.sources) and all(x in SOURCES for x in cfg.filters.sources),
        f"filters.sources must be a non-empty subset of {SOURCES}",
    )
    from .testplan import KINDS

    need(all(k in KINDS for k in t.kinds), f"tests.kinds must be from {KINDS}")
    need(t.max_spec_files_per_kind >= 1, "tests.max_spec_files_per_kind must be >= 1")
    need(t.mode in ("local", "ci", "off"), 'tests.mode must be "local", "ci" or "off"')
    need(t.ci_wait_minutes >= 0, "tests.ci_wait_minutes must be >= 0")
    need(t.output_tail_lines >= 10, "tests.output_tail_lines must be >= 10")
    for name, rc in cfg.repos.items():
        need(all(k in KINDS for k in rc.test_commands), f"repos.{name}.test_commands keys must be from {KINDS}")
        for rule in rc.test_rules:
            need(
                isinstance(rule, dict)
                and rule.get("paths")
                and rule.get("kinds")
                and all(k in KINDS for k in rule["kinds"]),
                f"repos.{name}.test_rules entries need paths and kinds from {KINDS}",
            )
    need(1 <= t.workers <= 16, "tests.workers must be 1..16")
    need(t.timeout_minutes > 0, "tests.timeout_minutes must be > 0")
    need(p.approve_event in ("APPROVE", "COMMENT"), "posting.approve_event must be APPROVE or COMMENT")
    need(
        p.request_changes_event in ("REQUEST_CHANGES", "COMMENT"),
        "posting.request_changes_event must be REQUEST_CHANGES or COMMENT",
    )
    need(p.min_comment_severity in ("nit", "important"), "posting.min_comment_severity must be nit or important")
    need(b.max_usd_per_review >= 0 and b.max_usd_per_day >= 0, "budget values must be >= 0")
    need(b.max_attempts >= 1, "budget.max_attempts must be >= 1")
    need(
        b.large_pr_lines >= 1 and b.max_usd_per_large_review >= 0 and b.large_pr_timeout_minutes > 0,
        "budget.large_pr_* values must be positive",
    )
    need(c.first_review_effort in EFFORTS and c.re_review_effort in EFFORTS, f"claude efforts must be one of {EFFORTS}")
    need(c.orchestrator in ("python", "claude"), 'claude.orchestrator must be "python" or "claude"')
    need(
        all(
            t in ("small", "medium", "large", "x-large") and e in EFFORTS
            for t, e in c.first_review_effort_by_tier.items()
        ),
        f"claude.first_review_effort_by_tier: tiers are small · medium · large · x-large, efforts one of {EFFORTS}",
    )
    need(not c.verify_effort or c.verify_effort in EFFORTS, f"claude.verify_effort must be one of {EFFORTS}")
    need(c.timeout_minutes > 0, "claude.timeout_minutes must be > 0")
    need(
        all(x in ("important", "pre_existing", "nit") for x in cfg.verdict.blocking_severities),
        "verdict.blocking_severities must be from important, pre_existing, nit",
    )
    need(
        cfg.verdict.strictness in STRICTNESS,
        f"verdict.strictness must be one of {', '.join(STRICTNESS)}",
    )
    need(cfg.ui.theme in THEME_NAMES, f"ui.theme must be one of {THEME_NAMES}")
    need(s.order in ("risk", "oldest", "newest"), 'schedule.order must be "risk", "oldest" or "newest"')
    need(s.snooze_hours > 0, "schedule.snooze_hours must be > 0")
    need(p.tone in ("neutral", "friendly", "concise"), 'posting.tone must be "neutral", "friendly" or "concise"')
    n = cfg.notify
    need(n.format in ("slack", "json"), 'notify.format must be "slack" or "json"')
    need(
        all(e in ("review_finished", "review_failed", "held_for_ci") for e in n.events),
        "notify.events must be from review_finished, review_failed, held_for_ci",
    )
    need(
        not n.webhook_url_env.startswith(("http://", "https://")),
        "notify.webhook_url_env is the NAME of an environment variable, not the URL (keep secrets out of config)",
    )
    color_keys = {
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
    }
    need(set(cfg.ui.colors) <= color_keys, f"ui.colors keys must be from {sorted(color_keys)}")
    need(any(sk.required and sk.enabled for sk in cfg.skills), "at least one enabled [[skills]] entry must be required")
    names = [sk.name for sk in cfg.skills]
    need(len(names) == len(set(names)), "duplicate [[skills]] names")
    for sk in cfg.skills:
        try:
            sk.args.format(url="u", effort="e", base_ref="b", number=1, target="t", plan_file="p", context_file="c")
        except (KeyError, IndexError) as e:
            raise ConfigError(f"skill {sk.name}: unknown placeholder {e} in args") from e


def merge(base: dict, over: dict) -> dict:
    """Deep-merge TOML tables; anything that isn't a table is replaced."""
    out = dict(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e


def local_path(path: Path | None = None) -> Path:
    return (Path(path) if path else DEFAULT_CONFIG).with_name(LOCAL_NAME)


def profile_path(path: Path | None, profile: str) -> Path:
    return (Path(path) if path else DEFAULT_CONFIG).parent / "profiles" / f"{profile}.toml"


def load(path: Path | None = None, use_local: bool = True, profile: str = "") -> Config:
    """team config.toml < plugins < profiles/<profile>.toml < config.local.toml.

    A profile is one team's or company's settings in a file (repos, agents,
    verdict rules…) with its own data folder, so one install can serve several."""
    import os

    from . import plugins as plugins_mod

    path = Path(path) if path else DEFAULT_CONFIG
    profile = profile or os.environ.get("REVIEWER_BOT_PROFILE", "")
    team = _read(path)
    if profile:
        pfile = profile_path(path, profile)
        if not pfile.exists():
            raise ConfigError(f"profile {profile!r} not found: create {pfile}")
        team = merge(team, _read(pfile))
        team["data_dir"] = str(Path(team.get("data_dir", "data")) / profile)
    local = _read(local_path(path)) if use_local else {}
    base = path.parent

    # Plugins: found before the config is built, because they add to it.
    pcfg = merge(team.get("plugins", {}), local.get("plugins", {}))
    paths = [_path(p, base) for p in pcfg.get("paths", [])] or plugins_mod.default_paths(base)
    found = plugins_mod.discover(paths)
    disabled = set(pcfg.get("disabled", []))
    raw = dict(team)
    if "skills" not in raw and "skills" not in local:
        # Plugins add agents on top of the built-in default, not instead of it.
        raw["skills"] = [{"name": s.name, "args": s.args, "required": s.required} for s in DEFAULT_SKILLS]
    extra_plugin_dirs: list[Path] = []
    for plugin in found:
        if plugin.name in disabled:
            plugin.enabled = False
        if not plugin.enabled:
            continue
        raw = plugins_mod.merge_config(raw, plugin.config)
        if plugin.claude_plugin:
            extra_plugin_dirs.append(plugin.path)
    raw = merge(raw, local)

    sections = {
        "schedule": ScheduleConfig,
        "filters": FiltersConfig,
        "tests": TestsConfig,
        "posting": PostingConfig,
        "budget": BudgetConfig,
        "claude": ClaudeConfig,
        "ui": UIConfig,
        "verdict": VerdictConfig,
        "prompt": PromptConfig,
        "notify": NotifyConfig,
        "learning": LearningConfig,
    }
    built = {name: _build(cls, raw.pop(name, {}), name) for name, cls in sections.items()}
    built["claude"].max_budget_usd = built["budget"].max_usd_per_review
    if not built["tests"].enabled:  # the old switch still works
        built["tests"].mode = "off"
    repos = {n: _build(RepoConfig, body, f"repos.{n}") for n, body in raw.pop("repos", {}).items()}
    for rc in repos.values():
        rc.test_commands = {k: v.strip() for k, v in rc.test_commands.items()}
    skills = [_build(SkillConfig, s, "skills") for s in raw.pop("skills", [])] or list(DEFAULT_SKILLS)
    plugin_dirs = [_path(d, base) for d in raw.pop("plugin_dirs", [])] + extra_plugin_dirs
    plugins_cfg = _build(PluginsConfig, raw.pop("plugins", {}), "plugins")
    keys = raw.pop("keys", {})
    if not isinstance(keys, dict) or not all(isinstance(v, str) for v in keys.values()):
        raise ConfigError('[keys] maps action names to keys, e.g. check_now = "c"')
    top = {"data_dir", "checkouts_root", "gh_bin", "gh_rest_only"}
    unknown = sorted(set(raw) - top)
    if unknown:
        raise ConfigError(f"unknown top-level key(s): {', '.join(unknown)}")
    cfg = Config(
        data_dir=_path(raw.get("data_dir", "data"), base),
        checkouts_root=_path(raw.get("checkouts_root", "~/Developer"), base),
        gh_bin=raw.get("gh_bin", "gh"),
        gh_rest_only=bool(raw.get("gh_rest_only", False)),
        plugin_dirs=plugin_dirs,
        repos=repos,
        skills=skills,
        plugins_cfg=plugins_cfg,
        keys=keys,
        **built,
    )
    cfg.profile = profile
    validate(cfg)
    for plugin in found:
        plugins_mod.load_hooks(plugin)
    cfg.plugins = found
    cfg.hooks = plugins_mod.Hooks(found)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg

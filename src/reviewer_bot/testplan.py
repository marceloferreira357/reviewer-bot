"""Decides, per PR and for free (no Claude), which kinds of tests the review
must run, and why. Claude then picks the concrete spec files inside that plan.

Kinds: unit · integration · e2e · smoke · regression.

Built-in rules read the changed paths; [[repos.<name>.test_rules]] in config
add repo-specific ones. A docs-only PR gets no tests at all."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

KINDS = ("unit", "integration", "e2e", "smoke", "regression")

CODE_EXT = (
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".py",
    ".go",
    ".rb",
    ".java",
    ".kt",
    ".php",
    ".cs",
    ".rs",
    ".sql",
    ".graphql",
    ".gql",
    ".vue",
    ".svelte",
)
DOC_EXT = (".md", ".mdx", ".txt", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico")

# (kind, reason, globs). First the patterns that say what *kind* of change it is.
RULES: list[tuple[str, str, list[str]]] = [
    (
        "integration",
        "data access changed (migrations, SQL, ORM, repositories)",
        [
            "**/migrations/**",
            "**/*.sql",
            "**/prisma/**",
            "**/*repository*",
            "**/*.entity.*",
            "**/models/**",
            "**/*query*",
            "**/*dao*",
            "**/database/**",
            "**/db/**",
        ],
    ),
    (
        "integration",
        "service boundaries changed (queues, events, external clients)",
        ["**/*consumer*", "**/*producer*", "**/*queue*", "**/*event*", "**/*client*", "**/*webhook*", "**/*gateway*"],
    ),
    (
        "e2e",
        "an API surface changed (routes, controllers, resolvers)",
        [
            "**/*controller*",
            "**/*resolver*",
            "**/routes/**",
            "**/*router*",
            "**/*.graphql",
            "**/*.gql",
            "**/handlers/**",
        ],
    ),
    (
        "e2e",
        "a user-facing page or flow changed",
        ["**/pages/**", "**/app/**/page.*", "**/screens/**", "**/views/**", "**/routes.*"],
    ),
    (
        "smoke",
        "app bootstrap, configuration or infrastructure changed",
        [
            "**/main.*",
            "**/app.module.*",
            "**/index.ts",
            "**/server.*",
            "**/package.json",
            "**/Dockerfile*",
            "**/docker-compose*",
            "**/sst.config*",
            "**/serverless*",
            "**/webpack*",
            "**/vite.config*",
            "**/next.config*",
            "**/tsconfig*.json",
            "**/*.env*",
            "**/config/**",
            "**/.circleci/**",
            "**/.github/**",
        ],
    ),
]

TEST_FILE = [
    "**/*.spec.*",
    "**/*.test.*",
    "**/test/**",
    "**/tests/**",
    "**/__tests__/**",
    "**/*_test.*",
    "**/test_*.py",
    "**/e2e/**",
    "**/*-e2e/**",
    "**/*.e2e-spec.*",
]


def matches(path: str, pattern: str) -> bool:
    return fnmatch.fnmatch(path, pattern) or (pattern.startswith("**/") and fnmatch.fnmatch(path, pattern[3:]))


def _any(path: str, patterns: list[str]) -> bool:
    return any(matches(path, p) for p in patterns)


def is_test_path(path: str) -> bool:
    return _any(path, TEST_FILE)


def suite_of(path: str) -> str:
    """Which suite a changed test file belongs to."""
    p = path.lower()
    if "smoke" in p:
        return "smoke"
    if "e2e" in p or "playwright" in p or "cypress" in p:
        return "e2e"
    if "integration" in p or "/it/" in p:
        return "integration"
    return "unit"


@dataclass
class TestPlan:
    __test__ = False  # not a pytest test class
    kinds: dict[str, list[str]] = field(default_factory=dict)  # kind -> reasons
    changed_tests: dict[str, list[str]] = field(default_factory=dict)  # kind -> changed spec files
    skipped: dict[str, str] = field(default_factory=dict)  # kind -> why not, when disabled
    note: str = ""

    def add(self, kind: str, reason: str) -> None:
        reasons = self.kinds.setdefault(kind, [])
        if reason not in reasons:
            reasons.append(reason)

    @property
    def empty(self) -> bool:
        return not self.kinds


def plan_document(plan: TestPlan, tests, commands: dict[str, str], base_ref: str, target: str) -> dict:
    """What the run-tests agent reads from disk (a file keeps the plan out of
    the orchestrator's prompt)."""
    return {
        "base_ref": base_ref,
        "diff_target": target,
        "kinds": {
            kind: {
                "reasons": reasons,
                "changed_specs": plan.changed_tests.get(kind, []),
                "command": commands.get(kind, "the repo's own runner for that kind, on one spec at a time"),
            }
            for kind, reasons in plan.kinds.items()
        },
        "limits": {
            "max_spec_files_per_kind": getattr(tests, "max_spec_files_per_kind", 5),
            "workers": getattr(tests, "workers", 2),
            "output_tail_lines": getattr(tests, "output_tail_lines", 60),
            "timeout_minutes": getattr(tests, "timeout_minutes", 15),
        },
    }


def plan_tests(changed: list[str], enabled: list[str], repo_rules: list[dict] | None = None) -> TestPlan:
    plan = TestPlan()
    code = [f for f in changed if f.lower().endswith(CODE_EXT) or not f.lower().endswith(DOC_EXT)]
    if not code:
        plan.note = "docs/assets-only change: no tests to run"
        return plan

    tests = [f for f in code if _any(f, TEST_FILE)]
    source = [f for f in code if f not in tests]

    for f in tests:
        kind = suite_of(f)
        plan.changed_tests.setdefault(kind, []).append(f)
        plan.add(kind, "the PR changes these specs, so they must pass")
    if source:
        if any(f.lower().endswith(CODE_EXT) for f in source):
            plan.add("unit", "source code changed: the specs covering it")
            plan.add("regression", "existing tests of the changed code's callers must still pass")
        for kind, reason, globs in RULES:
            if any(_any(f, globs) for f in source):
                plan.add(kind, reason)
    for rule in repo_rules or []:
        if any(_any(f, rule.get("paths", [])) for f in changed):
            for kind in rule.get("kinds", []):
                plan.add(kind, rule.get("reason", "repo rule"))

    for kind in list(plan.kinds):
        if kind not in enabled:
            plan.skipped[kind] = "disabled in [tests].kinds"
            del plan.kinds[kind]
    plan.kinds = {k: plan.kinds[k] for k in KINDS if k in plan.kinds}
    return plan

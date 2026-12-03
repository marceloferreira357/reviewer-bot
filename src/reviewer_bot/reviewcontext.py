"""Facts about a PR that Python finds for free, so agents don't spend turns
searching for them: which exported names the PR changes and where they're used
outside the diff, and which existing specs cover each changed file.

Written to one Markdown file per review; the specialist agents and the test
runner read it first and only search further for what it doesn't cover. Every
step is capped and best-effort: a failure leaves a section out, never the review."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path, PurePosixPath

from . import compat
from .testplan import CODE_EXT, TEST_FILE, _any

# Names a PR defines or changes, from its +/- lines. Top-level only: methods
# and locals are too noisy to grep for by name.
_SYMBOL = [
    # TS/JS: export [default] [async] function|const|let|class|interface|type|enum Name
    re.compile(
        r"^[+-]\s*export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?(?:abstract\s+)?"
        r"(?:function\*?|const|let|var|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"
    ),
    # Python: top-level def / class
    re.compile(r"^[+-](?:async\s+def|def|class)\s+([A-Za-z_]\w*)"),
    # Go: exported funcs and types
    re.compile(r"^[+-]func\s+(?:\([^)]*\)\s*)?([A-Z]\w*)"),
    re.compile(r"^[+-]type\s+([A-Z]\w*)"),
]
# Too generic to grep usefully.
_SKIP = {"default", "index", "main", "init", "setup", "config", "handler", "test", "props", "state", "types"}

MAX_SYMBOLS = 30
MAX_SITES = 12
MAX_SPECS = 6
MAX_CHARS = 14_000
TIMEOUT = 20


def changed_symbols(diff: str) -> list[str]:
    """Exported names on added or removed lines, in diff order, de-duplicated."""
    seen: dict[str, None] = {}
    for line in diff.splitlines():
        if line.startswith(("+++", "---")):
            continue
        for rx in _SYMBOL:
            m = rx.match(line)
            if m and len(m.group(1)) >= 4 and m.group(1).lower() not in _SKIP:
                seen.setdefault(m.group(1))
                break
    return list(seen)[:MAX_SYMBOLS]


def _git(cwd: Path, *args: str) -> list[str]:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=TIMEOUT, check=False, **compat.TEXT)
    except (OSError, subprocess.SubprocessError):
        return []
    return r.stdout.splitlines() if r.returncode in (0, 1) else []


def _excludes(paths: list[str]) -> list[str]:
    return [f":(exclude,literal){p}" for p in paths]


def call_sites(cwd: Path, name: str, changed: list[str], ignore: list[str]) -> list[str]:
    """`file:line: text` for each use of `name` outside the files the PR changed."""
    spec = [".", *_excludes(changed), *[f":(exclude,glob){g}" for g in ignore]]
    out = _git(cwd, "grep", "-n", "-w", "-F", "-I", "-e", name, "--", *spec)
    return [_trim(x) for x in out]


def _trim(line: str, n: int = 160) -> str:
    line = " ".join(line.split())
    return line if len(line) <= n else line[: n - 1] + "…"


def is_test(path: str) -> bool:
    return _any(path, TEST_FILE)


def related_specs(cwd: Path, path: str, all_tests: list[str]) -> list[str]:
    """Existing specs for a changed source file: same stem first (foo.ts →
    foo.spec.ts, test_foo.py), then specs that mention the module by name."""
    p = PurePosixPath(path)
    stem = p.name.split(".")[0]
    if len(stem) < 3:
        return []
    same = [t for t in all_tests if PurePosixPath(t).name.split(".")[0] in (stem, f"test_{stem}")]
    found = list(dict.fromkeys(same))
    if len(found) < MAX_SPECS and stem.lower() not in _SKIP:
        for t in _git(cwd, "grep", "-l", "-w", "-F", "-e", stem, "--", *[f":(glob){g}" for g in TEST_FILE]):
            if t not in found:
                found.append(t)
            if len(found) >= MAX_SPECS:
                break
    return found[:MAX_SPECS]


def build(
    cwd: Path, diff: str, changed: list[str], ignore: list[str], rules_md: str = "", flaky: list[str] = ()
) -> str:
    parts = [
        "# Review context (prepared by the bot)",
        "",
        "Found by plain `git grep`, so treat it as a lead, not a verdict: names can collide.",
        "Read this before searching yourself, and search further only for what it doesn't cover.",
    ]
    if rules_md:
        parts += [
            "",
            "## This team does these on purpose: don't flag them again",
            "",
            "Authors pushed back on these findings before, in these areas. Don't report the same thing again",
            "unless this PR makes it actually break something.",
            "",
            rules_md,
        ]
    if flaky:
        parts += [
            "",
            "## Specs that already fail on the base branch",
            "",
            "Seen failing without this PR's changes. If one fails, don't re-run it on the base to check: it isn't",
            "caused by this PR.",
            "",
            *[f"- `{x}`" for x in flaky],
        ]

    symbols = changed_symbols(diff)
    if symbols:
        parts += ["", "## Changed names and their uses outside this PR", ""]
        for name in symbols:
            sites = call_sites(cwd, name, changed, ignore)
            if not sites:
                parts.append(f"- `{name}`: no uses outside the changed files")
                continue
            more = f" (+{len(sites) - MAX_SITES} more: `git grep -n -w {name}`)" if len(sites) > MAX_SITES else ""
            parts.append(f"- `{name}`: {len(sites)} use(s){more}")
            parts += [f"  - {s}" for s in sites[:MAX_SITES]]

    sources = [f for f in changed if f.endswith(CODE_EXT) and not is_test(f)]
    if sources:
        all_tests = [t for t in _git(cwd, "ls-files") if is_test(t)]
        rows = []
        for f in sources:
            specs = related_specs(cwd, f, all_tests)
            rows.append(f"- `{f}`: " + (", ".join(f"`{s}`" for s in specs) if specs else "no spec found"))
        parts += ["", "## Existing specs for each changed source file", "", *rows]

    text = "\n".join(parts) + "\n"
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit("\n", 1)[0] + "\n\n(cut to keep it short; grep for the rest)\n"
    return text


def write(
    target: Path, cwd: Path, diff: str, changed: list[str], ignore: list[str], rules_md: str = "", flaky=()
) -> Path | None:
    try:
        target.write_text(build(cwd, diff, changed, ignore, rules_md, list(flaky)), encoding="utf-8")
        return target
    except Exception:
        return None

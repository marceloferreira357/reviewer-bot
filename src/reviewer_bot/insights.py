"""Facts about a PR that Python works out from its diff, for free: how risky
it is, which other open PRs it will likely conflict with, and whether it is big
enough to suggest splitting. No Claude, no checkout."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import diffutil
from .testplan import CODE_EXT, _any, is_test_path

# (points, reason, globs). Each area counts once.
AREAS: list[tuple[int, str, list[str]]] = [
    (
        3,
        "database migrations or SQL",
        ["**/migrations/**", "**/*.sql", "**/prisma/**", "**/*.prisma", "**/schema.rb", "**/alembic/**"],
    ),
    (
        3,
        "auth, permissions or secrets",
        [
            "**/*auth*",
            "**/*login*",
            "**/*session*",
            "**/*token*",
            "**/*permission*",
            "**/*guard*",
            "**/*policy*",
            "**/*role*",
            "**/*acl*",
            "**/*secret*",
            "**/*password*",
            "**/*crypto*",
        ],
    ),
    (
        3,
        "money (payments, billing, pricing)",
        [
            "**/*payment*",
            "**/*billing*",
            "**/*invoice*",
            "**/*refund*",
            "**/*charge*",
            "**/*stripe*",
            "**/*price*",
            "**/*pricing*",
            "**/*commission*",
            "**/*wallet*",
            "**/*checkout*",
            "**/*subscription*",
            "**/*ledger*",
            "**/*payout*",
        ],
    ),
    (
        2,
        "infrastructure or deploy config",
        [
            "**/terraform/**",
            "**/*.tf",
            "**/*.tfvars",
            "**/.env*",
            "**/sst.config*",
            "**/serverless*",
            "**/Dockerfile*",
            "**/.github/workflows/**",
            "**/.circleci/**",
            "**/k8s/**",
            "**/helm/**",
        ],
    ),
    (2, "public API or events", ["**/*controller*", "**/*resolver*", "**/*.graphql", "**/*event*", "**/*webhook*"]),
]

LEVELS = ((7, "high"), (4, "medium"), (0, "low"))


@dataclass
class Risk:
    score: int
    level: str
    reasons: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"score": self.score, "level": self.level, "reasons": self.reasons}


def risk(changed: list[str], lines: int, past_blockers: int = 0) -> Risk:
    """Score a PR before review. `past_blockers`: important findings authors
    fixed in the same areas before (from the learning data)."""
    score, reasons = 0, []
    for points, why, globs in AREAS:
        hits = [f for f in changed if _any(f, globs)]
        if hits:
            score += points
            reasons.append(f"{why} ({len(hits)} file{'s' if len(hits) != 1 else ''})")
    if lines >= 50:
        size_pts = min(3, int(math.log10(lines / 50) * 2) + 1)
        score += size_pts
        reasons.append(f"{lines} changed lines")
    code = [f for f in changed if f.endswith(CODE_EXT) and not is_test_path(f)]
    specs = [f for f in changed if is_test_path(f)]
    if code and not specs:
        score += 2
        reasons.append(f"{len(code)} code file{'s' if len(code) != 1 else ''} changed, no test changed")
    if past_blockers:
        score += min(3, (past_blockers + 2) // 3)
        reasons.append(f"{past_blockers} blocker{'s' if past_blockers != 1 else ''} fixed in these areas before")
    level = next(name for floor, name in LEVELS if score >= floor)
    return Risk(score, level, reasons)


# ------------------------------------------------------------ conflicts
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def hunks(diff: str) -> dict[str, list[tuple[int, int]]]:
    """Base-side line ranges each file's hunks touch. Two PRs on the same base
    that touch overlapping base lines will most likely conflict."""
    out: dict[str, list[tuple[int, int]]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = line.split(" b/", 1)[-1] if " b/" in line else None
        elif path and (m := _HUNK.match(line)):
            start, count = int(m.group(1)), int(m.group(2) or 1)
            out.setdefault(path, []).append((start, start + max(count, 1) - 1))
    return out


def overlaps(a: dict[str, list[tuple[int, int]]], b: dict[str, list[tuple[int, int]]]) -> dict[str, str]:
    """Files both PRs touch: 'lines' when the base ranges overlap, else 'file'."""
    out = {}
    for path in a.keys() & b.keys():
        hit = any(x0 <= y1 and y0 <= x1 for x0, x1 in a[path] for y0, y1 in b[path])
        out[path] = "lines" if hit else "file"
    return out


def conflict_note(found: list[tuple[str, dict[str, str]]]) -> str:
    """Markdown heads-up for the review body. found: (other PR label, overlaps)."""
    rows = []
    for label, files in found:
        same_lines = sorted(p for p, kind in files.items() if kind == "lines")
        if same_lines:
            shown = ", ".join(f"`{p}`" for p in same_lines[:3]) + (" …" if len(same_lines) > 3 else "")
            rows.append(f"- {label} changes the same lines in {shown}: one of you will have to resolve a conflict.")
    if not rows:
        return ""
    return "**Heads-up, overlapping PRs:**\n" + "\n".join(rows)


# ------------------------------------------------------------ split nudge
def split_suggestion(diff: str, ignore: list[str], threshold: int) -> str:
    """For a PR over `threshold` changed lines that spans several areas, a
    markdown suggestion of how it could be split. "" when it doesn't apply."""
    if threshold <= 0:
        return ""
    per_file = diffutil.changed_lines_per_file(diff, ignore)
    total = sum(per_file.values())
    if total < threshold:
        return ""
    groups: dict[str, int] = {}
    for path, n in per_file.items():
        groups[_area(path)] = groups.get(_area(path), 0) + n
    big = sorted(((g, n) for g, n in groups.items() if n >= total * 0.15), key=lambda kv: -kv[1])
    if len(big) < 2:
        return ""
    parts = ", ".join(f"`{g}` ({n:,} lines)" for g, n in big)
    return (
        f"**Consider splitting this PR.** It changes {total:,} lines across {len(big)} areas: {parts}. "
        "Smaller PRs get better reviews, from people and from this bot."
    )


def _area(path: str) -> str:
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] in ("apps", "packages", "services", "libs", "modules", "src"):
        return "/".join(parts[:2])
    return parts[0] if len(parts) > 1 else "(root)"

"""Pure helpers over a unified diff (the output of `gh pr diff`)."""

from __future__ import annotations

import hashlib
import re

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def commentable_lines(diff: str) -> dict[str, set[int]]:
    """Map each file to the new-side line numbers GitHub accepts an inline
    comment on (side=RIGHT): added lines and context lines inside a hunk."""
    out: dict[str, set[int]] = {}
    path: str | None = None
    line = 0
    in_hunk = False
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            path, in_hunk = None, False
            continue
        # File headers only appear before a file's first hunk; inside a hunk a
        # line like "+++ x" is an added line whose content starts with "++".
        if raw.startswith("+++ ") and not in_hunk:
            target = raw[4:].strip()
            path = None if target == "/dev/null" else target.removeprefix("b/")
            if path:
                out.setdefault(path, set())
            continue
        if raw.startswith("--- ") and not in_hunk:
            continue
        m = HUNK.match(raw)
        if m:
            line, in_hunk = int(m.group(1)), True
            continue
        if not in_hunk or path is None:
            continue
        if raw.startswith("+") or raw.startswith(" ") or raw == "":
            out[path].add(line)
            line += 1
        elif raw.startswith("-") or raw.startswith("\\"):
            pass
    return out


def content_hash(diff: str) -> str:
    """Hash of the PR's change content, ignoring hunk positions and blob ids.

    A rebase or a merge of the base branch moves line numbers and changes the
    `index` lines but leaves this hash alone, so we don't spend a review on it."""
    h = hashlib.sha256()
    for raw in diff.splitlines():
        if raw.startswith("index "):
            continue
        if raw.startswith("@@"):
            raw = "@@"
        h.update(raw.encode())
        h.update(b"\n")
    return h.hexdigest()


def file_hashes(diff: str) -> dict[str, str]:
    """A content fingerprint of each file's part of the diff (positions and blob
    ids ignored, as in content_hash). Comparing two of these tells a re-review
    exactly which files the author touched since, for free."""
    parts: dict[str, list[str]] = {}
    current: list[str] | None = None
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            pieces = raw.split(" b/", 1)
            current = parts.setdefault(pieces[1].strip() if len(pieces) == 2 else raw, [])
            continue
        if current is None or raw.startswith("index "):
            continue
        current.append("@@" if raw.startswith("@@") else raw)
    return {f: hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16] for f, lines in parts.items()}


def delta_files(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """Files whose change differs between two reviews (added, edited or reverted)."""
    return sorted(f for f in set(before) | set(after) if before.get(f) != after.get(f))


def changed_files(diff: str) -> list[str]:
    """Every path the PR touches (new side; the old side for deletions)."""
    files: list[str] = []
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            parts = raw.split(" b/", 1)
            if len(parts) == 2:
                files.append(parts[1].strip())
    return files


def _ignored(path: str, ignore: list[str]) -> bool:
    import fnmatch

    return any(fnmatch.fnmatch(path, g) or (g.startswith("**/") and fnmatch.fnmatch(path, g[3:])) for g in ignore)


def without_ignored(files: list[str], ignore: list[str]) -> list[str]:
    return [f for f in files if not _ignored(f, ignore)]


def changed_line_count(diff: str, ignore: list[str] | None = None) -> int:
    """How much there is to review, for filters.max_changed_lines: added and
    edited lines in full, but a wholly deleted file counts as 1. Nobody reads a
    removed file line by line; the question is only who still depends on it
    (a PR deleting 66 specs, 2,666 lines, is not a 2,666-line review)."""
    return sum(changed_lines_per_file(diff, ignore).values())


def changed_lines_per_file(diff: str, ignore: list[str] | None = None) -> dict[str, int]:
    """changed_line_count, per file."""
    out: dict[str, int] = {}
    path = ""
    in_hunk = False
    deleted_file = False
    skip = False
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            in_hunk, deleted_file = False, False
            pieces = raw.split(" b/", 1)
            path = pieces[1].strip() if len(pieces) == 2 else ""
            skip = bool(ignore) and len(pieces) == 2 and _ignored(path, ignore)
        elif skip:
            continue
        elif not in_hunk and raw.startswith("deleted file mode"):
            deleted_file = True
            out[path] = out.get(path, 0) + 1
        elif raw.startswith("@@"):
            in_hunk = True
        elif in_hunk and not deleted_file and raw[:1] in ("+", "-"):
            out[path] = out.get(path, 0) + 1
    return out

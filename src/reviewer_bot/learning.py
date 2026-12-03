"""The bot learns which of its findings matter, for free (no Claude).

Every posted finding gets an outcome:

- fixed: a re-review's follow-up check found it resolved;
- pushed_back: the author answered the inline comment with "won't fix",
  "false positive" and the like, or resolved the thread and merged it unchanged;
- ignored: the PR merged with the finding still open;
- dropped: the PR closed without merging (not counted either way);
- carried: still open at a re-review, so the re-review's copy takes over (not counted).

From those, a precision score per agent, per lens (the `[docs]`-style tag the
`specialists` agent puts on each summary) and per path: how many of its
decided findings authors acted on. The score then quiets noisy agents: their
non-blocking findings are posted in a collapsed section instead of as inline
comments, and (opt-in) an agent or lens nobody acts on stops running."""

from __future__ import annotations

import re
from dataclasses import dataclass

DECIDED = ("fixed", "pushed_back", "ignored")

_LENS = re.compile(r"^\s*\[([a-z][\w-]*)\]", re.I)

# A reply that rejects the finding. Lower-case, matched anywhere in the reply.
PUSHBACK = re.compile(
    r"won'?t fix|wontfix|false positive|not an issue|not a bug|not a problem|by design|intended|"
    r"intentional|on purpose|disagree|doesn'?t apply|does not apply|not applicable|not relevant|"
    r"out of scope|ignore (this|it)|not needed|no need|nope",
    re.I,
)


def agent_of(f: dict) -> str:
    return (f.get("source") or "unknown").split(":")[-1]


def lens_of(f: dict) -> str:
    m = _LENS.match(f.get("summary") or "")
    return m.group(1).lower() if m else ""


def key_of(f: dict) -> str:
    """The unit the bot learns about: an agent, or one lens of an agent."""
    lens = lens_of(f)
    return f"{agent_of(f)} [{lens}]" if lens else agent_of(f)


def path_group(path: str) -> str:
    """Two directory levels: `apps/api-v2`, `packages/billing-notifications`."""
    parts = path.split("/")
    return "/".join(parts[:2]) if len(parts) > 2 else (parts[0] if len(parts) > 1 else "(root)")


def _thread_for(f: dict, threads: list[dict]) -> dict | None:
    """The inline-comment thread the bot opened for this finding, if any."""
    head = (f.get("summary") or "")[:60]
    for t in threads:
        if t.get("path") != f.get("file"):
            continue
        comments = t.get("comments") or []
        if comments and head and head in (comments[0].get("body") or ""):
            return t
    return None


def pushback_reply(f: dict, threads: list[dict], me: str = "") -> str:
    """The reply in which someone rejected this finding ("by design", "won't
    fix"…), or "" if nobody did. Replies by the bot's own account don't count."""
    t = _thread_for(f, threads)
    for c in (t.get("comments") or [])[1:] if t else []:
        if (not me or c.get("author") != me) and PUSHBACK.search(c.get("body") or ""):
            return " ".join((c.get("body") or "").split())
    return ""


def thread_resolved(f: dict, threads: list[dict]) -> bool:
    t = _thread_for(f, threads)
    return bool(t and t.get("isResolved"))


def outcome_on_close(f: dict, merged: bool, threads: list[dict], me: str = "") -> str:
    """What happened to a still-open finding when its PR merged or closed."""
    t = _thread_for(f, threads)
    if t:
        if pushback_reply(f, threads, me):
            return "pushed_back"
        if merged and t.get("isResolved"):
            return "pushed_back"  # resolved the thread, merged the code unchanged
    return "ignored" if merged else "dropped"


@dataclass
class Score:
    key: str
    acted: int  # fixed
    decided: int  # fixed + pushed_back + ignored
    pushed_back: int = 0
    open: int = 0

    @property
    def rate(self) -> float:
        return self.acted / self.decided if self.decided else 0.0


def scores(rows, by: str = "key") -> list[Score]:
    """rows: (key, outcome) pairs. Most-decided first."""
    acc: dict[str, Score] = {}
    for key, outcome in rows:
        s = acc.setdefault(key, Score(key, 0, 0))
        if outcome == "fixed":
            s.acted += 1
        if outcome == "pushed_back":
            s.pushed_back += 1
        if outcome in DECIDED:
            s.decided += 1
        elif outcome == "open":
            s.open += 1
    return sorted(acc.values(), key=lambda s: (-s.decided, s.key))


def noisy(score_list: list[Score], min_samples: int, below: float) -> set[str]:
    """Keys with enough history whose findings authors rarely act on."""
    if below <= 0:
        return set()
    return {s.key for s in score_list if s.decided >= min_samples and s.rate < below}


def demote(findings: list[dict], quiet: set[str]) -> int:
    """Mark non-blocking findings from noisy agents or lenses; build_payload
    posts them collapsed instead of inline. Blocking findings are never touched."""
    n = 0
    for f in findings:
        if f.get("severity") != "important" and (key_of(f) in quiet or agent_of(f) in quiet):
            f["demoted"] = True
            n += 1
    return n


# ------------------------------------------------------------ team memory
def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]{4,}", re.sub(r"^\s*\[[\w-]+\]", "", text.lower())))


def matching_rule(f: dict, rules) -> object | None:
    """A stored team rule this finding repeats: same area, mostly the same words."""
    words = _words(f.get("summary") or "")
    if not words:
        return None
    area = path_group(f.get("file") or "")
    for r in rules:
        if r["area"] != area:
            continue
        rw = _words(r["finding"])
        if rw and len(words & rw) / min(len(words), len(rw)) >= 0.5:
            return r
    return None


def rules_text(rules) -> str:
    """For the context file: what this team does on purpose, in their words."""
    return "\n".join(
        f'- `{r["area"]}`: we flagged "{r["finding"][:160]}"; they said: "{r["reason"][:160]}"' for r in rules
    )

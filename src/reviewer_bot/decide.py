"""Turns Claude's structured review into a verdict and a GitHub review payload.

The verdict is decided here, in code, not by the model:
  REQUEST_CHANGES if any new `important` finding, any previous `important`
  finding still unresolved, or a test failure the PR caused (or, when
  block_on_tests_not_run is on, tests that could not run).
  APPROVE otherwise, with nits and pre-existing issues left as comments.

An `important` finding marked `advisory` (judged real but an edge case) or
`waived` (the author answered it, or a re-review found it on code they didn't
touch) is posted as "should fix" and never blocks."""

from __future__ import annotations

from dataclasses import dataclass

APPROVE = "APPROVE"
REQUEST_CHANGES = "REQUEST_CHANGES"
MARKER = "<!-- reviewer-bot -->"


@dataclass
class Verdict:
    event: str
    blocking: list[str]


def decide(
    output: dict,
    previous: list[dict],
    block_on_tests_not_run: bool,
    blocking_severities: tuple[str, ...] | list[str] = ("important",),
    block_on_test_failures: bool = True,
) -> Verdict:
    blocking: list[str] = []
    for f in output.get("findings", []):
        if f["severity"] in blocking_severities and not _soft(f):
            blocking.append(f"{_where(f)}: {f['summary']}")
    for p in output.get("previous_findings", []) or []:
        i = p.get("id")
        if (
            not p.get("resolved")
            and isinstance(i, int)
            and 0 <= i < len(previous)
            and previous[i]["severity"] in blocking_severities
            and not _soft(previous[i])
        ):
            blocking.append(f"still open from last review - {_where(previous[i])}: {previous[i]['summary']}")
    tests = output.get("tests", {})
    suites = tests.get("suites") or []
    if suites:
        for su in suites:
            if block_on_test_failures and su.get("status") == "failed" and su.get("failures_caused_by_pr", True):
                blocking.append(f"{su['kind']} tests fail: {su.get('details', '')}")
        if block_on_tests_not_run and all(su.get("status") == "not_run" for su in suites):
            blocking.append(f"tests could not run: {tests.get('details', '')}")
    else:
        if block_on_test_failures and tests.get("status") == "failed" and tests.get("failures_caused_by_pr", True):
            blocking.append(f"tests fail: {tests.get('details', '')}")
        if tests.get("status") == "not_run" and block_on_tests_not_run and tests.get("planned", True):
            blocking.append(f"tests could not run: {tests.get('details', '')}")
    return Verdict(APPROVE if not blocking else REQUEST_CHANGES, blocking)


def _soft(f: dict) -> bool:
    return bool(f.get("advisory") or f.get("waived"))


def _where(f: dict) -> str:
    return f"`{f['file']}:{f['line']}`" if f.get("line") else f"`{f['file']}`"


def _comment_body(f: dict) -> str:
    label = {"important": "**Blocking:**", "pre_existing": "**Pre-existing (not from this PR):**", "nit": "**nit:**"}
    tag = label.get(f["severity"], "")
    if f["severity"] == "important" and _soft(f):
        tag = "**Should fix (doesn't block):**"
    body = f"{tag} {f['summary']}".strip()
    source = (f.get("source") or "").split(":")[-1]
    if source and source != "code-review":
        body += f" _({source})_"
    if f.get("failure_scenario") and f["severity"] != "nit":
        body += f"\n\n_Failure scenario:_ {f['failure_scenario']}"
    return body


def build_payload(
    *,
    sha: str,
    output: dict,
    verdict: Verdict,
    commentable: dict[str, set[int]],
    previous: list[dict],
    signature: str,
    approve_event: str = APPROVE,
    request_changes_event: str = REQUEST_CHANGES,
    inline_comments: bool = True,
    min_comment_severity: str = "nit",
    state: dict | None = None,
    notes: list[str] | None = None,
) -> dict:
    """GitHub review payload. Findings on a line the diff shows become inline
    comments; the rest go in the body, since GitHub rejects the whole review
    (HTTP 422) if a single comment points outside the diff.

    `verdict.event` stays the logical verdict; the posted event can be softened
    to COMMENT by config."""
    inline, elsewhere, quiet = [], [], []
    for f in output.get("findings", []):
        if min_comment_severity == "important" and (f["severity"] != "important" or _soft(f)):
            continue
        if f.get("demoted"):
            quiet.append(f)
            continue
        line = f.get("line")
        if inline_comments and line and line in commentable.get(f["file"], set()):
            inline.append({"path": f["file"], "line": line, "side": "RIGHT", "body": _comment_body(f)})
        else:
            elsewhere.append(f)

    parts = [MARKER]
    head = "Changes requested" if verdict.event == REQUEST_CHANGES else "Approved"
    parts.append(f"**{head}** (reviewed `{sha[:9]}`)\n\n{output.get('summary', '').strip()}")

    if verdict.blocking:
        parts.append("**Needs fixing before merge:**\n" + "\n".join(f"- {b}" for b in verdict.blocking))

    prev = output.get("previous_findings") or []
    if prev and previous:
        rows = []
        for p in prev:
            i = p.get("id")
            if not isinstance(i, int) or not 0 <= i < len(previous):
                continue
            waived = not p.get("resolved") and previous[i].get("waived")
            mark = "✅" if p.get("resolved") else ("💬" if waived else "❌")
            note = f" ({p['note']})" if p.get("note") else ""
            if waived:
                note += f" (not blocking: {previous[i]['waived']})"
            rows.append(f"- {mark} {_where(previous[i])}: {previous[i]['summary']}{note}")
        if rows:
            parts.append("**Since the last review:**\n" + "\n".join(rows))

    tests = output.get("tests", {})
    parts.append(tests_section(tests))

    if elsewhere:
        parts.append(
            "**Findings outside the diff:**\n" + "\n".join(f"- {_where(f)} {_comment_body(f)}" for f in elsewhere)
        )
    parts += [n for n in notes or [] if n]
    if quiet:
        parts.append(
            f"<details><summary>{len(quiet)} more suggestion{'s' if len(quiet) != 1 else ''} "
            "(from checks this team rarely acts on)</summary>\n\n"
            + "\n".join(f"- {_where(f)} {_comment_body(f)}" for f in quiet)
            + "\n\n</details>"
        )
    if signature:
        parts.append(signature)
    if state:
        parts.append(encode_state(state))
    event = approve_event if verdict.event == APPROVE else request_changes_event
    return {"commit_id": sha, "event": event, "body": "\n\n".join(parts), "comments": inline}


ICON = {"passed": "✅", "failed": "❌", "not_run": "⏭️"}


def tests_section(tests: dict) -> str:
    """Markdown for the Tests part of the review: one row per suite kind."""
    head = f"**Tests:** {tests.get('status', 'not_run').replace('_', ' ')}. {tests.get('details', '').strip()}"
    suites = tests.get("suites") or []
    if not suites:
        if tests.get("commands"):
            head += "\n" + "\n".join(f"- `{c}`" for c in tests["commands"])
        return head
    rows = ["| | Kind | Specs | Result |", "|---|---|---|---|"]
    for su in suites:
        specs = ", ".join(f"`{x}`" for x in su.get("specs", [])[:4]) or "—"
        if len(su.get("specs", [])) > 4:
            specs += f" +{len(su['specs']) - 4}"
        detail = su.get("details", "").replace("|", "\\|").replace("\n", " ")
        icon = ICON.get(su.get("status"), "")
        if su.get("status") == "failed" and su.get("failures_caused_by_pr") is False:
            # Already broken on the base branch: the author shouldn't read it as theirs.
            icon, detail = "⚠️", f"Not caused by this PR. {detail}"
        rows.append(f"| {icon} | {su['kind']} | {specs} | {detail} |")
    return head + "\n\n" + "\n".join(rows)


STATE_PREFIX = "<!-- reviewer-bot-state:"


def encode_state(state: dict) -> str:
    """What the bot reviewed, hidden in its own GitHub review, so a fresh
    machine (a routine, a new laptop) knows where it left off. Base64 keeps
    any `--` in the JSON from closing the HTML comment."""
    import base64
    import json

    blob = base64.b64encode(json.dumps(state, separators=(",", ":")).encode()).decode()
    return f"{STATE_PREFIX}{blob} -->"


def decode_state(body: str) -> dict | None:
    import base64
    import json

    i = body.rfind(STATE_PREFIX)
    if i < 0:
        return None
    j = body.find(" -->", i)
    try:
        return json.loads(base64.b64decode(body[i + len(STATE_PREFIX) : j]))
    except (ValueError, TypeError):
        return None


def payload_without_inline(payload: dict) -> dict:
    """Fallback when GitHub still rejects an inline anchor: move every comment into the body."""
    extra = "\n".join(f"- `{c['path']}:{c['line']}` {c['body']}" for c in payload["comments"])
    body = payload["body"]
    if extra:
        body += "\n\n**Inline findings:**\n" + extra
    return {**payload, "body": body, "comments": []}

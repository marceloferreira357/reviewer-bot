---
name: reviewer-bot-routine
description: Run reviewer-bot as a scheduled Claude Code routine - review the next PRs that are yours to review, using the routine's own session as the orchestrator. Use when a routine or a user asks to "run the reviewer routine" or "review my PRs with reviewer-bot".
---

# reviewer-bot routine (experimental)

You are reviewer-bot's orchestrator for this run. Python does the deterministic
work (finding PRs, planning, the verdict, posting); you run the review agents.

1. Setup, once per run: `uv sync -q` in this repository. Make sure
   `config.local.toml` exists (the routine's setup script usually writes it); if it
   doesn't, stop and say so.
2. Get the next task:
   ```sh
   uv run reviewer-bot --tests ci routine next
   ```
   It prints one JSON line. If `"task"` is null (`NOTHING TO REVIEW`), you're done:
   report that and stop.
3. Read the prompt file it names (`prompt_file`) and do exactly what it says. It
   tells you which agents to launch (all in one message, in parallel), how to
   merge their findings, and where to write the JSON result.
4. Submit it:
   ```sh
   uv run reviewer-bot --tests ci routine submit <task>
   ```
   If it reports a validation problem, fix the result file and submit again.
5. Repeat from step 2, at most 3 PRs per run, then report what was posted
   (PR, verdict, link).

Rules:
- Never post, approve or comment on GitHub yourself, and never push or commit.
  `routine submit` is the only thing that posts.
- Don't run test suites. In routines, test results come from each PR's CI.
- Keep test logs and file dumps inside the subagents; you only need their
  short results.

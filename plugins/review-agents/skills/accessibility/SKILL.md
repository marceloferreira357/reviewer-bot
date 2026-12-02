---
name: accessibility
description: Review a pull request's UI changes for accessibility (WCAG) problems - labels, keyboard access, focus, contrast, semantics, ARIA. Use during PR review of front-end code.
context: fork
agent: general-purpose
model: sonnet
---

# Accessibility review

Args: the diff to review, as git arguments (a range, optionally with pathspecs). The working directory is a checkout of the PR head.

1. Get the diff by itself: `git diff <args>`. Look only at UI code this PR adds or changes (components, templates, styles).
2. Check, against WCAG 2.2 AA:
   - **Names:** form controls without a label; icon-only buttons and links without an accessible name; images without meaningful `alt` (or decorative ones without `alt=""`).
   - **Keyboard:** clickable `div`/`span` without a role, `tabIndex` and key handlers; anything reachable only by mouse or hover; positive `tabIndex`; keyboard traps in modals.
   - **Focus:** focus not moved into a dialog or not returned when it closes; `outline: none` with no visible replacement.
   - **Contrast and meaning:** text or icons below 4.5:1 (3:1 for large text and UI parts) where the colours are visible in the diff; state shown by colour alone.
   - **Semantics and ARIA:** headings out of order, lists that aren't lists, invalid or redundant ARIA, `aria-hidden` on focusable content, live updates with no `aria-live`.
3. Name the WCAG criterion for each finding (for example 1.1.1, 2.1.1, 2.4.7).

Severity: `important` when it blocks a keyboard or screen-reader user from completing the task; otherwise `nit`.

End with exactly one fenced JSON array, or the single word `(none)`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "important",
  "summary": "What, why it matters, and the fix, in at most three sentences.",
  "failure_scenario": "Concrete input or state, then the wrong outcome."}]
```

---
name: dependencies
description: Review dependency changes in a pull request - new or upgraded packages, licences, maintenance, risk, duplication, pinning and lockfile consistency. Use during PR review when manifests or lockfiles change.
context: fork
agent: general-purpose
model: sonnet
---

# Dependency review

Args: the diff to review, as git arguments (a range, optionally with pathspecs). The working directory is a checkout of the PR head.

1. List the dependency changes: `git diff <range> -- '**/package.json' '**/pyproject.toml' '**/requirements*.txt' '**/go.mod' '**/Cargo.toml' '**/Gemfile' '**/pom.xml' '**/build.gradle*' '**/composer.json'`, plus any lockfiles. For each added, removed or upgraded package, note the old and new version.
2. Check each one with what's available offline: the lockfile, the installed package's own metadata (for example `node_modules/<pkg>/package.json` for licence and repository), and the changelog if it's vendored:
   - **Need:** is it really used in the diff? Does an existing dependency already do this, so two libraries do the same job?
   - **Upgrades:** major bumps that need code changes the PR didn't make; peer-dependency conflicts.
   - **Licence:** copyleft (GPL or AGPL) in a proprietary project, or a missing licence.
   - **Risk:** unpinned or wide ranges where the project pins, packages installed from git URLs or tarballs, install scripts, typosquat-looking names, a package that looks abandoned (from what's on disk).
   - **Consistency:** the manifest changed but the lockfile didn't (or the other way round); a dev-only tool added to runtime dependencies.
3. Don't invent CVE numbers. Say "check for known vulnerabilities" when you can't verify.

Severity: `important` for licence violations, lockfile/manifest mismatches that break installs, or clearly risky sources; otherwise `nit`.

End with exactly one fenced JSON array, or the single word `(none)`:

```json
[{"file": "path/from/repo/root.ts", "line": 42, "severity": "important",
  "summary": "What, why it matters, and the fix, in at most three sentences.",
  "failure_scenario": "Concrete input or state, then the wrong outcome."}]
```

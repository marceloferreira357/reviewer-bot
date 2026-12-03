"""A self-contained world for integration tests: a real git "origin" with
GitHub-style refs/pull/N/head, your clone next to it (with node_modules and
uncommitted work, which the bot must never touch), fake gh/claude state, and
a config.toml pointing at all of it."""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

FAKES = Path(__file__).resolve().parent.parent / "fakes"

PASS = {"status": "passed", "details": "1 spec green", "commands": ["npx jest a.test.ts"]}


def review_output(findings=(), tests=PASS, previous=None, skills=("code-review",)):
    out = {"skills_run": list(skills), "summary": "Looks reasonable.", "findings": list(findings), "tests": tests}
    if previous is not None:
        out["previous_findings"] = previous
    return out


def git(cwd, *args) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


class World:
    def __init__(self, tmp: Path, monkeypatch, repo: str = "acme/app"):
        self.tmp, self.repo = tmp, repo
        self.owner, self.name = repo.split("/")
        self.origin = tmp / "remote" / self.owner / f"{self.name}.git"
        self.origin.mkdir(parents=True)
        git(self.origin, "init", "--bare", "-q", "-b", "main")

        # A scratch repo that "authors" push from.
        self.author = tmp / "author"
        self.author.mkdir()
        git(self.author, "init", "-q", "-b", "main")
        git(self.author, "config", "user.email", "a@example.com")
        git(self.author, "config", "user.name", "Author")
        git(self.author, "config", "commit.gpgsign", "false")
        (self.author / "a.ts").write_text("export const a = 1;\n" + "".join(f"// line {i}\n" for i in range(2, 30)))
        git(self.author, "add", "-A")
        git(self.author, "commit", "-q", "-m", "base")
        git(self.author, "remote", "add", "origin", str(self.origin))
        git(self.author, "push", "-q", "origin", "main")

        # Your clone, where the bot adds its worktrees.
        self.checkouts = tmp / "checkouts"
        self.checkouts.mkdir()
        self.clone = self.checkouts / self.name
        git(self.checkouts, "clone", "-q", str(self.origin), self.name)
        (self.clone / "node_modules" / "dep").mkdir(parents=True)
        (self.clone / "node_modules" / "dep" / "index.js").write_text("module.exports = 1\n")
        (self.clone / "WIP.txt").write_text("your uncommitted work\n")

        self.gh_state = tmp / "gh.json"
        self.claude_state = tmp / "claude.json"
        self._write(
            self.gh_state,
            {"login": "me", "search": [], "prs": {}, "diffs": {}, "posted": [], "origins": {repo: str(self.origin)}},
        )
        self._write(self.claude_state, {"responses": {}, "calls": []})
        monkeypatch.setenv("FAKE_GH_STATE", str(self.gh_state))
        monkeypatch.setenv("FAKE_CLAUDE_STATE", str(self.claude_state))
        self.data = tmp / "data"
        self.config_path = tmp / "config.toml"
        self.write_config()

    # ------------------------------------------------------------ config
    def write_config(self, extra: str = "", orchestrator: str = "claude") -> Path:
        body = f"""
        data_dir = {json.dumps(str(self.data))}
        checkouts_root = {json.dumps(str(self.checkouts))}
        gh_bin = {json.dumps(str(FAKES / "fake_gh.py"))}

        [schedule]
        max_parallel_reviews = 1

        [claude]
        bin = {json.dumps(str(FAKES / "fake_claude.py"))}
        timeout_minutes = 2
        orchestrator = "{orchestrator}"

        [ui]
        animate_splash = false
        desktop_notifications = false

        [posting]
        signature = "sig"
        """
        self.config_path.write_text(textwrap.dedent(body) + textwrap.dedent(extra), encoding="utf-8")
        return self.config_path

    # ------------------------------------------------------------ state io
    @staticmethod
    def _write(path: Path, data) -> None:
        path.write_text(json.dumps(data), encoding="utf-8")

    @staticmethod
    def _read(path: Path):
        return json.loads(path.read_text(encoding="utf-8"))

    def gh(self):
        return self._read(self.gh_state)

    def claude(self):
        return self._read(self.claude_state)

    def _edit(self, path, fn):
        st = self._read(path)
        fn(st)
        self._write(path, st)

    # ------------------------------------------------------------ PRs
    def url(self, n: int) -> str:
        return f"https://github.com/{self.repo}/pull/{n}"

    def open_pr(
        self,
        n: int,
        content: str = "export const a = 2;\n",
        *,
        title: str = "Change a",
        author: str = "dev",
        draft: bool = False,
        labels=(),
        requested: bool = True,
        file: str = "a.ts",
        source: str = "direct",
        files: dict[str, str] | None = None,
    ) -> str:
        git(self.author, "checkout", "-q", "-B", f"pr{n}", "main")
        self._write_files(files or {file: content})
        git(self.author, "add", "-A")
        git(self.author, "commit", "-q", "-m", f"pr {n}")
        git(self.author, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{n}/head")
        sha = git(self.author, "rev-parse", "HEAD")
        diff = git(self.author, "diff", "main...HEAD") + "\n"
        url = self.url(n)

        def upd(st):
            st["prs"][url] = {
                "title": title,
                "author": {"login": author},
                "state": "OPEN",
                "isDraft": draft,
                "headRefOid": sha,
                "baseRefName": "main",
            }
            st["diffs"][url] = diff
            st["search"] = [s for s in st["search"] if s["url"] != url]
            if requested:
                st["search"].append(
                    {
                        "url": url,
                        "number": n,
                        "title": title,
                        "author": {"login": author},
                        "isDraft": draft,
                        "repository": {"nameWithOwner": self.repo},
                        "labels": [{"name": lb} for lb in labels],
                        "source": source,
                    }
                )

        self._edit(self.gh_state, upd)
        git(self.author, "checkout", "-q", "main")
        return sha

    def _write_files(self, files: dict[str, str]) -> None:
        for path, text in files.items():
            target = self.author / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    def push(self, n: int, content: str = "", files: dict[str, str] | None = None) -> str:
        """The author pushes a new commit on top of PR n."""
        git(self.author, "checkout", "-q", "-B", f"pr{n}", "origin/main")
        git(self.author, "fetch", "-q", "origin", f"refs/pull/{n}/head")
        git(self.author, "reset", "-q", "--hard", "FETCH_HEAD")
        self._write_files(files or {"a.ts": content})
        git(self.author, "add", "-A")
        git(self.author, "commit", "-q", "-m", f"fix pr {n}")
        git(self.author, "push", "-q", "-f", "origin", f"HEAD:refs/pull/{n}/head")
        sha = git(self.author, "rev-parse", "HEAD")
        diff = git(self.author, "diff", "main...HEAD") + "\n"
        url = self.url(n)

        def upd(st):
            st["prs"][url]["headRefOid"] = sha
            st["diffs"][url] = diff

        self._edit(self.gh_state, upd)
        git(self.author, "checkout", "-q", "main")
        return sha

    def set_pr(self, n: int, **fields) -> None:
        self._edit(self.gh_state, lambda st: st["prs"][self.url(n)].update(fields))

    def unrequest(self, n: int) -> None:
        self._edit(self.gh_state, lambda st: st.update(search=[s for s in st["search"] if s["url"] != self.url(n)]))

    def respond(self, n: int, *responses: dict) -> None:
        """Queue fake-Claude responses for PR n: dicts with output/cost/sleep/no_result/is_error."""
        self._edit(self.claude_state, lambda st: st["responses"].setdefault(self.url(n), []).extend(responses))

    def fail_posts(self, *messages: str) -> None:
        self._edit(self.gh_state, lambda st: st.update(fail_post=list(messages)))

    def posted(self) -> list[dict]:
        return self.gh()["posted"]

    def claude_calls(self) -> list[dict]:
        return self.claude()["calls"]

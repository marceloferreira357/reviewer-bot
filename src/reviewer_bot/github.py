"""Thin wrapper over the `gh` CLI, which already holds your GitHub auth.

Every call here is a plain API read except `post_review`. None of them
touches Claude, so polling GitHub every cycle costs no tokens."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass

from . import compat

PR_URL = re.compile(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)")


class GhError(RuntimeError):
    pass


def rate_limited(e: Exception) -> bool:
    msg = str(e).lower()
    return "rate limit" in msg or "secondary rate" in msg or "abuse detection" in msg


def diff_too_large(e: Exception) -> bool:
    """GitHub refuses diffs past ~20,000 lines / 300 files with HTTP 406."""
    msg = str(e).lower()
    return "406" in msg or "too large" in msg or "exceeded the maximum" in msg or "maximum number" in msg


@dataclass
class PullRequest:
    url: str
    repo: str  # owner/name
    number: int
    title: str
    author: str
    state: str  # OPEN | CLOSED | MERGED
    is_draft: bool
    head_sha: str
    base_ref: str


def parse_url(url: str) -> tuple[str, int]:
    m = PR_URL.match(url)
    if not m:
        raise ValueError(f"not a GitHub PR URL: {url}")
    return m.group(1), int(m.group(2))


class GitHub:
    def __init__(self, gh_bin: str = "gh"):
        self.gh = gh_bin
        self._login: str | None = None

    def _run(self, *args: str, input: str | None = None) -> str:
        proc = subprocess.run(
            [*compat.command(self.gh), *args], input=input, capture_output=True, timeout=300, **compat.TEXT
        )
        if proc.returncode != 0:
            raise GhError(f"gh {' '.join(args[:3])} failed: {proc.stderr.strip()[:2000]}")
        return proc.stdout

    def login(self) -> str:
        if self._login is None:
            self._login = self._run("api", "user", "-q", ".login").strip()
        return self._login

    SOURCE_QUERY = {
        "direct": ["user-review-requested:@me"],  # requested from you by name
        "assigned": ["--assignee=@me"],  # you're an assignee
        "team": ["--review-requested=@me"],  # you, or any team you're in
    }

    def review_requested(self, sources: tuple[str, ...] | list[str] = ("direct", "assigned")) -> list[dict]:
        """Open PRs that are yours to review, de-duplicated across sources.
        Each carries `source`: the first source that found it."""
        # One at a time on purpose: GitHub's search API applies secondary rate
        # limits to concurrent requests (HTTP 403), and these are only 2-3 calls.
        seen: dict[str, dict] = {}
        for src in sources:
            for p in self._search(self.SOURCE_QUERY[src]):
                seen.setdefault(p["url"], {**p, "source": src})
            if src == "direct":
                for p in self._rerequested():
                    seen.setdefault(p["url"], {**p, "source": "direct"})
        return list(seen.values())

    RE_REQUESTED = """
    query($q: String!) {
      search(query: $q, type: ISSUE, first: 50) {
        nodes { ... on PullRequest {
          url number title isDraft
          author { login }
          repository { nameWithOwner }
          labels(first: 20) { nodes { name } }
          reviewRequests(first: 30) { nodes { requestedReviewer { ... on User { login } } } }
        } }
      }
    }"""

    def _rerequested(self) -> list[dict]:
        """Open PRs that requested your review *again* after you reviewed them.

        GitHub's search index drops you from `review-requested:` once you've
        submitted a review, even after the author re-requests it, so search
        alone silently misses the most important case: the fix-and-re-request.
        One GraphQL call reads the real request list of the open PRs you've
        reviewed and keeps those that still name you."""
        me = self.login()
        out = self._run(
            "api", "graphql", "-f", f"query={self.RE_REQUESTED}", "-f", "q=is:pr is:open archived:false reviewed-by:@me"
        )
        nodes = json.loads(out)["data"]["search"]["nodes"]
        found = []
        for n in nodes:
            if not n:
                continue
            requested = {(r.get("requestedReviewer") or {}).get("login") for r in n["reviewRequests"]["nodes"]}
            if me in requested:
                found.append(
                    {
                        "url": n["url"],
                        "repo": n["repository"]["nameWithOwner"],
                        "number": n["number"],
                        "title": n["title"],
                        "author": (n.get("author") or {}).get("login", ""),
                        "is_draft": n["isDraft"],
                        "labels": [lb["name"] for lb in n["labels"]["nodes"]],
                    }
                )
        return found

    def _search(self, query: list[str]) -> list[dict]:
        out = self._run(
            "search",
            "prs",
            *query,
            "--state=open",
            "--limit",
            "100",
            "--json",
            "url,number,title,author,isDraft,repository,labels",
        )
        return [
            {
                "url": p["url"],
                "repo": p["repository"]["nameWithOwner"],
                "number": p["number"],
                "title": p["title"],
                "author": p["author"]["login"],
                "is_draft": p["isDraft"],
                "labels": [lb["name"] for lb in p.get("labels") or []],
            }
            for p in json.loads(out)
        ]

    def pr(self, url: str) -> PullRequest:
        repo, number = parse_url(url)
        d = json.loads(
            self._run(
                "pr",
                "view",
                url,
                "--json",
                "title,author,state,isDraft,headRefOid,baseRefName",
            )
        )
        return PullRequest(
            url=url,
            repo=repo,
            number=number,
            title=d["title"],
            author=d["author"]["login"],
            state=d["state"],
            is_draft=d["isDraft"],
            head_sha=d["headRefOid"],
            base_ref=d["baseRefName"],
        )

    BATCH = 40  # PRs per GraphQL query

    def prs(self, urls: list[str]) -> dict[str, PullRequest | None]:
        """Refresh many PRs in one GraphQL round-trip per BATCH, instead of one
        `gh pr view` process each. A PR that no longer resolves maps to None."""
        out: dict[str, PullRequest | None] = {}
        for i in range(0, len(urls), self.BATCH):
            chunk = urls[i : i + self.BATCH]
            fields = "state isDraft title headRefOid baseRefName author { login }"
            body = " ".join(
                f"p{j}: resource(url: {json.dumps(u)}) {{ ... on PullRequest {{ {fields} }} }}"
                for j, u in enumerate(chunk)
            )
            data = json.loads(self._run("api", "graphql", "-f", f"query=query {{ {body} }}"))["data"]
            for j, u in enumerate(chunk):
                d = data.get(f"p{j}")
                if not d or "headRefOid" not in d:
                    out[u] = None
                    continue
                repo, number = parse_url(u)
                out[u] = PullRequest(
                    url=u,
                    repo=repo,
                    number=number,
                    title=d["title"],
                    author=(d.get("author") or {}).get("login", ""),
                    state=d["state"],
                    is_draft=d["isDraft"],
                    head_sha=d["headRefOid"],
                    base_ref=d["baseRefName"],
                )
        return out

    def diff(self, url: str) -> str:
        return self._run("pr", "diff", url)

    def post_review(self, repo: str, number: int, payload: dict) -> str:
        out = self._run(
            "api",
            "-X",
            "POST",
            f"repos/{repo}/pulls/{number}/reviews",
            "--input",
            "-",
            input=json.dumps(payload),
        )
        return json.loads(out).get("html_url", "")

"""A fake `gh` that answers the exact calls reviewer-bot makes, from a JSON
state file ($FAKE_GH_STATE), and records posted reviews into it."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _state import locked_state


def _pr_item(p):
    owner_repo = p["repository"]["nameWithOwner"]
    return {
        "html_url": p["url"],
        "repository_url": f"https://api.github.com/repos/{owner_repo}",
        "number": p["number"],
        "title": p["title"],
        "user": p["author"],
        "draft": p["isDraft"],
        "labels": p.get("labels", []),
    }


def rest_get(st, args):
    """GitHub REST GETs, as `gh api` makes them."""
    path = next(a for a in args[1:] if a.startswith(("repos/", "search/")))
    path, _, _query = path.partition("?")
    parts = path.split("/")
    if path == "search/issues":
        q = next(a[2:] for a in args if a.startswith("q="))
        if "user-review-requested:@me" in q:
            wanted = {"direct"}
        elif "assignee:@me" in q:
            wanted = {"assigned"}
        elif "reviewed-by:@me" in q:
            wanted = {"rerequested", "reviewed"}
        else:
            wanted = {"direct", "team"}
        items = [_pr_item(p) for p in st["search"] if p.get("source", "direct") in wanted]
        print(json.dumps({"total_count": len(items), "items": items}))
        return 0
    repo = "/".join(parts[1:3])
    if parts[3] == "pulls":
        url = f"https://github.com/{repo}/pull/{parts[4]}"
        if len(parts) == 5:
            if "Accept: application/vnd.github.diff" in args:
                sys.stdout.write(st["diffs"][url])
                return 0
            pr = st["prs"][url]
            print(
                json.dumps(
                    {
                        "state": "open" if pr["state"] == "OPEN" else "closed",
                        "merged": pr["state"] == "MERGED",
                        "draft": pr["isDraft"],
                        "title": pr["title"],
                        "user": pr["author"],
                        "head": {"sha": pr["headRefOid"]},
                        "base": {"ref": pr["baseRefName"]},
                    }
                )
            )
            return 0
        if parts[5] == "requested_reviewers":
            src = next((p.get("source") for p in st["search"] if p["url"] == url), "")
            print(json.dumps({"users": [{"login": st["login"]}] if src == "rerequested" else [], "teams": []}))
            return 0
        if parts[5] == "reviews":
            endpoint = f"repos/{repo}/pulls/{parts[4]}/reviews"
            mine = [
                {
                    "user": {"login": st["login"]},
                    "body": x["payload"]["body"],
                    "html_url": f"https://github.com/{endpoint}#{i}",
                }
                for i, x in enumerate(st.get("posted", []))
                if x["endpoint"] == endpoint
            ]
            print(json.dumps(st.get("foreign_reviews", {}).get(endpoint, []) + mine))
            return 0
    if parts[3] == "commits":
        ci = st.get("ci", {}).get(parts[4], {})
        if parts[5] == "check-runs":
            print(json.dumps({"total_count": len(ci.get("check_runs", [])), "check_runs": ci.get("check_runs", [])}))
        else:
            print(json.dumps({"state": "success", "statuses": ci.get("statuses", [])}))
        return 0
    print(f"fake gh: unsupported REST path {path}", file=sys.stderr)
    return 2


def main(args):
    path = os.environ["FAKE_GH_STATE"]
    with locked_state(path) as st:
        st.setdefault("calls", []).append(args)
        if st.get("proxy") and (args[:1] in (["pr"], ["search"]) or args[:2] == ["api", "graphql"]):
            # A cloud routine's GitHub proxy: GraphQL and `gh pr`/`gh search` are refused.
            print("gh: HTTP 403: Forbidden (graphql is not allowed through the proxy)", file=sys.stderr)
            return 1
        if args[0] == "api" and "POST" not in args and args[1] not in ("user", "graphql"):
            return rest_get(st, args)
        if args[:2] == ["repo", "clone"]:
            import subprocess

            origin = st["origins"][args[2]]
            subprocess.run(["git", "clone", "-q", origin, args[3]], check=True)
            return 0
        if args[:2] == ["api", "user"]:
            print(st["login"])
        elif args[:2] == ["search", "prs"] and st.get("search_error"):
            print(st["search_error"], file=sys.stderr)
            return 1
        elif args[:2] == ["search", "prs"]:
            # Each fake PR has a "source": direct (requested from you by name),
            # assigned, or team. Mirror what each GitHub query would return.
            if "user-review-requested:@me" in args:
                wanted = {"direct"}
            elif "--assignee=@me" in args:
                wanted = {"assigned"}
            elif "--review-requested=@me" in args:
                wanted = {"direct", "team"}
            else:
                wanted = set()
            print(json.dumps([p for p in st["search"] if p.get("source", "direct") in wanted]))
        elif args[:2] == ["api", "graphql"] and "resource(url:" in " ".join(args):
            import re

            st["graphql_batches"] = st.get("graphql_batches", 0) + 1
            data = {}
            for alias, url in re.findall(r'(p\d+): resource\(url: "([^"]+)"\)', " ".join(args)):
                pr = st["prs"].get(url)
                data[alias] = dict(pr) if pr else None
            print(json.dumps({"data": data}))
        elif args[:2] == ["api", "graphql"]:
            # Re-requested reviews: GitHub search won't list them; the bot reads
            # reviewRequests of PRs you've already reviewed.
            nodes = [
                {
                    "url": p["url"],
                    "number": p["number"],
                    "title": p["title"],
                    "isDraft": p["isDraft"],
                    "author": p["author"],
                    "repository": p["repository"],
                    "labels": {"nodes": p.get("labels", [])},
                    "reviewRequests": {
                        "nodes": [{"requestedReviewer": {"login": st["login"]}}]
                        if p.get("source") == "rerequested"
                        else [{"requestedReviewer": {"login": "someone-else"}}]
                    },
                }
                for p in st["search"]
                if p.get("source") in ("rerequested", "reviewed")
            ]
            print(json.dumps({"data": {"search": {"nodes": nodes}}}))
        elif args[:2] == ["pr", "view"]:
            st["pr_views"] = st.get("pr_views", 0) + 1
            pr = st["prs"].get(args[2])
            if pr is None:
                print(f"no pull request found for {args[2]}", file=sys.stderr)
                return 1
            print(json.dumps(pr))
        elif args[:2] == ["pr", "diff"]:
            if args[2] in st.get("diff_too_large", []):
                print(
                    "could not find pull request diff: HTTP 406: Sorry, the diff exceeded the maximum "
                    "number of lines (20000) (https://api.github.com/graphql)",
                    file=sys.stderr,
                )
                return 1
            sys.stdout.write(st["diffs"][args[2]])
        elif args[0] == "api" and "POST" in args:
            payload = json.loads(sys.stdin.read())
            endpoint = next(a for a in args if a.startswith("repos/"))
            fails = st.get("fail_post", [])
            if fails:
                msg = fails.pop(0)
                if msg == "422-inline" and not payload["comments"]:
                    pass  # the fallback without inline comments succeeds
                else:
                    print(f"gh: {msg} (HTTP 422 Unprocessable Entity)", file=sys.stderr)
                    return 1
            st.setdefault("posted", []).append({"endpoint": endpoint, "payload": payload})
            print(json.dumps({"html_url": f"https://github.com/{endpoint}#{len(st['posted'])}"}))
        else:
            print(f"fake gh: unsupported {args}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

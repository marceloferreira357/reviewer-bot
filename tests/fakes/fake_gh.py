"""A fake `gh` that answers the exact calls reviewer-bot makes, from a JSON
state file ($FAKE_GH_STATE), and records posted reviews into it."""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _state import locked_state


def main(args):
    path = os.environ["FAKE_GH_STATE"]
    with locked_state(path) as st:
        st.setdefault("calls", []).append(args)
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

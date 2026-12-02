from reviewer_bot.github import GitHub


class Recording(GitHub):
    def __init__(self, results, graphql_nodes=()):
        super().__init__("gh")
        self.results, self.queries = results, []
        self.graphql_nodes = list(graphql_nodes)
        self._login = "me"

    def _run(self, *args, input=None):
        import json

        assert args[:2] == ("api", "graphql")
        return json.dumps({"data": {"search": {"nodes": self.graphql_nodes}}})

    def _search(self, query):
        self.queries.append(query)
        return [dict(p) for p in self.results.get(query[0], [])]


def pr(n):
    return {
        "url": f"https://github.com/a/b/pull/{n}",
        "repo": "a/b",
        "number": n,
        "title": "t",
        "author": "x",
        "is_draft": False,
        "labels": [],
    }


def test_default_sources_are_direct_and_assigned_only():
    gh = Recording(
        {"user-review-requested:@me": [pr(1)], "--assignee=@me": [pr(1), pr(2)], "--review-requested=@me": [pr(3)]}
    )
    got = gh.review_requested(["direct", "assigned"])
    assert [(p["number"], p["source"]) for p in got] == [(1, "direct"), (2, "assigned")]
    assert ["--review-requested=@me"] not in gh.queries  # team requests never asked for


def test_team_source_is_opt_in():
    gh = Recording({"--review-requested=@me": [pr(3)]})
    assert [p["source"] for p in gh.review_requested(["team"])] == ["team"]


def node(n, requested):
    return {
        "url": f"https://github.com/a/b/pull/{n}",
        "number": n,
        "title": "t",
        "isDraft": False,
        "author": {"login": "alex"},
        "repository": {"nameWithOwner": "a/b"},
        "labels": {"nodes": []},
        "reviewRequests": {"nodes": [{"requestedReviewer": {"login": r}} for r in requested]},
    }


def test_re_requested_reviews_are_found_even_though_search_misses_them():
    # #5478: you requested changes, the author pushed and re-requested you.
    gh = Recording({}, graphql_nodes=[node(5478, ["sam", "me"]), node(5477, ["sam"]), None])
    got = gh.review_requested(["direct"])
    assert [(p["number"], p["source"], p["author"]) for p in got] == [(5478, "direct", "alex")]


def test_direct_search_and_re_request_are_deduplicated():
    gh = Recording({"user-review-requested:@me": [pr(5478)]}, graphql_nodes=[node(5478, ["me"])])
    assert len(gh.review_requested(["direct"])) == 1

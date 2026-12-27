"""GitHub account search and per-repository actions stay inside the installation."""

import json

import httpx
from bridge_fixture import (
    GH_REPO,
    GITHUB,
    TOKEN,
    BridgeCase,
    github_reply,
    membership,
    pull,
)


def search(*rows):
    return {"total_count": len(rows), "items": list(rows), "incomplete_results": False}


class GitHubAccount(BridgeCase):
    def list_pulls(self, **filters):
        return self.call("github/pulls:list", GITHUB, {"owner": "example", **filters})

    def test_account_default_search_filters_uninstalled_public_repositories_before_paging(self):
        repositories = membership("Demo", "work", "disabled")
        repositories["repositories"][-1]["disabled"] = True
        items = search(
            pull(repo="other"),
            pull(owner="another"),
            pull(repo="disabled"),
            pull(repo="demo"),
            pull(repo="work"),
            pull(repo="demo", number=4),
        )
        self.reply = lambda request: httpx.Response(
            200, json=items if request.url.path == "/search/issues" else repositories
        )
        result = self.list_pulls(per_page=2)
        self.assertEqual(result.status_code, 200)
        rows = result.json()["upstream"]
        self.assertEqual([pr["repo"] for pr in rows], ["Demo", "work"])
        self.assertEqual(rows[1]["html_url"], "https://github.com/example/work/pull/9")
        self.assertNotIn("private", result.text)
        self.assertEqual(
            [call.url.path for call in self.calls],
            ["/user/installations/71/repositories", "/search/issues"],
        )
        self.assertEqual(self.calls[1].url.params["q"], "is:pr user:example is:open")
        self.assertEqual(self.calls[1].url.params["sort"], "updated")
        self.assertEqual(self.calls[1].url.params["order"], "desc")
        self.assertTrue(all(call.headers["Authorization"] == "Bearer " + TOKEN for call in self.calls))
        second = self.list_pulls(per_page=2, page=2)
        self.assertEqual(
            [row["html_url"] for row in second.json()["upstream"]],
            ["https://github.com/example/demo/pull/4"],
        )

    def test_organization_state_and_branch_qualifiers(self):
        self.reply = lambda request: httpx.Response(
            200,
            json=(
                search(pull(state="closed"))
                if request.url.path == "/search/issues"
                else membership("demo", kind="Organization")
            ),
        )
        for state, clause in (("all", ""), ("closed", " is:closed")):
            result = self.list_pulls(state=state, direction="asc", head="team/x", base="main")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(
                self.calls[-1].url.params["q"], f"is:pr org:example{clause} head:team/x base:main"
            )
            self.assertEqual(self.calls[-1].url.params["order"], "asc")
        for bad in [{"head": "main org:other"}, {"base": "main OR is:issue"}, {"page": 1001}]:
            self.assertEqual(self.list_pulls(**bad).status_code, 422)
        self.assertEqual(sum(call.url.path == "/search/issues" for call in self.calls), 2)

    def test_paginated_membership_and_single_search_for_many_repositories(self):
        def reply(request):
            if request.url.path == "/search/issues":
                return httpx.Response(200, json=search(pull(repo="last")))
            page = request.url.params["page"]
            names = [f"repo-{i}" for i in range(100)] if page == "1" else ["last"]
            return httpx.Response(200, json=membership(*names, total=101))

        self.reply = reply
        result = self.list_pulls()
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["upstream"][0]["repo"], "last")
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(
            [call.url.params["page"] for call in self.calls if call.url.path.endswith("/repositories")],
            ["1", "2"],
        )

    def test_search_distinguishes_merge_requirements_reviewers_authors_and_assignees(self):
        self.reply = lambda request: httpx.Response(
            200,
            json=(
                search(pull(repo="outside"), pull(repo="demo"))
                if request.url.path == "/search/issues"
                else membership("demo", kind="Organization")
            ),
        )
        for choice, clause in (
            ("required", "review:required"),
            ("requested", "user-review-requested:@me"),
            ("unreviewed", "review:none"),
            ("authored", "author:@me"),
            ("assigned", "assignee:@me"),
        ):
            with self.subTest(choice=choice):
                result = self.list_pulls(pull_filter=choice)
                self.assertEqual(result.status_code, 200)
                page = result.json()["upstream"]
                self.assertEqual(page["pull_filter"], choice)
                self.assertEqual([pr["repo"] for pr in page["pulls"]], ["demo"])
                request = self.calls[-1]
                self.assertEqual(request.url.params["q"], f"is:pr org:example is:open {clause}")
                self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)

    def test_filtered_single_repo_requires_membership_and_refuses_other_installed_results(self):
        response = search()
        self.reply = lambda request: httpx.Response(
            200,
            json=response if request.url.path == "/search/issues" else membership("Demo", "work"),
        )
        result = self.list_pulls(repo="unknown", pull_filter="required")
        self.assertEqual(result.status_code, 403)
        self.assertEqual(len(self.calls), 1)
        result = self.list_pulls(repo="demo", pull_filter="requested")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["upstream"], {"pull_filter": "requested", "pulls": []})
        self.assertEqual(
            self.calls[-1].url.params["q"], "is:pr repo:example/Demo is:open user-review-requested:@me"
        )
        response = search(pull(repo="work"))
        result = self.list_pulls(repo="demo", pull_filter="requested")
        self.assertEqual(result.status_code, 502)
        self.assertNotIn("Sample", result.text)

    def test_filtered_repository_past_first_membership_page(self):
        def reply(request):
            if request.url.path == "/search/issues":
                return httpx.Response(200, json=search(pull(repo="last")))
            names = [f"repo-{i}" for i in range(100)] if request.url.params["page"] == "1" else ["last"]
            return httpx.Response(200, json=membership(*names, total=101))

        self.reply = reply
        result = self.list_pulls(repo="last", pull_filter="unreviewed")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["upstream"]["pulls"][0]["repo"], "last")
        self.assertEqual([call.url.params["page"] for call in self.calls], ["1", "2", "1"])

    def test_bad_filter_cannot_inject_or_drop_search_scope(self):
        for choice in ("review-requested:other", "assigned OR org:other", "", True, ["authored"]):
            self.assertEqual(self.list_pulls(pull_filter=choice).status_code, 422)
        for state in ("closed", "all"):
            self.assertEqual(self.list_pulls(pull_filter="requested", state=state).status_code, 422)
        self.assertFalse(self.calls)

    def test_account_search_continues_when_first_search_page_is_outside_installation(self):
        def reply(request):
            if request.url.path != "/search/issues":
                return github_reply(request)
            page = request.url.params["page"]
            rows = [pull(number=i, repo="uninstalled") for i in range(1, 101)] if page == "1" else [pull()]
            return httpx.Response(200, json={**search(*rows), "total_count": 101})

        self.reply = reply
        result = self.list_pulls(per_page=5)
        self.assertEqual(result.status_code, 200)
        self.assertEqual([row["repo"] for row in result.json()["upstream"]], ["demo"])
        self.assertEqual([call.url.params["page"] for call in self.calls], ["1", "1", "2"])

    def test_old_repo_target_bad_installation_id_and_malformed_bodies_fail_before_lookup(self):
        for target in [
            GH_REPO,
            {**GITHUB, "repo": "demo"},
            *({**GITHUB, "installation_id": bad} for bad in (7, "", "-1", "0", "7/../8", "07")),
        ]:
            self.assertEqual(self.call("github/pulls:list", target, GH_REPO).status_code, 400)
        for changes in (
            {"owner": "other"},
            {"installation_id": "71"},
            {"repo": None},
            {"repo": "."},
            {"repo": ""},
            {"repo": "../other"},
            {"repo": "demo?x=1"},
        ):
            self.assertIn(self.list_pulls(**changes).status_code, (403, 422))
        for endpoint in ("pulls:get", "pulls/comments:create"):
            for body in ({"owner": "example", "pull_number": 3}, GH_REPO, {**GH_REPO, "pull_number": True}):
                result = self.call("github/" + endpoint, GITHUB, {**body, "body": "Hello"})
                self.assertEqual(result.status_code, 422)
        self.assertFalse(self.calls)

    def test_stale_membership_foreign_owner_and_incomplete_pages_never_reach_a_repository(self):
        self.reply = github_reply
        self.assertEqual(self.list_pulls(repo="demo").status_code, 200)
        self.calls.clear()
        for data, status in (
            (membership("different"), 403),
            (membership("demo", owner="other"), 403),
            (membership("demo", kind="Unknown"), 502),
            (membership("demo", total=2), 502),
            ({"repositories": []}, 502),
            (membership(), 403),
        ):
            self.reply = lambda request: httpx.Response(200, json=data)
            self.assertEqual(self.list_pulls(repo="demo").status_code, status)
        self.assertTrue(all(call.url.path.endswith("/repositories") for call in self.calls))

    def test_incomplete_or_inconsistent_search_cannot_report_success(self):
        for data in (
            {**search(), "incomplete_results": True},
            {**search(), "total_count": 2},
            search({**pull(), "pull_request": None}),
            search({**pull(), "number": 7}),
            search({**pull(), "repository_url": "https://api.github.com/repos/example/other"}),
        ):
            self.reply = lambda request: (
                httpx.Response(200, json=data)
                if request.url.path == "/search/issues"
                else github_reply(request)
            )
            result = self.list_pulls()
            self.assertEqual(result.status_code, 502)
            self.assertNotIn("Sample", result.text)

    def test_comment_never_posts_to_an_ordinary_issue_moved_pr_or_wrong_pull_number(self):
        body = {**GH_REPO, "pull_number": 9, "body": "Reviewed"}
        for response, code in (
            (httpx.Response(404, json={"message": "No PR"}), 404),
            (httpx.Response(200, json=pull(number=6)), 502),
            (httpx.Response(200, json={**pull(), "base": {"repo": {"full_name": "another/demo"}}}), 502),
            (
                httpx.Response(
                    200, json={**pull(), "html_url": "https://github.com/example/demo/issues/9"}
                ),
                502,
            ),
        ):
            self.reply = lambda request: (
                github_reply(request) if request.url.path.endswith("/repositories") else response
            )
            self.assertEqual(self.call("github/pulls/comments:create", GITHUB, body).status_code, code)
        self.assertTrue(all(call.method == "GET" for call in self.calls))
        self.reply = github_reply
        self.assertEqual(self.call("github/pulls/comments:create", GITHUB, body).status_code, 201)
        self.assertEqual(self.calls[-2].url.path, "/repos/example/demo/pulls/9")
        self.assertEqual(self.calls[-1].url.path, "/repos/example/demo/issues/9/comments")
        self.assertEqual(json.loads(self.calls[-1].content), {"body": "Reviewed"})

    def test_recent_authored_includes_closed_and_open(self):
        self.reply = lambda request: httpx.Response(
            200, json=search(pull(repo="demo")) if request.url.path == "/search/issues" else membership("demo"))
        for bad in ({"state": "open"}, {"state": "all", "direction": "asc"}):
            self.assertEqual(self.list_pulls(pull_filter="recent_authored", **bad).status_code, 422)
        out = self.list_pulls(pull_filter="recent_authored", state="all")
        self.assertEqual(out.status_code, 200)
        self.assertEqual(out.json()["upstream"]["pull_filter"], "recent_authored")
        self.assertRegex(self.calls[-1].url.params["q"], r"^is:pr user:example author:@me updated:>=\d{4}-\d\d-\d\dT")

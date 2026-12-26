"""All provider calls are intercepted at the HTTP transport."""

import asyncio
import json

import httpx
from bridge_fixture import (
    AUTH,
    GCAL,
    GH_REPO,
    GITHUB,
    JIRA,
    TOKEN,
    BridgeCase,
    context,
    github_reply,
    main,
    membership,
)


class PersonalProviders(BridgeCase):
    def test_all_routes_require_service_auth_and_strict_context(self):
        path = "/personal/github/pulls:list"
        valid = context(GITHUB)
        for auth in (None, ("wrong", "auth")):
            result = self.client.post(path, auth=auth, headers=valid, json=GH_REPO)
            self.assertEqual(result.status_code, 401)
        for headers in [
            {},
            {"X-Provider-Target": valid["X-Provider-Target"]},
            {"X-Provider-Token": TOKEN},
            {**valid, "X-Provider-Target": "not-base64!"},
            [*valid.items(), ("X-Provider-Token", TOKEN)],
            [*valid.items(), ("X-Provider-Target", valid["X-Provider-Target"])],
            context({}),
            context(GCAL),
            context({**GITHUB, "token": TOKEN}),
            context({**GITHUB, "repo": ".."}),
            context(GITHUB, ""),
            context(GITHUB, "Bearer " + TOKEN),
            context(GITHUB, "ghp_example"),
            context(GITHUB, "ghs_example"),
            context(GITHUB, "ghr_example"),
            context(GITHUB, "github_pat_example"),
        ]:
            result = self.client.post(path, auth=AUTH, headers=headers, json=GH_REPO)
            self.assertEqual(result.status_code, 400)
            self.assertNotIn(TOKEN, result.text)
        self.assertEqual(
            self.client.post("/github/pulls:list", auth=AUTH, headers=valid, json=GH_REPO).status_code, 404
        )
        self.assertEqual(
            self.call("jira/issues:search", {**JIRA, "cloud_id": "../foreign"}, {}).status_code, 400
        )
        self.assertEqual(self.call("gcal/events:list", {"calendar_id": "../other"}, {}).status_code, 400)
        self.assertFalse(self.calls)

    def test_github_reads_and_write_match_the_selected_repository(self):
        for endpoint, body in [
            ("pulls:list", {}),
            ("pulls:get", {"pull_number": 9}),
            ("pulls/comments:create", {"pull_number": 9, "body": "Hello"}),
        ]:
            self.reply = github_reply
            for mismatch in [{"owner": "other"}, {"repo": "elsewhere"}]:
                wrong = {**GH_REPO, **body, **mismatch}
                self.assertEqual(self.call("github/" + endpoint, GITHUB, wrong).status_code, 403)
            result = self.call("github/" + endpoint, GITHUB, {**GH_REPO, **body})
            self.assertEqual(result.status_code, 201 if endpoint.endswith(":create") else 200)
            self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(
            [str(r.url).split("?")[0] for r in self.calls if "/repos/" in r.url.path],
            [
                "https://api.github.com/repos/example/demo/pulls",
                "https://api.github.com/repos/example/demo/pulls/9",
                "https://api.github.com/repos/example/demo/pulls/9",
                "https://api.github.com/repos/example/demo/issues/9/comments",
            ],
        )
        for request in self.calls:
            self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
            self.assertNotIn("X-Provider-Token", request.headers)
            self.assertNotIn("X-Provider-Target", request.headers)

    def test_jira_cloud_project_jql_and_aliases(self):
        self.reply = lambda request: httpx.Response(
            200,
            json={
                "key": "ABC-3",
                "fields": {"project": {"key": "ABC"}},
                "issues": [{"key": "ABC-3"}],
            },
        )
        create = {"issuetype": "Task", "summary": "Example"}
        for action, body in [
            (":search", {"jql": "project = OTHER"}),
            (":search", {"project": "KAN"}),
            (":create", {**create, "project": "KAN"}),
            ("/comments:list", {"issue_id": "123"}),
            ("/comments:add", {"issue_id": "KAN-3", "body": "Example"}),
        ]:
            self.assertEqual(self.call("jira/issues" + action, JIRA, body).status_code, 403)
        self.assertFalse(self.calls)
        result = self.call("jira/issues:search", JIRA, {"text": 'x" OR project = "KAN'})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(
            self.calls[0].url.params["jql"],
            'project = "ABC" AND text ~ "x\\" OR project = \\"KAN" ORDER BY created DESC',
        )
        self.assertEqual(self.call("jira/issues:create", JIRA, create).status_code, 200)
        self.assertEqual(json.loads(self.calls[-1].content)["fields"]["project"]["key"], "ABC")
        for action, extra in [("list", {}), ("add", {"body": "Hello"})]:
            result = self.call("jira/issues/comments:" + action, JIRA, {"issue_id": "abc-3", **extra})
            self.assertEqual(result.status_code, 200)
            self.assertTrue(self.calls[-1].url.path.endswith("/issue/ABC-3/comment"))
        for request in self.calls:
            self.assertTrue(
                str(request.url).startswith(
                    "https://api.atlassian.com/ex/jira/" + JIRA["cloud_id"] + "/rest/api/3/"
                )
            )
            self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
        self.reply = lambda request: httpx.Response(
            200, json={"key": "BAD-2", "issues": [{"key": "BAD-2"}]}
        )
        moved = self.call("jira/issues/comments:add", JIRA, {"issue_id": "ABC-3", "body": "Test"})
        self.assertEqual(moved.status_code, 403)
        self.assertEqual(self.calls[-1].method, "GET")
        self.assertEqual(self.call("jira/issues:search", JIRA, {}).status_code, 502)

    def test_calendar_requires_exact_id_and_quotes_path(self):
        event = {"summary": "Event", "start": "2026-03-08T11:00:00Z", "end": "2026-03-08T12:00:00Z"}
        for action, data in [("list", {}), ("create", event)]:
            path = "gcal/events:" + action
            self.assertEqual(self.call(path, GCAL, data).status_code, 403)
            self.assertEqual(self.call(path, GCAL, {**data, "calendarId": "primary"}).status_code, 403)
            result = self.call(path, GCAL, {**data, "calendarId": GCAL["calendar_id"]})
            self.assertEqual(result.status_code, 200)
        self.assertEqual(len(self.calls), 2)
        for request in self.calls:
            self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
            self.assertTrue(
                str(request.url).startswith(
                    "https://www.googleapis.com/calendar/v3/calendars/test%23holiday%40group.v.calendar.google.com/events"
                )
            )

    def test_parallel_requests_keep_tokens_and_cookies_separate(self):
        def reply(request):
            owner = request.headers["authorization"].split("oauth-")[-1]
            if request.headers["authorization"] == "Bearer " + TOKEN:
                owner = "example"
            data = membership("demo", owner=owner) if request.url.path.endswith("/repositories") else []
            return httpx.Response(200, json=data, headers={"Set-Cookie": "example=private"})

        self.reply = reply

        async def concurrent():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), base_url="http://test", auth=AUTH
            ) as client:

                async def fetch(user):
                    target = {**GITHUB, "owner": user}
                    return await client.post(
                        "/personal/github/pulls:list",
                        json={**GH_REPO, "owner": user},
                        headers=context(target, "oauth-" + user),
                    )

                return await asyncio.gather(fetch("one"), fetch("two"))

        self.assertEqual([response.status_code for response in asyncio.run(concurrent())], [200, 200])
        self.assertEqual(self.call("github/pulls:list", GITHUB, GH_REPO).status_code, 200)
        self.assertEqual(len(self.calls), 6)
        for request in self.calls:
            self.assertNotIn("cookie", request.headers)
            if "/repos/" not in request.url.path:
                continue
            owner = request.url.path.split("/")[2]
            token = TOKEN if owner == "example" else "oauth-" + owner
            self.assertEqual(request.headers["authorization"], "Bearer " + token)
            self.assertNotIn("cookie", request.headers)

    def test_no_owner_or_public_fallback_retries_redirects_or_private_errors(self):
        target = {**GITHUB, "owner": "CoetBoet68"}
        repo = {"owner": "CoetBoet68", "repo": "thesis-api"}
        for status in (401, 302, 429, 500, 200):
            self.reply = lambda request: httpx.Response(
                status, text="private-provider-error", headers={"location": "https://example.invalid/"}
            )
            endpoint = "github/pulls:list" if status == 401 else "github/pulls/comments:create"
            result = self.call(endpoint, target, {**repo, "pull_number": 1, "body": "test"})
            self.assertEqual(result.status_code, status if status in (401, 429, 500) else 502)
            self.assertNotIn("private-provider-error", result.text)
        self.assertEqual(len(self.calls), 5)
        self.reply = lambda request: httpx.Response(200, json=[{"title": TOKEN}])
        self.assertEqual(self.call("github/pulls:list", target, repo).status_code, 502)
        invalid = self.call("github/pulls:get", target, {**repo, "pull_number": "private-input"})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn("private-input", invalid.text)
        for private in (
            TOKEN,
            context(target)["X-Provider-Target"],
            "private-provider-error",
            "private-input",
        ):
            self.assertNotIn(private, self.logs.getvalue())

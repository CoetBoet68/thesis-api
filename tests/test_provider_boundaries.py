"""Deployment settings cannot reinstate shared routes or anonymous GitHub reads."""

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
)

ROUTES = [
    ("github/pulls:list", GITHUB, GH_REPO),
    ("github/pulls:get", GITHUB, {**GH_REPO, "pull_number": 9}),
    ("github/pulls/comments:create", GITHUB, {**GH_REPO, "pull_number": 9, "body": "Hello"}),
    ("jira/issues:search", JIRA, {}),
    ("jira/issues:create", JIRA, {"summary": "Example", "issuetype": "Story"}),
    ("jira/issues/comments:list", JIRA, {"issue_id": "ABC-3"}),
    ("jira/issues/comments:add", JIRA, {"issue_id": "ABC-3", "body": "Hello"}),
    ("gcal/events:list", GCAL, {"calendarId": GCAL["calendar_id"]}),
    (
        "gcal/events:create",
        GCAL,
        {
            "calendarId": GCAL["calendar_id"],
            "summary": "Test",
            "start": "2026-03-08T11:00:00Z",
            "end": "2026-03-08T12:00:00Z",
        },
    ),
]


class ProviderBoundaries(BridgeCase):
    def test_only_personal_routes_and_health_are_mounted(self):
        expected = {"/personal/" + endpoint for endpoint, _, _ in ROUTES}
        self.assertEqual({route.path for route in main.app.routes}, expected | {"/healthz"})
        for endpoint, target, body in ROUTES:
            with self.subTest(endpoint=endpoint):
                for headers in ({}, context(target)):
                    response = self.client.post("/" + endpoint, auth=AUTH, headers=headers, json=body)
                    self.assertEqual(response.status_code, 404)
        self.assertFalse(self.calls)

    def test_each_personal_call_requires_both_service_auth_and_provider_context(self):
        for endpoint, target, body in ROUTES:
            with self.subTest(endpoint=endpoint):
                path = "/personal/" + endpoint
                rejected = self.client.post(path, headers=context(target), json=body)
                self.assertEqual(rejected.status_code, 401)
                self.assertEqual(rejected.headers["www-authenticate"], "Basic")
                for headers in (
                    {},
                    {"X-Provider-Token": TOKEN},
                    {"X-Provider-Target": context(target)["X-Provider-Target"]},
                ):
                    rejected = self.client.post(
                        path, auth=AUTH, headers=headers, json={**body, "token": TOKEN}
                    )
                    self.assertEqual(rejected.status_code, 400)
                    self.assertNotIn(TOKEN, rejected.text)
        self.assertFalse(self.calls)

    def test_rejected_oauth_never_retries_with_a_shared_or_anonymous_token(self):
        self.reply = lambda request: httpx.Response(401, json={"message": "provider-only"})
        for name in ("api", "bert", "fe", "history", "infra", "llm", "mappers"):
            target = {**GITHUB, "owner": "CoetBoet68"}
            for endpoint in ("pulls:list", "pulls:get"):
                result = self.call(
                    "github/" + endpoint,
                    target,
                    {"owner": "CoetBoet68", "repo": "thesis-" + name, "pull_number": 1},
                )
                self.assertEqual(result.status_code, 401)
                self.assertNotIn("www-authenticate", result.headers)
                self.assertNotIn("provider-only", result.text)
        self.assertEqual(len(self.calls), 14)
        self.assertTrue(all(call.headers.get("authorization") == "Bearer " + TOKEN for call in self.calls))

    def test_github_reads_preserve_filters_and_authenticated_mode(self):
        self.reply = github_reply
        result = self.call("github/pulls:list", GITHUB, {**GH_REPO, "state": "all", "per_page": 2})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["x-github-read-mode"], "authenticated")
        self.assertEqual(result.json()["upstream"][0]["title"], "Sample")
        self.assertNotIn("private", result.json()["upstream"][0])
        self.assertEqual(self.calls[-1].url.params["state"], "all")
        self.assertEqual(self.calls[-1].url.params["per_page"], "2")

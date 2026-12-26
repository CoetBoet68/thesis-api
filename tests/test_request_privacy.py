"""Private request contents and provider errors stay out of responses and local logs."""

import base64
import logging
from unittest.mock import patch

import httpx
from bridge_fixture import (
    AUTH,
    GH_REPO,
    GITHUB,
    TOKEN,
    BridgeCase,
    context,
    github_reply,
    main,
    membership,
)

PATH = "/personal/github/pulls:list"


class RequestPrivacyTests(BridgeCase):
    def test_missing_login_blocks_integrations_but_keeps_health_check(self):
        for user, password in [(None, None), ("user", ""), (None, "pass")]:
            with patch.multiple(main, BASIC_USER=user, BASIC_PASS=password):
                self.assertEqual(self.client.get("/healthz").text, "ok")
                result = self.call("github/pulls:list", GITHUB, GH_REPO)
                self.assertEqual(result.status_code, 503)
                self.assertIn("not configured", result.json()["detail"])
        self.assertFalse(self.calls)

    def test_duplicate_or_invalid_authorization_always_fails_closed(self):
        valid = "Basic " + base64.b64encode(":".join(AUTH).encode()).decode()
        for auth_headers in (
            ["Basic !invalid!"],
            ["Basic /w=="],
            ["Bearer " + TOKEN],
            [valid, valid],
        ):
            headers = [*context(GITHUB).items(), *(("Authorization", value) for value in auth_headers)]
            result = self.client.post(PATH, headers=headers, json=GH_REPO)
            self.assertEqual(result.status_code, 401)
            self.assertEqual(result.headers["www-authenticate"], "Basic")
        self.assertFalse(self.calls)

    def test_authentication_and_redacted_logging(self):
        target = {**GITHUB, "owner": "example-owner"}
        self.reply = lambda request: httpx.Response(
            200,
            json=membership("example-repo", owner="example-owner")
            if request.url.path.endswith("/repositories")
            else [],
        )
        result = self.client.post(
            PATH + "?private-query",
            auth=AUTH,
            headers={**context(target), "Cookie": "example-cookie", "X-Trace-Id": "client-trace"},
            json={"owner": "example-owner", "repo": "example-repo"},
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["x-trace-id"], "client-trace")
        self.assertEqual(result.json()["upstream"], [])
        self.assertEqual(result.json()["meta"]["trace_id"], "client-trace")
        self.assertEqual(self.client.get("/private-path").status_code, 404)
        logs = self.logs.getvalue()
        self.assertIn("upstream.done", logs)
        self.assertIn(PATH, logs)
        credential = base64.b64encode(":".join(AUTH).encode()).decode()
        for value in (
            credential,
            "authorization",
            "example-cookie",
            "private-query",
            "client-trace",
            "example-owner",
            "example-repo",
            "private-path",
            TOKEN,
            context(target)["X-Provider-Target"],
        ):
            self.assertNotIn(value, logs)
        for name in ("uvicorn.access", "httpx", "httpcore"):
            self.assertFalse(logging.getLogger(name).isEnabledFor(logging.INFO))

    def test_private_provider_error_is_not_echoed_or_logged(self):
        def fail(request):
            raise RuntimeError("private-error")

        self.reply = fail
        result = self.call("github/pulls:list", GITHUB, GH_REPO)
        self.assertEqual(result.status_code, 500)
        self.assertEqual(result.json()["error"], "internal_error")
        self.assertNotIn("private-error", result.text)
        self.assertNotIn("private-error", self.logs.getvalue())
        self.assertIn("RuntimeError", self.logs.getvalue())

    def test_bad_upstream_json_and_escaped_token_never_reach_the_caller(self):
        escaped = TOKEN.replace("-", r"\u002d")
        for content in ('[{"title":"' + escaped + '"}]', "[null]", "{}", "not-json"):
            self.reply = lambda request: (
                github_reply(request)
                if request.url.path.endswith("/repositories")
                else httpx.Response(200, text=content)
            )
            result = self.call("github/pulls:list", GITHUB, GH_REPO)
            self.assertEqual(result.status_code, 502)
            self.assertNotIn(TOKEN, result.text)
        self.assertNotIn(TOKEN, self.logs.getvalue())

    def test_timeout_does_not_repeat_an_uncertain_write(self):
        def timeout(request):
            if request.method == "GET":
                return github_reply(request)
            raise httpx.ReadTimeout("private-error", request=request)

        self.reply = timeout
        result = self.call(
            "github/pulls/comments:create", GITHUB, {**GH_REPO, "pull_number": 3, "body": "Hello"}
        )
        self.assertEqual(result.status_code, 502)
        self.assertEqual([call.method for call in self.calls], ["GET", "GET", "POST"])
        self.assertNotIn("private-error", result.text + self.logs.getvalue())

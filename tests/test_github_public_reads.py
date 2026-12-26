"""Verify GitHub public-read policy with a fake transport and synthetic tokens."""

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

with patch.dict(os.environ, clear=True), patch("dotenv.load_dotenv", return_value=False):
    from app import main
    from app.core import config
    from app.http import client as upstream


class PublicReadTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {"THESIS_PUBLIC_GITHUB_READS": "1"}))
        self.enterContext(patch.multiple(main, BASIC_USER="mock", BASIC_PASS="pass"))
        self.enterContext(patch.object(config, "GITHUB_TOKEN", ""))
        self.enterContext(patch.object(upstream, "_client", None))
        self.requests = []
        self.auth_status = 401
        self.public_status = 200

        async def send(transport, request):
            self.requests.append(request)
            if "authorization" in request.headers:
                return httpx.Response(self.auth_status, json={}, headers={"set-cookie": "private=mock"})
            return httpx.Response(self.public_status, json=[] if request.url.path.endswith("/pulls") else {},
                                  headers={"location": "https://example.invalid/"})

        self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send))
        self.client = self.enterContext(TestClient(main.app))
        self.target = {"owner": "CoetBoet68", "repo": "thesis-bert"}

    def call(self, endpoint="pulls:list", **fields):
        return self.client.post("/github/" + endpoint, auth=("mock", "pass"),
                                json={**self.target, **fields})

    def test_explicit_opt_in_and_exact_allowlist(self):
        for flag in ("", "0", "true"):
            with patch.dict(os.environ, THESIS_PUBLIC_GITHUB_READS=flag):
                self.assertEqual(self.call().status_code, 500)
        for values in ({"owner": "other"}, {"repo": "thesis-other"}, {"repo": "thesis-api.git"}):
            self.assertEqual(self.call(**values).status_code, 500)
        self.assertEqual(self.client.post("/github/pulls:list", json=self.target).status_code, 401)
        self.assertFalse(self.requests)
        for suffix in ("api", "bert", "fe", "history", "infra", "llm", "mappers"):
            result = self.call(owner="coetboet68", repo="thesis-" + suffix)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.headers["X-GitHub-Read-Mode"], "public-no-token")
        self.assertEqual(len(self.requests), 7)
        self.assertTrue(all(r.method == "GET" and "authorization" not in r.headers for r in self.requests))

    def test_401_retry_is_isolated_and_preserves_filters(self):
        config.GITHUB_TOKEN = "mock-token"
        result = self.call(state="all", per_page=1)
        first, second = self.requests
        self.assertEqual(first.headers["authorization"], "Bearer mock-token")
        self.assertNotIn("authorization", second.headers)
        self.assertNotIn("cookie", second.headers)
        self.assertEqual(first.url, second.url)
        self.assertEqual(second.url.params["per_page"], "1")
        self.assertEqual(result.headers["X-GitHub-Read-Mode"], "public-after-401")
        self.assertEqual(result.json()["meta"]["retries"], 1)

    def test_only_401_retries_and_no_following_redirects(self):
        config.GITHUB_TOKEN = "mock-token"
        for status in (200, 403, 404):
            self.auth_status = status
            result = self.call("pulls:get", pull_number=1)
            self.assertEqual(result.status_code, status)
            self.assertEqual(result.headers["X-GitHub-Read-Mode"], "authenticated")
        self.auth_status = 401
        self.assertEqual(self.call(repo="unlisted").status_code, 401)
        self.assertEqual(len(self.requests), 4)
        self.public_status = 302
        result = self.call("pulls:get", pull_number=1)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(len(self.requests), 6)
        self.assertEqual(str(self.requests[-1].url),
                         "https://api.github.com/repos/CoetBoet68/thesis-bert/pulls/1")

    def test_no_anonymous_comments_or_unsafe_paths(self):
        for repo in ("..", "nested/repo", "thesis-api?x", "thesis-api%2fother", "thesis-api#"):
            self.assertEqual(self.call(repo=repo).status_code, 422)
        self.assertEqual(self.call(owner="CoetBoet68/other").status_code, 422)
        self.assertEqual(self.call("pulls:get", pull_number=-1).status_code, 422)
        endpoint = "pulls/comments:create"
        self.assertEqual(self.call(endpoint, pull_number=1, body="mock").status_code, 500)
        self.assertFalse(self.requests)
        config.GITHUB_TOKEN = "mock-token"
        self.assertEqual(self.call(endpoint, pull_number=1, body="mock").status_code, 401)
        self.assertEqual([r.method for r in self.requests], ["POST"])
        self.assertIn("authorization", self.requests[0].headers)

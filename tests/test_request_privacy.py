"""Exercise the API locally without loading a real .env or calling a provider."""

import base64
import io
import logging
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


class RequestPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.logs = self.enterContext(redirect_stdout(io.StringIO()))
        self.client = self.enterContext(TestClient(main.app))
        self.enterContext(patch.object(config, "GITHUB_TOKEN", "fake-token"))
        self.body = {"owner": "example-owner", "repo": "example-repo"}
        self.auth = ("example-user", "example-password")

    def configure_login(self):
        self.enterContext(patch.object(main, "BASIC_USER", self.auth[0]))
        self.enterContext(patch.object(main, "BASIC_PASS", self.auth[1]))

    def test_missing_login_blocks_integrations_but_keeps_health_check(self):
        self.assertIsNone(main.BASIC_USER)
        self.assertIsNone(main.BASIC_PASS)
        self.assertEqual(self.client.get("/healthz").text, "ok")
        for user, password in [(None, None), ("user", ""), (None, "pass")]:
            with patch.multiple(main, BASIC_USER=user, BASIC_PASS=password):
                result = self.client.post("/github/pulls:list", auth=self.auth, json=self.body)
                self.assertEqual(result.status_code, 503)
                self.assertIn("not configured", result.json()["detail"])

    def test_authentication_and_redacted_logging(self):
        self.configure_login()
        for headers in ({}, {"Authorization": "Basic !invalid!"}):
            result = self.client.post("/github/pulls:list", headers=headers, json=self.body)
            self.assertEqual(result.status_code, 401)
        wrong = self.client.post("/github/pulls:list", auth=("incorrect", "pass"), json=self.body)
        self.assertEqual(wrong.status_code, 401)

        def fake_provider(request):
            self.assertEqual(request.headers["Authorization"], "Bearer fake-token")
            return httpx.Response(200, json=[])

        transport = httpx.MockTransport(fake_provider)
        with patch.object(upstream, "_client", httpx.AsyncClient(transport=transport)):
            result = self.client.post(
                "/github/pulls:list?private-query",
                auth=self.auth,
                headers={"Cookie": "example-cookie", "X-Trace-Id": "client-trace"},
                json=self.body,
            )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["x-trace-id"], "client-trace")
        self.assertEqual(result.json()["upstream"], [])
        self.assertEqual(result.json()["meta"]["trace_id"], "client-trace")
        self.assertEqual(self.client.get("/private-path").status_code, 404)
        logs = self.logs.getvalue()
        self.assertIn("upstream.done", logs)
        self.assertIn("/github/pulls:list", logs)
        credential = base64.b64encode(":".join(self.auth).encode()).decode()
        for value in (credential, "authorization", "example-cookie", "private-query",
                      "client-trace", "example-owner", "example-repo", "private-path", "fake-token"):
            self.assertNotIn(value, logs)
        for name in ("uvicorn.access", "httpx", "httpcore"):
            self.assertFalse(logging.getLogger(name).isEnabledFor(logging.INFO))

    def test_private_provider_error_is_not_echoed_or_logged(self):
        self.configure_login()
        with patch.object(upstream, "get_client", side_effect=RuntimeError("private-error")):
            result = self.client.post("/github/pulls:list", auth=self.auth, json=self.body)
        self.assertEqual(result.status_code, 500)
        self.assertEqual(result.json()["error"], "internal_error")
        self.assertNotIn("private-error", result.text)
        self.assertNotIn("private-error", self.logs.getvalue())
        self.assertIn("RuntimeError", self.logs.getvalue())

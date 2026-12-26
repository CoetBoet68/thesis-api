"""Authenticated personal routes with a fake network and no deployment settings."""

import asyncio
import base64
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

with patch.dict(os.environ, clear=True), patch("dotenv.load_dotenv", return_value=False):
    from app import main

AUTH = ("test-bridge", "test-password")
GITHUB = {"owner": "example", "repo": "demo"}
JIRA = {"cloud_id": "db3de831-6ab5-42ec-a52e-b758da755123", "project": "ABC"}
GCAL = {"calendar_id": "test#holiday@group.v.calendar.google.com"}
TOKEN = "mock-oauth-value"


def context(target, token=TOKEN):
    encoded = base64.urlsafe_b64encode(json.dumps(target).encode()).decode()
    return {"X-Provider-Token": token, "X-Provider-Target": encoded}


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.logs = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.multiple(main, BASIC_USER=AUTH[0], BASIC_PASS=AUTH[1]))
        # Legacy deployment settings must have no effect on a personal operation.
        self.enterContext(
            patch.dict(
                os.environ,
                THESIS_PUBLIC_GITHUB_READS="1",
                JIRA_PROJECT_KEY="KAN",
                JIRA_STORY_TYPE="Feature",
                JIRA_BASE_URL="https://unused.invalid",
                GITHUB_TOKEN="legacy-github",
                JIRA_EMAIL="owner@example.invalid",
                JIRA_API_TOKEN="legacy-jira",
                GOOGLE_SA_KEY_JSON="invalid-credential",
            )
        )
        self.calls = []
        self.reply = lambda request: httpx.Response(200, json={})

        async def send(transport, request):
            self.calls.append(request)
            await asyncio.sleep(0)
            return self.reply(request)

        self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send))
        self.client = self.enterContext(TestClient(main.app))

    def call(self, endpoint, target, body):
        return self.client.post("/personal/" + endpoint, auth=AUTH, headers=context(target), json=body)

"""Verify Jira project boundaries with synthetic requests and no external I/O."""

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

with patch.dict(os.environ, clear=True), patch("dotenv.load_dotenv", return_value=False):
    from app import main
    from app.routers import jira


class JiraProjectTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, JIRA_PROJECT_KEY="KAN", JIRA_STORY_TYPE="Story"))
        self.enterContext(patch.multiple(main, BASIC_USER="mock", BASIC_PASS="pass"))
        self.enterContext(patch.object(jira, "JIRA_BASE_URL", "https://example.invalid"))
        self.enterContext(patch.object(jira, "jira_headers", return_value={}))
        self.upstream = self.enterContext(patch.object(jira, "call_upstream"))
        self.reply({})
        self.client = self.enterContext(TestClient(main.app))

    def reply(self, body):
        self.upstream.return_value = (httpx.Response(200, json=body), 0.0, 0)

    def call(self, endpoint, **fields):
        return self.client.post("/jira/issues" + endpoint, auth=("mock", "pass"), json=fields)

    def test_search_is_always_bound_and_counts_returned_page(self):
        self.reply({"issues": [{"key": "KAN-1"}, {"key": "KAN-2"}], "isLast": False})
        for filters in ({}, {"issue_types": ["all"]}, {"project": "CPG", "jql": "project = CPG"}):
            with self.subTest(filters=filters):
                result = self.call(":search", **filters)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["upstream"]["total"], 2)
                self.assertEqual(self.upstream.await_args.kwargs["params"]["jql"],
                                 'project = "KAN" ORDER BY created DESC')

    def test_search_filters_remain_quoted_and_explicit_total_is_preserved(self):
        self.reply({"total": 9, "issues": [{"key": "KAN-1"}]})
        result = self.call(":search", text='x" OR project = "CPG', created_from="2025-03-01",
                           issue_types=["story", "Feature", "Bug"])
        self.assertEqual(result.json()["upstream"]["total"], 9)
        self.assertEqual(self.upstream.await_args.kwargs["params"]["jql"],
                         'project = "KAN" AND text ~ "x\\" OR project = \\"CPG" '
                         'AND created >= "2025-03-01" AND issuetype in ("Bug", "Story") '
                         'ORDER BY created DESC')

    def test_create_defaults_to_configured_project_and_rejects_mismatches(self):
        issue = {"summary": "Example", "issuetype": "Feature"}
        self.assertEqual(self.call(":create", project="CPG", **issue).status_code, 403)
        self.upstream.assert_not_awaited()
        for extra in ({}, {"project": "kan"}):
            self.assertEqual(self.call(":create", **issue, **extra).status_code, 200)
            fields = self.upstream.await_args.kwargs["json"]["fields"]
            self.assertEqual(fields["project"]["key"], "KAN")
            self.assertEqual(fields["issuetype"]["name"], "Story")

    def test_comments_require_matching_issue_keys(self):
        for action, method, fields in (("list", "GET", {}), ("add", "POST", {"body": "Hello"})):
            endpoint = "/comments:" + action
            for bad in ("CPG-1", "KANOTHER-2", "123", "KAN-1/../CPG-1", "KAN-1%2F",
                        "KAN-1?query", "KAN-1#fragment", "KAN-1\n"):
                with self.subTest(action=action, issue_id=bad):
                    self.assertIn(self.call(endpoint, issue_id=bad, **fields).status_code, (400, 403))
            self.upstream.assert_not_awaited()
            self.assertEqual(self.call(endpoint, issue_id="kan-1", **fields).status_code, 200)
            self.assertEqual(self.upstream.await_args.args,
                             (method, "https://example.invalid/rest/api/3/issue/KAN-1/comment"))
            self.upstream.reset_mock()

    def test_invalid_server_configuration_fails_closed(self):
        with patch.dict(os.environ, JIRA_PROJECT_KEY='KAN" OR project = "CPG'):
            self.assertEqual(self.call(":search").status_code, 503)
            self.assertEqual(self.call(":create", summary="Test", issuetype="Bug").status_code, 503)
            self.assertEqual(self.call("/comments:list", issue_id="KAN-1").status_code, 503)
        with patch.dict(os.environ, JIRA_STORY_TYPE="unexpected"):
            self.assertEqual(self.call(":search", issue_types=["story"]).status_code, 503)
        self.upstream.assert_not_awaited()

    def test_unscoped_defaults_preserve_legacy_behavior_and_validate_paths(self):
        del os.environ["JIRA_PROJECT_KEY"], os.environ["JIRA_STORY_TYPE"]
        issue = {"summary": "Test", "issuetype": "story"}
        self.assertEqual(self.call(":create", **issue).status_code, 400)
        self.assertEqual(self.call("/comments:list", issue_id="../issue").status_code, 400)
        self.upstream.assert_not_awaited()
        self.assertEqual(self.call(":create", project="CPG", **issue).status_code, 200)
        self.assertEqual(self.upstream.await_args.kwargs["json"]["fields"]["issuetype"]["name"],
                         "Feature")
        self.assertEqual(self.call(":search").status_code, 200)
        self.assertEqual(self.upstream.await_args.kwargs["params"]["jql"], "ORDER BY created DESC")
        self.assertEqual(self.call("/comments:list", issue_id="123").status_code, 200)

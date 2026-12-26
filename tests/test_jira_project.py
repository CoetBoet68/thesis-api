"""Jira must always use the selected cloud and project."""

import json

import httpx
from bridge_fixture import JIRA, BridgeCase


class JiraProjectTests(BridgeCase):
    def test_search_is_always_bound_and_counts_returned_page(self):
        self.reply = lambda request: httpx.Response(
            200,
            json={
                "issues": [{"key": "ABC-1"}, {"key": "ABC-2"}],
                "isLast": False,
            },
        )
        for filters in ({}, {"issue_types": ["all"]}):
            with self.subTest(filters=filters):
                result = self.call("jira/issues:search", JIRA, filters)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()["upstream"]["total"], 2)
                self.assertEqual(self.calls[-1].url.params["jql"], 'project = "ABC" ORDER BY created DESC')

    def test_search_preserves_explicit_total_and_personal_issue_types(self):
        self.reply = lambda request: httpx.Response(200, json={"issues": [{"key": "ABC-2"}], "total": 9})
        result = self.call(
            "jira/issues:search",
            JIRA,
            {
                "created_from": "2026-03-01",
                "issue_types": ["story", "Feature", "Bug"],
            },
        )
        self.assertEqual(result.json()["upstream"]["total"], 9)
        self.assertEqual(
            self.calls[-1].url.params["jql"],
            'project = "ABC" AND created >= "2026-03-01" '
            'AND issuetype in ("Bug", "Feature", "Story") ORDER BY created DESC',
        )

    def test_personal_creation_ignores_legacy_project_and_type_settings(self):
        self.reply = lambda request: httpx.Response(201, json={"key": "ABC-1"})
        for issue_type in ("Story", "Feature", "Task", "Bug"):
            result = self.call(
                "jira/issues:create", JIRA, {"summary": "Sample", "issuetype": issue_type.lower()}
            )
            self.assertEqual(result.status_code, 201)
            fields = json.loads(self.calls[-1].content)["fields"]
            self.assertEqual(fields["project"]["key"], "ABC")
            self.assertEqual(fields["issuetype"]["name"], issue_type)

    def test_comments_reject_paths_and_unscoped_or_foreign_keys_before_lookup(self):
        for action, fields in (("list", {}), ("add", {"body": "Example"})):
            for bad in (
                "KAN-1",
                "ABCOTHER-2",
                "123",
                "ABC-1/../ABC-1",
                "ABC-1%2F",
                "ABC-1?query",
                "ABC-1#fragment",
                "ABC-1\n",
            ):
                with self.subTest(action=action, issue_id=bad):
                    result = self.call("jira/issues/comments:" + action, JIRA, {"issue_id": bad, **fields})
                    self.assertIn(result.status_code, (400, 403))
        self.assertFalse(self.calls)

    def test_comments_require_current_issue_key_and_project_before_writing(self):
        for wrong_key, wrong_project in (("ABC-2", "ABC"), ("ABC-1", "OTHER")):
            self.reply = lambda request: httpx.Response(
                200,
                json={
                    "key": wrong_key,
                    "fields": {"project": {"key": wrong_project}},
                },
            )
            result = self.call("jira/issues/comments:add", JIRA, {"issue_id": "ABC-1", "body": "Hello"})
            self.assertEqual(result.status_code, 403)
        self.assertEqual([request.method for request in self.calls], ["GET", "GET"])

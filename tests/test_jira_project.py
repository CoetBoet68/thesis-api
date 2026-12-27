"""Jira must always use the selected cloud and project."""

import json

import httpx
from bridge_fixture import JIRA, TOKEN, BridgeCase


class JiraProjectTests(BridgeCase):
    def test_exact_issue_returns_only_the_requested_current_key_and_fields(self):
        self.reply = lambda request: httpx.Response(200, json={
            "key": "ABC-32", "fields": {
                "project": {"key": "ABC"}, "status": {"name": "Blocked"},
                "summary": "Check the queue", "description": "Unrequested content",
            },
        })
        result = self.call("jira/issues:search", JIRA, {"issue_id": "abc-32"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["upstream"], {
            "issue_id": "ABC-32", "total": 1,
            "issues": [{"key":"ABC-32", "summary":"Check the queue", "status":"Blocked"}],
        })
        request, = self.calls
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.path, "/ex/jira/" + JIRA["cloud_id"] + "/rest/api/3/issue/ABC-32")
        self.assertEqual(dict(request.url.params), {"fields": "project,summary,status"})
        self.assertEqual(request.headers["Authorization"], "Bearer " + TOKEN)

    def test_invalid_key_or_mixed_filters_never_widen_a_search(self):
        for key in ("KAN-32", "ABC-32/../OTHER", "ABC-32\n", "32", "ABC-0", None, "", 42):
            result = self.call("jira/issues:search", JIRA, {"issue_id": key})
            self.assertIn(result.status_code, (403, 422))
        for filters in ({"assigned_to_me": True}, {"text": "query"}, {"issue_types": ["Task"]},
                        {"fields": ["description"]}, {"created_from": "2026-01-01"}):
            result = self.call("jira/issues:search", JIRA, {"issue_id": "ABC-32", **filters})
            self.assertEqual(result.status_code, 422)
        self.assertFalse(self.calls)

    def test_exact_issue_rejects_moved_renamed_missing_and_malformed_issues(self):
        for key, project, status in (
            ("ABC-33", "ABC", 403), ("ABC-32", "OTHER", 403), ("XYZ-32", "XYZ", 403),
            ("ABC-32", None, 403), ("ABC-32", "ABC", 502),
        ):
            self.reply = lambda request: httpx.Response(200, json={
                "key": key, "fields": {"project": {"key": project}, "summary": "Hidden value"},
            })
            result = self.call("jira/issues:search", JIRA, {"issue_id": "ABC-32"})
            self.assertEqual(result.status_code, status)
            self.assertNotIn("Hidden value", result.text)
        self.reply = lambda request: httpx.Response(404, json={"message": "Hidden value"})
        result = self.call("jira/issues:search", JIRA, {"issue_id": "ABC-32"})
        self.assertEqual(result.status_code, 404)
        self.assertNotIn("Hidden value", result.text)
        self.assertTrue(all(call.url.path.endswith("/issue/ABC-32") for call in self.calls))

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

    def test_calendar_dates_include_both_days_and_never_lose_the_upper_bound(self):
        self.reply = lambda request: httpx.Response(200, json={"issues": []})
        for lo, hi, start, end in [
            ("2028-02-29", "2028-02-29", "2028-02-29", "2028-03-01"),
            ("2027-12-31T00:00:00Z", "2027-12-31T23:59:59Z", "2027-12-31", "2028-01-01"),
            ("2026-02-04", "2026-02-01", "2026-02-01", "2026-02-05"),
        ]:
            with self.subTest(lo=lo, hi=hi):
                result = self.call("jira/issues:search", JIRA, {"created_from": lo, "created_to": hi})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(
                    self.calls[-1].url.params["jql"],
                    f'project = "ABC" AND created >= "{start}" AND created < "{end}" ORDER BY created DESC',
                )
        for when in ("2027-02-29", "9999-12-31"):
            self.assertEqual(self.call("jira/issues:search", JIRA, {"created_to": when}).status_code, 422)
        self.assertEqual(len(self.calls), 3)

    def test_comment_sort_preserves_the_requested_direction(self):
        self.reply = lambda request: httpx.Response(
            200, json={"key": "ABC-3", "fields": {"project": {"key": "ABC"}}, "comments": []},
        )
        for value, expected in ((None, None), ("created", "created"), ("created ASC", "created"),
                                ("created DESC", "-created"), ("-created", "-created")):
            result = self.call("jira/issues/comments:list", JIRA, {"issue_id": "ABC-3", "orderBy": value})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(self.calls[-1].url.params.get("orderBy"), expected)
        count = len(self.calls)
        invalid = self.call("jira/issues/comments:list", JIRA, {"issue_id": "ABC-3", "orderBy": "bogus"})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(len(self.calls), count)

    def test_assigned_tasks_use_authenticated_jira_identity_and_selected_project(self):
        self.reply = lambda request: httpx.Response(200, json={"issues": []})
        foreign = self.call("jira/issues:search", JIRA, {"assigned_to_me": True, "project": "FOREIGN"})
        self.assertEqual(foreign.status_code, 403)
        self.assertFalse(self.calls)
        result = self.call("jira/issues:search", JIRA, {
            "assigned_to_me": True, "issue_types": ["Task"], "assignee": "other",
        })
        self.assertEqual(self.calls[-1].url.params["jql"],
                         'project = "ABC" AND assignee = currentUser() AND issuetype in ("Task") ORDER BY created DESC')
        self.assertEqual(result.json()["upstream"], {"issues": [], "total": 0, "assigned_to_me": True})
        for invalid in ("true", "other", None, 1):
            self.assertEqual(self.call("jira/issues:search", JIRA, {"assigned_to_me": invalid}).status_code, 422)
        self.assertEqual(len(self.calls), 1)
        ordinary = self.call("jira/issues:search", JIRA, {})
        self.assertNotIn("assigned_to_me", ordinary.json()["upstream"])
        self.assertNotIn("assignee", self.calls[-1].url.params["jql"])

    def test_scoped_work_filters(self):
        self.reply = lambda request: httpx.Response(200, json={"issues": [], "isLast": True})
        for mode, clause in (
            ("outstanding", "assignee = currentUser() AND statusCategory != Done"),
            ("unassigned_created", "creator = currentUser() AND assignee is EMPTY AND statusCategory != Done"),
            ("recent", "(creator = currentUser() OR assignee = currentUser()) AND updated >= -14d"),
        ):
            result = self.call("jira/issues:search", JIRA, {"work_view": mode, "maxResults": 25})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()["upstream"]["work_view"], mode)
            self.assertEqual(self.calls[-1].url.params["jql"],
                             f'project = "ABC" AND {clause} ORDER BY updated DESC, key DESC')
        for bad in ({"work_view": None}, {"work_view": "all"}, {"text": "test"},
                    {"issue_id": "ABC-32"}, {"assigned_to_me": True}):
            self.assertEqual(self.call("jira/issues:search", JIRA, {"work_view": "recent", **bad}).status_code, 422)
        self.assertEqual(len(self.calls), 3)

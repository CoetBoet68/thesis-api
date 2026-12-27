from unittest import TestCase
import bridge_fixture  # loads the synthetic environment before app imports
from app.routers.gcal import GCalListBody, _normalize_time_range


class CalendarRangeTests(TestCase):
    def test_upcoming_returns_next_items_across_days(self):
        start = "2030-10-10T12:00:00Z"
        body = GCalListBody(calendarId="example", timeMin=start, maxResults=2)
        normalized = _normalize_time_range(body)
        self.assertEqual(normalized.timeMin, start)
        self.assertIsNone(normalized.timeMax)
        self.assertEqual(normalized.maxResults, 2)

    def test_explicit_interval_is_unchanged(self):
        start, end = "2030-10-11T00:00:00Z", "2030-10-12T00:00:00Z"
        body = GCalListBody(calendarId="example", timeMin=start, timeMax=end)
        normalized = _normalize_time_range(body)
        self.assertEqual((normalized.timeMin, normalized.timeMax), (start, end))

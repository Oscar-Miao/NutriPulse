from collections import deque
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

from app.shared import observability


class ObservabilityTest(unittest.TestCase):
    def test_diagnostics_drop_records_older_than_fourteen_days(self):
        old = {'at': (datetime.now(timezone.utc) - timedelta(days=15)).isoformat(), 'request_id': 'expired'}
        with patch.object(observability, '_events', deque([old], maxlen=500)):
            observability.record_request('fresh', 'GET', '/health', 200, 1)
            result = observability.recent_requests()
        self.assertEqual(result['retained'], 1)
        self.assertEqual(result['events'][0]['request_id'], 'fresh')

    def test_failure_log_preserves_cause_and_call_sites_without_private_values(self):
        private_value = "secret-token-and-health-input"
        try:
            exec(compile('raise ValueError("secret-token-and-health-input")',
                         "C:/private-personal-folder/adapter.py", "exec"))
        except ValueError as cause:
            try:
                raise RuntimeError(private_value) from cause
            except RuntimeError as error:
                with self.assertLogs("app.shared.observability", level="ERROR") as captured:
                    observability.log_failure("Test failure", error, request_id="request-123")
        output = "\n".join(captured.output)
        for expected in ("RuntimeError", "ValueError", "adapter.py", "request-123", "'line':"):
            self.assertIn(expected, output)
        for private in (private_value, "private-personal-folder", "C:/", "C:\\"):
            self.assertNotIn(private, output)

    def test_bounded_redacted_ring_and_newest_first(self):
        with patch.object(observability, "_events", deque(maxlen=500)):
            for index in range(501):
                observability.record_request(str(index), "GET",
                    "/api/v1/meals/private-id?token=secret", 200, 0.25)
            result = observability.recent_requests(2)
        self.assertEqual(result["retained"], 500)
        self.assertEqual([event["request_id"] for event in result["events"]], ["500", "499"])
        self.assertEqual(result["events"][0]["module"], "nutrition")
        self.assertNotIn("secret", str(result))
        self.assertNotIn("private-id", str(result))


if __name__ == "__main__":
    unittest.main()

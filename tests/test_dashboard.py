"""History maths for the dashboard: power cuts vs sensor blips, and the events file."""
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import dashboard  # noqa: E402


def ev(t, event, **fields):
    return {"t": t, "event": event, **fields}


class SummaryTests(unittest.TestCase):
    def test_short_outages_are_blips_not_cuts(self):
        now = time.time()
        events = [ev(now - 500, "lost"), ev(now - 400, "restored", duration_s=100.0),  # a real cut
                  ev(now - 300, "lost"), ev(now - 299, "restored", duration_s=0.8),    # blip
                  ev(now - 200, "paused"),
                  ev(now - 100, "lost"), ev(now - 98, "restored", duration_s=2.0)]     # blip
        s = dashboard.summary(events, now, blip_s=30)
        self.assertEqual((s["outages_total"], s["blips_total"]), (1, 2))
        self.assertEqual((s["downtime_total_s"], s["longest_s"]), (100.0, 100.0))
        self.assertEqual(s["blip_frozen_s"], 2.8)
        self.assertEqual([e["event"] for e in s["recent"]], ["paused", "restored", "lost"])

    def test_outage_cut_short_by_a_restart_leaves_no_stray_line(self):
        now = time.time()
        events = [ev(now - 90, "lost"),                                   # watcher restarted here
                  ev(now - 50, "lost"), ev(now - 49, "restored", duration_s=1.0)]
        self.assertEqual(dashboard.summary(events, now, 30)["recent"], [])

    def test_ongoing_outage_counts_once_it_outlasts_a_blip(self):
        now = time.time()
        events = [ev(now - 40, "lost")]
        self.assertEqual(dashboard.summary(events, now, 30, ongoing_since=now - 10)["outages_total"], 0)
        self.assertEqual(dashboard.summary(events, now, 30, ongoing_since=now - 40)["outages_total"], 1)


class EventsFileTests(unittest.TestCase):
    def test_each_event_is_forced_to_disk_and_read_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "events.jsonl")
            with mock.patch("os.fsync") as fsync:
                dashboard.record(path, "lost")
            self.assertTrue(fsync.called)
            self.assertEqual([e["event"] for e in dashboard.read_events(path)], ["lost"])
            dashboard.record(path, "restored", duration_s=1.5)     # changed file: read again
            self.assertEqual([e["event"] for e in dashboard.read_events(path)], ["lost", "restored"])

    def test_missing_file_is_empty_history(self):
        self.assertEqual(dashboard.read_events("/nonexistent/events.jsonl"), [])


if __name__ == "__main__":
    unittest.main()

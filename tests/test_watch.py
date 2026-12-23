"""State-machine tests for mains_watch. Run with: python3 -m unittest discover -s tests"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import mains_watch as m  # noqa: E402


def run_seq(seq, hibernate_after=600):
    m.HIBERNATE_AFTER = hibernate_after
    m.OUTAGE_CONFIRM, m.RESTORE_AFTER = 3, 0.5      # 3 misses; steps are 3 s apart, so 2 hits restore
    w = m.Watcher()
    out, t = [], 0.0
    for sensor, router in seq:
        out.append(w.step(sensor, router, t))
        t += 3.0
    return out


OK = (True, True)


class WatcherTests(unittest.TestCase):
    def test_steady_state_no_actions(self):
        self.assertTrue(all(a is None for a in run_seq([OK] * 20)))

    def test_router_also_silent_never_switches(self):
        self.assertTrue(all(a is None for a in run_seq([(False, False)] * 20)))

    def test_brief_flicker_no_action(self):
        self.assertTrue(all(a is None for a in run_seq([(False, True)] * 2 + [OK] * 5)))

    def test_power_saver_on_third_miss(self):
        r = run_seq([OK] * 2 + [(False, True)] * 3)
        self.assertEqual(r[-1], "POWER_SAVER")
        self.assertIsNone(r[-2])
        self.assertIsNone(r[-3])

    def test_hibernate_once_after_timeout(self):
        r = run_seq([OK] * 2 + [(False, True)] * 260)
        self.assertEqual(r.count("HIBERNATE"), 1)
        self.assertEqual(r.count("POWER_SAVER"), 1)

    def test_restore_needs_two_consecutive_hits(self):
        seq = ([OK] * 2 + [(False, True)] * 3 + [OK]
               + [(False, True)] + [OK] * 2)
        r = run_seq(seq)
        self.assertEqual(r.count("NORMAL"), 1)
        self.assertEqual(r[-1], "NORMAL")

    def test_restore_waits_for_half_a_second_of_steady_replies(self):
        m.OUTAGE_CONFIRM, m.RESTORE_AFTER, m.HIBERNATE_AFTER = 3, 0.5, None
        w, t = m.Watcher(), 0.0
        for _ in range(3):
            w.step(False, True, t)
            t += 0.125
        self.assertTrue(w.on_battery)
        out = []
        for _ in range(6):
            out.append(w.step(True, True, t))
            t += 0.125
        self.assertEqual(out.index("NORMAL"), 4)         # 4 x 0.125 s = 0.5 s after the first reply

    def test_a_gap_restarts_the_restore_wait(self):
        m.OUTAGE_CONFIRM, m.RESTORE_AFTER, m.HIBERNATE_AFTER = 3, 0.5, None
        w, t = m.Watcher(on_battery=True), 0.0
        for ok in (True, True, True, False, True, True, True):   # 0.375 s, gap, then 0.375 s
            self.assertIsNone(w.step(ok, True, t))
            t += 0.125

    def test_hibernate_disabled(self):
        self.assertNotIn("HIBERNATE",
                         run_seq([OK] * 2 + [(False, True)] * 260, hibernate_after=None))


class FakeStream:
    """Stands in for netutil.IcmpStream: reply times and counts per host."""
    def __init__(self):
        self.last, self.count, self.now = {}, {}, 0.0

    def alive(self, host, within):
        return self.now - self.last.get(host, -1e9) < within

    def reply(self, host, t):
        self.last[host] = t
        self.count[host] = self.count.get(host, 0) + 1


class StreamCheckTests(unittest.TestCase):
    def setUp(self):
        self.s = FakeStream()
        self.c = m.StreamCheck(self.s, "S", "R", silent_after=0.25, every=0.01)

    def run_for(self, start, end, sensor=True, router=True):
        """Tick every 10 ms from start to end; return the (sensor_ok, router_ok) verdicts."""
        out, i = [], 0
        while start + i * 0.01 < end - 1e-9:
            t = start + i * 0.01
            self.s.now = t
            if sensor:
                self.s.reply("S", t)
            if router:
                self.s.reply("R", t)
            out.append(self.c.check())
            i += 1
        return out

    def test_cut_needs_the_router_answering_through_the_silence(self):
        self.run_for(0, 1)
        v = self.run_for(1, 1.5, sensor=False)            # sensor dies, router keeps answering
        first = v.index((False, True))
        self.assertTrue(24 <= first <= 26, first)          # called after ~0.25 s of silence
        self.assertEqual(v[-1], (False, True))

    def test_this_pcs_own_wifi_hiccup_is_not_a_cut(self):
        self.run_for(0, 1)
        v = self.run_for(1, 1.6, sensor=False, router=False)        # our Wi-Fi stalls 0.6 s
        v += self.run_for(1.6, 1.62, sensor=False)                 # router's reply lands first
        v += self.run_for(1.62, 2)                                 # then the sensor's
        self.assertFalse(any(s is False and r is True for s, r in v))


if __name__ == "__main__":
    unittest.main()

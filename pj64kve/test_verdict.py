"""Tests for verdict.classify_match. Fixtures (never committed) are the .rmgr files an
integration run made for 67a0ba010102; they are copied into a temp dir.
Run: python3 -I pj64kve/test_verdict.py"""
import copy
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "pj64k-archive"))
import rmgr  # noqa: E402
import tape as tapemod  # noqa: E402
import verdict  # noqa: E402

import test_runner as tr  # noqa: E402

FIXTURES, KREC, HAVE = tr.FIXTURES, tr.KREC, tr.HAVE


@unittest.skipUnless(HAVE, "private krec and .rmgr fixture not available")
class VerdictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="verdict-")
        cls.path = os.path.join(cls.tmp, "67a0ba010102-4.rmgr")
        shutil.copy(os.path.join(FIXTURES, "67a0ba010102-4.rmgr"), cls.path)
        with open(KREC, "rb") as f:
            cls.tape = tapemod.build_tape(f.read(), cf=2)
        cls.rows = verdict.tape_words(cls.tape)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def classify(self, m=None, **kw):
        return verdict.classify_match(m or self.path, self.tape, 4, rows=self.rows, **kw)

    def test_match_4_is_good(self):
        r = self.classify()
        self.assertEqual(r["category"], "good", r)
        self.assertEqual(r["reasons"], [])
        d = r["details"]
        self.assertTrue(d["go_basis"].startswith("aligned"))
        self.assertLess(abs(d["length_diff"]), 100)
        self.assertEqual(d["heuristic"]["verdict"], "good")

    def test_truncated_by_2000_frames_is_doubtful_length_mismatch(self):
        m = rmgr.load(self.path)
        cut = 2000
        keep = m.final_frame - cut
        for p in range(4):
            st = m.states[p]
            for name in rmgr.STATE_COLUMNS:
                setattr(st, name, getattr(st, name)[:keep])
            m.inputs[p] = [e for e in m.inputs[p] if e[0] < keep]
        m.final_frame = keep
        r = self.classify(m)
        self.assertEqual(r["category"], "doubtful")
        self.assertIn("length_mismatch", r["reasons"])

    def test_cpu_seat_is_skipped(self):
        m = rmgr.load(self.path)
        m.slot_types[1] = 1
        r = self.classify(m)
        self.assertEqual(r["category"], "skipped")

    def test_run_problems_are_reasons(self):
        r = self.classify(run={"abnormal": True, "abnormal_detail": "TIMEOUT", "failed_reads": 2})
        self.assertEqual(r["category"], "doubtful")
        self.assertIn("abnormal_playback_end", r["reasons"])
        self.assertIn("failed_reads", r["reasons"])

    def test_no_results_screen(self):
        m = rmgr.load(self.path)
        m.end_reason = 0
        real = verdict.check.estimate_match_length
        verdict.check.estimate_match_length = lambda rows, n, go: (real(rows, n, go)[0], "eof")
        try:
            self.assertIn("no_results_screen", self.classify(m)["reasons"])
        finally:
            verdict.check.estimate_match_length = real

    def test_abort_end_is_good_with_no_contest_flag(self):
        m = rmgr.load(self.path)
        m.end_reason = 0
        real = verdict.check.estimate_match_length
        try:
            for mode in ("abort", "quiet"):
                verdict.check.estimate_match_length = lambda rows, n, go, _m=mode: (real(rows, n, go)[0], _m)
                r = self.classify(m)
                self.assertNotIn("no_results_screen", r["reasons"])
                self.assertIn("no_contest", r["flags"])
            verdict.check.estimate_match_length = lambda rows, n, go: (real(rows, n, go)[0], "eof")
            r = self.classify(m)
            self.assertIn("no_results_screen", r["reasons"])
            self.assertEqual(r["flags"], [])
        finally:
            verdict.check.estimate_match_length = real

    def test_player_drop_inside_the_match(self):
        t = copy.copy(self.tape)
        t.events = list(self.tape.events)
        go = self.classify()["details"]["go_idx"]
        # insert a drop record in the middle of the match
        seen = 0
        for i, ev in enumerate(t.events):
            if isinstance(ev, tapemod.Values):
                seen += 1
                if seen == go + 3000:
                    t.events.insert(i, tapemod.Drop(b"x", 2))
                    break
        rows = verdict.tape_words(t)
        r = verdict.classify_match(self.path, t, 4, rows=rows)
        self.assertIn("player_drop", r["reasons"])

    def test_three_player_match_is_flagged_unverified_without_changing_category(self):
        self.assertFalse(self.classify()["unverified"])
        m = rmgr.load(self.path)
        m.slot_types[2] = 0
        m.states[2] = copy.deepcopy(m.states[0])
        r = self.classify(m)
        self.assertTrue(r["unverified"])
        self.assertEqual(r["details"]["heuristic"]["verdict"], "unverified")
        self.assertNotIn("desync_heuristic", r["reasons"])

    def test_heuristic_file_is_the_frozen_one(self):
        self.assertTrue(verdict.heuristic_is_frozen())

    def test_ports_summary(self):
        r = self.classify()
        ports = [p for p in r["details"]["ports"] if p["seated"]]
        self.assertEqual(len(ports), 2)
        self.assertTrue(all(p["non_neutral_input"] for p in ports))
        self.assertEqual(sorted(p["falls"] for p in ports), [2, 3])


if __name__ == "__main__":
    unittest.main()

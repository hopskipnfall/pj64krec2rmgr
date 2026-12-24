import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tape  # noqa: E402
convert = tape.convert
import localconfig  # noqa: E402

KREC_DIR = os.environ.get("PJ64KREC_SAMPLES") or localconfig.get_path("tests", "krec_samples")


def load(sid):
    p = os.path.join(KREC_DIR, sid + ".krec")
    if not KREC_DIR or not os.path.exists(p):
        raise unittest.SkipTest("private krec %s.krec not available (set PJ64KREC_SAMPLES)" % sid)
    with open(p, "rb") as f:
        return f.read()


def roundtrip(t):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.tape")
        tape.write_tape(t, p)
        return tape.read_tape(p)


class TapeTests(unittest.TestCase):
    def test_values_roundtrip_67a0(self):
        k = load("67a0ba010102")
        t = tape.build_tape(k)
        self.assertEqual(roundtrip(t), t)

    def test_values_match_krec_records(self):
        k = load("67a0ba010102")
        _, recs = convert.parse_pj64k(k)
        want = [r for t, r in recs if t == 1]
        got = [e.data for e in tape.build_tape(k).events if isinstance(e, tape.Values)]
        self.assertEqual(len(got), len(want))
        self.assertEqual(b"".join(got), b"".join(want))
        self.assertEqual(got, want)
        self.assertTrue(any(len(r) == 0 for r in want))

    def test_cf_67a0_is_2(self):
        t = tape.build_tape(load("67a0ba010102"))
        self.assertEqual(t.cf, 2)
        self.assertTrue(t.cf_source)
        self.assertEqual(tape.build_tape(load("67a0ba010102"), cf=3).cf_source, "argument")

    def test_cf1_session(self):
        # state.jsonl records cf 1; the nick/chat hints name it
        t = tape.build_tape(load("67b489980202"))
        self.assertEqual(t.cf, 1)
        self.assertIn("hint", t.cf_source)

    def test_drop_event_kept(self):
        k = load("67b489980202")
        _, recs = convert.parse_pj64k(k)
        idx = [(i, r) for i, (t, r) in enumerate(recs) if t == 4]
        self.assertTrue(idx)
        events = tape.build_tape(k).events
        drops = [(i, e) for i, e in enumerate(events) if isinstance(e, tape.Drop)]
        self.assertEqual(len(drops), len(idx))
        # same position among the records, and the same Values count before it
        for (ri, r), (ei, e) in zip(idx, drops):
            self.assertEqual(ri, ei)
            self.assertEqual(sum(1 for t, _ in recs[:ri] if t == 1),
                             sum(1 for x in events[:ei] if isinstance(x, tape.Values)))
            self.assertEqual(e.nick, r.partition(b"\0")[0])

    def test_cp932_names_roundtrip(self):
        names = ["甲", "ﾃｽﾄ｢ｶﾀｶﾅ", "", "abc"]
        t = roundtrip(tape.build_tape(load("67a0ba010102"), names=names))
        self.assertEqual(len(t.names), 4)
        for want, got in zip(names, t.names):
            self.assertEqual(got, want.encode("cp932"))
            self.assertEqual(got.decode("cp932"), want) if want else None

    def test_cheats_match_convert(self):
        for sid in ("67a0ba010102", "67b489980202"):
            k = load(sid)
            _, meta = convert.convert_bytes(k, cf=2)
            want = []
            for ev in meta["timeline"]:
                if ev.get("applied"):
                    for _n, codes in ev["cheats"]:
                        for a, v in codes:
                            if (a, v) not in [(x[0], x[1]) for x in want]:
                                want.append((a, v, 1 if a >> 24 == 0x80 else 2))
            self.assertEqual(tape.build_tape(k).cheats, want)


if __name__ == "__main__":
    unittest.main()

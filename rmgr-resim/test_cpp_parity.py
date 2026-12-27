"""The Python recorder (ssb.Recorder + rmgr_write) against the C++ recorder, byte for byte.

Feeds scenarios.full_session() and, for each Smash Remix version, scenarios.remix_session() (synthetic
per-frame RDRAM sequences) to both and compares each match's
decompressed event stream and header recordedAt. Needs the recorder's C++ sources (env RMGR_CPP_SRC =
Source/RMG-Core of a checkout of hopskipnfall/RMG-K at 3aa0fdcb, see README.md) and g++; skipped when
either is missing. The SessionSettings and player names are fixed to what
cpp_parity/harness.cpp passes.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib

import rmgr_write
import scenarios
import fakejp
import remix
import ssb

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = ("RmgrFormat", "EventBuffer", "RmgrWriter", "Smash64Memory", "Smash64RemixMemory",
           "Smash64Format", "Smash64FrameSampler", "Smash64MatchPrelude", "Smash64Recorder")

PY_META = {
    "good_name": scenarios.JP_GOOD_NAME,
    "client_name": "harness",
    "player_names": ["P1 \u9d3a", "", "Third", ""],
    "session_settings": {"count_per_op": 2, "count_per_op_denom_pot": 0, "si_dma_duration": 2304,
                         "expansion_pak": 1, "save_type": 2, "randomize_interrupt": 0, "save_source": 1,
                         "gfx_plugin": "C:\\emu\\Plugin\\Jabo_Direct3D7.dll", "rsp_plugin": "RSP.dll"},
    "cheats": [(0, 0x810A28F8, 0x0FF0), (1, 0x800A28F7, 0x00FF)],
}


def build_harness(src, out):
    cmd = ["g++", "-std=c++20", "-O1", "-I" + src, os.path.join(HERE, "cpp_parity", "harness.cpp")]
    cmd += [os.path.join(src, "Replay", n + ".cpp") for n in SOURCES] + ["-o", out]
    subprocess.run(cmd, check=True, capture_output=True)


def split_events(raw):
    """-> [(code, payload)] after EventPayloads."""
    n = raw[1]
    sizes = {raw[2 + 3 * i]: raw[3 + 3 * i] | (raw[4 + 3 * i] << 8) for i in range(n)}
    pos, out = 2 + 3 * n, []
    while pos < len(raw):
        code = raw[pos]
        out.append((code, raw[pos + 1:pos + 1 + sizes[code]]))
        pos += 1 + sizes[code]
    return out


REMIX = {"SmashRemix2.0.1": remix.REMIX_201, "SmashRemix2.0.0": remix.REMIX_200, "SmashRemix1.5.2": remix.REMIX_152}


def python_matches(good_name=scenarios.JP_GOOD_NAME):
    layout = REMIX.get(good_name)
    if layout:
        sim = fakejp.new_sim(addrs=ssb.NA, remix_layout=layout)
        scenarios.remix_session(sim, layout)
    else:
        sim = fakejp.new_sim()
        scenarios.full_session(sim)
    out = []
    for i, m in enumerate(sim.rec.matches):
        meta = dict(PY_META, recorded_at_ms=sim.opened_at[i], good_name=good_name)
        data = rmgr_write.serialize_rmgr(m, meta)
        out.append((sim.opened_at[i], zlib.decompress(data[152:]), m))
    return sim, out


class CppParity(unittest.TestCase):
    @staticmethod
    def _skip(why):
        # a skip must be noticed: the C++ comparison did NOT run
        sys.stderr.write("\n*** test_cpp_parity SKIPPED, C++ parity NOT checked: %s ***\n" % why)
        raise unittest.SkipTest(why)

    @classmethod
    def setUpClass(cls):
        src = os.environ.get("RMGR_CPP_SRC", "")
        if not src or not os.path.isfile(os.path.join(src, "Replay", "Smash64Recorder.cpp")):
            cls._skip("C++ recorder sources not found (set RMGR_CPP_SRC, now %r)" % src)
        cls.tmp = tempfile.mkdtemp(prefix="rmgr-parity-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        exe = os.environ.get("RMGR_PARITY_HARNESS") or os.path.join(cls.tmp, "harness")
        if not os.path.exists(exe):
            try:
                build_harness(src, exe)
            except (OSError, subprocess.CalledProcessError) as e:
                cls._skip("cannot build the C++ harness: %s" % e)
        cls.exe = exe
        cls.py, cls.cpp = cls.both(scenarios.JP_GOOD_NAME)

    @classmethod
    def both(cls, good_name):
        sim, py = python_matches(good_name)
        script = os.path.join(cls.tmp, "script.txt")
        with open(script, "w") as f:
            f.write(sim.script_text())
        res = subprocess.run([cls.exe, script, good_name], check=True, capture_output=True, text=True)
        lines = res.stdout.strip().split("\n")
        return py, [(int(lines[i].split()[1]), bytes.fromhex(lines[i + 1])) for i in range(0, len(lines), 2)]

    def test_same_number_of_matches(self):
        self.assertEqual(len(self.py), len(self.cpp))
        self.assertEqual(len(self.py), 5)

    def test_event_streams_identical(self):
        self.compare(self.py, self.cpp)

    def test_smash_remix_event_streams_identical(self):
        for name in REMIX:
            with self.subTest(name):
                py, cpp = self.both(name)
                self.assertEqual((len(py), len(cpp)), (4, 4))
                self.compare(py, cpp)
                groups = [[(p[0], p[1], int.from_bytes(p[4:8], "little")) for c, p in split_events(raw) if c == 0x0F]
                          for _, raw, _ in py]
                self.assertEqual(groups[0], [(0, 0, 79)] * 2 + [(1, 0, 76)] * 2 + [(2, 0, 22)])
                self.assertEqual({g[1] for g in groups[1]}, {1})         # the rematch: read as it opened
                self.assertEqual([g for g in groups[2] if g[0] == 0], [(0, 0, 64)])
                self.assertEqual([g for g in groups[3] if g[0] == 0], [(0, 0, 0)])

    def compare(self, py, cpp):
        for i, ((at_p, raw_p, _), (at_c, raw_c)) in enumerate(zip(py, cpp)):
            self.assertEqual(at_p, at_c, "match %d recordedAt" % (i + 1))
            if raw_p != raw_c:
                ep, ec = split_events(raw_p), split_events(raw_c)
                for k, (a, b) in enumerate(zip(ep, ec)):
                    if a != b:
                        self.fail("match %d: first differing event #%d: python 0x%02X %s != C++ 0x%02X %s"
                                  % (i + 1, k, a[0], a[1].hex(), b[0], b[1].hex()))
                self.fail("match %d: event counts differ: python %d, C++ %d" % (i + 1, len(ep), len(ec)))

    def test_scenario_covers_the_new_events(self):
        codes = [set(c for c, _ in split_events(raw)) for _, raw, _ in self.py]
        self.assertTrue(all(0x0D in c for c in (codes[0], codes[1])))       # PauseFrame
        self.assertTrue(all(0x0C in c for c in codes[:3]))
        negs = 0
        for _, raw, _ in self.py:
            for code, p in split_events(raw):
                if code == 0x03 and int.from_bytes(p[:4], "little", signed=True) < 0:
                    negs += 1
        self.assertGreater(negs, 20)


if __name__ == "__main__":
    unittest.main()

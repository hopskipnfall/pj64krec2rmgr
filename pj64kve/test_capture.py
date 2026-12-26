"""Native test of capture.py's frame loop and ring protocol with a synthetic RDRAM (no emulator).
Run: python3 -I pj64kve/test_capture.py"""
import array
import os
import struct
import sys
import tempfile
import threading
import tracemalloc
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "pj64k-archive"))
import capture  # noqa: E402
import ssb  # noqa: E402
import tape as tapemod  # noqa: E402

MI = 0x80100000          # match info
PO = 0x80101000          # player object
PS = 0x80102000          # player struct


J_NAME = b"Nintendo All-Star! Dairantou Smash Brothers (J)"


def fake_tape(game_name=J_NAME):
    return tapemod.Tape(game_name=game_name, player=1, num_players=2, epoch=1738586625, cf=2, cf_source="argument",
                        names=["甲＠待ち".encode("cp932"), b"", b"", b""],
                        cheats=[(0x810A28F8, 0x0FF0, 2), (0x800A28F7, 0x00FF, 1), (0x12345678, 1, 0)])


def base_mem():
    return ssb.Mem(array.array("I", bytes(capture.RING_RDRAM)))


def set_match(m, status, stocks=(3, 3), seed=None):
    m.w32(ssb.MATCH_INFO_PTR, MI)
    m.w8(MI + ssb.MI_STAGE_ID, 6)
    m.w8(MI + ssb.MI_GAME_TYPE, 2)
    m.w8(MI + ssb.MI_STOCK_COUNT, 3)
    m.w8(MI + ssb.MI_GAME_STATUS, status)
    for port in range(4):
        base = MI + ssb.MI_PORT_BASE + port * ssb.MI_PORT_STRIDE
        seated = port < 2
        m.w8(base + ssb.PORT_SLOT_TYPE, 0 if seated else 2)
        if seated:
            m.w8(base + ssb.PORT_CHAR, 11 if port == 0 else 2)
            m.w8(base + ssb.PORT_STOCKS, stocks[port])
            m.w32(base + ssb.PORT_PLAYER_OBJ, PO)
    m.w32(PO + 0x84, PS)
    if seed is not None:
        m.w32(ssb.RNG_SEED, seed)


class OtherRoms(unittest.TestCase):
    def test_na_tapes_are_read_at_na_addresses(self):
        for game, good in ((b"Super Smash Bros. (U)", b"Super Smash Bros. (U) [!]"), (b"19XXTE 1.6", b"19XX TE 1.6")):
            tp = fake_tape(game)
            tp.cheats = [(0x800A4AD0, 0x0010, 1)]
            with tempfile.TemporaryDirectory() as d:
                cap = capture.Capture(tp, d, "t")
                for i, status in enumerate([0, 0] + [1] * 6 + [5], 1):
                    m = base_mem()
                    m.w8(ssb.NA.current_screen, 0x16)
                    set_match(m, status, stocks=(3, -1 if status == 5 else 3))
                    m.w32(ssb.NA.match_info_ptr, MI)
                    m.w32(ssb.MATCH_INFO_PTR, 0)
                    cap.frame(m, i)
                cap.finish()
                self.assertEqual(len(cap.files), 1)
                with open(cap.files[0], "rb") as f:
                    data = f.read()
                self.assertEqual(data[0x18:0x58].split(b"\0")[0], good)
                self.assertTrue(cap.cheat_check[0]["one_shot"])
                # NA's database section says 4 MB, 19XXTE's 8
                self.assertEqual(cap.session_settings["expansion_pak"], 0 if game.startswith(b"Super") else 1)

    def test_unknown_game_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "unsupported game"):
                capture.Capture(fake_tape(b"x"), d, "t")


class FrameLoop(unittest.TestCase):
    def run_script(self, cap, script):
        """script: list of (screen, status, seed). Fresh memory each frame like a ring slot."""
        for i, (scr, status, seed) in enumerate(script, 1):
            m = base_mem()
            m.w8(ssb.CURRENT_SCREEN, scr)
            m.w32(ssb.RNG_SEED, seed)
            if scr == 0x16:
                set_match(m, status, stocks=(3, -1 if status == 5 else 3), seed=seed)
            cap.frame(m, i)

    def test_one_match(self):
        s0 = 0x11111111
        s1 = ssb.lcg(ssb.lcg(s0))                       # two draws after the scene seed
        script = [(0x1B, 0, 7)] * 3 + [(0x15, 0, 8)] + [(0x16, 0, s0)] + [(0x16, 0, s1)] * 2 \
            + [(0x16, 1, s1)] * 40 + [(0x16, 5, s1)] + [(0x16, 5, s1)] * 2 + [(0x1B, 0, 9)] * 2
        with tempfile.TemporaryDirectory() as d:
            cap = capture.Capture(fake_tape(), d, "t")
            self.run_script(cap, script)
            cap.finish()
            self.assertEqual(len(cap.files), 1)
            with open(cap.files[0], "rb") as f:
                data = f.read()
            magic, version, fam_version = struct.unpack_from("<4sBH", data, 0)
            self.assertEqual((magic, version, fam_version), (b"RMGR", 7, 7))
            self.assertEqual(data[0x08:0x08 + 7], b"smash64")
            client = data[0x08 + 16 + 64:0x08 + 16 + 64 + 32].split(b"\0")[0]
            self.assertTrue(client.startswith(b"PJ64KVE converter 2"))
            self.assertEqual(cap.session_settings["expansion_pak"], 1)
            self.assertEqual(len(cap.rec.matches), 1)
            m = cap.rec.matches[0]
            self.assertEqual((m["end"][2], m["frames"]), (40, []))  # written, then the frames are let go
            self.assertEqual(m["scene_seed"], s0)                 # captured on the switch to 0x16
            self.assertEqual(m["scene_seed_prev"], 8)             # the previous frame's RNG
            self.assertEqual(m["end"][0], 1)                      # normal end
            self.assertEqual(m["placements"][:2], [3, -1])
            self.assertEqual(m["active_cheats"], [(0, 0x810A28F8, 0x0FF0), (0, 0x800A28F7, 0x00FF)])  # width-0 code skipped
            # the body decompresses and the scene seed was accepted (2 draws)
            raw = zlib.decompress(data[152:])
            self.assertGreater(len(raw), 0)
            self.assertIn(b"Jabo_Direct3D7\0", raw)                # plugin ids carry no file extension
            self.assertNotIn(b".dll", raw)

    def test_cheat_check_counts_held_not_held_garbled(self):
        s0 = 0x11111111
        s1 = ssb.lcg(ssb.lcg(s0))
        script = [(0x16, 0, s0)] + [(0x16, 0, s1)] * 2 + [(0x16, 1, s1)] * 10 + [(0x16, 5, s1)] * 2
        with tempfile.TemporaryDirectory() as d:
            cap = capture.Capture(fake_tape(), d, "t")
            for i, (scr, status, seed) in enumerate(script, 1):
                m = base_mem()
                m.w8(ssb.CURRENT_SCREEN, scr)
                set_match(m, status, stocks=(3, -1 if status == 5 else 3), seed=seed)
                m.w16(0x0A28F8, 0x0FF0)                       # 16-bit cheat held
                m.w8(0x0A28F7, 0xFF if i <= 8 else 0x00)      # 8-bit cheat held only for part of the frames
                cap.frame(m, i)
            cap.finish()
            chk = {c["address"]: c for c in cap.cheat_check}
            a, b, g = chk["810A28F8"], chk["800A28F7"], chk["12345678"]
            self.assertEqual((a["not_held"], b["held"] + b["not_held"]), (0, a["held"]))
            self.assertGreaterEqual(a["held"], 10)
            self.assertGreater(b["not_held"], 0)
            self.assertGreater(b["held"], 0)
            self.assertEqual((g["held"], g["not_held"], g["garbled"] > 0), (0, 0, True))

    def test_cheat_check_reports_screen_id_code_as_one_shot(self):
        tp = fake_tape()
        tp.cheats = tp.cheats + [(0x800A2A90, 0x0010, 1)]
        s0 = 0x11111111
        s1 = ssb.lcg(ssb.lcg(s0))
        script = [(0x16, 0, s0)] + [(0x16, 0, s1)] * 2 + [(0x16, 1, s1)] * 6
        with tempfile.TemporaryDirectory() as d:
            cap = capture.Capture(tp, d, "t")
            for i, (scr, status, seed) in enumerate(script, 1):
                m = base_mem()
                m.w8(ssb.CURRENT_SCREEN, scr)
                set_match(m, status, seed=seed)
                cap.frame(m, i)
            c = [x for x in cap.cheat_check if x["address"] == "800A2A90"][0]
            self.assertTrue(c["one_shot"])
            self.assertEqual((c["held"], c["not_held"], c["garbled"]), (0, 0, 0))
            self.assertGreater(c["one_shot_frames"], 0)

    def test_scene_leaves_and_returns_gives_two_matches(self):
        s = 0x22222222
        one = [(0x16, 0, s)] * 2 + [(0x16, 1, s)] * 5 + [(0x16, 5, s)]
        script = one + [(0x1B, 0, 1)] * 2 + one + [(0x1B, 0, 1)]
        with tempfile.TemporaryDirectory() as d:
            cap = capture.Capture(fake_tape(), d, "t")
            self.run_script(cap, script)
            cap.finish()
            self.assertEqual([os.path.basename(f) for f in cap.files], ["t-1.rmgr", "t-2.rmgr"])

    def test_open_match_is_finalized_at_end_of_stream(self):
        s = 0x33333333
        script = [(0x16, 0, s)] * 2 + [(0x16, 1, s)] * 5
        with tempfile.TemporaryDirectory() as d:
            cap = capture.Capture(fake_tape(), d, "t")
            self.run_script(cap, script)
            self.assertEqual(len(cap.files), 0)
            cap.finish()
            self.assertEqual(len(cap.files), 1)
            self.assertEqual(cap.rec.matches[0]["end"][0], 0)     # aborted

    def test_recorded_at_and_names(self):
        cap = capture.Capture(fake_tape(), "/nonexistent", "t")
        meta = cap.build_meta({"open_idx": 600})
        self.assertEqual(meta["recorded_at_ms"], 1738586625 * 1000 + 10000)
        self.assertEqual(meta["player_names"][0], "甲＠待ち")


def run_main(d, producer, extra=()):
    """capture.main() against a ring that `producer(ringpath)` drives from a thread."""
    tp = os.path.join(d, "t.tape")
    tapemod.write_tape(fake_tape(), tp)
    ringpath = os.path.join(d, "r.ring")
    out = os.path.join(d, "out")

    def go():
        for _ in range(500):
            if os.path.exists(ringpath) and os.path.getsize(ringpath) > 0:
                try:
                    r = capture.Ring(ringpath, 4)
                    break
                except AssertionError:
                    pass
            threading.Event().wait(0.01)
        publish = r.publish

        def publish_when_there_is_room(*args):
            # as the plugin does: never overwrite a slot the consumer has not released
            for _ in range(1000):
                if r.get(capture.OFF_PROD) - r.get(capture.OFF_CONS) < r.n:
                    break
                threading.Event().wait(0.01)
            publish(*args)
        r.publish = publish_when_there_is_room
        producer(r)

    th = threading.Thread(target=go)
    th.start()
    rc = capture.main(["--ring", ringpath, "--tape", tp, "--out", out, "--name", "m", "--slots", "4", *extra])
    th.join()
    names = os.listdir(out)
    marker = [n for n in names if n.startswith("RECORDER_")]
    text = ""
    if marker:
        with open(os.path.join(out, marker[0])) as f:
            text = f.read()
    return rc, marker, text, names


class Failures(unittest.TestCase):
    def test_finished_slot_is_recorded(self):
        s = 0x55555555
        frames = [(0x16, 0, s)] * 2 + [(0x16, 1, s)] * 10      # match still open at the tape's end

        def producer(r):
            for i, (scr, status, seed) in enumerate(frames, 1):
                m = base_mem()
                m.w8(ssb.CURRENT_SCREEN, scr)
                m.w32(ssb.RNG_SEED, seed)
                set_match(m, status, seed=seed)
                r.publish(m.w, i, 1 if i == len(frames) else 0, i)
            r.set(capture.OFF_CLOSED, 1)

        with tempfile.TemporaryDirectory() as d:
            rc, marker, text, names = run_main(d, producer)
            self.assertEqual((rc, marker), (0, ["RECORDER_DONE"]), text)
            self.assertIn("frames=%d" % len(frames), text)         # the finished slot went through frame()
            self.assertIn("files=1", text)                         # finalized at end of stream

    def test_frames_after_the_tape_end_are_dropped(self):
        # tape with 8 values records; the emulator keeps publishing (frame index stays 8) until the end grace
        s = 0x66666666
        frames = [(0x16, 0, s)] * 2 + [(0x16, 1, s)] * 10
        tp = fake_tape()
        tp.events = [tapemod.Values(bytes(48)) for _ in range(8)]

        def producer(r):
            for i, (scr, status, seed) in enumerate(frames, 1):
                m = base_mem()
                m.w8(ssb.CURRENT_SCREEN, scr)
                set_match(m, status, seed=seed)
                r.publish(m.w, min(i, 8), 0, i)
            r.set(capture.OFF_CLOSED, 1)

        with tempfile.TemporaryDirectory() as d:
            real = capture.tapemod.read_tape
            capture.tapemod.read_tape = lambda p: tp
            try:
                rc, marker, text, names = run_main(d, producer)
            finally:
                capture.tapemod.read_tape = real
            self.assertEqual((rc, marker), (0, ["RECORDER_DONE"]), text)
            self.assertIn("frames=8 ", text)      # slots 1-8; slots 9-12 (frame index 8 again) drained, not fed

    def _placements(self, d):
        import rmgr
        files = sorted(n for n in os.listdir(os.path.join(d, "out")) if n.endswith(".rmgr"))
        self.assertEqual(len(files), 1)
        with open(os.path.join(d, "out", files[0]), "rb") as f:
            return rmgr.parse(f.read()).placements

    def test_final_stocks_survive_the_slot_being_overwritten_after_the_tape_end(self):
        # stocks (3,3) while recorded; the producer then overwrites the last fed slot (frames after the
        # tape end carry stocks (0,0)) once the consumer has released it
        s = 0x77777777
        tp = fake_tape()
        tp.events = [tapemod.Values(bytes(48)) for _ in range(8)]

        def frame(status, stocks):
            m = base_mem()
            m.w8(ssb.CURRENT_SCREEN, 0x16)
            set_match(m, status, stocks=stocks, seed=s)
            return m

        def producer(r):
            for i in range(1, 9):
                r.publish(frame(0 if i < 3 else 1, (3, 3)).w, i, 0, i)
            for _ in range(500):                                   # until slot 8 is released
                if r.get(capture.OFF_CONS) >= 8:
                    break
                threading.Event().wait(0.01)
            for i in range(9, 13):
                r.publish(frame(1, (0, 0)).w, 8, 0, i)
            r.set(capture.OFF_CLOSED, 1)

        with tempfile.TemporaryDirectory() as d:
            real = capture.tapemod.read_tape
            capture.tapemod.read_tape = lambda p: tp
            try:
                rc, marker, text, _ = run_main(d, producer)
            finally:
                capture.tapemod.read_tape = real
            self.assertEqual((rc, marker), (0, ["RECORDER_DONE"]), text)
            self.assertEqual(self._placements(d)[:2], [3, 3])

    def test_final_stocks_survive_an_early_close_with_the_last_slot_recycled(self):
        s = 0x88888888
        tp = fake_tape()
        tp.events = [tapemod.Values(bytes(48)) for _ in range(100)]    # the tape is never reached

        def producer(r):
            for i in range(1, 7):
                m = base_mem()
                m.w8(ssb.CURRENT_SCREEN, 0x16)
                set_match(m, 0 if i < 3 else 1, stocks=(3, 2), seed=s)
                r.publish(m.w, i, 0, i)
            for _ in range(500):
                if r.get(capture.OFF_CONS) >= 6:
                    break
                threading.Event().wait(0.01)
            o = r.slot_off(5) + 4096                               # the emulator reuses the last slot
            r.mm[o:o + capture.RING_RDRAM] = bytes(capture.RING_RDRAM)
            r.set(capture.OFF_ABORTED, 1)
            r.set(capture.OFF_CLOSED, 1)

        with tempfile.TemporaryDirectory() as d:
            real = capture.tapemod.read_tape
            capture.tapemod.read_tape = lambda p: tp
            try:
                rc, marker, text, _ = run_main(d, producer)
            finally:
                capture.tapemod.read_tape = real
            self.assertEqual(marker, ["RECORDER_ERROR"], text)       # the emulator ended early
            self.assertEqual(self._placements(d)[:2], [3, 2])

    def test_zero_frames_is_an_error(self):
        def producer(r):
            r.set(capture.OFF_CLOSED, 1)

        with tempfile.TemporaryDirectory() as d:
            rc, marker, text, _ = run_main(d, producer)
            self.assertEqual((rc, marker), (2, ["RECORDER_ERROR"]))
            self.assertIn("no frames", text)

    def test_frames_but_no_match_is_done_with_files_zero(self):
        def producer(r):
            for i in range(1, 6):
                m = base_mem()
                m.w8(ssb.CURRENT_SCREEN, 0x1B)
                r.publish(m.w, i, 0, i)
            r.set(capture.OFF_CLOSED, 1)

        with tempfile.TemporaryDirectory() as d:
            rc, marker, text, _ = run_main(d, producer)
            self.assertEqual((rc, marker), (0, ["RECORDER_DONE"]))
            self.assertIn("files=0", text)
            self.assertIn("frames=5", text)

    def test_idle_timeout_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            rc, marker, text, _ = run_main(d, lambda r: None, ("--idle-timeout", "0.5"))
            self.assertEqual((rc, marker), (2, ["RECORDER_ERROR"]))
            self.assertIn("no new frame", text)

    def test_orphaned_capture_gives_up(self):
        with tempfile.TemporaryDirectory() as d:
            ring = capture.Ring(os.path.join(d, "r.ring"), 4, create=True)
            with self.assertRaises(capture.RingStalled):
                capture.consume(ring, capture.Capture(fake_tape(), d, "r"), parent_pid=os.getppid() + 1)
            ring.close()


class MemoryTests(unittest.TestCase):
    """A written match's frames are let go: memory must not grow with the number of matches."""

    MATCHES, FRAMES = 12, 200

    def session(self, cap, n):
        """Feeds n matches, yielding the traced memory after each."""
        s0 = 0x11111111

        def mem(scr, status):
            m = base_mem()
            m.w8(ssb.CURRENT_SCREEN, scr)
            m.w32(ssb.RNG_SEED, s0 if scr == 0x16 else 7)
            if scr == 0x16:
                set_match(m, status, stocks=(3, -1 if status == 5 else 3), seed=s0)
            return m
        script = [mem(0x1B, 0), mem(0x16, 0)] + [mem(0x16, 1)] * self.FRAMES + [mem(0x16, 5), mem(0x1B, 0)]
        for _ in range(n):
            for m in script:
                cap.frame(m, cap.frames + 1)
            yield tracemalloc.get_traced_memory()[0]

    def run_session(self, d, keep=False):
        tp = fake_tape()
        cap = capture.Capture(tp, d, "t")
        if keep:
            cap._release = lambda match: None
        tracemalloc.start()
        try:
            held = list(self.session(cap, self.MATCHES))
        finally:
            tracemalloc.stop()
        cap.finish()
        out = []
        for path in cap.files:
            with open(path, "rb") as f:
                data = f.read()
            out.append((os.path.basename(path), data[152:]))    # the header holds a random file id
        return held, out, cap

    def test_memory_levels_off_and_the_files_are_the_same(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            held, files, cap = self.run_session(a)
            held_keeping, files_keeping, _ = self.run_session(b, keep=True)
        self.assertEqual(len(files), self.MATCHES)
        self.assertEqual(files, files_keeping)
        self.assertEqual([n for n, _ in files], ["t-%d.rmgr" % i for i in range(1, self.MATCHES + 1)])
        self.assertEqual([m["end"][2] for m in cap.rec.matches], [self.FRAMES] * self.MATCHES)
        growth, growth_keeping = held[-1] - held[2], held_keeping[-1] - held_keeping[2]
        self.assertGreater(growth_keeping, 1_000_000)          # the measurement sees kept frames
        self.assertLess(growth, growth_keeping / 20, (held, held_keeping))


class RingProtocol(unittest.TestCase):
    def test_aborted_ring_is_not_a_finished_tape(self):
        with tempfile.TemporaryDirectory() as d:
            ring = capture.Ring(os.path.join(d, "r.ring"), 4, create=True)
            ring.set(capture.OFF_ABORTED, 1)
            ring.set(capture.OFF_CLOSED, 1)
            self.assertFalse(capture.consume(ring, capture.Capture(fake_tape(), d, "r")))
            ring.close()

    def test_ring_end_to_end_with_producer_thread(self):
        s = 0x44444444
        frames = [(0x1B, 0, 5)] * 3 + [(0x16, 0, s)] * 2 + [(0x16, 1, s)] * 30 + [(0x16, 5, s)] + [(0x1B, 0, 5)]
        with tempfile.TemporaryDirectory() as d:
            ringpath = os.path.join(d, "r.ring")
            ring = capture.Ring(ringpath, 4, create=True)
            prod = capture.Ring(ringpath, 4)
            prod.waits = 0

            def produce():
                for i, (scr, status, seed) in enumerate(frames, 1):
                    while prod.get(capture.OFF_PROD) - prod.get(capture.OFF_CONS) >= prod.n:
                        prod.waits += 1
                        threading.Event().wait(0.001)
                    m = base_mem()
                    m.w8(ssb.CURRENT_SCREEN, scr)
                    m.w32(ssb.RNG_SEED, seed)
                    if scr == 0x16:
                        set_match(m, status, stocks=(3, -1 if status == 5 else 3), seed=seed)
                    prod.publish(m.w, i, 0, i)
                prod.set(capture.OFF_CLOSED, 1)       # closed, not aborted, no final slot: the tape finished

            t = threading.Thread(target=produce)
            t.start()
            cap = capture.Capture(fake_tape(), d, "r")
            self.assertTrue(capture.consume(ring, cap))
            t.join()
            cap.finish()
            self.assertEqual(cap.frames, len(frames))
            self.assertEqual(len(cap.files), 1)
            ring.close()


if __name__ == "__main__":
    unittest.main()

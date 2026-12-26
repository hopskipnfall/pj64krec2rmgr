"""ssb.Recorder + rmgr_write against the smash64 familyVersion 7 spec, on a fake JP RDRAM (fakejp.Sim).
The same behaviour is checked against the C++ recorder byte for byte in test_cpp_parity.py."""
import functools
import os
import struct
import sys
import unittest
import zlib

import fakejp
import rmgr_write
import scenarios
import ssb

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pj64k-archive"))
import rmgr  # noqa: E402


def events(match, meta=None):
    """-> [(code, payload)] of the serialized match, after EventPayloads."""
    raw = zlib.decompress(rmgr_write.serialize_rmgr(match, meta)[152:])
    n = raw[1]
    sizes = {raw[2 + 3 * i]: raw[3 + 3 * i] | (raw[4 + 3 * i] << 8) for i in range(n)}
    pos, out = 2 + 3 * n, []
    while pos < len(raw):
        out.append((raw[pos], raw[pos + 1:pos + 1 + sizes[raw[pos]]]))
        pos += 1 + sizes[raw[pos]]
    return out


def s32(b):
    return struct.unpack("<i", b)[0]


def frames_of(evs, code):
    return [s32(p[:4]) for c, p in evs if c == code]


def start_match(sim, draws=2, **setup):
    scenarios.switch_to_battle(sim, draws=draws, **setup)
    sim.status(0)
    sim.step()


class Countdown(unittest.TestCase):
    def setUp(self):
        self.sim = fakejp.new_sim()
        self.sim.seed(500)
        self.sim.screen(0x1B)
        self.sim.step()

    def test_countdown_frames_are_negative_and_first_seed_is_the_baseline(self):
        sim = self.sim
        start_match(sim, slots=(0, 1, 2, 2))
        sim.spawn(0)
        sim.spawn(1)
        scenarios.run_countdown(sim, 5, seed_at={2: 9000})
        sim.status(1)
        scenarios.run_ongoing(sim, 3)
        sim.status(5)
        sim.step()
        m = sim.rec.matches[0]
        self.assertEqual((len(m["countdown"]), len(m["frames"])), (5, 3))
        evs = events(m)
        inp = [s32(p[:4]) for c, p in evs if c == 3]
        self.assertEqual(sorted(set(inp)), [-5, -4, -3, -2, -1, 0, 1, 2])
        self.assertEqual(inp[:2], [-5, -5])                     # two seated ports, in order, countdown first
        seeds = [(s32(p[:4]), s32(p[4:])) for c, p in evs if c == 0x0C]
        self.assertEqual(seeds[0][0], -5)                        # baseline on the first recorded frame
        self.assertEqual(seeds[1], (-3, 9000))                   # then only changes
        self.assertEqual(len(seeds), 2)
        # InputFrame and StateFrame carry frames in the same order, State right after its Input
        order = [c for c, _ in evs if c in (3, 4)]
        self.assertEqual(order, [3, 4] * (len(order) // 2))
        end = [p for c, p in evs if c == 5][0]
        self.assertEqual((s32(end[:4]), end[4]), (2, 1))

    def test_first_countdown_frame_waits_for_every_seated_fighter(self):
        sim = self.sim
        start_match(sim, slots=(0, 0, 2, 2))
        sim.spawn(0)                                             # port 1 is seated but has no fighter yet
        sim.fighter(0, 1)
        sim.step()
        self.assertEqual(len(sim.rec.cur["countdown"]), 0)
        sim.spawn(1)
        scenarios.run_countdown(sim, 2)
        self.assertEqual(len(sim.rec.cur["countdown"]), 2)
        sim.spawn(1)

    def test_countdown_state_and_input_come_from_the_raw_pad(self):
        sim = self.sim
        start_match(sim, slots=(0, 2, 2, 2))
        sim.spawn(0)
        sim.pad(0, 0x1010, 33, -44)
        sim.fighter(0, 3)
        sim.step()
        fr = sim.rec.cur["countdown"][0]["ports"][0]
        self.assertEqual(fr[:3], (0x1010, 33, -44))

    def test_pre_go_abort_writes_final_frame_minus_one(self):
        sim = self.sim
        start_match(sim, slots=(0, 2, 2, 2))
        sim.spawn(0)
        scenarios.run_countdown(sim, 4, port_slots=(0,))
        sim.screen(0x1B)
        sim.step()
        m = sim.rec.matches[0]
        self.assertEqual((len(m["frames"]), m["end"][0]), (0, 0))
        evs = events(m)
        self.assertEqual(sorted(set(frames_of(evs, 3))), [-4, -3, -2, -1])
        end = [p for c, p in evs if c == 5][0]
        self.assertEqual((s32(end[:4]), end[4]), (-1, 0))
        self.assertEqual([p for c, p in evs if c == 9][0][:1], bytes([2]))   # stocks of port 0

    def test_stop_before_any_fighter_still_writes_a_valid_match(self):
        sim = self.sim
        start_match(sim, slots=(0, 2, 2, 2))
        sim.stop()
        evs = events(sim.rec.matches[0])
        end = [p for c, p in evs if c == 5][0]
        self.assertEqual(s32(end[:4]), -1)
        self.assertEqual([c for c, _ in evs if c in (3, 4, 0x0C)], [])

    def test_open_at_status_one_records_that_frame_as_frame_zero(self):
        sim = self.sim
        scenarios.switch_to_battle(sim, slots=(0, 2, 2, 2))
        sim.spawn(0)
        sim.status(1)
        sim.fighter(0, 1)
        sim.step()
        self.assertEqual((len(sim.rec.cur["countdown"]), len(sim.rec.cur["frames"])), (0, 1))

    def test_status_zero_after_go_is_not_recorded(self):
        sim = self.sim
        start_match(sim, slots=(0, 2, 2, 2))
        sim.spawn(0)
        scenarios.run_countdown(sim, 2, port_slots=(0,))
        sim.status(1)
        scenarios.run_ongoing(sim, 2, port_slots=(0,))
        sim.status(0)
        scenarios.run_countdown(sim, 3, port_slots=(0,))
        self.assertEqual((len(sim.rec.cur["countdown"]), len(sim.rec.cur["frames"])), (2, 2))


class Pause(unittest.TestCase):
    def setUp(self):
        self.sim = sim = fakejp.new_sim()
        sim.seed(77)
        sim.screen(0x1B)
        sim.step()
        start_match(sim, slots=(0, 1, 2, 2))
        sim.spawn(0)
        sim.spawn(1)
        scenarios.run_countdown(sim, 2)
        sim.status(1)
        scenarios.run_ongoing(sim, 4)

    def test_pause_and_unpause_write_four_ports_per_paused_frame(self):
        sim = self.sim
        scenarios.run_pause(sim, 2, 3, pausing=1)
        scenarios.run_ongoing(sim, 2, base=300)
        sim.status(5)
        sim.step()
        m = sim.rec.matches[0]
        self.assertEqual(len(m["frames"]), 6)                    # paused frames do not advance the match
        evs = events(m)
        pf = [(s32(p[:4]), struct.unpack("<I", p[4:8])[0], p[8], p[13]) for c, p in evs if c == 0x0D]
        self.assertEqual(len(pf), 5 * 4)                         # 2 pause + 3 unpause frames x 4 ports
        self.assertEqual([x[1] for x in pf[::4]], [0, 1, 2, 3, 4])
        self.assertEqual([x[2] for x in pf[:4]], [0, 1, 2, 3])
        self.assertTrue(all(x[0] == 3 and x[3] == 1 for x in pf))     # last ongoing frame, pausing port
        # placed after frame 3's own events and before frame 4's
        codes = [(c, s32(p[:4])) for c, p in evs if c in (3, 0x0D)]
        first_pause = codes.index((0x0D, 3))
        self.assertEqual(codes[first_pause - 1], (3, 3))
        self.assertEqual(codes[first_pause + 20], (3, 4))
        # raw pads of unseated ports are recorded too; buttons of port 3 in the first paused frame
        self.assertEqual(struct.unpack("<H", evs[[i for i, (c, _) in enumerate(evs) if c == 0x0D][3]][1][9:11])[0], 0x4000)
        # no state, seed or items on paused frames; the seed baseline is untouched
        self.assertEqual(sorted(set(frames_of(evs, 4))), list(range(-2, 6)))
        self.assertEqual(len([1 for c, _ in evs if c == 4]), 2 * (2 + 6))

    def test_pause_index_restarts_with_the_next_pause_and_follows_the_frame(self):
        sim = self.sim
        scenarios.run_pause(sim, 1, 1, pausing=0)
        scenarios.run_ongoing(sim, 2, base=300)
        scenarios.run_pause(sim, 2, 1, pausing=1)
        sim.status(5)
        sim.step()
        pauses = sim.rec.matches[0]["pauses"]
        self.assertEqual(sorted(pauses), [3, 5])
        self.assertEqual([r["index"] for r in pauses[3]], [0, 1])
        self.assertEqual([r["index"] for r in pauses[5]], [0, 1, 2])
        self.assertEqual([r["pausing_port"] for r in pauses[5]], [1, 1, 1])

    def test_pause_then_reset_ends_aborted_without_recording_the_reset_frames(self):
        sim = self.sim
        scenarios.run_pause(sim, 2, 0, pausing=0)
        sim.status(2)
        sim.step()
        sim.status(7)
        sim.reset_flag(1)
        sim.step()                                               # the A+B+R+Z frame reads back as 7
        sim.step()
        m = sim.rec.matches[0]
        self.assertEqual(m["end"][0], 0)
        self.assertEqual(sim.rec.state, "waiting")
        self.assertEqual(sum(len(v) for v in m["pauses"].values()), 3)
        evs = events(m)
        end = [p for c, p in evs if c == 5][0]
        self.assertEqual((s32(end[:4]), end[4]), (3, 0))
        self.assertEqual(len([1 for c, _ in evs if c == 0x0D]), 3 * 4)

    def test_status_seven_without_reset_is_not_an_end(self):
        sim = self.sim
        sim.status(7)
        sim.step()
        self.assertEqual(sim.rec.state, "recording")
        self.assertEqual(len(sim.rec.cur["frames"]), 4)

    def test_pause_before_go_is_ignored(self):
        sim = fakejp.new_sim()
        sim.screen(0x1B)
        sim.step()
        start_match(sim, slots=(0, 2, 2, 2))
        sim.spawn(0)
        sim.status(2)
        sim.step()
        sim.step()
        self.assertEqual(sim.rec.cur["pauses"], {})
        self.assertEqual(sim.rec.cur["pause_index"], 0)

    def test_paused_frames_do_not_reset_the_seed_baseline(self):
        sim = self.sim
        seed_before = sim.mem.r32(ssb.RNG_SEED)
        scenarios.run_pause(sim, 2, 2)
        scenarios.run_ongoing(sim, 2, base=300)               # seed unchanged across the pause
        sim.status(5)
        sim.step()
        evs = events(sim.rec.matches[0])
        seeds = [s32(p[4:]) for c, p in evs if c == 0x0C]
        self.assertEqual(seeds, [ssb.s32(seed_before)])


class SettingsAndSeeds(unittest.TestCase):
    def open_match(self, sim, **setup):
        sim.screen(0x1B)
        sim.seed(1)
        sim.step()
        start_match(sim, **setup)
        return sim.rec.matches[0]["settings"]

    def test_handicap_and_cpu_level_come_from_the_slot_struct_before_fighters_spawn(self):
        sim = fakejp.new_sim()
        s = self.open_match(sim, slots=(0, 1, 2, 0), handicap=(3, 4, 9, 6), cpu=(0, 7, 8, 0))
        self.assertEqual(s["port_handicap"], [3, 4, 0, 6])       # port 2 is empty: 0
        self.assertEqual(s["port_cpu_level"], [0, 7, 0, 0])
        ev = [p for c, p in events(sim.rec.matches[0]) if c == 8][0]
        self.assertEqual(list(ev[0x18:0x1C]), [3, 4, 0, 6])
        self.assertEqual(list(ev[0x1C:0x20]), [0, 7, 0, 0])

    def test_scene_seed_draws_and_validity(self):
        sim = fakejp.new_sim()
        sim.screen(0x1B)
        sim.seed(4242)
        sim.step()
        scenarios.switch_to_battle(sim, draws=1234, slots=(0, 2, 2, 2))
        sim.status(0)
        sim.step()
        m = sim.rec.matches[0]
        ev = [p for c, p in events(m) if c == 8][0]
        self.assertEqual(s32(ev[0x4C:0x50]), 4242)
        self.assertEqual((ev[0x50], struct.unpack("<H", ev[0x51:0x53])[0]), (1, 1234))
        self.assertEqual(s32(ev[0x53:0x57]), 4242)               # sceneSeedPrev: the last callback before the switch

    def test_scene_seed_beyond_65535_draws_is_written_but_unverified(self):
        sim = fakejp.new_sim()
        sim.screen(0x1B)
        sim.seed(4242)
        sim.step()
        scenarios.switch_to_battle(sim, draws=65536, slots=(0, 2, 2, 2))
        sim.status(0)
        sim.step()
        ev = [p for c, p in events(sim.rec.matches[0]) if c == 8][0]
        self.assertEqual(s32(ev[0x4C:0x50]), 4242)
        self.assertEqual((ev[0x50], struct.unpack("<H", ev[0x51:0x53])[0]), (0, 0))
        self.assertEqual(s32(ev[0x53:0x57]), 4242)

    def test_no_switch_observed_means_all_scene_fields_zero(self):
        sim = fakejp.new_sim()
        sim.setup_match(slots=(0, 2, 2, 2))
        sim.screen(0x16)                                         # the very first callback is already on 0x16
        sim.status(0)
        sim.seed(99)
        sim.step()
        ev = [p for c, p in events(sim.rec.matches[0]) if c == 8][0]
        self.assertEqual((s32(ev[0x4C:0x50]), ev[0x50], ev[0x51:0x53], s32(ev[0x53:0x57])), (0, 0, b"\0\0", 0))

    def test_scene_capture_is_used_by_one_match_only(self):
        sim = fakejp.new_sim()
        sim.screen(0x1B)
        sim.seed(5)
        sim.step()
        scenarios.switch_to_battle(sim, slots=(0, 2, 2, 2))
        sim.status(0)
        sim.step()
        sim.status(5)
        sim.step()
        sim.status(0)                                            # a runback-like reopen on the same screen
        sim.step()
        sim.status(1)
        sim.step()
        self.assertEqual(len(sim.rec.matches), 2)
        self.assertIn("scene_seed", sim.rec.matches[0])
        self.assertNotIn("scene_seed", sim.rec.matches[1])

    def test_steps_to_reach_seed_matches_stepping(self):
        for n in (0, 1, 2, 255, 256, 1000, 65535):
            s = 123456789
            t = s
            for _ in range(n):
                t = ssb.lcg(t)
            self.assertEqual(rmgr_write.steps_to_reach_seed(s, t), n)
        t = 99
        for _ in range(65536):
            t = ssb.lcg(t)
        self.assertEqual(rmgr_write.steps_to_reach_seed(99, t), -1)


class Format(unittest.TestCase):
    def test_plugin_ids_have_no_extension(self):
        self.assertEqual(rmgr_write.plugin_id("Jabo_Direct3D7.dll"), "Jabo_Direct3D7")
        self.assertEqual(rmgr_write.plugin_id("C:\\Plugin\\RSP.DLL"), "RSP")
        self.assertEqual(rmgr_write.plugin_id("/p/mupen64plus-video-GLideN64.so"), "mupen64plus-video-GLideN64")
        self.assertEqual(rmgr_write.plugin_id("nullgfx"), "nullgfx")
        sim = fakejp.new_sim()
        sim.screen(0x16)
        sim.setup_match(slots=(0, 2, 2, 2))
        sim.status(0)
        sim.step()
        sim.stop()
        meta = {"session_settings": {"gfx_plugin": "Jabo_Direct3D7.dll", "rsp_plugin": "RSP.dll"}}
        ss = [p for c, p in events(sim.rec.matches[0], meta) if c == 0x0A][0]
        self.assertEqual(ss[0x10:0x30].rstrip(b"\0"), b"Jabo_Direct3D7")
        self.assertEqual(ss[0x30:0x50].rstrip(b"\0"), b"RSP")

    def test_save_data_is_declared_but_not_written(self):
        sim = fakejp.new_sim()
        sim.screen(0x16)
        sim.setup_match(slots=(0, 2, 2, 2))
        sim.status(0)
        sim.step()
        sim.stop()
        raw = zlib.decompress(rmgr_write.serialize_rmgr(sim.rec.matches[0])[152:])
        declared = {raw[2 + 3 * i] for i in range(raw[1])}
        self.assertIn(0x0E, declared)
        self.assertIn(0x0D, declared)
        self.assertNotIn(0x0E, [c for c, _ in events(sim.rec.matches[0])])

    def test_utf8_name_is_cut_on_a_character_boundary(self):
        self.assertEqual(rmgr_write._fixed_utf8("a" * 31 + "\u9d3a", 32), b"a" * 31 + b"\0")
        self.assertEqual(rmgr_write._fixed_utf8("a" * 29 + "\u9d3a", 32), b"a" * 29 + "\u9d3a".encode())
        self.assertEqual(len(rmgr_write._fixed_utf8("\u9d3a" * 20, 32)), 32)

    def test_archive_reader_keeps_countdown_apart_and_counts_pauses(self):
        sim = fakejp.new_sim()
        scenarios.full_session(sim)
        m0 = sim.rec.matches[0]
        data = rmgr_write.serialize_rmgr(m0, {"recorded_at_ms": 1})
        m = rmgr.parse(data)
        self.assertEqual(m.header.family_version, 7)
        self.assertEqual([len(i) for i in m.inputs[:2]], [len(m0["frames"])] * 2)
        self.assertEqual([i[0][0] for i in m.inputs[:2]], [0, 0])               # index == frame again
        self.assertEqual(len(m.countdown_inputs[0]), len(m0["countdown"]))
        self.assertEqual(len(m.states[0]), len(m0["frames"]))
        self.assertEqual(len(m.countdown_states[0]), len(m0["countdown"]))
        self.assertEqual(len(m.pause_events), 4 * sum(len(v) for v in m0["pauses"].values()))
        self.assertNotIn(0x0D, m.unknown_events)
        self.assertEqual(m.final_frame, len(m0["frames"]) - 1)
        m3 = rmgr.parse(rmgr_write.serialize_rmgr(sim.rec.matches[2], {"recorded_at_ms": 1}))
        self.assertEqual((m3.final_frame, m3.length, len(m3.inputs[0]), len(m3.countdown_inputs[0])), (-1, 0, 0, 5))

    def test_compare_rmgr_ignores_countdown_and_pause_frames(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pj64kve"))
        import tempfile
        import compare_rmgr
        sim = fakejp.new_sim()
        scenarios.full_session(sim)
        m0 = sim.rec.matches[0]
        stripped = dict(m0, countdown=[], pauses={})           # the same match as an older writer saw it
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for name, m in (("a", m0), ("b", stripped)):
                paths.append(os.path.join(d, name + ".rmgr"))
                rmgr_write.write_rmgr(paths[-1], m, {"recorded_at_ms": 1})
            r = compare_rmgr.compare(compare_rmgr.load(paths[0]), compare_rmgr.load(paths[1]))
        self.assertEqual((r["input_mismatches"], r["state_diffs"]["frames_with_any"]), (0, 0))
        self.assertEqual((r["frames_mine"], r["frames_theirs"]), (len(m0["frames"]),) * 2)
        self.assertEqual((r["countdown_frames_mine"], r["countdown_frames_theirs"]), (len(m0["countdown"]), 0))
        self.assertEqual((r["pause_events_mine"] > 0, r["pause_events_theirs"]), (True, 0))


class NaAddresses(unittest.TestCase):
    def test_na_memory_gives_the_same_matches_as_jp(self):
        got = []
        for addrs in (ssb.JP, ssb.NA):
            sim = fakejp.new_sim(addrs=addrs)
            sim.setup_match = functools.partial(sim.setup_match, backup_flags=0x21)
            scenarios.full_session(sim)
            got.append(sim.rec.matches)
        jp, na = got
        self.assertEqual(len(jp), 5)
        first = jp[0]
        frames = first["frames"]
        # the script really exercises what moved between the two sets
        self.assertTrue(any(i[8] == 1 for f in frames for i in f["items"]))          # an item held
        self.assertTrue(any(f["haz"] == 3 for f in frames))                          # Whispy
        self.assertTrue(first["countdown"] and first["pauses"])
        self.assertEqual(first["settings"]["backup_error_flags"], 0x21)
        self.assertEqual(na, jp)

    def test_na_set(self):
        self.assertEqual(
            (ssb.NA.current_screen, ssb.NA.match_reset_flag, ssb.NA.match_info_ptr, ssb.NA.rng_seed,
             ssb.NA.gc_common_links, ssb.NA.whispy_status, ssb.NA.whispy_lr, ssb.NA.controller_devices,
             ssb.NA.pause_player, ssb.NA.backup_error_flags, ssb.NA.item_flags),
            (0x800A4AD0, 0x800A4AE2, 0x800A50E8, 0x8003B940, 0x800466F0, 0x80131416, 0x8013141A, 0x80045228,
             0x801317E4, 0x800A4AC2, 0x2CE))
        self.assertEqual((ssb.JP.current_screen, ssb.JP.item_flags), (ssb.CURRENT_SCREEN, 0x2CA))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests for the older Project64k krec layouts. Run: python3 -I test_layouts.py

Synthetic files only: KRC1 + zlib (the reference), KRC1 uncompressed, KRC0.
"""
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "pj64kve"))

import convert as C  # noqa: E402
import players  # noqa: E402
import sessionlist  # noqa: E402
import tape  # noqa: E402
from test_convert import GAME, block, inp, make_pj64k, sync_block  # noqa: E402

APP = "Project 64k 0.13 (01 Aug 2003)"


def u16_body(records, end=True):
    return b"".join(bytes([t]) + struct.pack("<H", len(p)) + p for t, p in records) + (
        b"\x05\x00\x00" if end else b"")


def make_raw(records, players=2, local=1, stamp=1759350000, game=GAME, end=True, body=None):
    """KRC1 with an uncompressed body; the u32 at 0x200 is the body's length."""
    body = u16_body(records, end) if body is None else body
    head = bytearray(0x200)
    head[0:4] = b"KRC1"
    struct.pack_into("<IHH", head, 4, stamp, local, players)
    head[0x0C:0x0C + len(game)] = game.encode()
    head[0x8C:0x8C + len(APP)] = APP.encode()
    return bytes(head) + struct.pack("<I", len(body)) + body


def make_krc0(records, players=2, local=1, stamp=1759350000, game=GAME, end=True):
    """records use the KRC1 vocabulary: (1, values), (3, nick\\0msg\\0), (4, nick\\0 + u16 slot)."""
    head = bytearray(272)
    head[0:4] = b"KRC0"
    head[4:4 + len(APP)] = APP.encode()
    head[132:132 + len(game)] = game.encode()
    struct.pack_into("<Iii", head, 260, stamp, local, players)
    out = bytearray(head)
    for t, p in records:
        if t == 1:
            out += b"\x12" + struct.pack("<H", len(p)) + p
        elif t == 3:
            out += b"\x08" + p
        else:
            nick, _, rest = p.partition(b"\0")
            out += b"\x14" + nick + b"\0" + struct.pack("<i", struct.unpack("<H", rest)[0])
    if end:
        out += b"\x12\xff\xff"
    return bytes(out)


def chat(nick, msg):
    return (3, nick.encode("cp932") + b"\0" + msg.encode("cp932") + b"\0")


def drop(nick, slot):
    return (4, nick.encode("cp932") + b"\0" + struct.pack("<H", slot))


SETTEI = [sync_block(0, 0, 0x810A28F8, 0x0FF0), sync_block(0, 1, 0x800A28F7, 0x00FF),
          sync_block(0, 2, 0, 0), sync_block(1, 0, 0, 0x00FF0000)]


def session():
    recs = [(1, b""), chat("Server", "P1 Delay = 1 (1 frame delay)"),
            chat("Server", "P2 Delay = 2 (2 frame delay)")]
    for s in SETTEI:
        recs.append(inp(block(), s))
    recs += [inp(block(b"\x01\x02\x03\x04"), block()), chat("甲[CF1]", "こんにちは"),
             drop("甲[CF1]", 1), inp(block(), block()), drop("tester", 2)]
    return recs


MAKERS = {"zlib": make_pj64k, "raw": make_raw, "krc0": make_krc0}


class LayoutTests(unittest.TestCase):
    def test_all_layouts_parse_identically(self):
        recs = session()
        want = None
        for name, mk in MAKERS.items():
            info, got = C.parse_pj64k(mk(recs))
            self.assertEqual((info["stamp"], info["local"], info["players"], info["game"]),
                             (1759350000, 1, 2, GAME), name)
            self.assertEqual(info["app"], APP if name != "zlib" else "Project64k 0.13")
            if want is None:
                want = got
            self.assertEqual(got, want, name)
        self.assertEqual(want, recs)

    def test_layout_names(self):
        self.assertEqual(C.parse_pj64k(make_pj64k([]))[0]["layout"], "KRC1")
        self.assertEqual(C.parse_pj64k(make_raw([]))[0]["layout"], "KRC1-raw")
        self.assertEqual(C.parse_pj64k(make_krc0([]))[0]["layout"], "KRC0")

    def test_tapes_and_cheats_identical(self):
        recs = session()
        tapes = {n: tape.build_tape(mk(recs)) for n, mk in MAKERS.items()}
        for n in ("raw", "krc0"):
            self.assertEqual(tapes[n].events, tapes["zlib"].events, n)
            self.assertEqual(tapes[n].cheats, tapes["zlib"].cheats, n)
            self.assertEqual((tapes[n].cf, tapes[n].names), (tapes["zlib"].cf, tapes["zlib"].names))
        t = tapes["krc0"]
        self.assertEqual(t.cheats, [(0x810A28F8, 0x0FF0, 2), (0x800A28F7, 0x00FF, 1)])
        self.assertEqual(t.cf, 1)       # the nick's [CF1], not the Server delay lines
        self.assertEqual(t.names[0], "甲[CF1]".encode("cp932"))
        self.assertEqual(t.names[1], b"tester")      # drop slot 2 is player 2

    def test_cheat_groups_and_conversion_identical(self):
        recs = session()
        outs = {n: C.convert_bytes(mk(recs), 2)[0] for n, mk in MAKERS.items()}
        for n in ("raw", "krc0"):
            self.assertEqual(outs[n][400:], outs["zlib"][400:], n)
        g = C.extract_cheat_groups(make_krc0(recs))
        self.assertEqual(g, [((0x810A28F8, 0x0FF0), (0x800A28F7, 0x00FF))])
        self.assertEqual(g, C.extract_cheat_groups(make_pj64k(recs)))

    def test_server_lines_are_not_hints_or_players(self):
        recs = [chat("Server", "P1 Delay = 1 (1 frame delay)"), inp(block(), block())]
        for mk in MAKERS.values():
            a = players.analyze(mk(recs), "x.krec")
            self.assertEqual(a["cf_hints"], {})
            self.assertEqual(tape.choose_cf(mk(recs))[1], "default (no nick/chat hint)")

    def test_zero_length_values(self):
        recs = [(1, b""), inp(block(), block()), (1, b""), inp(block(), block())]
        for mk in MAKERS.values():
            t = tape.build_tape(mk(recs))
            self.assertEqual([len(e.data) for e in t.events], [0, 48, 0, 48])

    def test_krc0_end_marker_is_not_truncation(self):
        recs = [inp(block(), block())]
        self.assertEqual(C.parse_pj64k(make_krc0(recs, end=True))[1], recs)
        self.assertEqual(C.parse_pj64k(make_krc0(recs, end=False))[1], recs)
        data = make_krc0(recs, end=True)
        self.assertEqual(data[-3:], b"\x12\xff\xff")

    def test_krc0_header_not_filename(self):
        d = make_krc0([inp(block(), block(), block())], players=3, local=2, stamp=0x64F9B0EF)
        a = players.analyze(d, "64F9B0EF_NintendoAllStarDairantouSmashBrothe.krec")
        self.assertEqual((a["local"], a["players"], a["suffix"], a["time"]), (2, 3, "", 0x64F9B0EF))
        self.assertEqual(a["notes"], ["no cheat blocks"])
        # a name that happens to end in hex digits is not a local/players suffix either
        a = players.analyze(d, "64F9B0EF_NintendoAllStarDairantouSmashBrotheDEAD.krec")
        self.assertEqual(a["suffix"], "")

    def test_krc0_drop_numbering_matches_krc1(self):
        recs = [drop("a", 1), drop("b", 2), drop("c", 4)]
        self.assertEqual(C.parse_pj64k(make_krc0(recs))[1], C.parse_pj64k(make_pj64k(recs))[1])
        t = tape.build_tape(make_krc0(recs, players=4))
        self.assertEqual([(e.nick, e.player) for e in t.events],
                         [(b"a", 1), (b"b", 2), (b"c", 4)])
        self.assertEqual(t.names, [b"a", b"b", b"", b"c"])


class EmptyAndTruncated(unittest.TestCase):
    def test_empty_sessions(self):
        # 519 bytes: header, u32 3, "05 00 00"; 516 bytes: u32 0, nothing
        for d in (make_raw([]), make_raw([], body=b"")):
            info, recs = C.parse_pj64k(d)
            self.assertEqual(recs, [])
            t = tape.build_tape(d)
            self.assertEqual((t.events, t.cheats, t.cf), ([], [], 2))
            self.assertEqual(C.extract_cheat_groups(d), [])
        self.assertEqual(len(make_raw([])), 519)
        self.assertEqual(len(make_raw([], body=b"")), 516)
        # an empty KRC0 is just the header, with or without the end marker
        for d in (make_krc0([], end=False), make_krc0([], end=True)):
            self.assertEqual(C.parse_pj64k(d)[1], [])
            self.assertEqual(tape.build_tape(d).events, [])
        self.assertEqual(len(make_krc0([], end=False)), 272)

    def test_empty_session_converts(self):
        for d in (make_raw([]), make_krc0([])):
            krec, meta = C.convert_bytes(d, 2)
            self.assertEqual(krec[:4], b"KRC1")

    def test_record_size_not_matching_player_count_is_a_clean_error(self):
        recs = [inp(block(), block())]
        for mk in MAKERS.values():
            d = mk(recs, players=3)
            with self.assertRaisesRegex(C.ConvertError, "input record of 48 bytes for 3 players"):
                tape.build_tape(d)
            with self.assertRaises(C.ConvertError):
                players.analyze(d, "x.krec")

    def test_raw_header_promises_more_than_the_file_has(self):
        d = make_raw([inp(block(), block())] * 3)
        for cut in (len(d) - 1, len(d) - 40, 0x204, 0x203):
            with self.assertRaises(C.ConvertError, msg=cut):
                C.parse_pj64k(d[:cut])
        head = make_raw([])[:0x200] + struct.pack("<I", 17541199)    # a 516 byte file
        with self.assertRaisesRegex(C.ConvertError, "truncated"):
            C.parse_pj64k(head)

    def test_raw_record_cut_inside_its_body(self):
        body = u16_body([inp(block(), block())], end=False)
        with self.assertRaisesRegex(C.ConvertError, "truncated record"):
            C.parse_pj64k(make_raw([], body=body[:-5]))

    def test_raw_unknown_record_and_garbage(self):
        with self.assertRaisesRegex(C.ConvertError, "unknown record"):
            C.parse_pj64k(make_raw([], body=b"\x01\x00\x00\x07\x00\x00"))
        with self.assertRaises(C.ConvertError):
            C.parse_pj64k(b"KRC1" + b"\0" * 1000)
        with self.assertRaises(C.ConvertError):
            C.parse_pj64k(b"KRC1")

    def test_krc0_truncated(self):
        d = make_krc0([inp(block(), block()), chat("a", "hello"), drop("b", 2)], end=False)
        self.assertEqual(len(C.parse_pj64k(d)[1]), 3)
        for cut in range(272 + 1, len(d)):
            try:
                _, recs = C.parse_pj64k(d[:cut])
            except C.ConvertError:
                continue
            # a cut at a record boundary is a shorter, valid file; anywhere else must raise
            self.assertIn(cut, (272 + 3 + 48, 272 + 3 + 48 + 1 + 2 + 6), cut)
        with self.assertRaises(C.ConvertError):
            C.parse_pj64k(d[:200])
        with self.assertRaisesRegex(C.ConvertError, "unknown record"):
            C.parse_pj64k(d + b"\x99")

    def test_krc0_two_byte_tail(self):
        d = make_krc0([inp(block(), block())], end=False) + b"\x12\xff"
        with self.assertRaisesRegex(C.ConvertError, "truncated"):
            C.parse_pj64k(d)

    def test_krc0_cut_mid_record_is_not_taken_for_the_end_marker(self):
        d = make_krc0([inp(block(), block())], end=False)[:-10]
        with self.assertRaisesRegex(C.ConvertError, "truncated"):
            C.parse_pj64k(d)


def make_rmgk(magic=b"KRC1", app=b"RMG-K v0.9.16"):
    """A synthetic krec in RMG-K's layout: a 400-byte header with the app name at offset 4."""
    header = bytearray(400)
    header[0:4] = magic
    header[4:4 + len(app)] = app
    header[132:132 + 11] = b"Example ROM"
    struct.pack_into("<Iii", header, 260, 1759350000, 1, 2)
    return bytes(header) + b"\x12" + struct.pack("<H", 8) + bytes(8)


class NotProject64kTests(unittest.TestCase):
    def test_rmgk_krec_is_refused_with_a_pointer_to_rmgk_export(self):
        for magic in (b"KRC1", b"KRC0"):
            with self.assertRaisesRegex(C.ConvertError, "not a Project64k krec.*RMG-K krec.*Export Replays"):
                C.parse_pj64k(make_rmgk(magic))
        with self.assertRaisesRegex(C.ConvertError, "not a Project64k krec.*Export Replays"):
            tape.build_tape(make_rmgk())

    def test_scan_excludes_an_rmgk_krec_with_that_reason(self):
        entry, why = sessionlist.describe(make_rmgk(), "x.krec")
        self.assertIsNone(entry)
        self.assertIn("this is an RMG-K krec", why)

    def test_converted_copy_asks_for_the_original(self):
        d = make_rmgk(app=b"Project 64k 0.13 (01 Aug 2003) (converted)")
        with self.assertRaisesRegex(C.ConvertError, "Give the original Project64k krec"):
            C.parse_pj64k(d)


class CutTests(unittest.TestCase):
    def test_no_cut_when_every_record_has_the_header_size(self):
        d = make_pj64k([inp(block(), block())] * 5)
        self.assertEqual(C.cut_krec(d), (d, None))
        self.assertEqual(C.cut_krec(make_raw([]))[1], None)

    def test_cut_at_the_first_short_record(self):
        recs = [(1, b""), inp(block(), block()), inp(block(), block()), inp(block()), inp(block(), block()),
                drop("a", 2)]
        for mk in (make_pj64k, make_raw):
            d, cut = C.cut_krec(mk(recs))
            self.assertEqual((cut["at_record"], cut["kept_frames"], cut["kept_records"], cut["dropped_records"]),
                             (3, 2, 3, 3))
            self.assertEqual((cut["wrong_size"], cut["expected_size"]), (24, 48))
            self.assertIn("shorter blocks after a player drop", cut["reason"])
            info, got = C.parse_pj64k(d)
            self.assertEqual(got, recs[:3] + [drop("a", 2)])     # the later drop record names a player
            self.assertEqual((cut["kept_later_drops"], cut["original_layout"]),
                             (1, "KRC1" if mk is make_pj64k else "KRC1-raw"))
            self.assertEqual((info["stamp"], info["local"], info["players"], info["game"]),
                             (1759350000, 1, 2, GAME))
            self.assertEqual(info["layout"], "KRC1-raw")
            # the cut file converts like any other
            C.convert_bytes(d, 2)
            self.assertEqual(C.cut_krec(d), (d, None))

    def test_names_from_drops_after_the_cut(self):
        recs = [(1, b""), inp(block(), block()), inp(block()), inp(block()), chat("x", "late chat"),
                drop("p1", 1), inp(block()), drop("p2", 2)]
        d, cut = C.cut_krec(make_pj64k(recs))
        got = [t for t, _ in C.parse_pj64k(d)[1]]
        self.assertEqual(got, [1, 1, 4, 4])                    # no late value record or chat, both drops
        self.assertEqual(cut["kept_later_drops"], 2)
        from players import analyze
        self.assertEqual(sorted(analyze(d, "x.krec")["names_from_drops"].values()), ["p1", "p2"])

    def test_krc0_is_not_cut(self):
        with self.assertRaises(C.ConvertError):
            C.cut_krec(make_krc0([inp(block(), block()), inp(block())]))


if __name__ == "__main__":
    unittest.main()

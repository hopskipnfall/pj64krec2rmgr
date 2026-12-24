"""Tests for names.analyse (drop / chat-2p / server-lag).  Run: python3 -I pj64kve/test_names.py"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import names  # noqa: E402
import tape as tapemod  # noqa: E402


def enc(s):
    return s.encode("cp932")


def mk(players, local, events, drop_names=None):
    t = tapemod.Tape(game_name=b"x", player=local, num_players=players, epoch=1738586625, cf=2,
                     cf_source="t", names=[b""] * 4, cheats=[], events=list(events))
    for ev in events:
        if isinstance(ev, tapemod.Drop) and 1 <= ev.player <= 4 and not t.names[ev.player - 1]:
            t.names[ev.player - 1] = ev.nick
    return t


V = tapemod.Values(b"")


def chat(nick, msg=""):
    return tapemod.Chat(enc(nick), enc(msg))


class NamesTests(unittest.TestCase):
    def setUp(self):
        # invented nicknames of "the user", whatever the local config says
        self.addCleanup(setattr, names.players, "USER_NAMES", names.players.USER_NAMES)
        names.players.USER_NAMES = ("甲", "own")

    def test_without_configured_nicks_only_evidence_names_a_port(self):
        names.players.USER_NAMES = ()
        a = names.analyse(mk(2, 1, [V, chat("テスト", "gg"), tapemod.Drop(enc("甲"), 1)]))
        self.assertEqual(a["names"][1], b"")            # no chat-2p guess: the chatter may be the recorder
        self.assertEqual(a["user_port"], 1)             # the header's local player

    def test_local_nick_names_the_header_local_port_and_the_other_by_elimination(self):
        t = mk(2, 2, [V, chat("testerb＠3先", "gg"), chat("甲[CF2]", "gg"), chat("Server", "x")])
        a = names.analyse(t)
        self.assertEqual(a["names"][:2], [enc("testerb＠3先"), enc("甲[CF2]")])
        self.assertEqual(a["basis"][:2], ["chat-2p", "local-nick"])
        self.assertEqual(a["user_port"], 2)

    def test_local_nick_in_three_player_sessions_names_only_the_local_port(self):
        t = mk(3, 3, [V, chat("7"), chat("甲[CF2-1]@mati"), chat("甲[CF2]"), tapemod.Drop(enc("こけし@待ち"), 1)])
        a = names.analyse(t)
        self.assertEqual(a["names"][:3], [enc("こけし@待ち"), b"", enc("甲[CF2-1]@mati")])
        self.assertEqual(a["basis"][:3], ["drop", "unknown", "local-nick"])
        self.assertEqual({n["nick"] for n in a["nicks"] if n["kind"] == "chat"},
                         {"7", "甲[CF2-1]@mati", "甲[CF2]"})

    def test_local_nick_never_overrides_a_drop(self):
        t = mk(2, 1, [V, chat("甲"), tapemod.Drop(enc("ABC"), 1)])
        self.assertEqual(names.analyse(t)["names"][0], enc("ABC"))
        # a drop shows the user's nick on the other port: the local port is not the user's
        t = mk(2, 1, [V, chat("甲"), tapemod.Drop(enc("甲"), 2)])
        self.assertEqual(names.analyse(t)["basis"][:2], ["unknown", "drop"])

    def test_two_different_user_nicks_leave_the_local_port_unnamed(self):
        t = mk(2, 1, [V, chat("甲"), chat("own")])
        a = names.analyse(t)
        self.assertEqual(a["basis"][0], "unknown")
        self.assertTrue(a["notes"])

    def test_no_elimination_without_a_sign_of_the_user(self):
        t = mk(2, 1, [V, chat("偽名＠待ち", "hi")])
        self.assertEqual(names.analyse(t)["basis"][:2], ["unknown", "unknown"])

    def test_a_desync_notice_is_not_a_player(self):
        t = mk(2, 1, [V, chat("Desynch Detected!", "Player is lagged: x"), tapemod.Drop(enc("甲"), 1)])
        a = names.analyse(t)
        self.assertEqual((a["names"][1], a["basis"][1]), (b"", "unknown"))
        self.assertIn("Desynch Detected!", [n["nick"] for n in a["nicks"]])
        # and it does not make the one real nick ambiguous
        t = mk(2, 1, [V, chat("Desynch Detected!"), chat("テスト"), tapemod.Drop(enc("甲"), 1)])
        self.assertEqual(names.analyse(t)["names"][1], enc("テスト"))

    def test_drop_is_slot_exact(self):
        t = mk(2, 1, [V, tapemod.Drop(enc("甲＠待ち"), 1), tapemod.Drop(enc("guest"), 2)])
        a = names.analyse(t)
        self.assertEqual(a["basis"][:2], ["drop", "drop"])
        self.assertEqual(a["names"][1], enc("guest"))

    def test_chat_2p_names_the_other_port(self):
        t = mk(2, 1, [V, chat("甲＠待ち", "hi"), chat("テスト", "gg"), chat("Server", "x"),
                      tapemod.Drop(enc("甲＠待ち"), 1)])
        a = names.analyse(t)
        self.assertEqual(a["names"][1], enc("テスト"))
        self.assertEqual(a["basis"][1], "chat-2p")
        self.assertEqual(a["user_port"], 1)

    def test_chat_2p_ambiguous_stays_unknown(self):
        t = mk(2, 1, [V, chat("テスト"), chat("guest"), tapemod.Drop(enc("甲"), 1)])
        a = names.analyse(t)
        self.assertEqual(a["basis"][1], "unknown")
        self.assertTrue(a["notes"])
        self.assertEqual({n["nick"] for n in a["nicks"] if n["kind"] == "chat"}, {"テスト", "guest"})

    def test_chat_not_used_in_three_player_sessions(self):
        t = mk(3, 1, [V, chat("テスト"), tapemod.Drop(enc("甲"), 1)])
        self.assertEqual(names.analyse(t)["basis"][1:3], ["unknown", "unknown"])

    def test_server_lag_names_the_laggiest_port(self):
        t = mk(3, 1, [V, tapemod.Drop(enc("甲"), 1),
                      chat("Server", "Lag definitively caused by players: P1: 0.00s, P2: 0.00s, P3: 1.20s"),
                      chat("Server", "Recommendation: ためし should try playing on 3f. Enter 42 in the ping spoof field")])
        a = names.analyse(t)
        self.assertEqual(a["names"][2], enc("ためし"))
        self.assertEqual(a["basis"][2], "server-lag")

    def test_server_lag_japanese_and_ties_are_not_used(self):
        t = mk(3, 1, [V, tapemod.Drop(enc("甲"), 1),
                      chat("Server", "プレイヤーによる測定されたラグ： P1: 0.03秒, P2: 1.90秒, P3: 0.02秒"),
                      chat("Server", "推奨：ためしが3fにしたら快適になるかもしれません。")])
        self.assertEqual(names.analyse(t)["basis"][1], "server-lag")
        t = mk(3, 1, [V, tapemod.Drop(enc("甲"), 1),
                      chat("Server", "Lag caused by players: P1: 0.00s, P2: 1.00s, P3: 1.00s"),
                      chat("Server", "Recommendation: ためし should try playing on 3f.")])
        self.assertEqual(names.analyse(t)["basis"][1:], ["unknown", "unknown", "unknown"])

    def test_nicks_seen_have_first_seen_record_and_time(self):
        t = mk(2, 1, [V, V, chat("テスト", "a"), V, chat("テスト", "b")])
        n = [x for x in names.analyse(t)["nicks"] if x["nick"] == "テスト"][0]
        self.assertEqual((n["record"], n["frame"], n["count"]), (2, 2, 2))
        self.assertTrue(n["time"].startswith("2025-02-03T"))


if __name__ == "__main__":
    unittest.main()

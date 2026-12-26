"""Krec -> tape converter for the PJ64KVE playback stub.

A tape is the Project64k krec reduced to what the stub and the recorder
need, in recorded order. See TAPE_FORMAT.md for the binary layout.
Parsing is done by pj64k-archive/convert.py and players.py.
"""
import json
import os
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from typing import List, Optional, Tuple, Union

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "..", "pj64k-archive"))
import convert  # noqa: E402
import players  # noqa: E402
import roms  # noqa: E402

MAGIC = b"PJTAPE01"
EV_VALUES, EV_CHAT, EV_DROP = 1, 3, 4


@dataclass(frozen=True)
class Values:
    data: bytes


@dataclass(frozen=True)
class Chat:
    nick: bytes
    msg: bytes


@dataclass(frozen=True)
class Drop:
    nick: bytes
    player: int


Event = Union[Values, Chat, Drop]


@dataclass
class Tape:
    game_name: bytes
    player: int
    num_players: int
    epoch: int
    cf: int
    cf_source: str
    names: List[bytes]
    cheats: List[Tuple[int, int, int]]
    events: List[Event] = field(default_factory=list)


def choose_cf(data: bytes, cf: Optional[int] = None):
    """(cf, source). An explicit cf wins; else the counter factor named in a
    nick or chat line (players.cf_hints, the existing pipeline's signal; the
    most often named one wins, the lower on a tie); else the default of the
    game's profile (roms.py): 2 for J, which the ROM database gives and 690 of
    the 703 Japanese-ROM sessions used; 1 for NA and 19XXTE 1.6, where real
    playbacks ran right at 1 and fell apart at 2."""
    if cf is not None:
        return cf, "argument"
    hints = players.analyze(data)["cf_hints"]
    if hints:
        best = max(hints.items(), key=lambda kv: (kv[1], -kv[0]))[0]
        return best, "nick/chat hint cf%d (%s)" % (best, ", ".join(
            "cf%d x%d" % kv for kv in sorted(hints.items())))
    try:
        profile = roms.require(convert.parse_pj64k(data)[0]["game"])
    except ValueError as e:
        raise convert.ConvertError(str(e))
    return profile.default_cf, "default (no nick/chat hint)"


def _cheat_size(address):
    # GameShark type byte: 0x80 writes 8 bits, 0x81 writes 16 bits
    top = address >> 24
    if top == 0x80:
        return 1
    if top == 0x81:
        return 2
    return 0    # not a GameShark write code (garbled in the krec): size unknown


def build_tape(krec_bytes: bytes, *, cf: Optional[int] = None,
               names: Optional[List[str]] = None) -> Tape:
    info, records = convert.parse_pj64k(krec_bytes)
    try:
        profile = roms.require(info["game"])
    except ValueError as e:
        raise convert.ConvertError(str(e))
    cf, cf_source = choose_cf(krec_bytes, cf)
    if not 1 <= cf <= 6:
        raise convert.ConvertError("counter factor %d out of range 1-6" % cf)

    events: List[Event] = []
    tape_names = [b""] * 4
    for t, rec in records:
        if t == 0x01:
            events.append(Values(bytes(rec)))     # zero-length ones too
        elif t == 0x03:
            nick, _, msg = rec.partition(b"\0")
            events.append(Chat(nick, convert._cstr(msg)))
        elif t == 0x04:
            nick, _, rest = rec.partition(b"\0")
            slot = struct.unpack_from("<H", rest)[0] if len(rest) >= 2 else 0
            if not 0 <= slot <= 255:
                raise convert.ConvertError("drop slot %d out of range" % slot)
            events.append(Drop(nick, slot))
            if 1 <= slot <= 4 and not tape_names[slot - 1]:
                tape_names[slot - 1] = nick
    for k, name in enumerate(convert.parse_names_arg(",".join(names)) if names else []):
        if name:
            tape_names[k] = name.encode("cp932")

    cheats, seen = [], set()
    for group in convert.extract_cheat_groups(krec_bytes):
        for address, value in group:
            if (address, value) not in seen:
                seen.add((address, value))
                cheats.append((address, value, _cheat_size(address)))

    return Tape(game_name=profile.emulator_name.encode("latin1"), player=info["local"],
                num_players=info["players"], epoch=info["stamp"], cf=cf,
                cf_source=cf_source, names=tape_names, cheats=cheats, events=events)


def write_tape(tape: Tape, path: str) -> None:
    header = json.dumps(dict(
        game_name=tape.game_name.hex(), player=tape.player,
        num_players=tape.num_players, epoch=tape.epoch, cf=tape.cf,
        cf_source=tape.cf_source, names=[n.hex() for n in tape.names],
        cheats=[list(c) for c in tape.cheats]), ensure_ascii=True).encode("utf-8")
    out = bytearray(MAGIC + struct.pack("<I", len(header)) + header)
    for ev in tape.events:
        if isinstance(ev, Values):
            t, payload = EV_VALUES, ev.data
        elif isinstance(ev, Chat):
            t, payload = EV_CHAT, ev.nick + b"\0" + ev.msg
        elif isinstance(ev, Drop):
            t, payload = EV_DROP, ev.nick + b"\0" + bytes([ev.player])
        else:
            raise TypeError(ev)
        out += struct.pack("<BI", t, len(payload)) + payload
    with open(path, "wb") as f:
        f.write(out)


def read_tape(path: str) -> Tape:
    with open(path, "rb") as f:
        b = f.read()
    if b[:8] != MAGIC:
        raise ValueError("not a tape")
    (hl,) = struct.unpack_from("<I", b, 8)
    h = json.loads(b[12:12 + hl].decode("utf-8"))
    events: List[Event] = []
    i = 12 + hl
    while i < len(b):
        t, n = struct.unpack_from("<BI", b, i)
        i += 5
        p = b[i:i + n]
        if len(p) != n:
            raise ValueError("truncated tape")
        i += n
        if t == EV_VALUES:
            events.append(Values(p))
        elif t == EV_CHAT:
            nick, _, msg = p.partition(b"\0")
            events.append(Chat(nick, msg))
        elif t == EV_DROP:
            nick, _, rest = p.partition(b"\0")
            events.append(Drop(nick, rest[0]))
        else:
            raise ValueError("unknown event type %d" % t)
    return Tape(game_name=bytes.fromhex(h["game_name"]), player=h["player"],
                num_players=h["num_players"], epoch=h["epoch"], cf=h["cf"],
                cf_source=h["cf_source"], names=[bytes.fromhex(n) for n in h["names"]],
                cheats=[tuple(c) for c in h["cheats"]], events=events)

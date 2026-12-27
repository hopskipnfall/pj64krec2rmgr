#!/usr/bin/env python3
"""The games the converter can play, one profile each. The only place with facts about a ROM.

    roms.py key TAPE         the profile key of a tape's game
    roms.py rom-file TAPE    the file name its ROM has in the emulator's ROM folder
    roms.py default-rom-file that of the ROM every slot starts with (j)
    roms.py check-rom TAPE FILE    fail unless FILE's header is the tape's ROM

Standard library only, and no imports from this repository: it also runs on the machine with the emulator.
"""
import json
import re
import struct
import sys
from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class Profile:
    key: str
    game_names: Tuple[str, ...]     # as a krec names the game
    emulator_name: str              # the name the emulator is given to start it (goes on the tape)
    good_name: str                  # .rmgr goodName
    section: str                    # its section in Project64.rdb
    rom_file: str                   # in pfx32/drive_c/icons/Project64k/rom/
    addresses: str                  # name of the address set in rmgr-resim/ssb.py
    one_shot: int                   # cheat address that only writes the screen id once
    default_cf: int                 # counter factor when nothing says otherwise
    start_hold: int = 1             # frames START must be held to pause
    rdram_size: Optional[int] = None    # MB its database section says, where that matters
    copy_of: Optional[str] = None       # profile whose rdb section is copied when the emulator has none
    self_mod: Optional[str] = None      # its section's "Self-modifying code Method", where the copied one is wrong
    remix_layout: Optional[str] = None  # Smash Remix: name of its settings' addresses in rmgr-resim/remix.py
    max_character: int = 0x0B           # highest character id a player can have


_J = "Nintendo All-Star! Dairantou Smash Brothers (J)"
_NA = "Super Smash Bros. (U)"

PROFILES = {p.key: p for p in (
    Profile("j", (_J,), _J, _J + " [!]", "[67D20729-F696774C-C:4A]", _J + " [!].z64", "JP", 0x0A2A90, 2),
    Profile("na", (_NA, _NA + " [!]"), _NA, _NA + " [!]", "[916B8B5B-780B85A4-C:45]", _NA + " [!].z64",
            "NA", 0x0A4AD0, 1, rdram_size=4),
    # 19XXTE pauses on the 31st frame START is held
    Profile("te16", ("19XXTE 1.6",), "19XXTE 1.6", "19XX TE 1.6", "[50BB7AAB-79719420-C:45]", "19XXTE 1.6.z64",
            "NA", 0x0A4AD0, 1, start_hold=31, rdram_size=8, copy_of="na"),
    # "Change Memory", which the NA section has, puts a marker over the first instruction of compiled code. Remix
    # reads such an instruction before it looks at the stick (Joypad.asm, update_stick_), so its settings menu
    # ignores the stick, the wrong settings are chosen, and the match goes out of sync.
    # Remix has a Hold To Pause setting, which the .rmgr says (rmgr.Match.start_hold)
    Profile("remix152", ("SmashRemix1.5.2",), "SmashRemix1.5.2", "SmashRemix1.5.2", "[05BA5CCD-ABB97C1E-C:45]",
            "SmashRemix1.5.2.z64", "NA", 0x0A4AD0, 1, rdram_size=8, copy_of="na",
            self_mod="Check Memory & cache", remix_layout="REMIX_152",
            max_character=0x59),
    Profile("remix200", ("SmashRemix2.0.0",), "SmashRemix2.0.0", "SmashRemix2.0.0", "[D68CEFC0-0B81D955-C:45]",
            "SmashRemix2.0.0.z64", "NA", 0x0A4AD0, 1, rdram_size=8, copy_of="na",
            self_mod="Check Memory & cache", remix_layout="REMIX_200",
            max_character=0x60),
)}


def profile_for_game(name):
    """The profile of a krec's (or a tape's) game name, bytes or str; None if it is not supported."""
    if isinstance(name, bytes):
        name = name.decode("latin1")
    name = name.rstrip(" ")
    return next((p for p in PROFILES.values() if name in p.game_names), None)


def supported():
    return ", ".join("%s (%s)" % (p.emulator_name, p.key) for p in PROFILES.values())


def require(name):
    """profile_for_game, or ValueError."""
    p = profile_for_game(name)
    if p is None:
        raise ValueError("unsupported game %r: supported are %s" % (
            name.decode("latin1") if isinstance(name, bytes) else name, supported()))
    return p


def parse_selection(text):
    """'j', 'na,te16' or 'all' -> profile keys."""
    keys = [k.strip() for k in text.split(",")]
    if keys == ["all"]:
        return tuple(PROFILES)
    bad = [k for k in keys if k not in PROFILES]
    if bad:
        raise ValueError("unknown ROM %r: use %s or all" % (bad[0], ", ".join(PROFILES)))
    return tuple(keys)


def profile_of_tape(path):
    """The profile of a tape file (layout: TAPE_FORMAT.md). ValueError if it cannot be told."""
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:8] != b"PJTAPE01":
            raise ValueError("%s: not a tape" % path)
        header = json.loads(f.read(struct.unpack("<I", head[8:])[0]).decode("utf-8"))
    return require(bytes.fromhex(header["game_name"]))


def section_span(data, section):
    """(start, end) of a section in the bytes of a Project64.rdb, or None."""
    m = re.search(rb"(?m)^" + re.escape(section.encode()), data)
    if not m:
        return None
    end = data.find(b"\n[", m.end())
    return m.start(), len(data) if end < 0 else end


def rom_problem(path, profile):
    """Why the file is not the profile's ROM, going by its header, or None."""
    with open(path, "rb") as f:
        head = bytearray(f.read(0x40))
    if len(head) < 0x40:
        return "%s is not an N64 ROM" % path
    magic = bytes(head[:4]).hex()
    if profile.key == "j":      # the emulator reads any byte order, and J setups that work must stay working
        if magic == "37804012":
            head[0::2], head[1::2] = head[1::2], head[0::2]
        elif magic == "40123780":
            head = bytearray(b"".join(head[i:i + 4][::-1] for i in range(0, 0x40, 4)))
        magic = bytes(head[:4]).hex()
    if magic != "80371240":
        return "%s is not an N64 ROM in .z64 byte order" % path
    found = "[%08X-%08X-C:%02X]" % (struct.unpack_from(">II", head, 0x10) + (head[0x3E],))
    if found != profile.section:
        return "%s is not %s: its header says %s, not %s" % (path, profile.emulator_name, found, profile.section)
    return None


def main(argv):
    if argv[1:2] == ["check-rom"] and len(argv) == 4:
        try:
            problem = rom_problem(argv[3], profile_of_tape(argv[2]))
        except (OSError, ValueError) as e:
            problem = str(e)
        if problem:
            raise SystemExit("roms: %s" % problem)
        return
    if argv[1:] == ["default-rom-file"]:
        print(PROFILES["j"].rom_file)
        return
    if len(argv) != 3 or argv[1] not in ("key", "rom-file"):
        raise SystemExit("usage: roms.py key|rom-file TAPE, or roms.py default-rom-file, or roms.py check-rom TAPE FILE")
    try:
        p = profile_of_tape(argv[2])
    except (OSError, ValueError) as e:
        raise SystemExit("roms: %s" % e)
    print(p.key if argv[1] == "key" else p.rom_file)


if __name__ == "__main__":
    main(sys.argv)

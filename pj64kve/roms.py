#!/usr/bin/env python3
"""The games the converter can play, one profile each. The only place with facts about a ROM.

    roms.py key TAPE         the profile key of a tape's game
    roms.py rom-file TAPE    the file name its ROM has in the emulator's ROM folder
    roms.py default-rom-file that of the ROM every slot starts with (j)

Standard library only, and no imports from this repository: it also runs on the machine with the emulator.
"""
import json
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
    start_hold: int = 1             # frames START must be held to pause
    rdram_size: Optional[int] = None    # MB, for a section this converter adds
    copy_of: Optional[str] = None       # profile whose rdb section is copied when the emulator has none


_J = "Nintendo All-Star! Dairantou Smash Brothers (J)"
_NA = "Super Smash Bros. (U)"

PROFILES = {p.key: p for p in (
    Profile("j", (_J,), _J, _J + " [!]", "[67D20729-F696774C-C:4A]", _J + " [!].z64", "JP", 0x0A2A90),
    Profile("na", (_NA, _NA + " [!]"), _NA, _NA + " [!]", "[916B8B5B-780B85A4-C:45]", _NA + " [!].z64",
            "NA", 0x0A4AD0),
    # 19XXTE pauses on the 31st frame START is held
    Profile("te16", ("19XXTE 1.6",), "19XXTE 1.6", "19XX TE 1.6", "[50BB7AAB-79719420-C:45]", "19XXTE 1.6.z64",
            "NA", 0x0A4AD0, start_hold=31, rdram_size=8, copy_of="na"),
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


def main(argv):
    if argv[1:] == ["default-rom-file"]:
        print(PROFILES["j"].rom_file)
        return
    if len(argv) != 3 or argv[1] not in ("key", "rom-file"):
        raise SystemExit("usage: roms.py key|rom-file TAPE, or roms.py default-rom-file")
    try:
        p = profile_of_tape(argv[2])
    except (OSError, ValueError) as e:
        raise SystemExit("roms: %s" % e)
    print(p.key if argv[1] == "key" else p.rom_file)


if __name__ == "__main__":
    main(sys.argv)

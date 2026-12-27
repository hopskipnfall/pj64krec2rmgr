#!/usr/bin/env python3
"""Set "Counter Factor" for the tape's ROM in Project64.rdb (byte-exact otherwise), and for Smash Remix
"Self-modifying code Method" (roms.Profile.self_mod).

  set_cf.py RDB CF TAPE      prints "cf=N" when the section already has / now has that value

A ROM the database does not know (19XXTE) gets a section added first, a copy of the NA one.
"""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import roms  # noqa: E402


def _missing(profile):
    return SystemExit("set_cf: the rom database has no section %s for %s" % (profile.section, profile.emulator_name))


def ensure_section(data: bytes, profile) -> bytes:
    """data with a section for the profile; bytes already there are not touched."""
    if roms.section_span(data, profile.section):
        return data
    if not profile.copy_of:
        raise _missing(profile)
    source = roms.PROFILES[profile.copy_of]
    span = roms.section_span(data, source.section)
    if not span:
        raise _missing(source)
    keys = [line for line in data[span[0]:span[1]].replace(b"\r", b"").split(b"\n")[1:] if b"=" in line]
    wanted = {b"Good Name": profile.emulator_name.encode(), b"Internal Name": profile.emulator_name.encode(),
              b"RDRAM Size": b"%d" % profile.rdram_size}
    out = []
    for line in keys:
        name = line.split(b"=", 1)[0]
        out.append(name + b"=" + wanted.pop(name) if name in wanted else line)
    out += [name + b"=" + value for name, value in wanted.items()]
    end = b"" if data.endswith(b"\n") else b"\r\n"
    if not (data + end).endswith((b"\n\r\n", b"\n\n")):
        end += b"\r\n"
    return data + end + b"\r\n".join([profile.section.encode()] + out) + b"\r\n"


def set_cf(data: bytes, cf: int, profile) -> bytes:
    span = roms.section_span(data, profile.section)
    if not span:
        raise _missing(profile)
    start, end = span
    body = data[start:end]
    new, n = re.subn(rb"(?m)^Counter Factor=\d+", b"Counter Factor=%d" % cf, body, count=1)
    if n != 1:
        if profile.key == "j":
            raise SystemExit("set_cf: no Counter Factor line in the section %s" % profile.section)
        head = profile.section.encode()
        new = head + b"\r\nCounter Factor=%d" % cf + body[len(head):]
    return data[:start] + new + data[end:]


def set_self_mod(data: bytes, profile) -> bytes:
    """data with the profile's own "Self-modifying code Method", for profiles that name one."""
    if not profile.self_mod:
        return data
    start, end = roms.section_span(data, profile.section)
    line = b"Self-modifying code Method=" + profile.self_mod.encode()
    body, n = re.subn(rb"(?m)^Self-modifying code Method=[^\r\n]*", line, data[start:end], count=1)
    if n != 1:
        head = profile.section.encode()
        body = head + b"\r\n" + line + body[len(head):]
    return data[:start] + body + data[end:]


def main(argv):
    path, cf = argv[1], int(argv[2])
    if not 1 <= cf <= 6:
        raise SystemExit("set_cf: cf out of range")
    try:
        profile = roms.profile_of_tape(argv[3])
    except (OSError, ValueError) as e:
        raise SystemExit("set_cf: %s" % e)
    with open(path, "rb") as f:
        data = f.read()
    full = ensure_section(data, profile)
    out = set_self_mod(set_cf(full, cf, profile), profile)
    if full != data:
        # the emulator's cached ROM list does not know the new entry. Gone before the database is
        # written: a kill in between must not leave the old list beside the new database
        try:
            os.remove(os.path.join(os.path.dirname(os.path.abspath(path)), "Project64.cache"))
        except FileNotFoundError:
            pass
    if out != data:
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(out)
        os.replace(tmp, path)
    print("cf=%d" % cf)


if __name__ == "__main__":
    main(sys.argv)

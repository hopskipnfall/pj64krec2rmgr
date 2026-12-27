#!/usr/bin/env python3
"""Session lists for the PJ64KVE batch: ids, sources, order.

    sessionlist.py scan ROOT --out part.json [--rom j|na|te16|remix152|remix200|all] [--host HOST] [--user USER]
    sessionlist.py merge part.json [part.json ...] --out sessions.json

scan reads every .krec under ROOT (Project64k KRC1, KRC1 uncompressed, KRC0), keeps the readable
ones of the chosen ROMs (--rom, comma list allowed, default j; see roms.py) that have at least one non-empty values record, and writes their entries plus
the excluded files with the reason. merge joins the parts, makes the ids unique and orders the
sessions by recording date (header time, then id). The result is what run_batch.py --sessions
takes: {"sessions": [entry, ...], "excluded": [...], "totals": {...}}.

Session ids keep the existing style, 12 hex digits: the header time as 8 hex digits and the
local player and player count as two decimal digits each (600000000102). KRC1 files already are
named that way and keep their file name (the name is PJ64k's own; the header is what is believed
for local/players). KRC0 files are named <time>_<game>.krec, so their id is built from the header.
If two sessions get the same id, each gets "-<first 6 hex of the file's sha256>" added.
The original file name stays in the entry ("file") and run_krec writes it to sidecar.json.
A KRC1 session whose value records become shorter than the header's player count allows (after a
player drop) is cut at the first such record when at least MIN_CUT_FRAMES good frames come before
it; the entry has "cut" with the reason, and run_krec cuts the same way and records it.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "..", "pj64k-archive"))
import convert  # noqa: E402
import roms  # noqa: E402

FPS = 60.0
MIN_CUT_FRAMES = 10000      # a session with shorter records is kept (cut there) only with this many good frames
ID_RE = re.compile(r"^[0-9a-f]{12}$")


def header_id(stamp, local, players):
    return "%08x%02d%02d" % (stamp & 0xFFFFFFFF, local % 100, players % 100)


def session_id(layout, stamp, local, players, filename):
    """The id of a krec: its own 12-hex file name (KRC1), else built from the header."""
    stem = os.path.splitext(os.path.basename(filename))[0]
    if layout != "KRC0" and ID_RE.match(stem):
        return stem
    return header_id(stamp, local, players)


def iso(stamp):
    return datetime.datetime.fromtimestamp(stamp, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def describe(data, filename, keys=("j",)):
    """-> (entry or None, reason or None). entry has no source yet."""
    if not data:
        return None, "empty file"
    try:
        info, records = convert.parse_pj64k(data)
    except convert.ConvertError as e:
        return None, "unreadable: %s" % e
    n = info["players"]
    cut = None
    if info["layout"] == "KRC0":
        for t, rec in records:
            if t == 1 and rec and len(rec) != convert.PJ64K_BLOCK * n:
                return None, "unreadable: input record of %d bytes for %d players" % (len(rec), n)
    else:
        cdata, cut = convert.cut_krec(data)
    if cut:
        if cut["kept_frames"] < MIN_CUT_FRAMES:
            return None, ("unreadable: input record of %d bytes for %d players (only %d good frames before it)"
                          % (cut["wrong_size"], n, cut["kept_frames"]))
        _info, records = convert.parse_pj64k(cdata)
    nonempty = sum(1 for t, rec in records if t == 1 and rec)
    zero = sum(1 for t, rec in records if t == 1 and not rec)
    profile = roms.profile_for_game(info["game"])
    if profile is None or profile.key not in keys:
        return None, "other game"
    if not nonempty:
        return None, "no values records"
    entry = {
        "id": session_id(info["layout"], info["stamp"], info["local"], n, filename),
        "file": os.path.basename(filename), "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(), "layout": info["layout"], "rom": profile.key,
        "stamp": info["stamp"], "date": iso(info["stamp"]), "local": info["local"], "players": n,
        "frames": nonempty, "zero_frames": zero, "hours": round(nonempty / FPS / 3600, 4),
    }
    if cut:
        entry["cut"] = cut
    return entry, None


def scan(root, host=None, user=None, only=None, keys=("j",)):
    sessions, excluded = [], []
    for dp, _dn, fn in os.walk(root):
        for x in sorted(fn):
            if not x.lower().endswith(".krec") or (only and x not in only and x[:-5] not in only):
                continue
            p = os.path.join(dp, x)
            with open(p, "rb") as f:
                data = f.read()
            e, why = describe(data, x, keys)
            if e is None:
                excluded.append({"file": x, "reason": why, "size": len(data)})
                continue
            src = {"path": os.path.abspath(p)}
            if host:
                src.update(host=host)
                if user:
                    src["user"] = user
            e["source"] = src
            sessions.append(e)
    return sessions, excluded


def merge(parts):
    sessions, excluded = [], []
    for p in parts:
        sessions += p.get("sessions", [])
        excluded += p.get("excluded", [])
    by_sha = {}
    kept = []
    for e in sorted(sessions, key=lambda e: (e["stamp"], e["file"])):
        if e["sha256"] in by_sha:
            excluded.append({"file": e["file"], "reason": "same bytes as %s" % by_sha[e["sha256"]],
                             "size": e["size"]})
            continue
        by_sha[e["sha256"]] = e["file"]
        kept.append(e)
    count = {}
    for e in kept:
        count[e["id"]] = count.get(e["id"], 0) + 1
    for e in kept:
        if count[e["id"]] > 1:
            e["id"] = "%s-%s" % (e["id"], e["sha256"][:6])
    kept.sort(key=lambda e: (e["stamp"], e["id"]))
    ids = [e["id"] for e in kept]
    assert len(set(ids)) == len(ids), "ids are not unique"
    reasons = {}
    for x in excluded:
        k = "same bytes as another file" if x["reason"].startswith("same bytes") else x["reason"]
        reasons[k] = reasons.get(k, 0) + 1
    frames = sum(e["frames"] for e in kept)
    totals = {"sessions": len(kept), "frames": frames, "hours": round(frames / FPS / 3600, 2),
              "by_layout": {k: sum(1 for e in kept if e["layout"] == k) for k in sorted({e["layout"] for e in kept})},
              "players": {str(k): sum(1 for e in kept if e["players"] == k) for k in sorted({e["players"] for e in kept})},
              "first": kept[0]["date"] if kept else None, "last": kept[-1]["date"] if kept else None,
              "cut": sum(1 for e in kept if e.get("cut")),
              "excluded": len(excluded), "excluded_reasons": reasons}
    return {"sessions": kept, "excluded": excluded, "totals": totals}


def main(argv=None):
    ap = argparse.ArgumentParser(description="List Project64k (PJ64k) krecs for run_batch.py. "
                                             "Project64k krecs only, not RMG-K krecs.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("root")
    s.add_argument("--out", required=True)
    s.add_argument("--rom", default="j", help="%s or all, comma separated (default: j)" % ", ".join(roms.PROFILES))
    s.add_argument("--host")
    s.add_argument("--user")
    s.add_argument("--only", help="comma-separated file names or ids: scan just these")
    m = sub.add_parser("merge")
    m.add_argument("parts", nargs="+")
    m.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "scan":
        try:
            keys = roms.parse_selection(a.rom)
        except ValueError as e:
            ap.error(str(e))
        sessions, excluded = scan(a.root, a.host, a.user, set(a.only.split(",")) if a.only else None, keys)
        out = {"sessions": sessions, "excluded": excluded}
    else:
        out = merge([json.load(open(p, encoding="utf-8")) for p in a.parts])
    tmp = a.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, a.out)
    print(json.dumps(out.get("totals") or {"sessions": len(out["sessions"]), "excluded": len(out["excluded"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

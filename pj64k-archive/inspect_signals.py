#!/usr/bin/env python3 -I
"""Desync-heuristic signals for the review page's inspect mode.

    python3 -I review-server/inspect_signals.py EVENTS.json OUT.json [--queue Q.json]
        [--endinfo endinfo.json --handoff DIR] [--labels labels.jsonl]

EVENTS.json: per match {id, y, df, n, grabs, moves, deaths, dmg, ledgeW, pos}
(dmg = per-frame damage increases {f, p (victim), d}; pos = [f, x0, y0, x1, y1]
every 30 frames; ledgeW = ledge-to-ledge width of the stage, null if unknown).

Evidence (in sync): a "hit" is a damage increase to one player, merged with
increases to the same player <= HIT_GAP frames apart. A 20 s window (1200 f,
step 120) is "alive" if it holds >= EVIDENCE_HITS hits (either direction).
Change point, found from the END backwards (a desync never re-syncs): take the
last alive window; the suspect region starts at the last hit inside it. Stray
hits after that do not end the region, because a lone hit cannot make a
window alive.

Signals, evaluated on the suspect region (windows lying in it, or the region
itself if shorter than 20 s):
  low_damage_death  >= 1 death below LOW_DEATH_PCT damage
  low_death_share   MATCH-WIDE: >= SHARE_MIN_DEATHS deaths and >= SHARE_LOW of
                    all of them below LOW_DEATH_PCT (ignores the region)
  unprovoked_death  a death while the opponent is dead/reviving/entering
  early_redeath     low-damage death <= REDEATH_FRAMES after the player's respawn
  double_death      both players die within DOUBLE_DEATH_FRAMES, no hit between
  away_moves        >=3 ftilt/dtilt/fsmash starts (opponent not within 300),
                    >= half facing away from the opponent
  bad_grabs         >=5 grab starts, every one far (>1200) or facing away
  many_deaths       >=3 deaths
  drifting_apart    >= DRIFT_RUN samples (30 f apart) of fighter distance above
                    the stage width and strictly increasing, away from deaths
                    (display only unless DRIFT_IN_VERDICT)
  long_quiet_end    region >= LONG_QUIET_FRAMES AND (a death below
                    LONG_PATTERN_PCT in it, or drifting_apart); a quiet end
                    alone is not enough (LONG_NEEDS_PATTERN)
Verdict = desync if SIGNS_FOR_DESYNC or more signals fire in the region, possible if fewer do, else
good. unprovoked_death and double_death count as one, since they are often the same moment: both
players dying close together. One sign alone is usually just odd play, such as a missed edge guard.
"""
import json, os, statistics, sys

W, STEP = 1200, 120
HIT_GAP = 30
EVIDENCE_HITS = 3
LOW_DEATH_PCT = 17
LONG_QUIET_FRAMES = 12 * 60
LONG_NEEDS_PATTERN = True
LONG_PATTERN_PCT = 40
DRIFT_RUN = 3
DRIFT_NEEDS_ATTACK = True   # an attack start by either fighter within DRIFT_ATTACK_LOOKBACK frames of the run
DRIFT_ATTACK_LOOKBACK = 90
DRIFT_IN_VERDICT = False
SHARE_MIN_DEATHS = 4        # low_death_share: >= this many deaths in the region ...
SHARE_LOW = 0.75            # ... and at least this share of them below LOW_DEATH_PCT
REDEATH_FRAMES = 300        # early_redeath: low-damage death this soon after the player's own respawn
DOUBLE_DEATH_FRAMES = 300   # double_death: both players die within this, with no hit between
IN_VERDICT = {"low_damage_death", "away_moves", "bad_grabs", "many_deaths",
              "low_death_share", "unprovoked_death", "early_redeath",
              "double_death", "long_quiet_end"}
SIGNS_FOR_DESYNC = 2
SAME_SIGN = {"double_death": "unprovoked_death"}
NEXT_START_FRAMES = 1200  # "desynced from the very start" = region starts in the first 20 s
SIGNALS = ["low_damage_death", "away_moves", "bad_grabs", "many_deaths",
           "low_death_share", "unprovoked_death", "early_redeath", "double_death",
           "drifting_apart", "long_quiet_end"]


def cluster_hits(dmg):
    out, last = [], {}
    for x in sorted(dmg, key=lambda x: x["f"]):
        if x["p"] not in last or x["f"] - last[x["p"]] > HIT_GAP:
            out.append(x["f"])
        last[x["p"]] = x["f"]
    return sorted(out)


def drift_frames(m):
    """Frames ending a run of >= DRIFT_RUN increasing, above-stage-width distance samples."""
    w = m.get("ledgeW")
    if not w:
        return []
    dths = [x["f"] for x in m["deaths"]]
    ds = [(r[0], ((r[1] - r[3]) ** 2 + (r[2] - r[4]) ** 2) ** 0.5) for r in m.get("pos", [])
          if not any(f - 90 <= r[0] <= f + 300 for f in dths)]
    out, run = [], 0
    for i, (f, d) in enumerate(ds):
        if i > 0 and d > w and d > ds[i - 1][1] and f - ds[i - 1][0] == 30:
            run += 1
        else:
            run = 0
        if run >= DRIFT_RUN:
            if DRIFT_NEEDS_ATTACK and not any(
                    f - DRIFT_ATTACK_LOOKBACK <= a["f"] <= f for a in m.get("attacks", [])):
                continue
            out.append(f)
    return out


def span_signals(m, a, b, drift):
    ins = lambda f: a <= f < b
    fire = []
    d = [x for x in m["deaths"] if ins(x["f"])]
    if any(x["pct"] < LOW_DEATH_PCT for x in d):
        fire.append("low_damage_death")
    mv = [x for x in m["moves"] if ins(x["f"]) and x["dist"] >= 300]
    if len(mv) >= 3 and sum(1 for x in mv if not x["facing"]) * 2 >= len(mv):
        fire.append("away_moves")
    g = [x for x in m["grabs"] if ins(x["f"])]
    if len(g) >= 5 and all(x["dist"] > 1200 or not x["facing"] for x in g):
        fire.append("bad_grabs")
    if len(d) >= 3:
        fire.append("many_deaths")
    if any(ins(f) for f in drift):
        fire.append("drifting_apart")
    low = [x for x in d if x["pct"] < LOW_DEATH_PCT]
    # nobody could have caused this death: the opponent was dead, reviving or entering
    if any(x.get("opp") is not None and x["opp"] <= 9 for x in d):
        fire.append("unprovoked_death")
    sp = m.get("spawns", [])
    if any(any(0 < x["f"] - q["f"] <= REDEATH_FRAMES and q["p"] == x["p"] for q in sp) for x in low):
        fire.append("early_redeath")
    hit_f = cluster_hits(m.get("dmg", []))
    ds = sorted(d, key=lambda x: x["f"])
    if any(y["p"] != x["p"] and y["f"] - x["f"] <= DOUBLE_DEATH_FRAMES
           and not any(x["f"] < h < y["f"] for h in hit_f)
           for x, y in zip(ds, ds[1:])):
        fire.append("double_death")
    return fire


def region_start_from(windows):
    """windows: [{s, hits (frames of hits inside)}]. Last alive window's last hit, else 0."""
    for w in reversed(windows):
        if len(w["hits"]) >= EVIDENCE_HITS:
            return w["hits"][-1]
    return 0


def region_verdict(m, rs, drift):
    """-> (verdict, first_onset, signals)"""
    n = m["n"]
    segs = [(s, s + W) for s in range(rs, n - W + 1, STEP)] or ([(rs, n)] if n > rs else [])
    sigs, first = set(), None
    if n > rs:  # the whole region too, so short end regions and match-wide patterns count
        f = span_signals(m, rs, n, drift)
        if f:
            sigs |= set(f)
            first = rs
    for a, b in segs:
        f = span_signals(m, a, b, drift)
        if f:
            sigs |= set(f)
            if first is None:
                first = a
    # Match-wide (deliberately NOT limited to the region, so it ignores the
    # backward rule): most of all deaths in the match are low-damage.
    alld = m["deaths"]
    lows = [x for x in alld if x["pct"] < LOW_DEATH_PCT]
    if len(alld) >= SHARE_MIN_DEATHS and len(lows) >= SHARE_LOW * len(alld):
        sigs.add("low_death_share")
        if first is None:
            first = lows[0]["f"]
    if n - rs >= LONG_QUIET_FRAMES:
        if not LONG_NEEDS_PATTERN:
            sigs.add("long_quiet_end")
        elif any(x["f"] >= rs and x["pct"] < LONG_PATTERN_PCT for x in m["deaths"]) \
                or any(f >= rs for f in drift):
            sigs.add("long_quiet_end")
    sigs = {x for x in sigs if x in IN_VERDICT or (DRIFT_IN_VERDICT and x == "drifting_apart")}
    sigs = sorted(sigs, key=SIGNALS.index)
    if not sigs:
        return "good", None, []
    signs = len({SAME_SIGN.get(x, x) for x in sigs})
    return ("desync" if signs >= SIGNS_FOR_DESYNC else "possible"), first if first is not None else rs, sigs


def analyse(m):
    hits = cluster_hits(m.get("dmg", []))
    drift = drift_frames(m)
    ws = []
    for s in range(0, m["n"] - W + 1, STEP):
        h = [f for f in hits if s <= f < s + W]
        ws.append({
            "s": s, "fire": span_signals(m, s, s + W, drift), "hits": len(h),
            "evidence": len(h) >= EVIDENCE_HITS, "_h": h,
        })
    rs = region_start_from([{"s": w["s"], "hits": w["_h"]} for w in ws])
    for w in ws:
        del w["_h"]
    verdict, first, sigs = region_verdict(m, rs, drift)
    inreg = [x for x in m["deaths"] if x["f"] >= rs]
    return {
        "n": m["n"], "human": m["y"], "df": m["df"], "windows": ws,
        "region_start": rs, "verdict": verdict,
        "onset_region": rs if verdict != "good" else None,
        "onset_first_fire": first, "region_signals": sigs,
        "region_low_deaths": sum(1 for x in inreg if x["pct"] < LOW_DEATH_PCT),
        "region_zero_deaths": sum(1 for x in inreg if x["pct"] == 0),
        "region_deaths": len(inreg),
        "drift_any": bool(drift), "drift_frames": drift,
    }


def classify_end(end_reason, mm, session, is_last):
    """How a match ended -> (end_kind, end_detail).

    end_reason: .rmgr MatchEnd endReason ("normal"/"aborted"); mm: this match's
    manifest entry; session: manifest.json. expected_mode (check.py) is the
    converter's krec-side estimate of the match end: "quiet" = stick-quiet
    results screen found, "abort" = pause-quit/reset found, "eof" = krec ran
    out with neither. The converter writes endReason=aborted for a match cut by
    the krec end too, so "aborted" alone is ambiguous.
    """
    if end_reason == "normal":
        return "results", "results screen reached (endReason normal)"
    mode = mm.get("expected_mode")
    if mm.get("capped"):
        return "unknown", "match hit the converter's frame cap"
    if mode == "abort":
        return "no_contest", "aborted/reset; krec shows an abort and continues"
    if mode == "eof":
        trunc = session.get("truncated") or session.get("stop_reason") in ("max_match_vis", "max_matches")
        if trunc and is_last:
            return "unknown", "last converted match of a truncated session (stop_reason %s); converter stopped" % session.get("stop_reason")
        if not is_last:
            return "unknown", "krec EOF estimate but later matches exist"
        return "recording_ended", "krec ran out inside this match (aborted, no quiet/abort found, last match)"
    if mode == "quiet":
        return "no_contest", "aborted; stick-quiet window found, krec continues"
    return "unknown", "no expected_mode in manifest"


def main(argv):
    flagvals = {argv[i + 1] for i, a in enumerate(argv[:-1]) if a.startswith("--")}
    args = [a for a in argv[1:] if not a.startswith("--") and a not in flagvals]
    ev_path, out_path = args[0], args[1]
    matches = json.load(open(ev_path))
    act = {}
    if "--labels" in argv:  # latest non-retracted label per id; overrides y/df
        for line in open(argv[argv.index("--labels") + 1]):
            try:
                l = json.loads(line)
            except ValueError:
                continue
            if l.get("type") == "retract":
                act.pop(l["id"], None)
            elif l.get("type") == "label":
                act[l["id"]] = l
        for m in matches:
            l = act.get(m["id"])
            if l and l["label"] in ("good", "desync"):
                m["y"], m["df"] = l["label"], l.get("desync_frame")
    out = {m["id"]: analyse(m) for m in matches}
    ends = {}
    for k, r in out.items():
        r["human_note"] = (act.get(k) or {}).get("note", "")
    if "--endinfo" in argv:
        ends = json.load(open(argv[argv.index("--endinfo") + 1]))
        handoff = argv[argv.index("--handoff") + 1]
        for m in matches:
            root, session, file = m["id"].split("/")
            man = json.load(open(os.path.join(handoff, root, session, "manifest.json")))
            mm = next((x for x in man["matches"] if x["file"] == file), {})
            last = max(x["match"] for x in man["matches"])
            kind, detail = classify_end(ends[m["id"]]["endReason"], mm, man, mm.get("match") == last)
            out[m["id"]]["end_kind"], out[m["id"]]["end_detail"] = kind, detail
    if "--queue" in argv:
        q = argv[argv.index("--queue") + 1]
        ents = []
        for i, m in enumerate(matches):
            root, session, file = m["id"].split("/")
            ents.append({
                "id": m["id"], "root": root, "session": session,
                "match": int(file.rsplit("-", 1)[1].split(".")[0]),
                "file": file, "frames": m["n"], "expected_frames": None,
                "length_diff": None, "verdict": "", "reasons": [],
                "reason_codes": [], "chosen_rewind": None, "opening_sds": None,
                "characters": None, "stage": None, "players": [], "sampled_for": ["inspect"],
            })
        json.dump({"version": "inspect", "entries": ents}, open(q, "w"))
    by = {}
    for m in matches:
        root, session, file = m["id"].split("/")
        by[(root, session, int(file.rsplit("-", 1)[1].split(".")[0]))] = m["id"]
    avail = fired = 0
    co = {"good": [0, 0], "desync": [0, 0]}  # human label -> [next available, fires]
    for m in matches:
        root, session, file = m["id"].split("/")
        num = int(file.rsplit("-", 1)[1].split(".")[0])
        nid = by.get((root, session, num + 1))
        r = out[m["id"]]
        if nid is None:
            r["next_match_desynced_from_start"] = None
            continue
        nr = out[nid]
        f = nr["verdict"] == "desync" and nr["region_start"] <= NEXT_START_FRAMES
        r["next_match_desynced_from_start"] = f
        co[r["human"]][0] += 1
        co[r["human"]][1] += f
    print("next-match carry-over (human label -> [next available, fires]):", co)
    json.dump(out, open(out_path, "w"))
    dr = {"good": [0, 0], "desync": [0, 0]}
    for r in out.values():
        dr[r["human"]][0] += r["drift_any"]
        dr[r["human"]][1] += "drifting_apart" in [f for w in r["windows"] for f in w["fire"]]
    print("drifting_apart anywhere (human -> [matches with a run, matches with a firing window]):", dr)
    drops = {k for k, r in out.items() if r.get("end_kind") == "recording_ended"}
    print("netplay drops (recording_ended), excluded from scoring:", len(drops),
          [(k.split("/")[1], k.rsplit("-", 1)[1][:-5], out[k]["human"], out[k]["verdict"]) for k in sorted(drops)])
    right = tp = fp = fn = tn = 0
    errs_r, errs_f = [], []
    for k, r in out.items():
        if k in drops:
            continue
        h = r["human"] == "desync"
        d = r["verdict"] == "desync"
        right += h == d
        tp += h and d; fn += h and not d; fp += d and not h; tn += (not h) and (not d)
        if h and d and r["df"] is not None:
            errs_r.append(r["onset_region"] - r["df"])
            errs_f.append(r["onset_first_fire"] - r["df"])
        if h and not d:
            print("missed:", k, "df", r["df"], "frames", r["n"])
        if d and not h:
            print("false alarm:", k, r["region_signals"])
    n = len(out) - len(drops)
    print(f"backward verdict right: {right}/{n} ({100*right/n:.1f}%)  TP={tp} FN={fn} FP={fp} TN={tn}")
    for name, e in (("region start", errs_r), ("first firing", errs_f)):
        if e:
            print(f"onset error ({name}) vs human df, n={len(e)}: median {statistics.median(e):+.0f}f, median abs {statistics.median(abs(x) for x in e):.0f}f")
    sg = {}
    for k, r in out.items():
        if k in drops:
            continue
        for x in r["region_signals"]:
            sg.setdefault(x, {"good": 0, "desync": 0})[r["human"]] += 1
    print("signals firing in region, matches by human label:", sg)


if __name__ == "__main__":
    main(sys.argv)

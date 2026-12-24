#!/usr/bin/env python3
"""Pure-Python event/position extractor for inspect_signals.py.

Extracts the exact fields consumed by inspect_signals.analyse(m) directly from
an rmgr.Match object (v6 or v7), matching the batch-4 ev/pos/ev4 extraction
without Node/tsx startup overhead.
"""
import math

# Dream Land (stage 6) ledge-to-ledge width; other stages null (matches batch-4 pos.mts).
STAGE_LEDGE_W = {6: 4636}

# Smash 64 action state IDs matching batch-4 ev/ev4 extraction:
DEATH_ACTS = frozenset((0x00, 0x01, 0x02, 0x03))
REBIRTH_ACTS = frozenset((0x08, 0x09))
GRAB_ACT = 0xA6
# Grounded directional tilts/smashes (FTiltHi..FTiltLw, DTilt, FSmashHi..FSmashLw):
AWAY_MOVE_ACTS = frozenset((0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD, 0xCE))


def _is_attack_act(act: int) -> bool:
    return (0xA6 <= act <= 0xA8) or (0xBE <= act <= 0xD5) or act >= 0xDE


def extract_for_match(m, match_id: str = "", path: str = "") -> dict:
    """Extract the inspect_signals.analyse() input dict from a parsed rmgr.Match."""
    ports = [p for p in range(4) if len(m.states[p]) > 0]
    n = min((len(m.states[p]) for p in ports), default=0)
    stage = int(m.settings["stage"]) if m.settings else None
    ledge_w = STAGE_LEDGE_W.get(stage)

    grabs = []
    moves = []
    deaths = []
    dmg = []
    attacks = []
    spawns = []
    pos = []

    if len(ports) != 2 or n == 0:
        return {
            "id": match_id, "path": path, "y": "unlabelled", "df": None,
            "n": n, "stage": stage, "ledgeW": ledge_w,
            "grabs": grabs, "moves": moves, "deaths": deaths, "dmg": dmg,
            "attacks": attacks, "spawns": spawns, "pos": pos,
            "endReason": "normal" if m.end_reason == 1 else "aborted",
        }

    p0, p1 = ports[0], ports[1]
    s0, s1 = m.states[p0], m.states[p1]

    for f in range(n):
        if f % 30 == 0:
            pos.append([f, s0.x[f], s0.y[f], s1.x[f], s1.y[f]])

        for pi, ps, op in ((p0, s0, s1), (p1, s1, s0)):
            act = ps.action[f]
            prev_act = ps.action[f - 1] if f > 0 else None

            if f > 0:
                if ps.damage[f] > ps.damage[f - 1] and act not in DEATH_ACTS and prev_act not in DEATH_ACTS:
                    dmg.append({"f": f, "p": pi, "d": ps.damage[f] - ps.damage[f - 1]})

                if act in DEATH_ACTS and prev_act not in DEATH_ACTS:
                    deaths.append({
                        "f": f,
                        "p": pi,
                        "pct": ps.damage[f - 1],
                        "opp": op.action[f],
                    })

                if prev_act in REBIRTH_ACTS and act not in REBIRTH_ACTS:
                    spawns.append({"f": f, "p": pi})

            if act != prev_act:
                if act == GRAB_ACT:
                    dx = op.x[f] - ps.x[f]
                    dy = op.y[f] - ps.y[f]
                    grabs.append({
                        "f": f,
                        "p": pi,
                        "dist": math.hypot(dx, dy),
                        "facing": (dx * ps.facing[f]) >= 0,
                    })
                if act in AWAY_MOVE_ACTS:
                    dx = op.x[f] - ps.x[f]
                    dy = op.y[f] - ps.y[f]
                    moves.append({
                        "f": f,
                        "p": pi,
                        "dist": math.hypot(dx, dy),
                        "facing": (dx * ps.facing[f]) >= 0,
                    })
                if _is_attack_act(act):
                    attacks.append({"f": f, "p": pi})

    return {
        "id": match_id,
        "path": path,
        "y": "unlabelled",
        "df": None,
        "n": n,
        "stage": stage,
        "ledgeW": ledge_w,
        "grabs": grabs,
        "moves": moves,
        "deaths": deaths,
        "dmg": dmg,
        "attacks": attacks,
        "spawns": spawns,
        "pos": pos,
        "endReason": "normal" if m.end_reason == 1 else "aborted",
    }

"""Player names for a tape, with the basis of each one, and the nick evidence for manual attribution.

Order of evidence ("the user" is whoever the local config file's nicknames name):
  1. drop records, slot-exact (basis "drop"; tape.names already holds them);
  1b. "local-nick": a nick of the user's that chats in the session names the header's local port
     (when no drop record names it and no drop shows the user's nick on another port);
  2. "chat-2p": in a 2-player session, a chat nick that is neither the user's nor "Server"
     belongs to the port that is not the user's, when that port has no name yet and exactly one
     such nick (by base nick) chatted (a client's "Desynch Detected!" notice is not a nick); only when a drop
     or chat shows the user's nick;
  3. "server-lag": a Server line "Recommendation: <nick> should try playing on Nf" (or the
     Japanese form) right after a lag-by-players line "P1: x, P2: y" names the port with the
     unique largest lag, when every such pairing for that nick agrees and the port is free.
Anything else stays empty with basis "unknown". Nothing is guessed: ambiguous evidence is
reported in `nicks` for the person who identifies players by hand.
"""
import datetime
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "pj64k-archive"))
sys.path.insert(0, _HERE)
import players  # noqa: E402
import tape as tapemod  # noqa: E402

RECOMMEND_EN = re.compile(r"Recommendation:\s*(.+?)\s+should try playing on", re.S)
RECOMMEND_JA = re.compile(r"推奨[：:]\s*(.+?)が\d+f")
LAG_LINE = re.compile(r"(?:Lag (?:definitively )?caused by players|プレイヤーによる測定されたラグ)\s*[:：]\s*(.*)")
LAG_ITEM = re.compile(r"P(\d)\s*:\s*([\d.]+)\s*(ms|s|秒)")
LAG_LOOKBACK_CHATS = 6


def _dec(b):
    return b.decode("cp932", "replace")


def _is_server(nick):
    return nick == "Server"


def _is_notice(nick):
    """A netplay client's warning, sent as a chat line under its own heading: nobody's nick."""
    return nick == "Desynch Detected!"


def _group(nick):
    return players.base_nick(nick).strip().lower()


def _lag_seconds(text):
    m = LAG_LINE.search(text)
    if not m:
        return None
    out = {}
    for port, val, unit in LAG_ITEM.findall(m.group(1)):
        v = float(val)
        out[int(port)] = v / 1000.0 if unit == "ms" else v
    return out or None


def _iso(epoch, frame):
    if not epoch:
        return None
    return (datetime.datetime.fromtimestamp(epoch + frame / 60.0, datetime.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ"))


def analyse(tape):
    """-> dict(names=[bytes x4], basis=[str x4], user_port, nicks=[...], notes=[...])."""
    n = tape.num_players
    seen = {}      # (kind, nick) -> record
    chat_nicks = {}   # base group -> {full nick: count}
    first_full = {}   # group -> raw bytes of the first full nick seen
    recent_lag = []   # (chat_ordinal, {port: seconds})
    votes = {}        # server-mentioned group -> {port: count}
    mentioned_raw = {}
    values = 0
    chat_ord = 0

    def note(kind, nick, rec_idx, slot=None):
        key = (kind, nick)
        e = seen.get(key)
        if e is None:
            seen[key] = dict(nick=nick, kind=kind, slot=slot, record=rec_idx, frame=values,
                             time=_iso(tape.epoch, values), count=1)
        else:
            e["count"] += 1

    for idx, ev in enumerate(tape.events):
        if isinstance(ev, tapemod.Values):
            values += 1
        elif isinstance(ev, tapemod.Drop):
            note("drop", _dec(ev.nick), idx, ev.player)
        elif isinstance(ev, tapemod.Chat):
            nick = _dec(ev.nick)
            chat_ord += 1
            if not _is_server(nick):
                note("chat", nick, idx)
                if _is_notice(nick):
                    continue             # listed in nicks_seen, never a candidate name
                g = _group(nick)
                chat_nicks.setdefault(g, {})
                chat_nicks[g][nick] = chat_nicks[g].get(nick, 0) + 1
                first_full.setdefault(g, ev.nick)
                continue
            msg = _dec(ev.msg)
            lag = _lag_seconds(msg)
            if lag:
                recent_lag.append((chat_ord, lag))
                continue
            mm = RECOMMEND_EN.search(msg) or RECOMMEND_JA.search(msg)
            if mm:
                who = mm.group(1).strip()
                note("server-mention", who, idx)
                g = _group(who)
                mentioned_raw.setdefault(g, who.encode("cp932", "replace"))
                prior = [lg for o, lg in recent_lag if chat_ord - o <= LAG_LOOKBACK_CHATS]
                if prior:
                    lg = prior[-1]
                    top = max(lg.values())
                    winners = [p for p, v in lg.items() if v == top]
                    if top > 0 and len(winners) == 1:
                        votes.setdefault(g, {})
                        votes[g][winners[0]] = votes[g].get(winners[0], 0) + 1

    names = [b""] * 4
    basis = ["unknown"] * 4
    for k in range(min(n, 4)):
        if k < len(tape.names) and tape.names[k]:
            names[k] = tape.names[k]
            basis[k] = "drop"
    notes = []
    local = tape.player
    taken = {_group(_dec(nm)) for nm in names if nm}

    # who is the user's port: the one whose drop nick is the user's; else the header's local port
    user_ports = [k + 1 for k in range(n) if names[k] and players.is_user_nick(_dec(names[k]))]
    if user_ports:
        user_port = user_ports[0]
    elif players.USER_NAMES and names[local - 1 if 1 <= local <= 4 else 0] and not players.is_user_nick(_dec(names[local - 1])):
        user_port = None
        notes.append("local port's drop nick is not the user's")
    else:
        user_port = local

    # 1b. local-nick: the header's local port is the person who made the krec, and a nick of the user
    # (see players.USER_NAMES) that chats in the session is theirs, whatever its variant ("甲[CF2]",
    # "甲[CF2-1]@mati"). Never over a drop name; not when a drop already shows the user's nick elsewhere.
    if 1 <= local <= min(n, 4) and not names[local - 1] and not user_ports:
        mine = [g for g in chat_nicks if g and players.is_user_nick(first_full_str(first_full, g))
                and g not in taken]
        if len(mine) == 1:
            names[local - 1] = first_full[mine[0]]
            basis[local - 1] = "local-nick"
            taken.add(mine[0])
            user_port = local
        elif len(mine) > 1:
            notes.append("%d user nicks chatted; the local port %d stays unnamed" % (len(mine), local))

    # 2. chat-2p: by elimination, so only when something shows the user was in the session (a drop or a
    # chat under the user's nick). Without it the krec may be someone else's, and the nick that chats
    # may be the local player's own.
    user_seen = bool(user_ports) or any(g and players.is_user_nick(first_full_str(first_full, g))
                                        for g in chat_nicks)
    if n == 2 and user_port in (1, 2) and user_seen:
        other = 3 - user_port
        cands = [g for g in chat_nicks
                 if g and not players.is_user_nick(first_full_str(first_full, g)) and g not in taken]
        if not names[other - 1]:
            if len(cands) == 1:
                names[other - 1] = first_full[cands[0]]
                basis[other - 1] = "chat-2p"
                taken.add(cands[0])
            elif len(cands) > 1:
                notes.append("2p: %d candidate chat nicks for port %d" % (len(cands), other))
    # 3. server-lag
    for g, vs in sorted(votes.items()):
        if len(vs) != 1:
            notes.append("server-lag: %r pairs with several ports %s" % (g, sorted(vs)))
            continue
        port = next(iter(vs))
        if not 1 <= port <= min(n, 4) or names[port - 1] or g in taken or not g:
            continue
        if players.USER_NAMES and user_port == port and not players.is_user_nick(_dec(mentioned_raw[g])):
            continue
        names[port - 1] = mentioned_raw[g]
        basis[port - 1] = "server-lag"
        taken.add(g)

    nicks = sorted(seen.values(), key=lambda e: (e["record"], e["kind"]))
    return dict(names=names, basis=basis, user_port=user_port, nicks=nicks, notes=notes)


def first_full_str(first_full, g):
    return _dec(first_full[g])


def names_section(tape, an=None, seated=None):
    """The sidecar.json "names" section (without the per-match table). seated: 1-based ports that
    sat in at least one recorded match (None = unknown)."""
    an = an or analyse(tape)
    ports = []
    for k in range(min(tape.num_players, 4)):
        e = dict(port=k + 1, name=_dec(an["names"][k]) if an["names"][k] else "", basis=an["basis"][k])
        if seated is not None:
            e["seated_in_matches"] = (k + 1) in seated
        ports.append(e)
    return dict(ports=ports, user_port=an["user_port"], notes=an["notes"], nicks_seen=an["nicks"])


def needs_attention(an, n_players, seated=None):
    """True when a port that played is unknown or only inferred (the NAMES.tsv rule). seated: the
    1-based ports that sat in a recorded match; None counts every port, an empty list none."""
    ports = range(min(n_players, 4)) if seated is None else [p - 1 for p in seated if p <= 4]
    return any(an["basis"][k] != "drop" for k in ports)

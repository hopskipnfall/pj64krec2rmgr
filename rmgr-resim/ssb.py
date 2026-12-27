"""SSB64 (Japanese vanilla) memory readout, mirroring Source/RMG-Core/ReplayMemory.cpp
and the state machine of Replay::OnFrame() in Source/RMG-Core/Replay.cpp, so a
frame read here is the same sample the live recorder takes.

Global addresses come in a JP and an NA set (kJpAddrs, kNaAddrs); struct offsets are shared, except the
item flags. Everything that reads a global address takes the set and defaults to JP.
"""
import struct
from collections import namedtuple

import remix

# --- JP absolute addresses -------------------------------------------------
CURRENT_SCREEN = 0x800A2A90
MATCH_RESET_FLAG = 0x800A2AA2
MATCH_INFO_PTR = 0x800A30A8
RNG_SEED = 0x8003BD50
GC_COMMON_LINKS = 0x800466E0
WHISPY_STATUS = 0x8012EFA6
WHISPY_LR = 0x8012EFAA
WHISPY_WIND_WAIT = 0x8012EFA0   # u16 wait, u16 duration, s16 blink wait (GRCommonGroundVarsPupupu)
CONTROLLER_DEVICES = 0x80045218 # JP gSYControllerDevices[4] (stride 0x0A)
BACKUP_ERROR_FLAGS = 0x800A2A82 # JP gSCManagerBackupData.error_flags (u8)
PAUSE_PLAYER = 0x8012F374       # JP sIFCommonBattlePausePlayer (u8, 0..3)
SY_CTRL_STRIDE, SY_CTRL_BTN, SY_CTRL_SX, SY_CTRL_SY = 0x0A, 0x00, 0x08, 0x09

SCREEN_VS_MATCH = 0x16

MI_STAGE_ID, MI_TEAMS, MI_GAME_TYPE = 0x01, 0x02, 0x03
MI_TIME_LIMIT, MI_STOCK_COUNT, MI_HANDICAP_MODE, MI_TEAM_ATTACK = 0x06, 0x07, 0x08, 0x09
MI_DAMAGE_RATIO, MI_ITEM_TOGGLES, MI_GAME_STATUS, MI_ITEM_FREQ = 0x0B, 0x0C, 0x11, 0x1C
MI_PORT_BASE, MI_PORT_STRIDE = 0x20, 0x74

PORT_CPU_LEVEL, PORT_HANDICAP = 0x00, 0x01     # SCPlayerData slot struct
PORT_SLOT_TYPE, PORT_CHAR, PORT_TEAM, PORT_COSTUME, PORT_TEAM_COLOR = 0x02, 0x03, 0x05, 0x06, 0x08
PORT_STOCKS, PORT_COMBO_DAMAGE, PORT_COMBO_HITS, PORT_PLAYER_OBJ = 0x0B, 0x50, 0x54, 0x58

PS_ACTION_FRAME, PS_ACTION_STATE, PS_DAMAGE, PS_FACING = 0x1C, 0x24, 0x2C, 0x44
PS_VX, PS_VY, PS_POS_PTR, PS_JUMPS_USED, PS_ATTR_PTR = 0x48, 0x4C, 0x78, 0x148, 0x9C8
PS_KINETIC, PS_STATUS_FLAGS, PS_BUTTONS, PS_STICK_X, PS_STICK_Y = 0x14C, 0x18C, 0x1BC, 0x1C2, 0x1C3
PS_HURTBOX, PS_KNOCKBACK, PS_HITSTUN = 0x5BB, 0x7EC, 0xB1A
PS_TOP_JOINT, PS_PASSIVE, PS_SHIELD, PS_SPECIAL_HIT, PS_KB_RESIST = 0x8E8, 0xADC, 0x34, 0x5AF, 0x7E8
FT_ATTR_MAX_JUMPS = 0x64
DOBJ_CHILD, DOBJ_X, DOBJ_Y, DOBJ_Z, DOBJ_SX, DOBJ_SY = 0x10, 0x1C, 0x20, 0x24, 0x40, 0x44
IT_PLAYER, IT_FLAGS_JP, IT_IS_HOLD_MASK, ITEM_NOT_HELD = 0x15, 0x2CA, 0x40, 0xFF

Addresses = namedtuple("Addresses", "current_screen match_reset_flag match_info_ptr rng_seed gc_common_links "
                       "whispy_status whispy_lr controller_devices pause_player backup_error_flags item_flags")
JP = Addresses(CURRENT_SCREEN, MATCH_RESET_FLAG, MATCH_INFO_PTR, RNG_SEED, GC_COMMON_LINKS, WHISPY_STATUS,
               WHISPY_LR, CONTROLLER_DEVICES, PAUSE_PLAYER, BACKUP_ERROR_FLAGS, IT_FLAGS_JP)
NA = Addresses(0x800A4AD0, 0x800A4AE2, 0x800A50E8, 0x8003B940, 0x800466F0, 0x80131416, 0x8013141A, 0x80045228,
               0x801317E4, 0x800A4AC2, 0x2CE)

_F = struct.Struct("<f")
_I = struct.Struct("<I")

STATE_FIELDS = ("char", "action", "x", "y", "facing", "vx", "vy", "damage", "stocks",
                "jumps", "grounded", "hurtbox", "hitstun", "action_frame", "combo_hits",
                "combo_damage", "scale_x", "scale_y", "char_specific", "shield",
                "special_hit", "kb_resist")


def lcg(seed):
    return (seed * 214013 + 2531011) & 0xFFFFFFFF


def lcg_steps(old, new, limit=200):
    """Number of LCG steps taking old -> new (None when more than limit)."""
    s = old & 0xFFFFFFFF
    new &= 0xFFFFFFFF
    for k in range(1, limit + 1):
        s = lcg(s)
        if s == new:
            return k
    return None


class Mem:
    """Word-array view of RDRAM (host-endian words holding big-endian values)."""

    def __init__(self, words):
        self.w = words

    def r32(self, a):
        return self.w[(a & 0x7FFFFF) >> 2]

    def r16(self, a):
        return (self.w[(a & 0x7FFFFF) >> 2] >> (16 - 8 * (a & 2))) & 0xFFFF

    def r8(self, a):
        return (self.w[(a & 0x7FFFFF) >> 2] >> (24 - 8 * (a & 3))) & 0xFF

    def rf(self, a):
        return _F.unpack(_I.pack(self.w[(a & 0x7FFFFF) >> 2]))[0]

    def w32(self, a, v):
        self.w[(a & 0x7FFFFF) >> 2] = v & 0xFFFFFFFF

    def w8(self, a, v):
        i = (a & 0x7FFFFF) >> 2
        sh = 24 - 8 * (a & 3)
        self.w[i] = (self.w[i] & ~(0xFF << sh) & 0xFFFFFFFF) | ((v & 0xFF) << sh)

    def w16(self, a, v):
        i = (a & 0x7FFFFF) >> 2
        sh = 16 - 8 * (a & 2)
        self.w[i] = (self.w[i] & ~(0xFFFF << sh) & 0xFFFFFFFF) | ((v & 0xFFFF) << sh)


def valid_ptr(p):
    return 0x80000000 <= p < 0x80800000


def s32(v):
    return v - (1 << 32) if v & 0x80000000 else v


def s8(v):
    return v - 256 if v & 0x80 else v


def read_match_info(m, a=JP):
    p = m.r32(a.match_info_ptr)
    if not valid_ptr(p):
        return None
    return {
        "ptr": p, "stage": m.r8(p + MI_STAGE_ID), "game_type": m.r8(p + MI_GAME_TYPE),
        "time_limit": m.r8(p + MI_TIME_LIMIT), "stock_setting": m.r8(p + MI_STOCK_COUNT),
        "damage_ratio": m.r8(p + MI_DAMAGE_RATIO), "item_frequency": m.r8(p + MI_ITEM_FREQ),
        "item_toggles": m.r32(p + MI_ITEM_TOGGLES),
        "backup_error_flags": m.r8(a.backup_error_flags),
        "status": m.r8(p + MI_GAME_STATUS), "was_reset": m.r8(a.match_reset_flag) != 0,
        "teams": m.r8(p + MI_TEAMS) != 0, "handicap_mode": m.r8(p + MI_HANDICAP_MODE),
        "team_attack": m.r8(p + MI_TEAM_ATTACK) != 0,
        "seed": s32(m.r32(a.rng_seed)),
    }


def read_port_info(m, mp, port):
    base = mp + MI_PORT_BASE + port * MI_PORT_STRIDE
    slot = m.r8(base + PORT_SLOT_TYPE)
    return {
        "slot": slot, "seated": slot != 2, "char": m.r8(base + PORT_CHAR),
        "cpu_level": m.r8(base + PORT_CPU_LEVEL), "handicap": m.r8(base + PORT_HANDICAP),
        "costume": m.r8(base + PORT_COSTUME), "team": m.r8(base + PORT_TEAM),
        "team_color": m.r8(base + PORT_TEAM_COLOR),
        "stocks": s8(m.r8(base + PORT_STOCKS)),
        "combo_damage": m.r32(base + PORT_COMBO_DAMAGE),
        "combo_hits": m.r32(base + PORT_COMBO_HITS),
    }


def read_player(m, mp, port):
    """Returns None if the player struct isn't reachable (ReadPortPlayerState)."""
    base = mp + MI_PORT_BASE + port * MI_PORT_STRIDE
    pobj = m.r32(base + PORT_PLAYER_OBJ)
    if not valid_ptr(pobj):
        return None
    ps = m.r32(pobj + 0x84)
    if not valid_ptr(ps):
        return None
    d = {
        "action": m.r32(ps + PS_ACTION_STATE) & 0xFFFF,
        "action_frame": m.r32(ps + PS_ACTION_FRAME),
        "facing": s32(m.r32(ps + PS_FACING)),
        "vx": m.rf(ps + PS_VX), "vy": m.rf(ps + PS_VY),
        "grounded": m.r32(ps + PS_KINETIC) & 0xFF,
        "buttons": m.r16(ps + PS_BUTTONS), "sx": s8(m.r8(ps + PS_STICK_X)),
        "sy": s8(m.r8(ps + PS_STICK_Y)),
        "hurtbox": m.r8(ps + PS_HURTBOX),
        "hitstun": m.r16(ps + PS_HITSTUN) if ((m.r32(ps + PS_STATUS_FLAGS) & 1) != 0 or m.r32(ps + PS_KNOCKBACK) != 0) else 0,
        "damage": m.r32(ps + PS_DAMAGE),
        "char_specific": s32(m.r32(ps + PS_PASSIVE)), "shield": s32(m.r32(ps + PS_SHIELD)),
        "special_hit": m.r8(ps + PS_SPECIAL_HIT), "kb_resist": m.rf(ps + PS_KB_RESIST),
        "scale_x": 0.0, "scale_y": 0.0, "x": 0.0, "y": 0.0, "jumps": 0, "ps": ps,
    }
    tj = m.r32(ps + PS_TOP_JOINT)
    if valid_ptr(tj):
        d["scale_x"] = m.rf(tj + DOBJ_SX)
        d["scale_y"] = m.rf(tj + DOBJ_SY)
    pp = m.r32(ps + PS_POS_PTR)
    if valid_ptr(pp):
        d["x"] = m.rf(pp)
        d["y"] = m.rf(pp + 4)
    used = m.r8(ps + PS_JUMPS_USED)
    ap = m.r32(ps + PS_ATTR_PTR)
    if valid_ptr(ap):
        d["jumps"] = max(0, min(255, s32(m.r32(ap + FT_ATTR_MAX_JUMPS)) - used))
    return d


def read_controller_device(m, port, a=JP):
    """Read raw gSYControllerDevices[port] (matches Smash64Memory.cpp ReadControllerDevice)."""
    base = a.controller_devices + port * SY_CTRL_STRIDE
    return m.r16(base + SY_CTRL_BTN), s8(m.r8(base + SY_CTRL_SX)), s8(m.r8(base + SY_CTRL_SY))


def read_pausing_port(m, a=JP):
    """sIFCommonBattlePausePlayer (matches Smash64Memory.cpp ReadPausingPort)."""
    return m.r8(a.pause_player)


def has_all_valid_seated_fighters(m, mp):
    """Smash64FrameSampler.cpp HasAllValidSeatedFighters: at least one seated port, and every
    seated port has a reachable fighter struct."""
    any_seated = False
    for port in range(4):
        pi = read_port_info(m, mp, port)
        if not pi["seated"]:
            continue
        any_seated = True
        if read_player(m, mp, port) is None:
            return False
    return any_seated


def read_items(m, a=JP):
    """Read link 4 (items) & link 5 (weapons) with holderPort, matching Smash64Memory.cpp ReadItemObjects."""
    out = []
    for link in (4, 5):
        cur = m.r32(a.gc_common_links + link * 4)
        for _ in range(32):
            if not valid_ptr(cur):
                break
            nxt = m.r32(cur + 4)
            if m.r8(cur + 0x0C) == link:
                dobj = m.r32(cur + 0x74)
                if valid_ptr(dobj):
                    x, y, z = m.rf(dobj + DOBJ_X), m.rf(dobj + DOBJ_Y), m.rf(dobj + DOBJ_Z)
                    sx, sy = m.rf(dobj + DOBJ_SX), m.rf(dobj + DOBJ_SY)
                    kind = 0
                    holder_port = ITEM_NOT_HELD
                    ud = m.r32(cur + 0x84)
                    if valid_ptr(ud):
                        kind = s32(m.r32(ud + 0x0C))
                        if link == 4:
                            flags = m.r8(ud + a.item_flags)
                            player = m.r8(ud + IT_PLAYER)
                            if (flags & IT_IS_HOLD_MASK) != 0 and player < 4:
                                holder_port = player
                                child = m.r32(dobj + DOBJ_CHILD)
                                if valid_ptr(child):
                                    sx, sy = m.rf(child + DOBJ_SX), m.rf(child + DOBJ_SY)
                    out.append((cur, link, kind, x, y, z, sx, sy, holder_port))
            cur = nxt
    return out


EFGROUND_ACTOR = 0x8012F668   # JP: EFGroundActor {s32 make_wait; u16 effect_id; u16 make_queue; ...; s32 lr @0x10}


def read_stage_timers(m):
    """Stage-init state drawn before the recorder captures rngSeed (Dream Land):
    whispy_wind_wait, whispy_blink_wait, background-actor make_wait, effect_id, make_queue, lr."""
    a = EFGROUND_ACTOR
    return (m.r16(WHISPY_WIND_WAIT), m.r16(WHISPY_WIND_WAIT + 4), m.r32(a), m.r16(a + 4), m.r16(a + 6), m.r32(a + 0x10))


def write_stage_timers(m, t):
    a = EFGROUND_ACTOR
    m.w16(WHISPY_WIND_WAIT, t[0])
    m.w16(WHISPY_WIND_WAIT + 4, t[1])
    if len(t) > 2:
        m.w32(a, t[2])
        m.w16(a + 4, t[3])
        m.w16(a + 6, t[4])
        m.w32(a + 0x10, t[5])


def read_hazards(m, stage, a=JP):
    if stage == 0x06:
        blowing = m.r8(a.whispy_status) == 4
        return (1 if blowing else 0) | (2 if blowing and m.r8(a.whispy_lr) != 0 else 0)
    return 0


class Recorder:
    """The Smash64Recorder::StepFrame() state machine (Source/RMG-Core/Replay/Smash64Recorder.cpp),
    for smash64 familyVersion 7. Call on_frame() from every frame callback.

    Produces self.matches: a list of dicts, one per match opened:
      settings            as captured at open (port_handicap/port_cpu_level from the slot struct)
      frames              ONGOING frames only (game_status 1), index == the spec's frame number:
                          {ports: {port: (raw_btns, raw_sx, raw_sy, statetuple)}, items, haz, seed}
      countdown           the game_status 0 frames, oldest first (spec frames -N..-1, N = len(countdown));
                          same per-frame dict as frames
      pauses              {ongoing frame index: [pause record, ...]} for game_status 2/3 frames,
                          record = {"index": pauseIndex, "pausing_port": p, "ports": [(btns, sx, sy) x4]}
      scene_seed, scene_seed_prev   the 0x16 screen-switch capture (u32), absent when no switch was seen
      remix_settings      Smash Remix only: (captureSource, (toggles, panels, mode globals)), read at that
                          switch (source 0) or, when none was seen, as the match opened (source 1)
      seed_log, status_log, end, placements, open_cb, mem_ptr
    Consumers that only want the ongoing match keep using frames; len(frames) and every index into it
    are unchanged by countdown and pause recording.
    """

    def __init__(self, mem, hooks=None, addrs=JP, remix_layout=None):
        self.m = mem
        self.a = addrs
        self.remix = remix_layout       # remix.RemixLayout on Smash Remix, which uses the NA addresses
        self.prev_salty = False
        self.state = "waiting"
        self.matches = []
        self.cur = None
        self.hooks = hooks or {}
        self.cb_index = 0
        # 0x16 screen-switch capture (CaptureSceneSnapshot): consumed by the next match open,
        # dropped when the screen leaves 0x16.
        self.prev_screen = None
        self.prev_cb_seed = 0
        self.pending_scene = None

    def _open(self, mi, cbn):
        m = self.m
        mp = mi["ptr"]
        ports = [read_port_info(m, mp, p) for p in range(4)]
        s = {
            "stage": mi["stage"], "game_type": mi["game_type"], "stock_setting": mi["stock_setting"],
            "time_limit": mi["time_limit"], "damage_ratio": mi["damage_ratio"],
            "item_frequency": mi["item_frequency"], "teams": int(mi["teams"]),
            "item_toggles": mi.get("item_toggles", 0),
            "backup_error_flags": mi.get("backup_error_flags", 0),
            "handicap_mode": mi["handicap_mode"], "team_attack": int(mi["team_attack"]),
            "rng_seed": mi["seed"],
            "characters": [p["char"] for p in ports], "costumes": [p["costume"] for p in ports],
            "team_color": [p["team_color"] for p in ports], "port_team": [p["team"] for p in ports],
            # per-port SCPlayerData slot struct (valid before fighters spawn); unseated ports stay 0
            "port_handicap": [p["handicap"] if p["seated"] else 0 for p in ports],
            "port_cpu_level": [p["cpu_level"] if p["seated"] else 0 for p in ports],
            "slot_types": [p["slot"] for p in ports],
        }
        self.cur = {"settings": s, "open_cb": cbn, "frames": [], "countdown": [], "pauses": {},
                    "seed_log": [], "status_log": [], "end": None, "mem_ptr": mp,
                    # FrameTrackState (RngSeed events are derived from each frame's seed by the writer)
                    "countdown_ended": False, "pause_index": 0}
        if self.pending_scene is not None:
            self.cur["scene_seed"], self.cur["scene_seed_prev"], counter, remix_settings = self.pending_scene
            s["scene_frame_counter"] = counter
            self.pending_scene = None          # one match per 0x16 screen switch
        else:
            remix_settings = None
        if self.remix:
            s["remix_toggles"] = remix.match_toggles(m, self.remix)
            s["item_toggles"] |= remix.extended_item_toggles(m, self.remix) << 32
            self.cur["remix_settings"] = (0, remix_settings) if remix_settings else \
                (1, remix.read_settings(m, self.remix))
            # a match a runback started can begin with the flag still set: only a change counts
            self.prev_salty = remix.salty_runback(m, self.remix)
        self.matches.append(self.cur)
        if "on_open" in self.hooks:
            self.hooks["on_open"](self.cur, mi)

    def on_frame(self):
        m = self.m
        self.cb_index += 1
        cbn = self.cb_index
        screen = m.r8(self.a.current_screen)
        seed_now = m.r32(self.a.rng_seed)
        # screen switches are tracked on every callback so the 0x16 capture runs before stage setup
        if screen == SCREEN_VS_MATCH and self.prev_screen is not None and self.prev_screen != SCREEN_VS_MATCH:
            self.pending_scene = (seed_now, self.prev_cb_seed,
                                  m.r32(remix.GLOBAL_FRAME_COUNTER) if self.remix else 0,
                                  remix.read_settings(m, self.remix) if self.remix else None)
        elif screen != SCREEN_VS_MATCH:
            self.pending_scene = None
        self.prev_screen = screen
        self.prev_cb_seed = seed_now
        if screen != SCREEN_VS_MATCH:
            if self.state == "recording":
                self._finalize(0, cbn)
            self.state = "waiting"
            return
        mi = read_match_info(m, self.a)
        if mi is None:
            return
        if self.state == "waiting":
            if mi["status"] not in (0, 1):
                return
            self._open(mi, cbn)
            self.state = "recording"
            # fall through: the opening callback is itself sampled (status 1 -> ongoing frame 0)
        cur = self.cur
        # seed bookkeeping (net change per frame callback)
        seed = mi["seed"] & 0xFFFFFFFF
        last = cur.get("last_seed", cur["settings"]["rng_seed"] & 0xFFFFFFFF)
        if seed != last:
            cur["seed_log"].append((len(cur["frames"]), cbn, mi["status"], lcg_steps(last, seed), seed))
        cur["last_seed"] = seed
        if mi["status"] != cur.get("last_status"):
            cur["status_log"].append((len(cur["frames"]), cbn, mi["status"]))
            cur["last_status"] = mi["status"]
        # final stocks as of this callback: finalize(live=False) uses them when the memory behind
        # self.m may have been recycled by the producer (a ring slot) since the last callback
        cur["last_placements"] = self._read_placements(mi["ptr"])
        salty = self.remix is not None and remix.salty_runback(m, self.remix)
        runback = salty and not self.prev_salty
        self.prev_salty = salty
        # normal end (5), a pause-menu A+B+R+Z reset (7 with is_reset) or Remix's Salty Runback;
        # 6 and trailing 7 are not recorded
        if mi["status"] == 5 or (mi["status"] == 7 and mi["was_reset"]) or runback:
            self._finalize(0 if mi["was_reset"] else 1, cbn)
            self.state = "waiting"
            return
        if mi["status"] == 0 and not cur["countdown_ended"]:
            # gate only the first countdown frame on every seated fighter being live, then latch
            if cur["countdown"] or has_all_valid_seated_fighters(m, mi["ptr"]):
                self._record(mi, True)
        elif mi["status"] == 1:
            self._record(mi, False)
        elif mi["status"] in (2, 3):
            self._record_pause(mi)

    def _record(self, mi, countdown):
        m = self.m
        mp = mi["ptr"]
        cur = self.cur
        if not countdown:
            cur["countdown_ended"] = True
            cur["pause_index"] = 0
        fr = {"ports": {}, "items": None, "haz": 0, "seed": mi["seed"]}
        for port in range(4):
            pi = read_port_info(m, mp, port)
            if not pi["seated"]:
                continue
            ps = read_player(m, mp, port)
            if ps is None:
                continue
            row = (pi["char"], ps["action"], ps["x"], ps["y"], ps["facing"], ps["vx"], ps["vy"],
                   ps["damage"], pi["stocks"], ps["jumps"], ps["grounded"], ps["hurtbox"],
                   ps["hitstun"], ps["action_frame"], pi["combo_hits"], pi["combo_damage"],
                   ps["scale_x"], ps["scale_y"], ps["char_specific"], ps["shield"],
                   ps["special_hit"], ps["kb_resist"])
            raw_btns, raw_sx, raw_sy = read_controller_device(m, port, self.a)
            fr["ports"][port] = (raw_btns, raw_sx, raw_sy, row)
        fr["items"] = read_items(m, self.a)
        fr["haz"] = read_hazards(m, mi["stage"], self.a)
        if countdown:
            cur["countdown"].append(fr)
            return
        cur["frames"].append(fr)
        if "on_frame" in self.hooks:
            self.hooks["on_frame"](cur, len(cur["frames"]) - 1)

    def _record_pause(self, mi):
        """game_status 2/3: raw pads of all four ports, no state (RecordPauseFrame)."""
        cur = self.cur
        if not cur["frames"]:
            return          # a pause cannot precede GO; nothing is written and the index does not advance
        m = self.m
        rec = {"index": cur["pause_index"], "pausing_port": read_pausing_port(m, self.a),
               "ports": [read_controller_device(m, port, self.a) for port in range(4)]}
        cur["pauses"].setdefault(len(cur["frames"]) - 1, []).append(rec)
        cur["pause_index"] += 1

    def _read_placements(self, mp):
        placements = []
        for port in range(4):
            pi = read_port_info(self.m, mp, port)
            placements.append(pi["stocks"] if pi["seated"] else -1)
        return placements

    def _finalize(self, reason, cbn, live=True):
        """live=False: end of stream, self.m is not trusted to be unchanged; use the stocks seen on the
        last callback (the same values StopSession would read, since nothing ran in between)."""
        if self.cur is not None and self.cur["end"] is None:
            if live or "last_placements" not in self.cur:
                self.cur["placements"] = self._read_placements(self.cur["mem_ptr"])
            else:
                self.cur["placements"] = list(self.cur["last_placements"])
            self.cur["end"] = (reason, cbn, len(self.cur["frames"]))
            self.pending_scene = None
            if "on_close" in self.hooks:
                self.hooks["on_close"](self.cur)

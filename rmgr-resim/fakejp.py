"""A scriptable fake of the Japanese SSB64 RDRAM, for unit-testing ssb.Recorder and for feeding the
same frame sequence to the C++ recorder (test_cpp_parity.py).

Sim logs every write as an op, so one script can be replayed into the C++ harness
(cpp_parity/harness.cpp reads it as text: "w8 ADDR VAL", "w32 ADDR VAL", "step NOW", "stop").
Layout (JP addresses unless an NA address set is given; struct offsets are shared):
  match info   MI = 0x80200000, port slot structs at +0x20 + 0x74*port
  fighter GObj 0x80210000 + 0x100*port, FTStruct 0x80220000 + 0x1000*port
  item nodes   0x80240000 + 0x200*i (their DObj at +0x100, their ITStruct/WPStruct at +0x180)
"""
import struct

import remix
import ssb

MI = 0x80200000
GOBJ = 0x80210000
FT = 0x80220000
POS = 0x80230000
ATTR = 0x80238000
JOINT = 0x80239000
ITEM_NODE = 0x80240000
MENU = 0x80600000


class Sim:
    def __init__(self, addrs=ssb.JP):
        self.a = addrs
        self.mem = ssb.Mem([0] * (0x800000 // 4))
        self.ops = []
        self.rec = None
        self.now = 0

    # ---- raw writes (logged) ----
    def w8(self, a, v):
        v &= 0xFF
        self.mem.w8(a, v)
        self.ops.append(("w8", a, v))

    def w16(self, a, v):
        v &= 0xFFFF
        self.w8(a, v >> 8)
        self.w8(a + 1, v & 0xFF)

    def w32(self, a, v):
        v &= 0xFFFFFFFF
        self.mem.w32(a, v)
        self.ops.append(("w32", a, v))

    def wf(self, a, f):
        self.w32(a, struct.unpack("<I", struct.pack("<f", f))[0])

    # ---- game state ----
    def screen(self, s):
        self.w8(self.a.current_screen, s)

    def seed(self, s):
        self.w32(self.a.rng_seed, s)

    def status(self, st):
        self.w8(MI + ssb.MI_GAME_STATUS, st)

    def reset_flag(self, v):
        self.w8(self.a.match_reset_flag, v)

    def setup_match(self, stage=6, slots=(0, 1, 2, 2), chars=(1, 9, 0, 0), handicap=(0, 0, 0, 0),
                    cpu=(0, 0, 0, 0), teams=0, stocks=3, backup_flags=0, item_toggles=0x1234):
        self.w32(self.a.match_info_ptr, MI)
        self.w8(MI + ssb.MI_STAGE_ID, stage)
        self.w8(MI + ssb.MI_TEAMS, teams)
        self.w8(MI + ssb.MI_GAME_TYPE, 2)
        self.w8(MI + ssb.MI_TIME_LIMIT, 100)
        self.w8(MI + ssb.MI_STOCK_COUNT, stocks - 1)
        self.w8(MI + ssb.MI_HANDICAP_MODE, 1)
        self.w8(MI + ssb.MI_TEAM_ATTACK, 1)
        self.w8(MI + ssb.MI_DAMAGE_RATIO, 100)
        self.w32(MI + ssb.MI_ITEM_TOGGLES, item_toggles)
        self.w8(MI + ssb.MI_ITEM_FREQ, 3)
        self.w8(self.a.backup_error_flags, backup_flags)
        for p in range(4):
            b = MI + ssb.MI_PORT_BASE + p * ssb.MI_PORT_STRIDE
            self.w8(b + ssb.PORT_CPU_LEVEL, cpu[p])
            self.w8(b + ssb.PORT_HANDICAP, handicap[p])
            self.w8(b + ssb.PORT_SLOT_TYPE, slots[p])
            self.w8(b + ssb.PORT_CHAR, chars[p])
            self.w8(b + ssb.PORT_TEAM, p)
            self.w8(b + ssb.PORT_COSTUME, p + 1)
            self.w8(b + ssb.PORT_TEAM_COLOR, p)
            self.w8(b + ssb.PORT_STOCKS, stocks - 1 if slots[p] != 2 else 0)
            self.w32(b + ssb.PORT_COMBO_DAMAGE, 0)
            self.w32(b + ssb.PORT_COMBO_HITS, 0)
            self.w32(b + ssb.PORT_PLAYER_OBJ, 0)

    def spawn(self, port):
        """Create the port's fighter structs (GObj -> FTStruct -> sub-structs)."""
        b = MI + ssb.MI_PORT_BASE + port * ssb.MI_PORT_STRIDE
        g, ft = GOBJ + 0x100 * port, FT + 0x1000 * port
        self.w32(b + ssb.PORT_PLAYER_OBJ, g)
        self.w32(g + 0x84, ft)
        self.w32(ft + ssb.PS_POS_PTR, POS + 0x10 * port)
        self.w32(ft + ssb.PS_ATTR_PTR, ATTR + 0x100 * port)
        self.w32(ATTR + 0x100 * port + ssb.FT_ATTR_MAX_JUMPS, 2)
        self.w32(ft + ssb.PS_TOP_JOINT, JOINT + 0x100 * port)
        self.wf(JOINT + 0x100 * port + ssb.DOBJ_SX, 1.0)
        self.wf(JOINT + 0x100 * port + ssb.DOBJ_SY, 1.0)

    def fighter(self, port, n, damage=0, hitstun_flag=0):
        """Per-frame fighter data derived from n so every frame differs."""
        ft = FT + 0x1000 * port
        self.w32(ft + ssb.PS_ACTION_STATE, 0x10 + (n % 7))
        self.w32(ft + ssb.PS_ACTION_FRAME, n)
        self.w32(ft + ssb.PS_FACING, 1 if port % 2 == 0 else 0xFFFFFFFF)
        self.wf(ft + ssb.PS_VX, 0.5 * n)
        self.wf(ft + ssb.PS_VY, -0.25 * n)
        self.w32(ft + ssb.PS_KINETIC, n % 2)
        self.w8(ft + ssb.PS_HURTBOX, 1)
        self.w32(ft + ssb.PS_STATUS_FLAGS, hitstun_flag)
        self.w16(ft + ssb.PS_HITSTUN, 5 if hitstun_flag else 0x7777)
        self.w32(ft + ssb.PS_DAMAGE, damage)
        self.w8(ft + ssb.PS_JUMPS_USED, n % 3)
        self.w32(ft + ssb.PS_PASSIVE, 100 + n)
        self.w32(ft + ssb.PS_SHIELD, 55)
        self.w8(ft + ssb.PS_SPECIAL_HIT, 2 if n % 5 == 0 else 0)
        self.wf(ft + ssb.PS_KB_RESIST, 0.0)
        self.wf(POS + 0x10 * port, 10.0 * port + n)
        self.wf(POS + 0x10 * port + 4, 3.5 + n)

    def pad(self, port, buttons, sx, sy):
        base = self.a.controller_devices + port * ssb.SY_CTRL_STRIDE
        self.w16(base + ssb.SY_CTRL_BTN, buttons)
        self.w8(base + ssb.SY_CTRL_SX, sx)
        self.w8(base + ssb.SY_CTRL_SY, sy)

    def pausing_port(self, p):
        self.w8(self.a.pause_player, p)

    def items(self, specs):
        """specs: list of (link 4|5, kind, x, y, z, holder or None). Replaces both lists."""
        for link in (4, 5):
            self.w32(self.a.gc_common_links + link * 4, 0)
        heads = {4: [], 5: []}
        for i, (link, kind, x, y, z, holder) in enumerate(specs):
            node = ITEM_NODE + 0x200 * i
            dobj, ud = node + 0x100, node + 0x180
            self.w8(node + 0x0C, link)
            self.w32(node + 0x74, dobj)
            self.w32(node + 0x84, ud)
            self.w32(ud + 0x0C, kind)
            self.wf(dobj + ssb.DOBJ_X, x)
            self.wf(dobj + ssb.DOBJ_Y, y)
            self.wf(dobj + ssb.DOBJ_Z, z)
            self.wf(dobj + ssb.DOBJ_SX, 1.5)
            self.wf(dobj + ssb.DOBJ_SY, 2.5)
            self.w8(ud + self.a.item_flags, ssb.IT_IS_HOLD_MASK if holder is not None else 0)
            self.w8(ud + ssb.IT_PLAYER, holder if holder is not None else 0)
            if holder is not None:
                child = node + 0x140
                self.w32(dobj + ssb.DOBJ_CHILD, child)
                self.wf(child + ssb.DOBJ_SX, 0.75)
                self.wf(child + ssb.DOBJ_SY, 0.875)
            heads[link].append(node)
        for link, nodes in heads.items():
            for a, nxt in zip(nodes, nodes[1:] + [0]):
                self.w32(a + 4, nxt)
            if nodes:
                self.w32(self.a.gc_common_links + link * 4, nodes[0])

    def whispy(self, blowing, right):
        self.w8(self.a.whispy_status, 4 if blowing else 0)
        self.w8(self.a.whispy_lr, 1 if right else 0)

    # ---- Smash Remix ----
    def remix_settings(self, layout, base=0, lists=(70, 3, 0, 5, 1)):
        """A different value at every address of the layout, and the five menus as linked lists, each with
        a title (type 0) and an input (type 11) that carry no value."""
        words = [layout.extended_item_toggles] + list(layout.toggles) + list(layout.globals_head)
        words += list(layout.globals_tail[:remix.SALTY_RUNBACK])
        words += [a + 4 * p for a in layout.css_panels for p in range(4)]
        for i, a in enumerate(words):
            if a:
                self.w32(a, 0x01000100 * (base + 1) + i)
        for p in range(4):
            self.w8(layout.stock_count + p, base + 0x10 + p)
            self.w8(layout.stock_previous + p, 0xF0 + p)
        self.w32(remix.GLOBAL_FRAME_COUNTER, 0x00ABC000 + base)
        node = MENU
        for i, n in enumerate(lists):
            types = ([0] + [1 + k % 3 for k in range(n)] + [11]) if n else []
            self.w32(layout.block_head_table + 4 * i, node if types else 0)
            for k, t in enumerate(types):
                self.w32(node + remix.ENTRY_TYPE, t)
                self.w32(node + remix.ENTRY_VALUE, base + 1000 * i + k)
                self.w32(node + remix.ENTRY_NEXT, node + remix.ENTRY_SIZE if k + 1 < len(types) else 0)
                node += remix.ENTRY_SIZE

    def salty_runback(self, layout, on):
        self.w32(layout.globals_tail[remix.SALTY_RUNBACK], 1 if on else 0)

    # ---- driving the recorder ----
    def step(self, now=None):
        """One frame callback. now = the epoch-ms the C++ recorder is told (the recordedAt of a match opened here)."""
        self.now = now if now is not None else self.now + 16
        self.ops.append(("step", self.now))
        self.rec.on_frame()

    def stop(self):
        """End of emulation (capture.Capture.finish(), the C++ StopSession): an open match ends Aborted."""
        self.ops.append(("stop",))
        if self.rec.state == "recording":
            self.rec._finalize(0, self.rec.cb_index)
            self.rec.state = "waiting"

    def script_text(self):
        out = []
        for op in self.ops:
            if op[0] in ("w8", "w32"):
                out.append("%s %X %X" % op)
            elif op[0] == "step":
                out.append("step %d" % op[1])
            else:
                out.append("stop")
        return "\n".join(out) + "\n"


def new_sim(hooks=None, addrs=ssb.JP, remix_layout=None):
    sim = Sim(addrs)
    opened = []
    h = {"on_open": lambda match, mi: opened.append(sim.now)}
    h.update(hooks or {})
    sim.rec = ssb.Recorder(sim.mem, h, addrs, remix_layout)
    sim.opened_at = opened
    return sim

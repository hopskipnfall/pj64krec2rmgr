"""Smash Remix settings in memory, mirroring Source/RMG-Core/Replay/Smash64RemixMemory.cpp.

Remix is built on the NA release, so matches, fighters and items are read at ssb.NA. What is here is what
Remix adds, at addresses that differ between its versions: 0 marks a setting a version does not have, and it
is recorded as 0. The order of every table is that of the .rmgr events (docs/RMGR_SPEC.md 5.1 and 5.8).
"""
from collections import namedtuple

GLOBAL_FRAME_COUNTER = 0x8003CB30       # the same in every version
BLOCK_HEADS = 5                         # the saved toggle menus: remix, gameplay, music, stage, pokemon
ENTRY_TYPE, ENTRY_VALUE, ENTRY_NEXT, ENTRY_SIZE = 0x00, 0x04, 0x1C, 0x20
TYPES_WITHOUT_VALUE = (0, 11)           # titles and inputs
MAX_ENTRIES = 4096
SALTY_RUNBACK = 7                       # index in globals_tail

RemixLayout = namedtuple("RemixLayout", "extended_item_toggles block_head_table toggles css_panels stock_count "
                         "stock_previous globals_head globals_tail")

REMIX_201 = RemixLayout(
    extended_item_toggles=0x8044571C,
    block_head_table=0x80469DEC,
    toggles=(
        0x804623F8, 0x80462428, 0x80462458, 0x80462484, 0x804624BC, 0x804624F8, 0x80462530, 0x80462564,
        0x80462598, 0x804625D8, 0x8046260C, 0x80462640, 0x80462670, 0x804626AC, 0x804626E0, 0x80462714,
        0x8046274C, 0x80462788, 0x804627C0, 0x804627F8, 0x80462834, 0x8046286C, 0x804628A4, 0x804628DC,
        0x80462914, 0x80462948, 0x80462984, 0x804629C4, 0x80462A00, 0x80462A44, 0x80462A7C, 0x80466ED4,
        0x80466F10, 0x80466F44, 0x80466F78, 0x80466FB8, 0x80466FF4, 0x8046702C, 0x80467060,
    ),
    css_panels=(
        0x804E0808, 0x8050ECCC, 0x80506904, 0x804EA154, 0x80528334, 0x8050BEAC, 0x80504F74, 0x8050CD40,
        0x8050AB20, 0x8050BE9C, 0x8048B178, 0x80453A48, 0x80453CA8, 0x80443424, 0x8058EF10, 0x80526D0C,
        0x80527410, 0x80527438, 0x805275D4,
    ),
    stock_count=0x8050CD50,
    stock_previous=0x8050CD54,
    globals_head=(
        0x80444970, 0x804F7568, 0x804F7F58, 0x80502304, 0x80502308, 0x8050CE6C,
    ),
    globals_tail=(
        0x804FD228, 0x80503804, 0x80503808, 0x8050380C, 0x80504760, 0x80504764, 0x80504788, 0x8048B174,
    ),
)

REMIX_200 = RemixLayout(
    extended_item_toggles=0x80445424,
    block_head_table=0x804697DC,
    toggles=(
        0x80461EF8, 0x80461F28, 0x80461F58, 0x80461F84, 0, 0x80461FBC, 0x80461FF4, 0x80462028,
        0x8046205C, 0x8046209C, 0x804620D0, 0x80462104, 0x80462134, 0x80462170, 0x804621A4, 0x804621D8,
        0x80462210, 0x8046224C, 0x80462284, 0x804622BC, 0x804622F8, 0x80462330, 0x80462368, 0x804623A0,
        0x804623D8, 0x8046240C, 0x80462448, 0x80462488, 0x804624C4, 0x80462508, 0x80462540, 0x80466900,
        0x8046693C, 0x80466970, 0x804669A4, 0x804669E4, 0x80466A20, 0x80466A58, 0x80466A8C,
    ),
    css_panels=(
        0x804E0658, 0x8050CC3C, 0x8050490C, 0x804E957C, 0x80522D2C, 0x80509E6C, 0x80502FAC, 0x8050AD00,
        0x80508AE0, 0x80509E5C, 0x804891A0, 0x80453748, 0x804539A8, 0x80443150, 0x80584160, 0x80521704,
        0x80521E08, 0x80521E30, 0x80521FCC,
    ),
    stock_count=0x8050AD10,
    stock_previous=0x8050AD14,
    globals_head=(
        0x8044469C, 0x804F6318, 0x804F6D00, 0x80500C28, 0x80500C2C, 0x8050AE00,
    ),
    globals_tail=(
        0x804FBB60, 0x80502128, 0x8050212C, 0x80502130, 0, 0, 0, 0x8048919C,
    ),
)

REMIX_152 = RemixLayout(
    extended_item_toggles=0,
    block_head_table=0x80459B1C,
    toggles=(
        0x80452FEC, 0x8045301C, 0x8045304C, 0x80453080, 0, 0x804530B8, 0x804530F0, 0x80453130,
        0x80453164, 0x804531A4, 0x804531D8, 0, 0x8045320C, 0x80453248, 0x8045327C, 0x804532B0,
        0x804532E4, 0, 0x80453320, 0x80453358, 0x80453394, 0x804533CC, 0x80453404, 0x80453444,
        0, 0, 0x8045347C, 0, 0, 0, 0, 0x80456E3C,
        0x80456E78, 0x80456EAC, 0x80456EE0, 0x80456F20, 0x80456F5C, 0x80456F94, 0x80456FC8,
    ),
    css_panels=(
        0x804C32B8, 0x804E4248, 0x804DDB4C, 0x804CB724, 0x804F4AC0, 0x804E16FC, 0x804DC204, 0x804E2590,
        0x804E0370, 0x804E16EC, 0x80477E38, 0x804462C8, 0x80446524, 0x80438D38, 0x80546178, 0x804F353C,
        0x804F3C40, 0x804F3C68, 0x804F3E04,
    ),
    stock_count=0x804E25A0,
    stock_previous=0x804E25A4,
    globals_head=(
        0x8043A25C, 0, 0x804D7608, 0, 0, 0x804E2670,
    ),
    globals_tail=(
        0, 0, 0, 0, 0, 0, 0, 0x80477E34,
    ),
)


def _r32(m, a):
    return m.r32(a) if a else 0


def salty_runback(m, layout):
    """GameEnd.is_salty_runback: a rematch started without leaving the battle screen."""
    return m.r32(layout.globals_tail[SALTY_RUNBACK]) != 0


def match_toggles(m, layout):
    """The 39 one-byte toggles of MatchSettings."""
    return bytes(_r32(m, a) & 0xFF for a in layout.toggles)


def extended_item_toggles(m, layout):
    return _r32(m, layout.extended_item_toggles)


def _toggle_list(m, layout):
    """Every saved toggle, or [] when a list is damaged (the C++ recorder writes an empty group then too)."""
    out, entries = [], 0
    for i in range(BLOCK_HEADS):
        node = m.r32(layout.block_head_table + 4 * i)
        while node:
            if not 0x80000000 <= node <= 0x80800000 - ENTRY_SIZE or node & 3 or entries >= MAX_ENTRIES:
                return []
            entries += 1
            if m.r32(node + ENTRY_TYPE) not in TYPES_WITHOUT_VALUE:
                out.append(m.r32(node + ENTRY_VALUE))
            node = m.r32(node + ENTRY_NEXT)
    return out


def read_settings(m, layout):
    """The three RemixSettings groups: saved toggles, per-port character-select panels, mode globals."""
    panels = [m.r32(base + 4 * port) for base in layout.css_panels for port in range(4)]
    mode = [_r32(m, a) for a in layout.globals_head]
    mode += [m.r8(layout.stock_count + p) for p in range(4)]
    mode += [m.r8(layout.stock_previous + p) for p in range(4)]
    mode += [_r32(m, a) for a in layout.globals_tail]
    return _toggle_list(m, layout), panels, mode

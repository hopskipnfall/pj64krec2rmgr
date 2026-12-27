"""Frame scripts for the fake JP RDRAM (fakejp.Sim) shared by test_ssb_recorder.py and test_cpp_parity.py."""
import fakejp
import remix
import ssb

JP_GOOD_NAME = "Nintendo All-Star! Dairantou Smash Brothers (J) [!]"


def run_countdown(sim, n, port_slots=(0, 1), base=0, seed_at=None, pad=True, damage=0):
    """n game_status 0 frames with both fighters live."""
    for i in range(n):
        for p in port_slots:
            sim.fighter(p, base + i, damage=damage)
            if pad:
                sim.pad(p, (0x1000 if i % 4 == 0 and p == 1 else 0) | (i & 0xF), (i * 3 - 8) & 0xFF, (-i) & 0xFF)
        if seed_at and i in seed_at:
            sim.seed(seed_at[i])
        sim.step()


def run_ongoing(sim, n, base=100, port_slots=(0, 1), items=None, whispy=None, seeds=None, damage_step=0):
    for i in range(n):
        for p in port_slots:
            sim.fighter(p, base + i, damage=damage_step * i, hitstun_flag=1 if i % 6 == 5 else 0)
            sim.pad(p, 0x8000 if i % 2 else 0x0020, (i - 4) & 0xFF, 0x20 + i)
        if items is not None and i in items:
            sim.items(items[i])
        if whispy is not None and i in whispy:
            sim.whispy(*whispy[i])
        if seeds and i in seeds:
            sim.seed(seeds[i])
        sim.step()


def run_pause(sim, n_pause, n_unpause, pausing=1):
    sim.pausing_port(pausing)
    sim.status(2)
    for i in range(n_pause):
        for p in range(4):
            sim.pad(p, (0x1000 if p == pausing and i == 0 else 0) | (0x4000 if p == 3 else 0), 5 * i - 20, 7 * p)
        sim.step()
    sim.status(3)
    for i in range(n_unpause):
        for p in range(4):
            sim.pad(p, 0x1000 if p == pausing and i == 0 else 0, i, -i)
        sim.step()
    sim.status(1)


def switch_to_battle(sim, draws=0, seed=None, **setup):
    """The callback on which the screen id becomes 0x16 (stage setup has not run: status is neither 0 nor 1),
    then `draws` RNG draws of stage setup before the next callback. Returns the seed after them."""
    sim.screen(0x16)
    sim.setup_match(**setup)
    sim.status(4)
    if seed is not None:
        sim.seed(seed)
    sim.step()
    s = sim.mem.r32(sim.a.rng_seed)
    for _ in range(draws):
        s = ssb.lcg(s)
    sim.seed(s)
    return s


def full_session(sim):
    """Four matches plus an unfinished one: normal end with countdown and two pauses, a pause-menu
    reset after a stray status 0, an abort before GO, and a match opened directly at status 1."""
    s = 1000
    sim.screen(0x1B)
    sim.seed(s)
    sim.status(0)
    for _ in range(3):
        sim.step()
        s = ssb.lcg(s)
        sim.seed(s)
    # ---- match 1: Dream Land, human + CPU, slot handicap/CPU level, normal end
    s = switch_to_battle(sim, draws=5, stage=6, slots=(0, 1, 2, 2), chars=(1, 9, 0, 0), handicap=(3, 4, 9, 9),
                         cpu=(0, 7, 5, 5))
    sim.status(0)
    sim.step()                                        # opens; fighters not spawned yet
    sim.step()
    sim.spawn(0)
    sim.spawn(1)
    run_countdown(sim, 7, seed_at={3: ssb.lcg(s), 5: ssb.lcg(ssb.lcg(ssb.lcg(s)))})
    s = ssb.lcg(ssb.lcg(ssb.lcg(s)))
    sim.status(2)                                     # a pause before GO is not recorded
    sim.step()
    sim.status(0)
    sim.step()
    sim.status(1)
    run_ongoing(sim, 6, items={1: [(4, 21, 5.0, 6.0, 7.0, None)], 3: [(4, 21, -69.8, 341.6, 113.8, 1), (5, 2, 1.0, 2.0, 3.0, None)]},
                whispy={2: (True, True), 4: (False, False)}, seeds={2: ssb.lcg(s)})
    run_pause(sim, 3, 4, pausing=1)
    run_ongoing(sim, 3, base=200, seeds={1: ssb.lcg(ssb.lcg(s))})
    run_pause(sim, 1, 1, pausing=0)
    run_ongoing(sim, 2, base=300, damage_step=7)
    sim.status(5)
    sim.step()
    sim.status(6)
    sim.step()
    sim.status(7)
    sim.step()
    sim.screen(0x1B)
    sim.status(0)
    sim.step()
    sim.step()
    # ---- match 2: ongoing, a status 0 frame after GO, pause then pause-menu reset (A+B+R+Z)
    s = ssb.lcg(s)
    sim.seed(s)
    sim.step()
    s = switch_to_battle(sim, draws=3, stage=3, slots=(0, 0, 1, 2), chars=(0, 1, 5, 0), cpu=(0, 0, 3, 0),
                         handicap=(0, 0, 0, 0), teams=1)
    sim.status(0)
    sim.step()
    for p in range(3):
        sim.spawn(p)
    run_countdown(sim, 4, port_slots=(0, 1, 2))
    sim.status(1)
    run_ongoing(sim, 3, port_slots=(0, 1, 2))
    sim.status(0)                                     # status 0 after GO (savestate): not recorded again
    run_countdown(sim, 2, port_slots=(0, 1, 2), base=50)
    sim.status(1)
    run_ongoing(sim, 2, port_slots=(0, 1, 2))
    run_pause(sim, 2, 2, pausing=2)
    sim.status(2)
    sim.step()
    sim.status(7)
    sim.reset_flag(1)
    sim.step()
    sim.step()
    sim.screen(0x1B)
    sim.reset_flag(0)
    sim.step()
    # ---- match 3: left before GO
    s = switch_to_battle(sim, draws=9, seed=ssb.lcg(s), stage=0, slots=(0, 2, 2, 2), chars=(2, 0, 0, 0),
                         handicap=(1, 0, 0, 0), cpu=(0, 0, 0, 0))
    sim.status(0)
    sim.spawn(0)
    run_countdown(sim, 5, port_slots=(0,))
    sim.screen(0x1B)
    sim.step()
    # ---- match 4: opened directly at status 1 (no countdown), scene seed too far from the live seed
    switch_to_battle(sim, seed=0xDEADBEEF, stage=16, slots=(1, 0, 2, 2), chars=(3, 4, 0, 0))
    sim.spawn(0)
    sim.spawn(1)
    sim.status(1)
    sim.seed(0x12345678)
    run_ongoing(sim, 4)
    # ---- match 5: still recording when emulation stops
    sim.screen(0x1B)
    sim.step()
    switch_to_battle(sim, draws=70000, seed=0xCAFE0001, stage=2, slots=(0, 0, 2, 2), chars=(6, 7, 0, 0))
    sim.status(0)
    sim.step()
    sim.spawn(0)
    sim.spawn(1)
    run_countdown(sim, 3)
    sim.status(1)
    run_ongoing(sim, 2)
    sim.stop()


def remix_session(sim, layout):
    """Smash Remix: a match a Salty Runback cuts short, the rematch it starts on the same screen, one that
    ends normally after the menus changed, and one with a damaged menu list."""
    sim.screen(0x1B)
    sim.seed(77)
    sim.remix_settings(layout)
    sim.status(0)
    sim.step()
    # ---- match 1: settings from the screen switch, although they change before it opens
    switch_to_battle(sim, draws=4, stage=0x5A, slots=(0, 0, 2, 2), chars=(0x1D, 0x49, 0, 0))
    sim.remix_settings(layout, base=1)
    sim.status(0)
    sim.spawn(0)
    sim.spawn(1)
    run_countdown(sim, 3)
    sim.status(1)
    run_ongoing(sim, 4)
    sim.salty_runback(layout, True)
    sim.step()
    # ---- match 2: no screen switch, and the flag stays set
    sim.status(0)
    run_countdown(sim, 2)
    sim.status(1)
    run_ongoing(sim, 5)
    sim.status(5)
    sim.step()
    sim.screen(0x1B)
    sim.salty_runback(layout, False)
    sim.step()
    # ---- match 3: exactly one full event of toggles
    sim.remix_settings(layout, base=2, lists=(64, 0, 0, 0, 0))
    switch_to_battle(sim, draws=2, stage=6, slots=(0, 0, 2, 2), chars=(1, 2, 0, 0))
    sim.status(1)
    sim.spawn(0)
    sim.spawn(1)
    run_ongoing(sim, 3, whispy={1: (True, False)})
    sim.status(5)
    sim.step()
    sim.screen(0x1B)
    sim.step()
    # ---- match 4: a list that runs in a circle
    head = sim.mem.r32(layout.block_head_table)
    sim.w32(head + remix.ENTRY_NEXT, head)
    switch_to_battle(sim, draws=1, stage=6, slots=(0, 0, 2, 2), chars=(1, 2, 0, 0))
    sim.status(1)
    run_ongoing(sim, 2)
    sim.stop()

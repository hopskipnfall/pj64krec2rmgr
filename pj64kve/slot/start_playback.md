# Starting Project64KVE playback without clicks, and how fast it runs

Notes from development (Wine 9.0, Xvfb, a 12-core machine shared with other jobs),
with a krec of 191,708 game frames at counter factor 2.

## Route (worked 10 of 10 cold starts)

The stand-in `kailleraclient.dll` is loaded at process start and the emulator
calls `kailleraInit` at startup, so the trigger lives in the stub itself
(`stub/autostart.c`): no extra plugin and no xdotool.

With `PJ64KVE_AUTOSTART=1`, `kailleraInit` starts a thread that:

1. finds the main window (visible, has a menu, title starts `Project64`);
2. walks the menu tree for the item whose text contains "NetPlay" (not
   "end"/"stop"): "Start &NetPlay...", command ID 40147 (the walk is logged to
   `autostart.log`, so a changed ID is visible);
3. waits for the ROM list to have a row and selects row 0;
4. posts `WM_COMMAND 40147`; the emulator then calls
   `kailleraSelectServerDialog`, which starts the game thread;
5. retries up to 6 times until the stub reports the dialog was reached;
6. logs the served frame number twice a second (`frames N`).

`PJ64KVE_AUTOSTART=dump` only logs the menu tree.

The registry's `Rom Directory` is set to the slot's ROM folder (`setup_slot.sh`).
It may hold several ROMs; row 0 is selected only so that the menu item is enabled,
and the ROM played is the one named by the tape's game name. Passing the ROM on the command line
would boot it instead of leaving the list for Start NetPlay.

## Environment knobs of run_playback.sh

`PJ64KVE_AUTOSTART_WAIT` (seconds for the window and ROM list, default 90),
`PJ64KVE_NORENDER=1` (do not draw, see
`gfxwrap/gfxwrap.cpp`; the runner sets it, so screenshots need `--draw`),
`PJ64KVE_LIMITER=on|off`, `PJ64KVE_SHOT_EVERY=N` (hold the game at every Nth
frame and screenshot it; needs ImageMagick's `import`, as does a non-zero
SHOT_INTERVAL), `PJ64KVE_AUTOSTART` (default 1), `RUN` (output subfolder).

## Faithfulness

One match of a run with the real Kaillera client and the same match played
through the stub showed "GO!" and the results screen at the same times, with the
damage percentages following the same sequence.

## Speed, and why the limiter stays on

| frame limiter | game frames per wall second |
|---|---|
| on (netplay forces it) | median 58 |
| off | 68.5 average; about 100 on a quiet machine |

The emulator is render bound (about 245% CPU on llvmpipe), so switching the
limiter off gains little. It is also unsafe: with it on, two runs were
pixel-identical at every common frame; with it off, three runs each diverged from
the limiter-on game at a different place. Keep it on; to go faster, run more
slots in parallel.

## Unattended use

* one emulator per slot folder (`flock` on `SLOT/.lock`, exit 7 if busy); a
  second emulator on one prefix gives a Windows "sharing violation" dialog;
* its own free Xvfb display, checked alive before Wine starts;
* a trap kills this slot's Wine and Xvfb on exit; leftovers of an earlier run are
  cleared first;
* the stub writes `PJ64KVE_ERROR` with the reason on failure; the runner also
  ends on a frame stall (`STALL_SECONDS`, default 120) or `MAX_SECONDS`;
* `setup_slot.sh` writes `SLOT/.setup-ok` last; a slot without it is rebuilt.
  Null audio is a slot-local `asound.conf`.
* `slot/test_runner.sh` exercises the failure paths and `slot/start_check.sh`
  cold-starts the emulator repeatedly (both start the emulator).

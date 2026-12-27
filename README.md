# pj64krec2rmgr

Converts **Project64k (PJ64k) `.krec` recordings** of Super Smash Bros. to `.rmgr` v7 replay
files, for these games:

| `--rom` | Game (name in the krec) | ROM file name |
|---|---|---|
| `j` | Nintendo All-Star! Dairantou Smash Brothers (J) | `Nintendo All-Star! Dairantou Smash Brothers (J) [!].z64` |
| `na` | Super Smash Bros. (U), the NA release | `Super Smash Bros. (U) [!].z64` |
| `te16` | 19XXTE 1.6 (made from the NA release) | `19XXTE 1.6.z64` |
| `remix152` | Smash Remix 1.5.2 (`SmashRemix1.5.2`) | `SmashRemix1.5.2.z64` |
| `remix200` | Smash Remix 2.0.0 (`SmashRemix2.0.0`) | `SmashRemix2.0.0.z64` |

It is **not** a converter for any `.krec`: krecs recorded by RMG-K are not read.

If your krecs were recorded by RMG-K, use RMG-K itself: **Netplay > Replays**, select the
recording, **Export Replays**. That button exists in
[hopskipnfall/RMG-K](https://github.com/hopskipnfall/RMG-K) (checked at commit `3867f933`),
is Windows only, appears only for Smash 64 builds it supports, and writes that fork's
`.rmgr` format version 6. It is not in the official
[Jay-Day/RMG-K](https://github.com/Jay-Day/RMG-K) releases (latest checked: v0.9.16) or in
pull request 310.

## Which kind of krec do I have?

Both programs write files that can start with `KRC1`, so the first four bytes are not
enough. Look at the program name near the start of the file:

```sh
head -c 400 your.krec | strings
```

| You see | Where the name is | Kind | Supported here |
|---|---|---|---|
| `Project 64k 0.13 ...`, file starts `KRC0` | offset 4 | oldest Project64k layout, uncompressed | yes |
| `Project 64k ...`, file starts `KRC1` | offset 0x8C | Project64k, zlib-compressed or uncompressed | yes |
| `RMG-K v...` | offset 4 | RMG-K (`KRC1`, older ones `KRC0`) | no |

Given an RMG-K krec, the tools say so and stop.

## How it works, and what it does not do

A krec holds only the controller inputs of a session. To recover what happened, this tool
plays the krec again in the emulator it was recorded with, Project64KVE, under Wine:

* a stand-in `kailleraclient.dll` feeds the recorded inputs to the emulator;
* a wrapper video plugin sits in front of the real Jabo plugin and copies the game's
  memory out on every frame. By default it does **not draw**: it leaves out the drawing calls
  and reproduces the one thing they do to the emulated machine, so the files come out the
  same for a fraction of the CPU;
* a Python recorder turns those copies into one `.rmgr` file per match.

It does not:

* handle any game but the three above;
* run faster than real time. Netplay forces the emulator's frame limiter on, and turning
  it off changed the game from one run to the next, so a two-hour krec takes about two
  hours;
* run on Windows or macOS (there is no Windows package yet);
* promise that a replay is faithful. A wrong counter factor or a difference in setup makes
  the game drift from what was played. Matches are sorted into `good` and `doubtful`;
  `good` means no check failed, not that someone verified it;
* store the save data the original players had (the `.rmgr` says "not recorded").

You bring your own Project64KVE, ROM and krecs. None are included, and none should ever be
committed to this repository.

## Requirements

* Linux. It was developed on Ubuntu 24.04 with Wine 9.0, including **32-bit Wine**
  (`wine32:i386`).
* Xvfb, rsync, make, unzip, `flock` (util-linux), Python 3 (standard library only; used
  with 3.12 and 3.13).
* The 32-bit MinGW compilers: `i686-w64-mingw32-gcc` and `i686-w64-mingw32-g++-posix`.
* The `ja_JP.UTF-8` locale and the Noto CJK fonts.
* Project64KVE 0.13, which includes the Jabo Direct3D7 plugin. The copy used here has
  `Project64KVE.exe` with SHA-256
  `8bccbb95d1615dfeabf8f91f826140a65c5bdd2e5c2e07da9778e8d0500893d5`.
* Your ROMs in `.z64` byte order, only for the games you have krecs of. The Japanese one used
  here has SHA-256 `f69fb97addb8eabad5162b86e804749f9f5cd5928e573bd56d984d023063b05a`.
* Per krec being played at once: 0.25 to 0.35 of a CPU thread and 300 to 370 MiB of memory
  for the emulator, about 70 MiB for the recorder, and roughly 130 MB free in `/dev/shm`.
  With drawing on (`--draw`) the emulator needs from about 1.2 to 2.5 threads.

On Ubuntu 24.04:

```sh
sudo dpkg --add-architecture i386
sudo apt update
sudo apt install wine wine32:i386 xvfb rsync make unzip python3 fonts-noto-cjk \
    gcc-mingw-w64-i686 g++-mingw-w64-i686
sudo locale-gen ja_JP.UTF-8
```

## Setup

All commands below are run from the top of this repository.

```sh
git clone https://github.com/hopskipnfall/pj64krec2rmgr.git
cd pj64krec2rmgr
```

### 1. Build the two DLLs

```sh
make -C pj64kve/stub dll       # pj64kve/stub/build/kailleraclient.dll
make -C pj64kve/gfxwrap dll    # pj64kve/gfxwrap/build/PJ64KVEWrap.dll
```

### 2. Make the template

Each "slot" (a private emulator folder and Wine prefix) is copied from one template that you
prepare once. The template is never modified afterwards.

```sh
T=$HOME/pj64krec2rmgr-template
mkdir -p "$T/emu"
unzip -O cp932 Project64KVE.zip -d "$T/emu"    # must give $T/emu/Project64KVE/
```

Project64KVE needs more than 2 GB of address space under Wine (the unpatched program fails
with "Not enough memory for Jump Table"). Make a large-address-aware copy:

```sh
python3 - "$T/emu/Project64KVE" <<'EOF'
import struct, sys
d = bytearray(open(sys.argv[1] + "/Project64KVE.exe", "rb").read())
pe = struct.unpack_from("<I", d, 0x3C)[0]
assert d[pe:pe + 4] == b"PE\0\0"
struct.pack_into("<H", d, pe + 22, struct.unpack_from("<H", d, pe + 22)[0] | 0x20)
open(sys.argv[1] + "/Project64KVE_laa.exe", "wb").write(d)
EOF
```

For the `Project64KVE.exe` named above, the result has SHA-256
`a0aa749cfb6b220f2c00556336eb8bb3f53cd6c6f855bcdeaebc97ebafb65fc7`.

Create the 32-bit prefix with Japanese fonts, ALSA audio, the plugins and the ROM. The long
run of spaces inside the registry key is part of the key's name.

```sh
export WINEPREFIX=$T/pfx32 WINEARCH=win32 LANG=ja_JP.UTF-8
wineboot -i
wine regedit pj64kve/slot/japanese_fonts.reg
wine reg add 'HKCU\Software\Wine\Drivers' /v Audio /d alsa /f
K='HKCU\Software\N64 Emulation\Project64KVE 0.13 Core 1.4      \Dll'
wine reg add "$K" /v 'Graphics Dll' /d Jabo_Direct3D7.dll /f
wine reg add "$K" /v 'Audio Dll' /d AudioHLE.dll /f
wine reg add "$K" /v 'Controller Dll' /d NRage_DInput8.dll /f
mkdir -p "$T/pfx32/drive_c/icons/Project64k/rom"
cp your-japanese-rom.z64 \
  "$T/pfx32/drive_c/icons/Project64k/rom/Nintendo All-Star! Dairantou Smash Brothers (J) [!].z64"
wineserver -w
unset WINEPREFIX WINEARCH
```

Without a display `wineboot` may print `err:ole:...` lines; the steps still worked.

Smash Remix is released as a patch for the NA ROM
([releases](https://github.com/JSsixtyfour/smashremix/releases); unzip it and use the `.xdelta` file
without `PAL60` in its name). With the `xdelta3` program:

```sh
xdelta3 -d -s your-na-rom.z64 smashremix2.0.0.xdelta SmashRemix2.0.0.z64
md5sum SmashRemix2.0.0.z64    # 43571020fa5ddb138bbd7f64a8c9c0d4; 1.5.2: 18ec45dd6c723aab1f2d6577c68164f2
```

The other games' ROMs go in the same folder, under exactly the file names in the table at the
top. A slot made before the template had one of them gets it copied over when it is first
needed, after its header (CRCs and country) has been checked. The emulator only lists the ROMs named in its `Project64.cache`, so the slot's copy of
that file is deleted then, and it is rebuilt at the next start.

Project64KVE's database (`Project64.rdb`) has no entry for 19XXTE 1.6 or Smash Remix. One is
added, copied from the NA entry (for Smash Remix with another "Self-modifying code Method"), **in the slot's copy only**; the template is not changed. The slot's copy of
the emulator also gets a larger table of compiled code blocks, which long Smash Remix sessions fill
(`slot/code_table.py`).

The original setup chose the plugins in the emulator's **Options > Settings** dialog instead
of with `reg add`. If the first conversion fails, start `Project64KVE_laa.exe` once from the
template on a real display with the same `WINEPREFIX`, pick the plugins there and close it
(**not verified:** whether a template made only with `reg add` needs this).

### 3. Set up a slot

Conversions do this by themselves; running it once by hand shows setup problems early.

```sh
./pj64kve/slot/setup_slot.sh "$HOME/pj64krec2rmgr/slots/slot1"
```

It ends with `slot ready: ...`. It copies the template, installs the two DLLs (keeping the
original client as `kailleraclient.orig.dll`), points the ROM folder at the slot, and makes
the wrapper the selected video plugin.

If your template is somewhere else, run it as `TEMPLATE=/path ./pj64kve/slot/setup_slot.sh ...`
and also set `template` in the config file.

### 4. Config (optional)

Everything has a default for a single machine. To change something:

```sh
cp pj64krec2rmgr.example.ini pj64krec2rmgr.ini    # git-ignored
```

`PJ64KREC2RMGR_CONFIG=/path/to/file.ini` selects another file. The settings are described
in the example file. The one most people want:

* `[players] user`: your own nicknames. They are used to work out which port was you, to name
  that port from your chat messages, and to guess the opponent's name in 2-player sessions.
  Without them, the recording's local player is taken to be you, and no name is guessed from
  chat alone.

`[runner] root` is where slots live (default `~/pj64krec2rmgr`; no spaces).

### Drawing

The emulator does not draw unless asked: `--draw` on `run_krec.py` or `run_batch.py`, or
`draw = yes` under `[runner]`, for watching or debugging. The video plugin writes what it
really did, `sidecar.json` records that (`render`), and a playback that was to run without
drawing fails if the plugin does not confirm it, which also catches an old build of the DLL.

After updating this repository, build both DLLs again. `run_batch.py` does not start, and
`run_krec.py --sync` warns, when a DLL is missing or was built from other sources (with
`[runner] host`, the DLLs on that machine are checked; they are never copied there).

## Converting one krec

```sh
python3 pj64kve/run_krec.py path/to/session.krec --out out
```

Add `--cf 1` or `--cf 2` to choose the counter factor, or `--cf-retry` to have a
wrong-looking result replayed at the other one. It prints a JSON summary and exits 0 when the
playback completed, 2 otherwise. Output goes to `out/<session>/`.

The session id is the file's own 12-hex-digit name when it has one, else it is built from the
header (time, local player, player count).

## Converting a folder

```sh
python3 pj64kve/sessionlist.py scan path/to/krecs --out part.json
python3 pj64kve/sessionlist.py merge part.json --out sessions.json
python3 pj64kve/run_batch.py --sessions sessions.json --out out --slots 1
```

`scan` reads every `.krec` below the folder, keeps the readable ones of the games chosen with
`--rom j|na|te16|remix152|remix200|all` (a comma list is allowed; default `j`, so say so for other games) and lists the others under
`excluded` with the reason. `merge` joins one or more such parts, drops
byte-identical duplicates and orders sessions by date.

`--slots N` plays N krecs at once. Each extra one needs its own CPU cores; a slow machine
causes stalls and time limits.

**Resuming:** run the same command again. Finished sessions are in `out/state.jsonl` and are
skipped, including failed ones unless you add `--retry-errors`. Sessions that failed for an
infrastructure reason (`infra_error`: slot busy or not set up, disk full, copy failures) are
always retried. Ctrl-C or SIGTERM stops new krecs from starting and lets running ones finish.
Only one batch can use an output folder. Below 1.5 GB of free space it waits
(`--min-free-gb`).

## What comes out

```
out/
  state.jsonl            one line per finished session (batch only)
  manifest.csv           one row per match (batch only)
  NAMES.tsv              sessions where some player's name is unknown or guessed (batch only)
  pj64kve-archive.log    batch log
  <session>/
    <yymmddhhmmss>-pj64k-cf<N>-<session>-<n>.rmgr    one per match (local time)
    <session>.krec       copy of the source (--no-keep-krec to skip)
    krec.json            the session, its matches, and the gameplay no match covers
    manifest.json        how this run went (status, markers, timings)
    sidecar.json         how the files were made: emulator, plugins and ROM hashes, counter
                         factor and why, Wine version, host name, player names and the basis
                         of each, every nickname seen in the recording, whether it was drawn,
                         hashes of both DLLs
    run.log, logs/       runner and emulator logs
```

These files contain the players' nicknames and chat-derived names. Check before sharing.

`manifest.csv` columns include `rom`, `category`, `reasons`, `unverified`, `frames`,
`expected_frames`, `length_diff`, `cf`, `cf_source`, `completion` and `cheat_mismatch`.

* `good`: no check failed. `desync_possible` in the `flags` column marks one with a single sign of a
  desync. That is usually just odd play, but a few real desyncs show no more than that.
* `doubtful`: see `reasons`: `length_mismatch`, `no_results_screen`, `abnormal_playback_end`,
  `failed_reads`, `desync_heuristic`, `player_drop`, `invalid_settings`, `go_not_aligned`.
  A match that only looks too short because the players went on to the next one without a pause is
  not marked `length_mismatch`: `length_recheck` names the later match the estimate ran on to.
* `skipped`: a match with a computer-controlled player.
* `unverified=yes`: the desync heuristic could not judge it (not 1-vs-1, or under 30
  seconds), so nobody checked it for desync.

The descriptions of the reasons are at the top of `pj64kve/verdict.py`.

## Counter factor (CF 1 and CF 2)

The emulator's counter factor must match what the players used, or the replay drifts. A krec
does not record it. The order of choice is:

1. `--cf` (`run_krec.py`), or a `[paths] cf_table` / `--cf-from` file of values you know;
2. a `CF1` / `CF2` mention in a nickname or chat line;
3. otherwise the game's default: **2 for J, 1 for the others**.

Those mentions are often wrong: `--cf-first two` ignores them on the first try and uses the
game's default (the name dates from when there was only J).

After a completed playback the session is played again at the other value when the result
looks wrong: the match lengths are far from what the krec implies (at least two matches and
75% of those checkable are 1000 or more frames off, or the only checkable one is and also
looks desynced), or matches seem to be missing (at least 60 seconds, and a quarter of the
gameplay visible in the krec's inputs, fall outside every recorded match). The second result
is kept only if it has more good matches. `run_batch.py` does this
unless you pass `--no-cf-retry`; `run_krec.py` only with `--cf-retry`. `run_batch.py` also
tries the other value after two failed playbacks. `krec.json` records what happened
(`cf_check`, `cf_retry`).

## Playing on another machine, job schedulers

These are optional and were built for one particular setup.

* `[runner] host`, `user`, `root`: the krecs are played on another machine over ssh (key
  login, no password prompt). `root` is an absolute path there. `run_batch.py` copies the
  tool folders to `<root>/src/` unless given `--no-sync` (`run_krec.py` needs `--sync`).
  Build the DLLs there, under `<root>/src/pj64kve/`, and make the template there.
* `[lease] command`: a prefix that runs the job through a scheduler. A scheduler that sets
  `LEASE_BIN` and `LEASE_ID` in the job's environment can ask a batch to stop by making
  `$LEASE_BIN should-yield $LEASE_ID` exit 10. If your scheduler uses other names, end the
  prefix with a small script that sets these two and runs its arguments. Without them,
  `run.log` carries a warning that such requests are ignored.
* `[board]`: a shared-machine claims board. It expects a specific command-line interface;
  read the `Board` class in `pj64kve/run_batch.py` before using it.

The ssh route with a scheduler has been used for real conversions. **Not verified:** ssh
without a scheduler, and the board, are covered only by tests with stand-ins.

## Tests

No emulator is started. From the top of the repository:

```sh
for t in pj64k-archive/test_*.py pj64kve/test_*.py rmgr-resim/test_*.py scripts/test_*.py; do
    echo "== $t"; python3 "$t" || break
done
make -C pj64kve/stub test      # C tape reader, with a synthetic krec
```

Tests that need private krecs or `.rmgr` files are skipped without them (`OK (skipped=N)`;
add `-v` to see why). To run them, set `PJ64KREC_SAMPLES`, `PJ64KREC_FIXTURES` and
`RMGR_SAMPLES`, or the `[tests]` settings. They expect particular files that are not
published.

The C++ parity test compares the Python recorder byte for byte with RMG-K's C++ recorder. It
needs `g++` and the source tree of the commit below, and says loudly when it is skipped:

```sh
git clone https://github.com/hopskipnfall/RMG-K.git ../RMG-K-parity
git -C ../RMG-K-parity checkout a8afb880115db4a5765aa0426e175ccbfac3feb1
RMGR_CPP_SRC=$PWD/../RMG-K-parity/Source/RMG-Core python3 rmgr-resim/test_cpp_parity.py
```

CI (`.github/workflows/ci.yml`) runs all of this on pull requests and on pushes to `master`,
and builds both DLLs. It has no private files, so those tests are skipped there, and it checks
file types only, without a private word list.

## Before committing

ROMs, krecs, saves, replays, binaries and people's names must never get into this repository.
`.gitignore` covers the file types; `scripts/check_repo.py` checks what git tracks (after
`git add`), by extension and by content, and searches for words you list, one per line, in
`private_words.txt` (git-ignored), such as your and your opponents' nicknames:

```sh
python3 scripts/check_repo.py
```

## Troubleshooting

Start with `out/<session>/run.log` and `logs/`. `manifest.json` has `status`, `rc` and
`error`.

| `rc` | Meaning | What to check |
|---|---|---|
| 0 | playback and recorder finished | |
| 2 | stand-in client or recorder error | `logs/PJ64KVE_ERROR`, `logs/RECORDER_ERROR`, `logs/autostart.log`; an empty ROM list shows up here |
| 3 | time limit | a slow or overloaded machine; `--timeout` (`run_krec.py`) |
| 4 | no frame progress for 120 s | emulator hung or starved; `logs/wine.log` |
| 5 | emulator exited early | `logs/wine.log`; is `Project64KVE_laa.exe` present, is 32-bit Wine installed |
| 6 | Xvfb failed | `logs/xvfb.log` |
| 7 | slot busy | another run holds `slots/slotN/.lock` |
| 8 | slot not set up (`error` may say "fetch failed"; `run.log` has the reason) | DLLs built? run `setup_slot.sh` by hand (step 3) and read its message |
| 8 | the game's ROM is missing from the template or its header is another game's (nothing is removed) | the message in `run.log` names the file |
| 8 | `NO-DRAWING NOT CONFIRMED` in `error` | the video plugin DLL is old: build it again |
| 124 | the runner stopped an overdue job | as for 3 |
| 130 / 143 | interrupted / terminated | |
| 255 | copying or connecting failed | rsync installed; ssh settings |

`run_batch.py` itself exits:

| Code | Meaning |
|---|---|
| 0 | nothing left to do, or stopped by Ctrl-C / SIGTERM |
| 3 | another batch holds the output folder |
| 4 | another batch or playback is already running |
| 5 | workers kept dying |
| 6 | gave up on some sessions after repeated infrastructure failures |
| 7 | not started: a DLL is missing or older than its sources |
| 8 | stopped: three playbacks in a row could not be set up (rc 8) |
| 10 | stopped by a yield or release request with sessions left; run it again later |

Both runners first say which config file they use, or `none`.

`scan` excludes files with `this is an RMG-K krec` (see above), `other game`,
`no values records` or `unreadable: ...`.

## What has been verified

Real krecs have been converted from this repository on Linux, driving the emulator on a
second machine over ssh, and the output was byte-identical to that of the code this
repository was taken from (apart from the random file id in the header). Without drawing,
sessions at counter factor 1 and 2 gave the same decompressed data as with drawing. Also: the DLLs build, a slot can be set up as described, the
tests, and byte-identical tapes against the original code for a sample of real krecs.

## Where the code comes from

* The code was developed under `Tools/` in
  [hopskipnfall/RMG-K](https://github.com/hopskipnfall/RMG-K) and moved here, last at commit
  `ca253cd3`, plus the no-drawing mode from `d393e9d4`; neither is published on GitHub.
* That work branched from
  [Jay-Day/RMG-K commit 38d43e9cc801c46052a06b52946e9b156524e825](https://github.com/Jay-Day/RMG-K/commit/38d43e9cc801c46052a06b52946e9b156524e825)
  (2026-12-07).
* The replay format, its specification
  ([docs/RMGR_SPEC.md](https://github.com/hopskipnfall/RMG-K/blob/a8afb880115db4a5765aa0426e175ccbfac3feb1/docs/RMGR_SPEC.md))
  and the reference recorder this converter is checked against are at
  [hopskipnfall/RMG-K commit a8afb880115db4a5765aa0426e175ccbfac3feb1](https://github.com/hopskipnfall/RMG-K/commit/a8afb880115db4a5765aa0426e175ccbfac3feb1)
  ([Jay-Day/RMG-K pull request 310](https://github.com/Jay-Day/RMG-K/pull/310)).

## Credits

[Project64](https://www.pj64-emu.com/), Project64k and Project64KVE, the emulators these
recordings come from and are played in, and Kaillera, the netplay protocol that made the
recordings.

Licensed under the Apache License 2.0 (`LICENSE`).

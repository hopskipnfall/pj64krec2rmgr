#!/usr/bin/env python3
"""Consume the RDRAM ring written by PJ64KVEWrap.dll and write one .rmgr (v7) per match,
with the archive's own recorder (rmgr-resim: ssb.Recorder + rmgr_write).

  capture.py --ring RING --tape TAPE --out DIR --name STEM [--version N]

Creates the ring file, then runs until the plugin closes it. Writes DIR/<STEM>-<n>.rmgr,
DIR/capture.log and DIR/RECORDER_DONE (or RECORDER_ERROR with the reason). Exit 0 / 2.
Ring layout: gfxwrap/ring.h.
"""
import argparse
import hashlib
import json
import mmap
import os
import struct
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
for d in (HERE, os.path.join(HERE, "..", "rmgr-resim"), os.path.join(HERE, "..", "pj64k-archive")):
    sys.path.insert(0, os.path.abspath(d))
import remix  # noqa: E402
import rmgr_write  # noqa: E402
import roms  # noqa: E402
import ssb  # noqa: E402
import tape as tapemod  # noqa: E402

CONVERTER_VERSION = "2"
# the plugins PJ64KVE ran (the wrapper forwards to Jabo), as SessionSettings ids: no file extension
GFX_PLUGIN = "Jabo_Direct3D7"
RSP_PLUGIN = "RSP"

# ring.h
RING_MAGIC = 0x47524A50
RING_HDR = 4096
RING_RDRAM = 0x800000
RING_STRIDE = 4096 + RING_RDRAM
(OFF_MAGIC, OFF_NSLOTS, OFF_STRIDE, OFF_PROD, OFF_CONS, OFF_CLOSED, OFF_ABORTED,
 OFF_WAITS, OFF_WAITMS, OFF_WAITMAX, OFF_DONE, OFF_BADLAYOUT) = range(0, 48, 4)


class Ring:
    def __init__(self, path, nslots=32, create=False):
        self.path = path
        if create:
            size = RING_HDR + nslots * RING_STRIDE
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
            os.ftruncate(fd, size)
        else:
            fd = os.open(path, os.O_RDWR)
            size = os.fstat(fd).st_size
        self.mm = mmap.mmap(fd, size)
        os.close(fd)
        if create:
            self.set(OFF_NSLOTS, nslots)
            self.set(OFF_STRIDE, RING_STRIDE)
            self.set(OFF_MAGIC, RING_MAGIC)
        assert self.get(OFF_MAGIC) == RING_MAGIC and self.get(OFF_STRIDE) == RING_STRIDE
        self.n = self.get(OFF_NSLOTS)
        self.view = memoryview(self.mm)
        self.words = {}

    def get(self, off):
        return struct.unpack_from("<I", self.mm, off)[0]

    def set(self, off, v):
        struct.pack_into("<I", self.mm, off, v & 0xFFFFFFFF)

    def slot_off(self, i):
        return RING_HDR + (i % self.n) * RING_STRIDE

    def slot_header(self, i):
        return struct.unpack_from("<4I", self.mm, self.slot_off(i))   # seq, stub_frame, finished, updates

    def mem(self, i):
        """ssb.Mem over slot i's RDRAM (zero copy, host-order words)."""
        k = i % self.n
        if k not in self.words:
            o = self.slot_off(i) + 4096
            self.words[k] = ssb.Mem(self.view[o:o + RING_RDRAM].cast("I"))
        return self.words[k]

    def stats(self):
        return dict(waits=self.get(OFF_WAITS), wait_ms=self.get(OFF_WAITMS), wait_ms_max=self.get(OFF_WAITMAX))

    def close(self):
        for m in self.words.values():
            m.w.release()
        self.words.clear()
        self.view.release()
        self.mm.close()

    # producer side, for tests (the plugin does the same in C++)
    def publish(self, rdram_words, stub_frame, finished=0, updates=0):
        prod = self.get(OFF_PROD)
        o = self.slot_off(prod)
        self.mm[o + 4096:o + 4096 + RING_RDRAM] = rdram_words.tobytes() if hasattr(rdram_words, "tobytes") else bytes(rdram_words)
        struct.pack_into("<4I", self.mm, o, prod, stub_frame, finished, updates)
        self.set(OFF_PROD, prod + 1)


class Capture:
    """The per-frame loop: what rewind_export.py's parent mode does that matters here."""

    def __init__(self, tape, out_dir, name, log=None):
        self.tape = tape
        self.rom = roms.require(tape.game_name)
        self.addrs = getattr(ssb, self.rom.addresses)
        self.remix = getattr(remix, self.rom.remix_layout) if self.rom.remix_layout else None
        self.out_dir = out_dir
        self.name = name
        self.log = log or (lambda s: None)
        self.rec = None
        self.stub_frame = 0
        self.files = []
        self.frames = 0
        names = []
        for n in (tape.names + [b""] * 4)[:4]:
            names.append(n.decode("cp932", "replace") if isinstance(n, bytes) else n)
        self.names = names
        # Cheats the tape carries (address with its 0x80/0x81 type byte, value, width). A flat list:
        # every code gets cheat index 0. Width 0 = garbled type byte, PJ64k applied nothing.
        self.cheats = [(0, a, v) for a, v, size in tape.cheats if size]
        # Validation: does every decoded cheat's target hold its value while a match is recorded?
        # Per tape cheat: frames held / not held / garbled (type byte not 0x80/0x81, nothing applied).
        # Codes that are one-shot host commands, not standing cheats: the one that writes the current screen id.
        # Not checked, reported as one_shot.
        self.cheat_check = [{"address": "%08X" % a, "value": "%04X" % v, "size": size,
                             "held": 0, "not_held": 0, "garbled": 0, "one_shot": (a & 0xFFFFFF) == self.rom.one_shot,
                             "one_shot_frames": 0} for a, v, size in tape.cheats]
        self.session_settings = {
            "count_per_op": tape.cf, "count_per_op_denom_pot": 0, "si_dma_duration": 2304,
            "expansion_pak": int(self.rom.rdram_size != 4), "save_type": 2, "randomize_interrupt": 0, "save_loading_disabled": 1,
            "gfx_plugin": GFX_PLUGIN, "rsp_plugin": RSP_PLUGIN,
        }
        self.client_name = "PJ64KVE converter " + CONVERTER_VERSION
        # Number of values records on the tape. Frames the emulator publishes after the stub has served
        # the last one (it keeps running until the end-of-tape grace fires) are not on the tape.
        self.tape_frames = sum(1 for e in tape.events if isinstance(e, tapemod.Values))

    def build_meta(self, match):
        open_idx = match.get("open_idx", 0)
        base = self.tape.epoch
        return {
            "good_name": self.rom.good_name,
            "client_name": self.client_name,
            "recorded_at_ms": base * 1000 + round(open_idx * 1000.0 / 60.0) if base else 0,
            "player_names": self.names,
            "session_settings": self.session_settings,
            "cheats": match.get("active_cheats", []),
            "scene_seed": match.get("scene_seed"),
            "scene_seed_prev": match.get("scene_seed_prev"),
        }

    def _on_open(self, match, mi):
        # sceneSeed / sceneSeedPrev were captured by the Recorder itself at the switch to the battle screen
        match["open_idx"] = self.stub_frame
        match["active_cheats"] = list(self.cheats)

    def _on_close(self, match):
        n = len(self.files) + 1
        path = os.path.join(self.out_dir, "%s-%d.rmgr" % (self.name, n))
        rmgr_write.write_rmgr(path, match, self.build_meta(match))
        self.files.append(path)
        npause = sum(len(v) for v in match["pauses"].values())
        self.log("wrote %s: %d frames (+%d countdown, %d pause), end %s, placements %s" % (
            os.path.basename(path), len(match["frames"]), len(match["countdown"]), npause,
            match.get("end"), match.get("placements")))
        self._release(match)

    @staticmethod
    def _release(match):
        """Drop a written match's per-frame data: the recorder keeps every match it opened, and at
        1.5 KiB or more a frame a long session would end up holding over a gigabyte. Settings,
        seeds, end (which carries the frame count) and placements stay."""
        for key in ("frames", "countdown", "pauses", "seed_log", "status_log"):
            match[key] = type(match[key])()

    def frame(self, mem, stub_frame):
        """One UpdateScreen worth of RDRAM."""
        self.stub_frame = stub_frame
        self.frames += 1
        if self.rec is None:
            self.rec = ssb.Recorder(mem, {"on_open": self._on_open, "on_close": self._on_close}, self.addrs,
                                    self.remix)
        self.rec.m = mem
        self.rec.on_frame()
        if self.rec.state == "recording":
            self._check_cheats(mem)

    def _check_cheats(self, mem):
        for c, (addr, value, size) in zip(self.cheat_check, self.tape.cheats):
            if c["one_shot"]:
                c["one_shot_frames"] += 1
            elif not size:
                c["garbled"] += 1
            elif size == 1:
                c["held" if mem.r8(addr & 0xFFFFFF) == value & 0xFF else "not_held"] += 1
            else:
                c["held" if mem.r16(addr & 0xFFFFFF) == value & 0xFFFF else "not_held"] += 1

    def finish(self):
        """End of stream: finalize an open match the way Replay::OnEmulationStop does. The stocks come from
        the last frame fed, never from memory: the ring slot behind it may already be overwritten."""
        if self.rec is not None and self.rec.state == "recording":
            self.rec._finalize(0, self.rec.cb_index, live=False)
            self.rec.state = "waiting"


class RingStalled(Exception):
    pass


def trace_slot(out, ring, i, every, addrs):
    """Test only (PJ64KVE_TRACE=N): one line per frame the emulator published, with a hash of all
    of RDRAM on every Nth, to compare two playbacks that may record no match."""
    seq, stub_frame, finished, _ = ring.slot_header(i)
    m = ring.mem(i)
    line = "%d\t%d\t%d\t%d\t%08x" % (seq, stub_frame, finished, m.r8(addrs.current_screen), m.r32(addrs.rng_seed))
    if seq % every == 0:
        o = ring.slot_off(i) + 4096
        line += "\t" + hashlib.sha256(ring.view[o:o + RING_RDRAM]).hexdigest()
    out.write(line + "\n")


def consume(ring, cap, idle_sleep=0.001, idle_timeout=None, parent_pid=None, trace=None):
    """Drain the ring until the plugin closes it. Returns True when the tape finished.

    Raises RingStalled when the parent process (the runner) is gone, or when no new frame
    arrived for idle_timeout seconds (the ring is neither closed nor advancing)."""
    saw_finished = False
    past_end = False
    last_progress = time.monotonic()
    ticks = 0
    while True:
        cons = ring.get(OFF_CONS)
        if cons != ring.get(OFF_PROD):
            seq, stub_frame, finished, _ = ring.slot_header(cons)
            if seq != cons:
                raise RuntimeError("ring slot %d has sequence %d" % (cons, seq))
            if finished:
                saw_finished = True
            if trace:
                trace_slot(trace[0], ring, cons, trace[1], cap.addrs)
            # the tape's end slot is still a real VI frame: like rewind_export, run the recorder on
            # it, then finalize at end of stream
            # feed the recorder up to and including the first slot at the tape's last frame index;
            # later slots are drained and dropped so the producer never blocks
            if not past_end:
                cap.frame(ring.mem(cons), stub_frame)
                if cap.tape_frames and stub_frame >= cap.tape_frames:
                    past_end = True
                    cap.finish()          # before the slot is released to the producer
            ring.set(OFF_CONS, cons + 1)
            last_progress = time.monotonic()
            continue
        if ring.get(OFF_CLOSED):
            if ring.get(OFF_CONS) == ring.get(OFF_PROD):
                # the plugin closes the ring without a final slot when the game ends under it:
                # closed and not aborted means the tape finished
                return saw_finished or not ring.get(OFF_ABORTED)
            continue
        time.sleep(idle_sleep)
        ticks += 1
        if ticks % 200 == 0:
            if parent_pid is not None and os.getppid() != parent_pid:
                raise RingStalled("parent process gone")
            if idle_timeout is not None and time.monotonic() - last_progress > idle_timeout:
                raise RingStalled("no new frame for %d s" % idle_timeout)


def marker(out_dir, name, text):
    with open(os.path.join(out_dir, name), "w") as f:
        f.write(text + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ring", required=True)
    ap.add_argument("--tape", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--slots", type=int, default=32)
    ap.add_argument("--idle-timeout", type=float, default=600.0, help="seconds without a new frame before giving up")
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    logf = open(os.path.join(args.out, "capture.log"), "a", buffering=1)

    def log(s):
        logf.write("%s %s\n" % (time.strftime("%H:%M:%S"), s))

    ring = None
    try:
        tape = tapemod.read_tape(args.tape)
        ring = Ring(args.ring, args.slots, create=True)
        log("rom %s; ring %s created: %d slots; tape cf=%d epoch=%d cheats=%d names=%s" % (
            roms.require(tape.game_name).key, args.ring, ring.n, tape.cf, tape.epoch, len(tape.cheats), [n.hex() for n in tape.names]))
        cap = Capture(tape, args.out, args.name, log)
        trace, every = None, int(os.environ.get("PJ64KVE_TRACE") or 0)
        if every > 0:       # beside the run's other logs, which the runner keeps
            trace = (open(os.path.join(os.path.dirname(os.path.abspath(args.out)), "trace.tsv"), "w"), every)
        try:
            saw_finished = consume(ring, cap, idle_timeout=args.idle_timeout, parent_pid=os.getppid(),
                                   trace=trace)
        finally:
            if trace:
                trace[0].close()
        aborted = ring.get(OFF_ABORTED)
        cap.finish()
        with open(os.path.join(args.out, "cheat_check.json"), "w") as f:
            json.dump(cap.cheat_check, f)
        st = ring.stats()
        summary = "files=%d frames=%d aborted=%d bad_layout=%d ring_waits=%d ring_wait_ms=%d ring_wait_ms_max=%d" % (
            len(cap.files), cap.frames, aborted, ring.get(OFF_BADLAYOUT), st["waits"], st["wait_ms"], st["wait_ms_max"])
        log("summary: " + summary)
        if ring.get(OFF_BADLAYOUT):
            marker(args.out, "RECORDER_ERROR", "unexpected RDRAM layout; " + summary)
        elif cap.frames == 0:
            marker(args.out, "RECORDER_ERROR", "no frames captured; " + summary)
        elif aborted or not saw_finished:
            marker(args.out, "RECORDER_ERROR", "emulation ended before the tape did; " + summary)
        else:
            marker(args.out, "RECORDER_DONE", summary)
        rc = 0 if not (ring.get(OFF_BADLAYOUT) or aborted or not saw_finished or cap.frames == 0) else 2
    except RingStalled as e:
        log("STALLED: %s" % e)
        marker(args.out, "RECORDER_ERROR", "capture gave up: %s" % e)
        rc = 2
    except Exception:
        tb = traceback.format_exc()
        log("EXCEPTION " + tb)
        marker(args.out, "RECORDER_ERROR", tb.strip().splitlines()[-1])
        rc = 2
    finally:
        if ring is not None:
            try:
                ring.set(OFF_DONE, 1)      # let the plugin close the emulator, or stop waiting
                ring.close()
            except Exception:
                pass
    logf.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())

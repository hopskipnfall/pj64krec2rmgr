#!/usr/bin/env python3
"""Convert one Project64k (PJ64k) krec to .rmgr v7 files by playing it in Project64KVE.

run_krec(session_id, slot, out_dir, timeout_s) -> manifest dict

Project64k krecs only, not RMG-K krecs. It builds the tape, copies it to the slot dir
<root>/slots/slot<N>, plays it there with slot/run_one.sh (on this machine, or on the configured
host over ssh; through the lease tool when one is configured, see localconfig.py), copies the
outputs back and writes into out_dir/<session>/:
  <stamp>-pj64k-cf<N>-<session>-<n>.rmgr   one per match
  <session>.krec                           a copy of the source (optional)
  krec.json     the session and its matches, with the "reasons" of doubtful ones
  manifest.json what happened in this run (rc, markers, files, timings)
  sidecar.json  how the files were made: emulator, plugins, CF and its source, save file, stub,
                wrapper and recorder commit, tape sha256, failed reads, player names with the
                basis of each, every nick seen, a per-match port table
  run.log       this runner's log (appended over attempts)
  logs/         the slot's autostart/recorder/capture/wine logs
"""
import argparse
import datetime
import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(_HERE, ".."))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "..", "pj64k-archive"))
import convert  # noqa: E402
import coverage  # noqa: E402
import localconfig  # noqa: E402
import names as namesmod  # noqa: E402
import players  # noqa: E402
import roms  # noqa: E402
import tape as tapemod  # noqa: E402
import verdict  # noqa: E402

CONVERTER_VERSION = "pj64kve-2"
HOST = localconfig.get("runner", "host")                 # "" = play on this machine
REMOTE_USER = localconfig.get("runner", "user")
# the folder that holds slots/ (on HOST when there is one)
REMOTE_ROOT = localconfig.get("runner", "root") if HOST else localconfig.get_path("runner", "root", "~/pj64krec2rmgr")
TEMPLATE = localconfig.get("runner", "template") if HOST else localconfig.get_path("runner", "template")
LEASE_COMMAND = localconfig.get("lease", "command")      # "" = run the job directly
DEFAULT_CLASS = localconfig.get("lease", "class", "default")
BOARD_AGENT = localconfig.get("board", "agent", "pj64krec2rmgr")
DEFAULT_SRC_DIR = localconfig.get_path("paths", "krec_dir", ".")
DEFAULT_CF_STATE = localconfig.get_path("paths", "cf_table")
# not drawing gives the same files (the game cannot tell) for much less CPU; draw to watch or debug
DEFAULT_DRAW = localconfig.get_bool("runner", "draw", False)
# the DLLs and what each is built from (the Makefiles record a hash of these beside the DLL)
DLLS = (("pj64kve/stub", "kailleraclient.dll",
         "kailleraclient.c autostart.c autostart.h tape_play.c tape_play.h kailleraclient.def"),
        ("pj64kve/gfxwrap", "PJ64KVEWrap.dll", "gfxwrap.cpp gfxwrap.def ring.h atomicfile.h"))
PLAYBACK_FPS = 30.0            # game frames per wall second; 37-60 measured, 30 leaves room for a loaded machine
TIMEOUT_FACTOR = 1.5
TIMEOUT_EXTRA_S = 300
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]
KEEP_PREFIXES = ("work-src-", "work-cfalt-")     # the fetched krec and the staged second pass: not stale
MARKERS = ("PJ64KVE_DONE", "PJ64KVE_ERROR", "TIMEOUT", "STALLED", "EXITED")


def timeout_for_frames(frames):
    """1.5 x the recording length at the measured playback speed, plus 300 s."""
    return TIMEOUT_FACTOR * (frames / PLAYBACK_FPS) + TIMEOUT_EXTRA_S


def tape_frames(tape):
    return sum(1 for e in tape.events if isinstance(e, tapemod.Values))


def play_tape(tape, all_drops=False):
    """(tape to play, number of drop records removed). Drop records after the last values event
    are the players leaving once the session is over; PJ64k ends the game on a drop, before the
    stand-in client reports the tape finished, which made the recorder see an aborted run. They
    carry nothing for the match frames, and the names they hold are already in the tape header.
    all_drops (the retry after an error) removes every drop record: the drops stay in the
    verdict, which reads the full tape."""
    last = max((i for i, e in enumerate(tape.events) if isinstance(e, tapemod.Values)), default=-1)
    keep = [e for i, e in enumerate(tape.events)
            if not (isinstance(e, tapemod.Drop) and (all_drops or i > last))]
    removed = len(tape.events) - len(keep)
    if not removed:
        return tape, 0
    import copy
    t = copy.copy(tape)
    t.events = keep
    return t, removed


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_krec(session_id, src_dir=DEFAULT_SRC_DIR):
    for root, _dirs, files in os.walk(src_dir):
        if session_id + ".krec" in files:
            return os.path.join(root, session_id + ".krec")
    raise FileNotFoundError("no %s.krec under %s" % (session_id, src_dir))


def load_cf_table(path=DEFAULT_CF_STATE):
    """session -> counter factor the mupen archive settled on (the last state.jsonl line wins)."""
    table = {}
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("session") and isinstance(r.get("cf"), int):
                    table[r["session"]] = r["cf"]
    return table


def git_info():
    """Recorder/wrapper/stub commit: HEAD of this repo, "+dirty" when the tool folders have uncommitted changes."""
    def git(*a):
        try:
            return subprocess.run(["git", "-C", REPO] + list(a), capture_output=True, text=True,
                                  timeout=30).stdout.strip()
        except Exception:  # noqa: BLE001
            return ""
    head = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain", "--", "pj64kve", "rmgr-resim", "pj64k-archive"))
    return {"commit": head + ("+dirty" if dirty else ""),
            "branch": git("rev-parse", "--abbrev-ref", "HEAD")}


class Log:
    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8", buffering=1)

    def __call__(self, msg):
        self.f.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))

    def close(self):
        self.f.close()


def remote_dest(host, user):
    return "%s@%s" % (user, host) if user else host


def shell(host, user, cmd, timeout):
    """Run the words of cmd as one shell command line on host over ssh, or here when host is empty."""
    if host:
        argv = ["ssh"] + SSH_OPTS + [remote_dest(host, user)] + list(cmd)
    else:
        argv = ["sh", "-c", " ".join(cmd)]
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          cwd=None if host else "/")     # "/": nothing for a pattern such as [r]un_one.sh to glob


class SlotLauncher:
    """Files into the slot dir with rsync and the emulator inside one run_one.sh job: on this machine,
    or on `host` over ssh; through `lease_command` when one is given."""

    def __init__(self, klass=DEFAULT_CLASS, host=HOST, user=REMOTE_USER, agent=BOARD_AGENT,
                 lease_command=LEASE_COMMAND, root=REMOTE_ROOT, template=TEMPLATE, draw=DEFAULT_DRAW,
                 env=None):
        # the slot paths go into shell command lines unquoted
        if not re.fullmatch(r"[\w./+-]+", root or "") or not root.startswith("/"):
            raise ValueError("[runner] root must be an absolute path without spaces or shell characters, "
                             "not %r" % root)
        self.klass, self.host, self.user, self.agent = klass, host, user, agent
        self.lease_command, self.root, self.template = lease_command, root, template
        self.draw = bool(draw)
        self.env = dict(env or {})          # extra environment of the playback job

    def slot_dir(self, slot):
        return "%s/slots/slot%d" % (self.root, slot)

    def _ssh(self, *cmd, timeout=300):
        return shell(self.host, self.user, cmd, timeout)

    def _rsync(self):
        return ["rsync", "-a"] + (["-e", "ssh " + " ".join(SSH_OPTS)] if self.host else [])

    def _at(self, path):
        return "%s:%s" % (remote_dest(self.host, self.user), path) if self.host else path

    def run_one_path(self):
        if self.host:                           # the copy sync_tools() made there
            return "%s/src/pj64kve/slot/run_one.sh" % self.root
        return os.path.join(_HERE, "slot", "run_one.sh")

    def command(self, sd, tape_path, run_name, cf, max_seconds):
        job = [self.run_one_path(), sd, tape_path, run_name, str(cf), str(int(max_seconds))]
        env = []
        if self.template:
            env.append("TEMPLATE=" + self.template)
        if self.lease_command:
            env.append("PJ64KVE_EXPECT_LEASE=1")     # run_one.sh warns when the lease tool gives it no lease id
        env.append("PJ64KVE_NORENDER=%d" % (not self.draw))       # always said: nothing inherited decides it
        env += ["%s=%s" % kv for kv in sorted(self.env.items())]
        job = ["env"] + env + job
        if self.lease_command:
            values = {"{host}": self.host, "{class}": self.klass, "{agent}": self.agent,
                      "{who}": "pj64kve-" + run_name}
            words = shlex.split(self.lease_command)
            for key, value in values.items():
                words = [w.replace(key, value) for w in words]
            return words + job
        if self.host:
            return ["ssh"] + SSH_OPTS + [remote_dest(self.host, self.user)] + job
        return job

    def _kill_remote(self, sd, log):
        """Stop this slot's own run_one.sh (it traps TERM and cleans up wine/Xvfb); nothing else."""
        script = ('pid=$(cat "%s/run_one.pid" 2>/dev/null); '
                  '[ -n "$pid" ] && tr "\\0" " " < /proc/$pid/cmdline 2>/dev/null | grep -q "run_one.sh %s" '
                  '&& { kill -TERM "$pid"; for i in $(seq 1 90); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done; '
                  'kill -0 "$pid" 2>/dev/null && echo "still running $pid" || echo "stopped $pid"; }' % (sd, sd))
        try:
            r = self._ssh("bash", "-c", "'" + script + "'", timeout=150)
            log("remote stop: %s" % (r.stdout.strip() or "nothing to stop"))
        except Exception as e:  # noqa: BLE001
            log("remote stop failed: %s" % e)

    def play(self, slot, tape_path, run_name, cf, max_seconds, log, wall_limit, queue_limit=24 * 3600,
             poll_s=30):
        """-> dict(rc, text, fetched=<local dir>|None, started, infra=<reason>|None).

        The playback limit (wall_limit) counts from the moment the job really starts
        (run_one.sh drops a marker); time queued inside the lease tool is not counted (queue_limit,
        24 h by default)."""
        sd = self.slot_dir(slot)
        remote_tape = "%s/in/%s" % (sd, os.path.basename(tape_path))
        marker = "%s/in/%s.started" % (sd, run_name)
        infra = lambda why: {"rc": 255, "text": why, "fetched": None, "started": False, "infra": why}  # noqa: E731
        try:
            r = self._ssh("bash", "-c", "'mkdir -p %s/in && rm -rf %s/out/%s %s'" % (sd, sd, run_name, marker))
            if r.returncode:
                return infra("ssh mkdir/pre-clean failed: " + (r.stderr or r.stdout))
            r = subprocess.run(self._rsync() + [tape_path, self._at(remote_tape)],
                               capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired as e:
            return infra("ssh/rsync timed out: %s" % e)
        if r.returncode:
            return infra("tape copy failed: " + (r.stderr or r.stdout))
        cmd = self.command(sd, remote_tape, run_name, cf, max_seconds)
        log("run: " + " ".join(cmd))
        env = dict(os.environ, BOARD_AGENT=self.agent)
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                             start_new_session=True)
        t_submit, started, why = time.time(), None, None
        while True:
            try:
                text, _ = p.communicate(timeout=poll_s)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.time()
            if started is None:
                try:
                    if self._ssh("test", "-f", marker, timeout=60).returncode == 0:
                        started = now
                        log("job started after %ds in the queue" % (now - t_submit))
                except Exception:  # noqa: BLE001
                    pass
                if started is None and queue_limit and now - t_submit > queue_limit:
                    why = "queue limit %ds" % queue_limit
            elif now - started > wall_limit:
                why = "playback wall limit %ds" % wall_limit
            if why:
                if not started:                 # the marker may have appeared since the last poll
                    try:
                        started = now if self._ssh("test", "-f", marker, timeout=60).returncode == 0 else None
                    except subprocess.TimeoutExpired:
                        pass
                if started:
                    self._kill_remote(sd, log)
                # our own client of the job and its children only (a process group of our making)
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except OSError:
                    pass
                try:
                    text, _ = p.communicate(timeout=20)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    text, _ = p.communicate()
                break
        rc = p.returncode
        if why:
            text = (text or "") + "\njob client stopped: " + why
            rc = 124
        if started is None:
            try:
                if self._ssh("test", "-f", marker, timeout=60).returncode == 0:
                    started = time.time()
            except subprocess.TimeoutExpired:
                pass
        if started is None:
            return dict(infra("the job did not start (rc %s): %s" % (rc, (text or "").strip()[-300:])),
                        rc=rc, text=text)
        fetched = tempfile.mkdtemp(prefix="fetch-", dir=os.path.dirname(tape_path))
        try:
            r = subprocess.run(self._rsync() + ["--exclude", "shots/", "--exclude", "frames/", "--exclude", "play.tape",
                                "--exclude", "gate_*",
                                self._at("%s/out/%s/" % (sd, run_name)), fetched + "/"],
                               capture_output=True, text=True, timeout=900)
        except subprocess.TimeoutExpired as e:
            shutil.rmtree(fetched, ignore_errors=True)
            return dict(infra("fetch timed out: %s" % e), rc=rc, text=text, started=True)
        if r.returncode:
            log("fetch failed: " + (r.stderr or r.stdout).strip())
            shutil.rmtree(fetched, ignore_errors=True)
            return dict(infra("fetch failed: " + (r.stderr or r.stdout).strip()), rc=rc, text=text, started=True)
        try:
            self._ssh("bash", "-c", "'rm -rf %s/out/%s %s %s'" % (sd, run_name, remote_tape, marker))
        except subprocess.TimeoutExpired:
            log("remote cleanup timed out (harmless, the next run pre-cleans)")
        return {"rc": rc, "text": text, "fetched": fetched, "started": True, "infra": None}


def _read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def _natural_files(d):
    def key(fn):
        m = re.search(r"-(\d+)\.rmgr$", fn)
        return int(m.group(1)) if m else 0
    return sorted((f for f in os.listdir(d) if f.endswith(".rmgr")), key=key)


def inspect_run(fetched, rc, frames_expected):
    """Markers and recorder summary of a fetched run dir -> dict."""
    info = {"rc": rc, "markers": [], "recorder": None, "recorder_text": "", "yield_rc": None,
            "failed_reads": 0, "abnormal": False, "abnormal_detail": "", "files": [], "rmgr_dir": None}
    if not fetched:
        info.update(abnormal=True, abnormal_detail="no run output could be fetched")
        return info
    rmgr_dir = os.path.join(fetched, "rmgr")
    info["rmgr_dir"] = rmgr_dir
    for mk in MARKERS:
        if os.path.exists(os.path.join(fetched, mk)):
            info["markers"].append("%s: %s" % (mk, _read(os.path.join(fetched, mk))))
    for mk in ("RECORDER_DONE", "RECORDER_ERROR"):
        p = os.path.join(rmgr_dir, mk)
        if os.path.exists(p):
            info["recorder"] = mk
            info["recorder_text"] = _read(p)
    m = re.search(r"bad_layout=(\d+)", info["recorder_text"])
    info["failed_reads"] = int(m.group(1)) if m else 0
    m = re.search(r"frames=(\d+)", info["recorder_text"])
    info["recorder_frames"] = int(m.group(1)) if m else None
    y = _read(os.path.join(fetched, "yield_rc"))
    info["yield_rc"] = int(y) if y.isdigit() else None
    if os.path.isdir(rmgr_dir):
        info["files"] = _natural_files(rmgr_dir)
    problems = []
    if info["recorder"] == "RECORDER_DONE":
        nums = sorted(int(re.search(r"-(\d+)\.rmgr$", f).group(1)) for f in info["files"]
                      if re.search(r"-(\d+)\.rmgr$", f))
        mf = re.search(r"files=(\d+)", info["recorder_text"])
        if mf and int(mf.group(1)) != len(info["files"]):
            problems.append("recorder reported files=%s but %d .rmgr files were fetched" % (
                mf.group(1), len(info["files"])))
        if nums != list(range(1, len(nums) + 1)):
            problems.append("gaps in the .rmgr numbering %s" % nums)
    if rc != 0:
        problems.append("run rc=%s" % rc)
    if info["recorder"] != "RECORDER_DONE":
        problems.append("recorder marker %s" % info["recorder"])
    if os.path.exists(os.path.join(fetched, "PJ64KVE_ERROR")):
        problems.append("PJ64KVE_ERROR")
    rf = info.get("recorder_frames")
    if rf is not None and frames_expected and rf < 0.99 * frames_expected:
        problems.append("recorder saw %d of %d frames" % (rf, frames_expected))
    if problems:
        info["abnormal"] = True
        info["abnormal_detail"] = "; ".join(problems + info["markers"])
    return info


def read_render_mode(fetched):
    """What the video plugin said it did, from rmgr/RENDER_MODE -> {"mode", "skipped", "forwarded"} or None."""
    text = _read(os.path.join(fetched, "rmgr", "RENDER_MODE")) if fetched else ""
    m = re.fullmatch(r"mode=(norender|draw) skipped=(\d+) forwarded=(\d+)", text)
    return {"mode": m.group(1), "skipped": int(m.group(2)), "forwarded": int(m.group(3))} if m else None


def render_problem(draw, reported):
    """Why a successful playback is not what was asked for, or None. draw: what was asked."""
    if draw:
        return "drawing was asked but the plugin did not draw" if reported and reported["mode"] != "draw" else None
    if reported is None:
        return "no drawing was asked and the video plugin did not say what it did (a stale PJ64KVEWrap.dll?)"
    # skipped=0 is fine: a krec can end before the game's first display list
    if reported["mode"] != "norender" or reported["forwarded"]:
        return "no drawing was asked but the video plugin reported mode=%(mode)s skipped=%(skipped)d " \
               "forwarded=%(forwarded)d" % reported
    return None


def is_enospc(e):
    """Disk full, from our own writes or from a fetch/rsync that says so."""
    import errno
    return (isinstance(e, OSError) and e.errno == errno.ENOSPC) or "No space left on device" in str(e)


def _write_json(path, obj):
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _match_entry(n, fname, res):
    d = res["details"]
    h = d.get("heuristic") or {}
    return {
        "match": n, "file": fname,
        "no_file_reason": None,
        "category": res["category"], "reasons": res["reasons"], "flags": res.get("flags") or [],
        "stage": d.get("stage"), "characters": d.get("characters"),
        "frames": d.get("frames"), "expected_frames": d.get("expected_frames"),
        "length_diff": d.get("length_diff"), "expected_mode": d.get("expected_mode"),
        "player_type": d.get("player_type"),
        "heuristic_verdict": h.get("verdict"), "heuristic_signals": h.get("signals"),
        "unverified": bool(res.get("unverified")),
        "onset_region": h.get("onset_region"), "region_start": h.get("region_start"),
        "end_reason": d.get("end_reason"),
        "length_recheck": d.get("length_recheck"), "pauses": d.get("pauses"),
        "open_idx": d.get("open_idx"), "go_idx": d.get("go_idx"), "go_basis": d.get("go_basis"),
        "drops": d.get("drops"), "ports": d.get("ports"),
    }


def _load_tape(a):
    """The session's tape, built from the krec the same way in both phases -> (data, raw_sha, cut info,
    tape, names analysis); tape.names are the analysed ones."""
    with open(a["krec_path"], "rb") as f:
        data = f.read()
    raw_sha, cut_info = sha256_bytes(data), None
    if a["cut"]:
        data, cut_info = convert.cut_krec(data)      # records of the wrong size and what follows are left out
    # tape: CF from the mupen archive when it has the session, else the tape's own hints
    cf_force = a["cf_force"]
    cf_arg = cf_force if cf_force is not None else a["cf_settled"]
    policy_note = None
    if cf_arg is None and a["cf_first"] == "two":
        # on J a nick hint of CF 1 is right only about half the time (first batch: 5 of 13), so the
        # first try is the ROM's default unless the mupen archive settled it; the retry covers a
        # wrong guess. An unknown game is left to build_tape to refuse.
        profile = roms.profile_for_game(convert.parse_pj64k(data)[0]["game"])
        hint_cf, hint_src = tapemod.choose_cf(data) if profile else (None, "")
        if hint_src.startswith("nick/chat hint") and hint_cf != profile.default_cf:
            cf_arg = profile.default_cf
            policy_note = "cf%d first, nick/chat hint ignored (%s)" % (cf_arg, hint_src)
    tape = tapemod.build_tape(data, cf=cf_arg)
    if policy_note:
        tape.cf_source = policy_note
    elif cf_force is not None:
        tape.cf_source = a["cf_source_note"] or "forced cf%d" % cf_force
    elif cf_arg is not None:
        tape.cf_source = "mupen archive state.jsonl (empirical cf%d)" % cf_arg
    an = namesmod.analyse(tape)
    tape.names = list(an["names"])
    return data, raw_sha, cut_info, tape, an


def _phase_prepare(a):
    """Build the tape and write the file to play -> what the runner needs while it waits (small)."""
    _data, _raw_sha, _cut, tape, an = _load_tape(a)
    stem = convert.output_name(tape.epoch, tape.cf, a["session_id"])
    tape_path = os.path.join(a["work"], stem + ".tape")
    ptape, dropped = play_tape(tape, all_drops=a["attempt"] >= 2)
    tapemod.write_tape(ptape, tape_path)
    return {"stem": stem, "rom": roms.require(tape.game_name).key, "tape_path": tape_path, "frames": tape_frames(tape), "cf": tape.cf,
            "cf_source": tape.cf_source, "tape_sha": sha256_file(tape_path), "dropped": dropped,
            "events": len(ptape.events),
            "names_log": [[nm.decode("cp932", "replace"), b] for nm, b in zip(an["names"], an["basis"])]}


def _phase_finish(a):
    """Everything after the playback: verdicts, the output folder, krec.json, sidecar.json, manifest.json."""
    data, raw_sha, cut_info, tape, an = _load_tape(a)
    manifest, run, res = a["manifest"], a["run"], {"fetched": a["fetched"]}
    session_id, slot, sess_dir, attempt = a["session_id"], a["slot"], a["sess_dir"], a["attempt"]
    krec_path, krec_name, source_info = a["krec_path"], a["krec_name"], a["source_info"]
    keep_krec, t_start = a["keep_krec"], a["t_start"]
    frames, tape_sha, dropped, timeout_s = a["frames"], a["tape_sha"], a["dropped"], a["timeout_s"]
    log = Log(os.path.join(sess_dir, "run.log"))
    try:
        # output folder: drop earlier attempts' files, keep ours
        for fn in os.listdir(sess_dir):
            if fn.endswith(".rmgr"):
                os.remove(os.path.join(sess_dir, fn))
        rows = verdict.tape_words(tape)
        matches, files = [], []
        for fname in run["files"]:
            n = int(re.search(r"-(\d+)\.rmgr$", fname).group(1))
            shutil.copy2(os.path.join(run["rmgr_dir"], fname), os.path.join(sess_dir, fname))
            files.append(fname)
            try:
                v = verdict.classify_match(os.path.join(sess_dir, fname), tape, n,
                                           run={"abnormal": run["abnormal"], "abnormal_detail": run["abnormal_detail"],
                                                "failed_reads": run["failed_reads"]}, rows=rows)
            except Exception as e:  # noqa: BLE001
                v = {"category": "doubtful", "reasons": ["unreadable_rmgr"],
                     "details": {"match": n, "error": "%s: %s" % (type(e).__name__, e)}}
                log("classify %s failed: %s" % (fname, e))
            matches.append(_match_entry(n, fname, v))
            log("match %d: %s %s frames=%s exp=%s" % (n, v["category"], v["reasons"],
                                                      v["details"].get("frames"), v["details"].get("expected_frames")))
        verdict.clear_quick_rematches(matches)
        for m in matches:
            if (m["length_recheck"] or {}).get("rematch"):
                log("match %d: length cleared, the estimate ran on to the end of match %d -> %s" % (
                    m["match"], m["length_recheck"]["rematch"], m["category"]))
        cats = {}
        for m in matches:
            cats[m["category"]] = cats.get(m["category"], 0) + 1

        # logs and slot info
        logs_dir = os.path.join(sess_dir, "logs")
        shutil.rmtree(logs_dir, ignore_errors=True)
        slot_info = {}
        if res.get("fetched"):
            os.makedirs(logs_dir)
            for fn in os.listdir(res["fetched"]):
                p = os.path.join(res["fetched"], fn)
                if os.path.isfile(p) and fn not in ("display", "t0"):
                    shutil.copy2(p, logs_dir)
            for fn in ("recorder.log", "capture.log", "RECORDER_DONE", "RECORDER_ERROR", "cheat_check.json"):
                p = os.path.join(res["fetched"], "rmgr", fn)
                if os.path.exists(p):
                    shutil.copy2(p, os.path.join(logs_dir, fn))
            try:
                slot_info = json.load(open(os.path.join(res["fetched"], "slot_info.json"), encoding="utf-8"))
            except (OSError, ValueError):
                slot_info = {"error": "slot_info.json missing"}
        cheat_check = None
        if res.get("fetched"):
            try:
                cheat_check = json.load(open(os.path.join(res["fetched"], "rmgr", "cheat_check.json"), encoding="utf-8"))
            except (OSError, ValueError):
                cheat_check = None
        unplayed = coverage.measure(rows, tape.num_players, matches)
        manifest["unplayed"] = unplayed
        log("gameplay on the tape %ds, outside every recorded match %ds %s" % (
            unplayed["gameplay_s"], unplayed["uncovered_s"], unplayed["uncovered"]))
        ok = (not run["abnormal"])
        no_matches = ok and not files
        if no_matches:
            log("NO MATCHES: the run finished cleanly but recorded no match (%s)" % run["recorder_text"])
        manifest.update(status="completed" if ok else "error", files=files,
                        match_count=len(matches), categories=cats, no_matches=bool(no_matches),
                        elapsed_sec=round(time.time() - t_start, 2))

        # krec.json (the mupen archive's shape)
        pa = players.analyze(data, krec_name)
        st = os.stat(krec_path)
        src_rec = dict(source_info or {}, file=krec_name, size=os.path.getsize(krec_path), sha256=raw_sha,
                       layout=(cut_info or {}).get("original_layout") or pa.get("layout"),
                       kept_in_output=bool(keep_krec))
        if cut_info:
            src_rec["cut"] = cut_info
        src_rec.setdefault("path", os.path.abspath(krec_path))
        date_iso = datetime.datetime.fromtimestamp(tape.epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if keep_krec:
            shutil.copy2(krec_path, os.path.join(sess_dir, session_id + ".krec"))
        krec_json = {
            "session": {
                "name": session_id, "file": krec_name,
                "source_path": src_rec["path"], "source": src_rec, "size_bytes": len(data),
                "date": date_iso, "source_mtime": datetime.datetime.fromtimestamp(
                    st.st_mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "converted_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "players": {k: pa[k] for k in ("players", "local", "user_port", "user_port_basis",
                                               "local_player_name", "names_from_drops", "cheat_ports",
                                               "cf_hints", "notes")},
                "cf": tape.cf, "cf_source": tape.cf_source, "cheats_mode": "file",
                "run_time_sec": manifest["elapsed_sec"], "converter_version": CONVERTER_VERSION,
                "emulator": "Project64KVE", "rmgr_format": "v7/fv7",
                "heuristic_sha256": verdict.heuristic_sha256(),
                "completion": "completed" if ok else "error", "no_matches": bool(no_matches),
                "error": None if ok else run["abnormal_detail"],
                "rom": a["rom"], "tape_frames": frames, "slot": slot, "attempt": attempt,
                "cut": cut_info, "unplayed": unplayed,
                "source_host": src_rec.get("host"), "source_sha256": raw_sha, "layout": src_rec.get("layout"),
            },
            "matches": matches,
        }
        _write_json(os.path.join(sess_dir, "krec.json"), krec_json)

        # sidecar.json
        seated_ports = sorted({pt["port"] for m in matches for pt in (m["ports"] or []) if pt["seated"]})
        gi = git_info()
        sidecar = {
            "session": session_id, "converter_version": CONVERTER_VERSION,
            "source": src_rec, "cut": cut_info,
            "emulator": slot_info.get("emulator"), "plugins": slot_info.get("plugins"),
            "stub_client": slot_info.get("stub_client"),
            "rom": dict(slot_info.get("rom") or {}, profile=a["rom"],
                        good_name=roms.PROFILES[a["rom"]].good_name),
            "wine": slot_info.get("wine"), "host": slot_info.get("host"),
            "rom_database_counter_factor": slot_info.get("rom_database_counter_factor"),
            "render": manifest.get("render"),
            "cf": {"value": tape.cf, "source": tape.cf_source},
            "save_file": slot_info.get("save_file"),
            "wrapper_stub_recorder_git": gi,
            "heuristic": {"sha256": verdict.heuristic_sha256(), "frozen": verdict.heuristic_is_frozen()},
            "tape": {"sha256": tape_sha, "frames": frames, "events": a["events"],
                     "trailing_drops_removed": dropped,
                     "epoch": tape.epoch, "players": tape.num_players, "local": tape.player},
            "failed_reads": run["failed_reads"],
            "cheat_check": cheat_check,
            "recorder": {"marker": run["recorder"], "text": run["recorder_text"]},
            "run": {"rc": run["rc"], "markers": run["markers"], "abnormal": run["abnormal"],
                    "abnormal_detail": run["abnormal_detail"], "slot": slot, "attempt": attempt,
                    "timeout_s": round(timeout_s), "play_sec": manifest.get("play_sec")},
            "names": dict(namesmod.names_section(tape, an, seated=seated_ports),
                          needs_attention=namesmod.needs_attention(an, tape.num_players, seated_ports),
                          matches=[{"match": m["match"], "file": m["file"], "category": m["category"],
                                    "ports": [{k: p.get(k) for k in ("port", "character", "non_neutral_input",
                                                                      "stocks_start", "stocks_final", "falls", "kos")}
                                              for p in (m["ports"] or []) if p["seated"]]}
                                   for m in matches]),
        }
        _write_json(os.path.join(sess_dir, "sidecar.json"), sidecar)
        _write_json(os.path.join(sess_dir, "manifest.json"), manifest)
        log("done: %s, %d matches %s in %.0fs" % (manifest["status"], len(matches), cats, manifest["elapsed_sec"]))
        return manifest
    finally:
        log.close()


PHASES = {"prepare": _phase_prepare, "finish": _phase_finish}
TAPE_BUILDS = threading.BoundedSemaphore(2)      # a parsed tape is a Python object per record: at most two at once
PHASE_TIMEOUT_S = 30 * 60                        # generous: the largest session takes under a minute


class PhaseError(Exception):
    """A phase subprocess raised; text is "Type: message" as an in-process run would report it."""

    def __init__(self, text, trace=""):
        super().__init__(text)
        self.text, self.trace = text, trace


class PhaseDied(Exception):
    """A phase subprocess ended without an answer (killed for memory, a signal): infrastructure."""


def _phase(name, args, isolate):
    """Run a memory-heavy step, at most two at once. isolate: in a short-lived interpreter, so the
    runner's own memory does not grow (a freed tape does not go back to the system)."""
    with TAPE_BUILDS:
        if not isolate:
            return PHASES[name](args)
        in_path, out_path = [os.path.join(args["work"], "%s.%s.json" % (name, k)) for k in ("in", "out")]
        _write_json(in_path, args)
        if os.path.exists(out_path):
            os.remove(out_path)                  # a retry must not read the last try's answer
        # its own process group: a Ctrl-C at the batch does not cut a step short, and a timeout ends it whole
        proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--phase", name, in_path, out_path],
                                start_new_session=True)
        try:
            proc.wait(timeout=PHASE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise PhaseDied("the %s subprocess did not finish within %d s and was killed (pid %d)" % (
                name, PHASE_TIMEOUT_S, proc.pid))
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        if proc.returncode or not os.path.exists(out_path):
            raise PhaseDied("the %s subprocess ended with status %s" % (name, proc.returncode))
        with open(out_path, encoding="utf-8") as f:
            out = json.load(f)
    if out.get("enospc"):
        raise OSError(errno.ENOSPC, "No space left on device (%s)" % out["error"])
    if "error" in out:
        raise PhaseError(out["error"], out.get("trace", ""))
    return out["result"]


def _phase_main(name, in_path, out_path):
    import traceback
    try:
        with open(in_path, encoding="utf-8") as f:
            args = json.load(f)
        out = {"result": PHASES[name](args)}
    except Exception as e:  # noqa: BLE001
        out = {"error": "%s: %s" % (type(e).__name__, e), "enospc": is_enospc(e), "trace": traceback.format_exc()}
    _write_json(out_path, out)
    return 0


def _run_once(session_id, slot, out_dir, timeout_s, *, launcher, krec_path, krec_name, source_info,
              cf_table, attempt, klass, cf_force=None, cf_source_note=None, keep_krec=True,
              keep_tape=False, cf_first="hint", cut=False, isolate=False, should_stop=None):
    """One playback of one krec into out_dir/<session>/ (see run_krec). krec_path is a local file;
    krec_name its original file name; source_info what goes into krec.json/sidecar.json about it."""
    t_start = time.time()
    sess_dir = os.path.join(out_dir, session_id)
    os.makedirs(sess_dir, exist_ok=True)
    for fn in os.listdir(sess_dir):
        if fn.startswith(("work-", "fetch-")) and not fn.startswith(KEEP_PREFIXES):
            shutil.rmtree(os.path.join(sess_dir, fn), ignore_errors=True)
    log = Log(os.path.join(sess_dir, "run.log"))
    log("=== %s slot %s attempt %d%s ===" % (session_id, slot, attempt,
                                           "" if cf_force is None else " (forced cf%d)" % cf_force))
    manifest = {"session": session_id, "slot": slot, "attempt": attempt, "status": "error",
                "converter_version": CONVERTER_VERSION}
    work = tempfile.mkdtemp(prefix="work-", dir=sess_dir)
    try:
        args = {"session_id": session_id, "krec_path": os.path.abspath(krec_path), "cut": bool(cut), "work": work,
                "cf_force": cf_force, "cf_source_note": cf_source_note, "cf_first": cf_first,
                "cf_settled": (cf_table or {}).get(session_id), "attempt": attempt}
        pre = _phase("prepare", args, isolate)
        stem, tape_path, frames, tape_sha = pre["stem"], pre["tape_path"], pre["frames"], pre["tape_sha"]
        cf, dropped = pre["cf"], pre["dropped"]
        if timeout_s is None:
            timeout_s = timeout_for_frames(frames)
        manifest["trailing_drops_removed"] = dropped
        if keep_tape:
            shutil.copy2(tape_path, os.path.join(sess_dir, stem + ".tape"))
        log("tape %s: rom %s, %d frames, cf %d (%s), timeout %.0fs, sha256 %s" % (
            stem, pre["rom"], frames, cf, pre["cf_source"], timeout_s, tape_sha))
        log("names: %s" % [tuple(x) for x in pre["names_log"]])
        manifest.update(stem=stem, rom=pre["rom"], frames=frames, cf=cf, cf_source=pre["cf_source"],
                        timeout_s=round(timeout_s), tape_sha256=tape_sha)

        # the wait for a tape permit can be long: do not start a playback the batch no longer wants
        if should_stop and should_stop():
            log("stop requested before the playback started")
            manifest.update(status="infra_error", error="infrastructure: stop requested before the playback started",
                            match_count=0, categories={}, elapsed_sec=round(time.time() - t_start, 2))
            _write_json(os.path.join(sess_dir, "manifest.json"), manifest)
            return manifest

        launcher = launcher or SlotLauncher(klass=klass)
        run_name = "%s-a%d" % (session_id, attempt)
        t_play = time.time()
        res = launcher.play(slot, tape_path, run_name, cf, timeout_s, log, wall_limit=timeout_s + 900)
        manifest["play_sec"] = round(time.time() - t_play, 1)
        log("launcher rc=%s" % res["rc"])
        for line in (res.get("text") or "").splitlines()[-40:]:
            log("| " + line)
        draw = getattr(launcher, "draw", None)        # None: a launcher with no drawing setting
        reported = read_render_mode(res.get("fetched"))
        problem = None
        if draw is not None:
            manifest["render"] = {"asked": "draw" if draw else "no drawing", "plugin": reported}
            log("drawing: asked %s, plugin reported %s" % (manifest["render"]["asked"], reported))
            if res["rc"] == 0 and not res.get("infra"):
                problem = render_problem(draw, reported)
        if problem or res.get("infra") or res["rc"] in (7, 8, 255):
            why = problem or res.get("infra") or "run_one rc=%s" % res["rc"]
            for line in (res.get("text") or "").splitlines():
                if "NO-DRAWING NOT CONFIRMED" in line:
                    why = line.strip()
            log("INFRASTRUCTURE: %s" % why)
            manifest.update(status="infra_error", error="infrastructure: " + str(why)[:400],
                            rc=res["rc"], match_count=0, categories={},
                            elapsed_sec=round(time.time() - t_start, 2))
            if problem or res["rc"] == 8:
                manifest["setup_failure"] = True     # the next playback would fail the same way
            _write_json(os.path.join(sess_dir, "manifest.json"), manifest)
            if res.get("fetched"):
                shutil.rmtree(res["fetched"], ignore_errors=True)
            return manifest
        run = inspect_run(res.get("fetched"), res["rc"], frames)
        manifest.update(rc=run["rc"], markers=run["markers"], recorder=run["recorder"],
                        recorder_text=run["recorder_text"], yield_rc=run["yield_rc"],
                        failed_reads=run["failed_reads"], abnormal=run["abnormal"],
                        abnormal_detail=run["abnormal_detail"])
        log("run: abnormal=%s %s recorder=%s %s" % (run["abnormal"], run["abnormal_detail"],
                                                    run["recorder"], run["recorder_text"]))

        args.update(pre, manifest=manifest, run=run, fetched=res.get("fetched"), slot=slot, sess_dir=sess_dir,
                    krec_name=krec_name, source_info=source_info, keep_krec=bool(keep_krec), t_start=t_start,
                    timeout_s=timeout_s)
        try:
            manifest = _phase("finish", dict(args, manifest=dict(manifest)), isolate)
        except Exception as e:  # noqa: BLE001
            if is_enospc(e):
                raise
            # the playback is done and its output is here: one more try before it is thrown away
            log("finish step failed (%s); trying once more" % (getattr(e, "text", None) or e))
            manifest = _phase("finish", dict(args, manifest=dict(manifest)), isolate)
        if res.get("fetched"):
            shutil.rmtree(res["fetched"], ignore_errors=True)
        return manifest
    except Exception as e:  # noqa: BLE001
        import traceback
        full = is_enospc(e)
        died = isinstance(e, PhaseDied)
        text = e.text if isinstance(e, PhaseError) else "%s: %s" % (type(e).__name__, e)
        manifest.update(status="infra_error" if full or died else "error",
                        error=("infrastructure: disk full: " if full else "infrastructure: " if died else "") + text,
                        elapsed_sec=round(time.time() - t_start, 2), match_count=0, categories={})
        try:
            if died:
                log("INFRASTRUCTURE: %s" % e)
            log("EXCEPTION " + (getattr(e, "trace", "") or traceback.format_exc()))
            _write_json(os.path.join(sess_dir, "manifest.json"), manifest)
        except OSError:
            pass
        if full or died:
            return manifest
        try:
            kj = {"session": {"name": session_id, "completion": "error", "error": manifest["error"],
                              "converted_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "cf": manifest.get("cf"), "players": {}, "cheats_mode": "file"},
                  "matches": []}
            _write_json(os.path.join(sess_dir, "krec.json"), kj)
        except OSError:
            pass
        return manifest
    finally:
        shutil.rmtree(work, ignore_errors=True)
        log.close()


# --------------------------------------------------------------------------
# Counter factor check
# --------------------------------------------------------------------------
# A wrong counter factor desyncs the game from the recording. The matches then still end on a
# results screen (end reason 1), but their length is thousands of frames off the krec's own
# estimate. Evidence is only a match that ended normally and could be length-checked (no player
# drop, aligned). The rule fires on
#   - at least 2 such matches, at least 2 of them 1000+ frames off, and at least 75% of them; or
#   - exactly 1 such match that is 1000+ frames off and shows any sign of a desync.
# Measured on the 380 completed sessions of the first batch (played at the counter factor the mupen
# archive had settled on): see the report in the commit message of the change that added the second
# clause; the first clause alone fires for 3 (0.8%), all with every match length_mismatch +
# desync_heuristic at -4k..-13k frames. A session whose first pass errors twice is also tried once
# at the other counter factor (run_batch.process).
CF_RULE_MIN_MATCHES = 2        # matches that ended normally and could be length-checked
CF_RULE_MIN_BAD = 2
CF_RULE_FRACTION = 0.75
CF_RULE_LENGTH_DIFF = 1000     # frames; good matches: median 31, 95th percentile 395, 99th 690
# Too few matches. A wrong counter factor often desyncs so early that later matches, or all of them,
# are never recorded, so the rules above have little or nothing to look at. coverage.measure finds the
# gameplay on the tape (two or more ports changing their input) that no recorded match covers; fire when
# it is CF_RULE_UNPLAYED_S seconds or more and CF_RULE_UNPLAYED_FRACTION of the session's gameplay.
# Evidence (first batch, 390 completed sessions): of the 87 without a match, 58 have one player and the
# 29 others at most 33 s of such gameplay, so none fires; of the 303 with matches 4 fire, 3 of which the
# rules above or the wrong-CF history already had, one new. On three known wrong-CF playbacks with
# missing matches it saw 225 of 225 s, 147 of 147 s and 157 of 278 s; at the right CF all 0.
CF_RULE_UNPLAYED_S = 60
CF_RULE_UNPLAYED_FRACTION = 0.25
OTHER_CF = {1: 2, 2: 1}
PENDING = "cf_retry_pending.json"


def wrong_cf_suspect(matches):
    """(suspect, detail) from a session's krec.json match entries."""
    ev = [m for m in matches if m["category"] in ("good", "doubtful") and m.get("end_reason") == 1
          and "player_drop" not in (m.get("reasons") or ()) and "go_not_aligned" not in (m.get("reasons") or ())]
    bad = [m for m in ev if abs(m.get("length_diff") or 0) >= CF_RULE_LENGTH_DIFF and not m.get("length_recheck")]
    detail = "%d of %d length-checked matches are %d+ frames off the krec's length" % (
        len(bad), len(ev), CF_RULE_LENGTH_DIFF)
    suspect = (len(ev) >= CF_RULE_MIN_MATCHES and len(bad) >= CF_RULE_MIN_BAD
               and len(bad) / len(ev) >= CF_RULE_FRACTION)
    if len(ev) == 1 and bad and ("desync_heuristic" in (bad[0].get("reasons") or ())
                                 or "desync_possible" in (bad[0].get("flags") or ())):
        suspect = True
        detail = "the only length-checked match is %d frames off the krec's length and shows signs of a desync" % (
            abs(bad[0]["length_diff"]))
    return suspect, detail


def unplayed_suspect(unplayed):
    """(suspect, detail) from coverage.measure's result: matches that never showed up."""
    u = unplayed or {}
    got, total = u.get("uncovered_s", 0), u.get("gameplay_s", 0)
    return (got >= CF_RULE_UNPLAYED_S and got >= CF_RULE_UNPLAYED_FRACTION * total,
            "%ds of the tape's %ds of gameplay are outside every recorded match" % (got, total))


def cf_assess(matches, *, status="completed", settled=False, retry=True, cf=None, unplayed=None):
    """The session's counter-factor check: {"state": "checked"|"not_checkable"|"replay", "why": ...,
    "suspect": bool}. "replay" means the rule fired; the caller changes it to "replayed" once done."""
    if settled:
        return {"state": "not_checkable", "why": "the mupen archive settled the counter factor", "suspect": False}
    if status != "completed":
        return {"state": "not_checkable", "why": "the first pass did not complete", "suspect": False}
    suspect, detail = wrong_cf_suspect(matches)
    if not suspect:
        missing, why = unplayed_suspect(unplayed)
        if missing:
            suspect, detail = True, why
    if not matches and not suspect:
        return {"state": "not_checkable", "why": "no matches recorded", "suspect": False}
    if suspect:
        if not retry:
            return {"state": "not_checkable", "why": "looks wrong (%s) but the retry is off" % detail, "suspect": False}
        if OTHER_CF.get(cf) is None:
            return {"state": "not_checkable", "why": "looks wrong (%s) but cf%s has no alternative" % (detail, cf),
                    "suspect": False}
        return {"state": "replay", "why": detail, "suspect": True}
    ev = [m for m in matches if m["category"] in ("good", "doubtful") and m.get("end_reason") == 1
          and "player_drop" not in (m.get("reasons") or ()) and "go_not_aligned" not in (m.get("reasons") or ())]
    if not ev:
        return {"state": "not_checkable", "why": "none of the %d matches ended normally and could be length-checked"
                % len(matches), "suspect": False}
    return {"state": "checked", "why": "%s; rule not met" % detail, "suspect": False}


def _summary(matches):
    return [{k: m.get(k) for k in ("match", "category", "reasons", "flags", "length_diff", "frames", "end_reason")}
            for m in matches]


def outcome_of(matches, status):
    cats = {}
    for m in matches:
        cats[m["category"]] = cats.get(m["category"], 0) + 1
    return {"status": status, "good": cats.get("good", 0), "doubtful": cats.get("doubtful", 0),
            "clean": sum(m["category"] == "good" and "desync_possible" not in (m.get("flags") or ()) for m in matches),
            "matches": len(matches), "categories": cats, "per_match": _summary(matches)}


def better(a, b):
    """True when outcome b replaces a: it completed and has strictly more good matches, not
    counting those with a sign of a desync. Fewer doubtful
    matches, no matches, or only skipped ones are never enough (the first pass's files would be lost);
    the one exception is a first pass that recorded no match at all, which any completed pass with matches replaces."""
    if b["status"] != "completed":
        return False
    if not a.get("matches", a["good"] + a["doubtful"]) and b.get("matches", b["good"] + b["doubtful"]):
        return True                        # the earlier pass recorded nothing: nothing to lose
    return b.get("clean", b["good"]) > a.get("clean", a["good"])


def fetch_krec(source, dest_dir, log=None):
    """Local path of a krec described by source: {"path"} (used in place) or {"host", "user", "path"}
    (rsync'd into dest_dir). -> (path, is_copy)."""
    if not source.get("host"):
        return source["path"], False
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, os.path.basename(source["path"]))
    r = subprocess.run(["rsync", "-a", "-e", "ssh " + " ".join(SSH_OPTS),
                        "%s:%s" % (remote_dest(source["host"], source.get("user", REMOTE_USER)), source["path"]), dest],
                       capture_output=True, text=True, timeout=900)
    if r.returncode:
        raise FetchError("krec fetch failed: " + (r.stderr or r.stdout).strip()[-300:])
    return dest, True


class FetchError(Exception):
    pass


def _previous_pass(sess_dir):
    """(manifest, matches) of the pass whose files the session folder holds, or None."""
    try:
        with open(os.path.join(sess_dir, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        with open(os.path.join(sess_dir, "krec.json"), encoding="utf-8") as f:
            matches = json.load(f).get("matches", [])
        return man, matches
    except (OSError, ValueError, AttributeError):
        return None


def _swap_in(stage_sess, sess_dir):
    """Replace the session's result files with the staged second pass."""
    for fn in os.listdir(sess_dir):
        if fn.startswith(KEEP_PREFIXES) or fn in ("run.log", PENDING):
            continue
        p = os.path.join(sess_dir, fn)
        shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    for fn in os.listdir(stage_sess):
        if fn != "run.log":
            shutil.move(os.path.join(stage_sess, fn), os.path.join(sess_dir, fn))


def _patch_json(path, fn):
    with open(path, encoding="utf-8") as f:
        obj = json.load(f)
    fn(obj)
    _write_json(path, obj)


def _record_check(sess_dir, man, check, info=None):
    """Put the counter-factor check (and the retry, if any) into manifest, sidecar and krec.json."""
    man["cf_check"] = check
    if info is not None:
        man["cf_retry"] = info
    _write_json(os.path.join(sess_dir, "manifest.json"), man)

    def put(o):
        o["cf_check"] = check
        if info is not None:
            o["cf_retry"] = info

    p = os.path.join(sess_dir, "sidecar.json")
    if os.path.exists(p):
        _patch_json(p, put)
    p = os.path.join(sess_dir, "krec.json")
    if os.path.exists(p):
        _patch_json(p, lambda o: put(o["session"]))


def run_krec(session_id, slot, out_dir, timeout_s=None, *, draw=None, launcher=None, src_dir=DEFAULT_SRC_DIR,
             krec_path=None, cf_table=None, attempt=1, klass=DEFAULT_CLASS, source=None, keep_krec=True,
             keep_tape=False, cf_retry=False, cf_first="hint", cf_force=None, cf_force_note=None,
             should_stop=None, isolate=False):
    """See the module docstring. timeout_s=None uses timeout_for_frames(tape frames).

    draw: whether the emulator draws (None: the configured default); ignored with a launcher.

    source: {"path"} or {"host", "user", "path"[, "sha256", "file", "cut"]}; a remote krec is fetched
    into a work folder of the session and deleted when done, and the sha256 (when given) is checked.
    keep_krec: copy the krec into the session folder (otherwise krec.json and sidecar.json
    carry its source path and sha256). keep_tape: copy the tape there too (never done by default).
    cf_retry: when the finished session looks like it was played at the wrong counter factor
    (wrong_cf_suspect) and the counter factor was not settled by the mupen archive, play it once
    at the other one (1 <-> 2) and keep the second pass only if it has strictly more good matches;
    both outcomes (with every match's summary) go to sidecar.json. A second pass that fails for an
    infrastructure reason, or a stop request between the passes, returns infra_error with the first
    pass's files left in place and a cf_retry_pending.json: the next run_krec of the session resumes
    at the second pass. cf_force plays the session at that counter factor only (the batch's third
    attempt after two errors) and, when the session folder holds the errored pass at the other
    counter factor, plays beside it and replaces it only with strictly more good matches. cf_first: "hint" (the nick/chat hint, else the ROM's
    default: 2 for J, 1 for the others) or "two" (that default unless the mupen archive says otherwise). should_stop(): checked before each playback and between the passes."""
    t0 = time.time()
    sess_dir = os.path.join(out_dir, session_id)
    os.makedirs(sess_dir, exist_ok=True)
    for fn in os.listdir(sess_dir):
        if fn.startswith(("work-", "fetch-")):
            shutil.rmtree(os.path.join(sess_dir, fn), ignore_errors=True)
    launcher = launcher or SlotLauncher(klass=klass, draw=DEFAULT_DRAW if draw is None else draw)
    krec_name = (source or {}).get("file")
    source_info = {k: v for k, v in (source or {}).items() if k in ("host", "user", "path")}
    src_work = None
    try:
        if source:
            try:
                src_work = tempfile.mkdtemp(prefix="work-src-", dir=sess_dir)
                krec_path, _copy = fetch_krec(source, src_work)
                want = source.get("sha256")
                if want and sha256_file(krec_path) != want:
                    raise FetchError("krec sha256 differs from the session list (%s)" % krec_path)
            except (FetchError, subprocess.TimeoutExpired, OSError) as e:
                man = {"session": session_id, "slot": slot, "attempt": attempt, "status": "infra_error",
                       "error": "infrastructure: %s" % e, "match_count": 0, "categories": {},
                       "converter_version": CONVERTER_VERSION, "elapsed_sec": round(time.time() - t0, 2)}
                _write_json(os.path.join(sess_dir, "manifest.json"), man)
                return man
        else:
            krec_path = krec_path or find_krec(session_id, src_dir)
        krec_name = krec_name or os.path.basename(krec_path)
        raw_sha = sha256_file(krec_path)
        common = dict(launcher=launcher, krec_path=krec_path, krec_name=krec_name, source_info=source_info,
                      cf_table=cf_table, attempt=attempt, klass=klass, keep_krec=keep_krec, keep_tape=keep_tape,
                      cf_first=cf_first, cut=bool((source or {}).get("cut")), isolate=isolate,
                      should_stop=should_stop)
        settled = bool((cf_table or {}).get(session_id))
        pending = None
        try:
            with open(os.path.join(sess_dir, PENDING), encoding="utf-8") as f:
                pending = json.load(f)
            if pending.get("krec_sha256") != raw_sha or not os.path.exists(os.path.join(sess_dir, "krec.json")):
                pending = None
        except (OSError, ValueError):
            pending = None
        if pending:
            man = dict(pending["first_manifest"])
            man.pop("yield_rc", None)      # a yield asked for during the first pass is over; it must not stop the batch again
            check = pending["check"]
        forced = False
        if not pending and cf_force is not None:
            prev = _previous_pass(sess_dir)
            if prev and prev[0].get("status") == "error" and OTHER_CF.get(prev[0].get("cf")) == cf_force:
                # the session folder holds an errored pass at the other counter factor: play this one
                # beside it and swap only when it has strictly more good matches
                forced = True
                man = prev[0]
                check = {"state": "replay", "why": cf_force_note or "forced cf%d" % cf_force}
            else:
                man = _run_once(session_id, slot, out_dir, timeout_s, cf_force=cf_force,
                                cf_source_note=cf_force_note, **common)
                if man.get("status") == "completed":
                    _record_check(sess_dir, man, {"state": "replayed", "kept_cf": cf_force,
                                                  "why": cf_force_note or "forced cf%d" % cf_force})
                return man
        elif not pending:
            man = _run_once(session_id, slot, out_dir, timeout_s, cf_force=cf_force,
                            cf_source_note=cf_force_note, **common)
            check = None
        if man.get("status") == "infra_error":
            return man
        if check is None:
            matches = []
            if man.get("status") == "completed":
                with open(os.path.join(sess_dir, "krec.json"), encoding="utf-8") as f:
                    matches = json.load(f)["matches"]
            check = cf_assess(matches, status=man.get("status"), settled=settled, retry=cf_retry, cf=man.get("cf"),
                              unplayed=man.get("unplayed"))
            first_matches = matches
            if man.get("status") != "completed":
                man["cf_check"] = check
                return man
            if check["state"] != "replay":
                _record_check(sess_dir, man, check)
                return man
        else:
            with open(os.path.join(sess_dir, "krec.json"), encoding="utf-8") as f:
                first_matches = json.load(f)["matches"]
        alt = OTHER_CF[man["cf"]]
        first = outcome_of(first_matches, man["status"])
        first_cf, first_src = man["cf"], man.get("cf_source")
        detail = check["why"]

        def pend(why):
            """Leave the first pass in place and ask for a resume at the second."""
            _write_json(os.path.join(sess_dir, PENDING), {
                "krec_sha256": raw_sha, "first_manifest": man, "check": check, "alt": alt, "reason": detail})
            out = dict(man, status="infra_error", error="infrastructure: " + why, cf_check=dict(check, pending=True))
            _write_json(os.path.join(sess_dir, "manifest.json"), out)
            return out
        if not forced:
            if should_stop and should_stop():
                return pend("stop requested between the cf%d pass and the cf%d pass" % (first_cf, alt))
            if not pending and man.get("yield_rc") == 10:
                return pend("the cf%d pass ended on a yield request (rc 10)" % first_cf)
        stage = tempfile.mkdtemp(prefix="work-cfalt-", dir=sess_dir)
        note = cf_force_note if forced else "retry at cf%d: the cf%d pass looked wrong (%s)" % (alt, first_cf, detail)
        man2 = _run_once(session_id, slot, stage, timeout_s, cf_force=alt, cf_source_note=note,
                         **dict(common, attempt=attempt))
        if man2.get("status") == "infra_error":
            if forced:
                return man2
            return pend("second pass at cf%d: %s" % (alt, man2.get("error")))
        second_matches = []
        try:
            with open(os.path.join(stage, session_id, "krec.json"), encoding="utf-8") as f:
                second_matches = json.load(f).get("matches", [])
        except (OSError, ValueError):
            pass
        second = outcome_of(second_matches, man2.get("status"))
        info = {"reason": detail, "first": dict(first, cf=first_cf, cf_source=first_src),
                "second": dict(second, cf=alt), "kept_cf": first_cf}
        take = better(first, second)
        if take:
            info["kept_cf"] = alt
            with open(os.path.join(sess_dir, "run.log"), "a", encoding="utf-8") as f:
                f.write("--- second pass at cf%d (kept) ---\n" % alt)
                try:
                    f.write(open(os.path.join(stage, session_id, "run.log"), encoding="utf-8").read())
                except OSError:
                    pass
            try:
                os.remove(os.path.join(sess_dir, PENDING))     # before the swap: a kill in between redoes the session
            except OSError:
                pass
            _swap_in(os.path.join(stage, session_id), sess_dir)
            man = man2
        else:
            with open(os.path.join(sess_dir, "run.log"), "a", encoding="utf-8") as f:
                f.write("--- second pass at cf%d not better (%d good vs %d); kept cf%d ---\n" % (
                    alt, second["good"], first["good"], first_cf))
        shutil.rmtree(stage, ignore_errors=True)
        try:
            os.remove(os.path.join(sess_dir, PENDING))
        except OSError:
            pass
        _record_check(sess_dir, man, {"state": "replayed", "why": detail, "kept_cf": info["kept_cf"]}, info)
        return man
    except Exception as e:  # noqa: BLE001
        if not is_enospc(e):
            raise
        man = {"session": session_id, "slot": slot, "attempt": attempt, "status": "infra_error",
               "error": "infrastructure: disk full: %s" % e, "match_count": 0, "categories": {},
               "converter_version": CONVERTER_VERSION, "elapsed_sec": round(time.time() - t0, 2)}
        try:
            _write_json(os.path.join(sess_dir, "manifest.json"), man)
        except OSError:
            pass
        return man
    finally:
        if src_work:
            shutil.rmtree(src_work, ignore_errors=True)
        for fn in os.listdir(sess_dir):
            if fn.startswith("work-cfalt-"):
                shutil.rmtree(os.path.join(sess_dir, fn), ignore_errors=True)


def stale_dlls(host, user, tools_root):
    """Warnings for DLLs under tools_root (on host, or here) that are missing or built from other
    sources than the ones now there."""
    out = []
    for folder, dll, sources in DLLS:
        d = "%s/%s" % (tools_root, folder)
        script = ('cd "%s" && [ -f build/%s ] && [ "$(cat %s | sha256sum)" = "$(cat build/%s.sources 2>/dev/null)" ]'
                  ' || echo stale' % (d, dll, sources, dll))
        r = shell(host, user, [script], 120)
        if r.returncode or r.stdout.strip():
            out.append("%s%s/build/%s is missing or older than its sources; rebuild it: make -C %s dll" % (
                host + ":" if host else "", d, dll, d))
    return out


def dll_problems(host=HOST, user=REMOTE_USER, remote_root=REMOTE_ROOT):
    """stale_dlls() for the DLLs a playback would use."""
    return stale_dlls(host, user, "%s/src" % remote_root if host else REPO)


def warn_stale_dlls(host, user, tools_root):
    for w in stale_dlls(host, user, tools_root):
        print("WARNING: " + w, file=sys.stderr)


def sync_tools(host=HOST, user=REMOTE_USER, remote_root=REMOTE_ROOT):
    """Copy pj64kve, rmgr-resim and pj64k-archive to the other machine's source tree (build dirs kept).
    Nothing is copied when playing on this machine (host empty). Either way, warns about stale DLLs."""
    if not host:
        warn_stale_dlls("", user, REPO)
        return
    r = shell(host, user, ["mkdir", "-p", "%s/src" % remote_root], 120)
    if r.returncode:
        raise RuntimeError("mkdir on %s failed: %s" % (host, r.stderr or r.stdout))
    for sub in ("pj64kve", "rmgr-resim", "pj64k-archive"):
        r = subprocess.run(["rsync", "-a", "--exclude", "__pycache__", "--exclude", "build/",
                            "-e", "ssh " + " ".join(SSH_OPTS),
                            os.path.join(REPO, sub) + "/",
                            "%s:%s/src/%s/" % (remote_dest(host, user), remote_root, sub)],
                           capture_output=True, text=True, timeout=600)
        if r.returncode:
            raise RuntimeError("rsync %s failed: %s" % (sub, r.stderr or r.stdout))
    warn_stale_dlls(host, user, "%s/src" % remote_root)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--phase"]:
        return _phase_main(*argv[1:4])
    ap = argparse.ArgumentParser(description="Convert one Project64k (PJ64k) krec to .rmgr replay files. "
                                             "Project64k krecs only, not RMG-K krecs.")
    ap.add_argument("krec", help="a .krec file, or a session id (<id>.krec under --src-dir)")
    ap.add_argument("--slot", type=int, default=1)
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeout", type=float, default=None, help="playback limit in seconds (default: from the length)")
    ap.add_argument("--src-dir", default=DEFAULT_SRC_DIR, help="where a session id is looked up")
    ap.add_argument("--cf", type=int, choices=range(1, 7),
                    help="play at this counter factor (default: nick/chat hint, else 2 for J and 1 for the others)")
    ap.add_argument("--cf-from", default=DEFAULT_CF_STATE, help="JSON-lines table of known counter factors")
    ap.add_argument("--class", dest="klass", default=DEFAULT_CLASS, help="job class for the lease tool")
    ap.add_argument("--sync", action="store_true",
                    help="with [runner] host: copy the tools there first; warns about stale DLLs")
    ap.add_argument("--draw", action=argparse.BooleanOptionalAction, default=None,
                    help="let the emulator draw (watching, debugging); default: [runner] draw, else no")
    ap.add_argument("--list", help="sessions.json: take the krec's source from its entry")
    ap.add_argument("--no-keep-krec", action="store_true", help="do not copy the krec into the output")
    ap.add_argument("--keep-tape", action="store_true", help="copy the tape into the output")
    ap.add_argument("--cf-first", choices=("hint", "two"), default="hint",
                    help="first counter factor: the nick/chat hint (default), or with 'two' the ROM's default "
                         "(2 for J, 1 for the others) whatever the hint says")
    ap.add_argument("--cf-retry", action="store_true", help="replay once at the other counter factor when it looks wrong")
    a = ap.parse_args(argv)
    print("config: %s" % localconfig.describe(), file=sys.stderr)
    source, session = None, a.krec
    if a.list:
        import run_batch
        source = run_batch.load_entries(a.list)[1].get(a.krec)
    elif a.krec.lower().endswith(".krec"):
        import sessionlist
        try:
            with open(a.krec, "rb") as f:
                entry, why = sessionlist.describe(f.read(), os.path.basename(a.krec), tuple(roms.PROFILES))
        except OSError as e:
            entry, why = None, str(e)
        if entry is None:
            print("run_krec: %s: %s" % (a.krec, why), file=sys.stderr)
            return 2
        session = entry["id"]
        source = {"path": os.path.abspath(a.krec), "sha256": entry["sha256"], "file": entry["file"]}
        if entry.get("cut"):
            source["cut"] = entry["cut"]
    if a.sync:
        sync_tools()
    m = run_krec(session, a.slot, a.out, a.timeout, src_dir=a.src_dir,
                 cf_table=load_cf_table(a.cf_from), klass=a.klass, source=source,
                 keep_krec=not a.no_keep_krec, keep_tape=a.keep_tape, cf_retry=a.cf_retry,
                 cf_first=a.cf_first, draw=a.draw, cf_force=a.cf, cf_force_note="--cf %d" % a.cf if a.cf else None)
    print(json.dumps(m, indent=1, ensure_ascii=False))
    return 0 if m["status"] == "completed" else 2


if __name__ == "__main__":
    sys.exit(main())

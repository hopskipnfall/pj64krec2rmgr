#!/usr/bin/env python3
"""Resumable batch driver for the PJ64KVE converter (Project64k krecs only, not RMG-K krecs).

  run_batch.py --sessions JSON --out DIR --slots N [--retry-errors]

Up to N workers each play one krec at a time (worker K uses slot dir <root>/slots/slotK), on this
machine or on the configured host; see run_krec.py and localconfig.py.

DIR gets state.jsonl (one line per finished session; a restart skips sessions already there,
real errors too unless --retry-errors; infra_error sessions are always retried), manifest.csv and
NAMES.tsv (rebuilt after every session), pj64kve-archive.log, .batch.lock (one batch per DIR),
and one folder per session (see run_krec.py).

Optional, for a shared machine: with a [board] command configured, one claim (cores = workers now
running a krec x 3, progress = state.jsonl) is renewed every 30 minutes (backing off on failure,
re-claimed if it vanished) and freed at the end, and between krecs each worker checks for a release
request (the board is paused). A job that reports a yield request (rc 10 in yield_rc) stops the
batch from starting new krecs (running ones finish).
A playback "error" is retried once straight away. An "infra_error" (slot busy or not set up, ssh
or rsync failure, the lease tool refusing the job) is retried after a backoff, never counted as done.
"""
import argparse
import csv
import fcntl
import datetime
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import shutil
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "..", "pj64k-archive"))
import localconfig  # noqa: E402
import rmgr  # noqa: E402
import run_krec as rk  # noqa: E402

BOARD_BIN = localconfig.get_path("board", "command")          # "" = no board
CORES_PER_WORKER = 3
PRIORITY_OWNER = localconfig.get("board", "priority_owner")
SETUP_FAILURE_LIMIT = 3       # playbacks in a row that could not be set up (rc 8) stop the batch
PRIORITY_WORKERS = int(localconfig.get("board", "priority_workers", "3"))   # cap while that owner is active
HOST_DESC = rk.HOST or "this machine"
DISK_REMIND_S = 1800
MAX_WORKER_RESTARTS = 5
CLAIM_TTL_S = 3600
RENEW_EVERY_S = 1800


class Board:
    """The claims board CLI (and the lease tool's status), both optional (stubbed in tests)."""

    def __init__(self, agent=rk.BOARD_AGENT, host=rk.HOST or socket.gethostname(), board_bin=BOARD_BIN,
                 lease_bin=None, priority_owner=PRIORITY_OWNER):
        words = shlex.split(rk.LEASE_COMMAND)
        self.agent, self.host, self.board_bin = agent, host, board_bin
        self.lease_bin = lease_bin or (os.path.expanduser(words[0]) if words else None)
        self.priority_owner = priority_owner
        self.env = dict(os.environ, BOARD_AGENT=agent)

    def _run(self, cmd):
        return subprocess.run(cmd, capture_output=True, text=True, env=self.env, timeout=120)

    def status(self):
        r = self._run([self.board_bin, "status"])
        if r.returncode:
            raise RuntimeError("board status: " + (r.stderr or r.stdout))
        return json.loads(r.stdout)

    def priority_active(self):
        """The priority owner holds an active board claim, or a lease of that class, on the host."""
        if not self.priority_owner:
            return False
        now = time.time()
        claims = (self.status().get("claims") or {}).get(self.host) or {}
        if any(c.get("owner") == self.priority_owner and c.get("expires", 0) > now for c in claims.values()):
            return True
        if not self.lease_bin:
            return False
        r = self._run([self.lease_bin, "status", "--json", "--host", self.host])
        if r.returncode == 0:
            leases = (json.loads(r.stdout).get("leases") or {})
            if isinstance(leases, dict):
                leases = leases.values()
            return any(l.get("class") == self.priority_owner for l in leases)
        raise RuntimeError("lease status: " + (r.stderr or r.stdout))

    def claim_alive(self, claim_id):
        claims = (self.status().get("claims") or {}).get(self.host) or {}
        c = claims.get(claim_id)
        return bool(c) and c.get("expires", 0) > time.time()

    def release_requested(self):
        return bool((self.status().get("paused") or {}).get(self.host))

    def claim(self, description, cores, progress, ttl=CLAIM_TTL_S):
        r = self._run([self.board_bin, "claim", description, "--host", self.host, "--cores", str(cores),
                       "--ttl", str(ttl), "--progress", progress])
        if r.returncode:
            raise RuntimeError("board claim: " + (r.stderr or r.stdout))
        return r.stdout.strip().splitlines()[-1].strip()

    def renew(self, claim_id, ttl=CLAIM_TTL_S):
        r = self._run([self.board_bin, "renew", claim_id, "--ttl", str(ttl)])
        if r.returncode:
            raise RuntimeError("board renew: " + (r.stderr or r.stdout))

    def free(self, claim_id):
        self._run([self.board_bin, "free", claim_id])

    def post_status(self, text, ttl=7200):
        self._run([self.board_bin, "send", "status", text, "--to", "all", "--ttl", str(ttl)])


def load_state(path):
    last = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("session"):
                    last[r["session"]] = r
    return last


def load_entries(path):
    """-> (ids in the list's order, {id: source dict}). The file is a JSON list of ids, one id per
    line, or sessions.json ({"sessions": [{"id", "source": {...}, "sha256", "file", ...}]}, see
    sessionlist.py), whose entries carry where the krec is."""
    txt = open(path, encoding="utf-8").read().strip()
    if txt.startswith("{"):
        sessions = json.loads(txt)["sessions"]
        return ([e["id"] for e in sessions],
                {e["id"]: dict(e["source"], sha256=e.get("sha256"), file=e.get("file"),
                               **({"cut": e["cut"]} if e.get("cut") else {})) for e in sessions})
    if txt.startswith("["):
        return [str(x) for x in json.loads(txt)], {}
    return [x.strip() for x in txt.splitlines() if x.strip()], {}


def load_sessions(path):
    return load_entries(path)[0]


# ---- manifest.csv / NAMES.tsv -------------------------------------------------------------

CSV_COLS = ["session", "match", "file", "category", "reasons", "unverified", "player_type",
            "heuristic_verdict", "end_reason", "stage", "characters", "frames", "expected_frames",
            "length_diff", "go_basis", "heuristic_signals", "flags", "cheat_mismatch", "cf", "cf_source", "completion",
            "cf_check", "cf_check_why", "cf_kept", "source_file", "rom"]


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def cheat_mismatch(sidecar_path, limit=0.01):
    """Cheats (not one-shot) that did not hold on more than `limit` of the recorded frames, as
    "ADDR:not_held/frames;..." ; empty when all hold or there is no check."""
    try:
        cc = _load_json(sidecar_path).get("cheat_check") or []
    except (OSError, ValueError):
        return ""
    bad = []
    for c in cc:
        if c.get("one_shot"):
            continue
        n = c.get("held", 0) + c.get("not_held", 0)
        if n and c.get("not_held", 0) > limit * n:
            bad.append("%s:%d/%d" % (c["address"], c["not_held"], n))
    return ";".join(bad)


def write_manifest_csv(out_root):
    rows = []
    for entry in sorted(os.listdir(out_root)):
        p = os.path.join(out_root, entry, "krec.json")
        if not os.path.isfile(p):
            continue
        try:
            kj = _load_json(p)
        except ValueError:
            continue
        s = kj["session"]
        chk = s.get("cf_check") or {}
        base = {"rom": s.get("rom") or "", "cheat_mismatch": cheat_mismatch(os.path.join(out_root, entry, "sidecar.json")),
                "cf": s.get("cf"), "cf_source": s.get("cf_source") or "", "completion": s.get("completion"),
                "cf_check": chk.get("state") or "", "cf_check_why": chk.get("why") or "",
                "cf_kept": chk.get("kept_cf") or "",
                "source_file": s.get("file") or (s.get("source") or {}).get("file") or ""}
        if s.get("no_matches"):
            rows.append(dict(base, session=s["name"], match="", file="", category="no_matches",
                             reasons="no_matches"))
        for m in kj["matches"]:
            rows.append(dict(
                base, session=s["name"], match=m["match"], file=m["file"] or "",
                category=m["category"], reasons=",".join(m.get("reasons") or ()),
                unverified="yes" if m.get("unverified") else "",
                player_type=m.get("player_type") or "",
                heuristic_verdict=m.get("heuristic_verdict") or "",
                end_reason="" if m.get("end_reason") is None else m["end_reason"],
                stage="" if m.get("stage") is None else m["stage"],
                characters=json.dumps(m["characters"]) if m.get("characters") is not None else "",
                frames="" if m.get("frames") is None else m["frames"],
                expected_frames="" if m.get("expected_frames") is None else m["expected_frames"],
                length_diff="" if m.get("length_diff") is None else m["length_diff"],
                go_basis=m.get("go_basis") or "",
                heuristic_signals=",".join(m.get("heuristic_signals") or ()),
                flags=",".join(m.get("flags") or ())))
    path = os.path.join(out_root, "manifest.csv")
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)
    return len(rows)


def port_summary(match_table):
    """Per port over the session: characters played (x count), total falls and KOs, matches with input.
    match_table: sidecar names.matches. -> {port: text}"""
    acc = {}
    for m in match_table:
        for p in m.get("ports") or []:
            a = acc.setdefault(p["port"], {"chars": {}, "falls": 0, "kos": 0, "n": 0, "input": 0})
            a["n"] += 1
            c = p.get("character")
            name = rmgr.VANILLA_CHARACTERS.get(c, "char%s" % c) if c is not None else "?"
            a["chars"][name] = a["chars"].get(name, 0) + 1
            a["falls"] += p.get("falls") or 0
            a["kos"] += p.get("kos") or 0
            a["input"] += 1 if p.get("non_neutral_input") else 0
    out = {}
    for port, a in sorted(acc.items()):
        chars = ", ".join("%s x%d" % kv for kv in sorted(a["chars"].items(), key=lambda kv: -kv[1]))
        out[port] = "%s; %d matches, falls %d, KOs %d" % (chars, a["n"], a["falls"], a["kos"])
    return out


def write_names_tsv(out_root):
    """Sessions with an unknown or inferred port: what was seen, for the manual attribution."""
    rows = []
    for entry in sorted(os.listdir(out_root)):
        p = os.path.join(out_root, entry, "sidecar.json")
        if not os.path.isfile(p):
            continue
        try:
            sc = _load_json(p)
        except ValueError:
            continue
        nm = sc.get("names") or {}
        if not nm.get("needs_attention"):
            continue
        ports = nm.get("ports") or []
        kj = {}
        try:
            kj = _load_json(os.path.join(out_root, entry, "krec.json"))["session"]
        except (OSError, ValueError, KeyError):
            pass
        cells = ["%s [%s]" % (pt["name"], pt["basis"]) if pt["name"] else "[%s]" % pt["basis"] for pt in ports]
        cells += [""] * (4 - len(cells))
        summ = port_summary(nm.get("matches") or [])
        summary = " | ".join("P%d: %s" % (k, v) for k, v in summ.items())
        seen = ["%s:%s x%d" % (n["kind"], n["nick"], n["count"]) for n in nm.get("nicks_seen") or []]
        rows.append([entry, (kj.get("date") or "")[:10], str(len(ports)), *cells, summary,
                     "; ".join(seen)[:600], "; ".join(nm.get("notes") or [])])
    path = os.path.join(out_root, "NAMES.tsv")
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t")
        w.writerow(["session", "date", "players", "port1", "port2", "port3", "port4", "port_summary",
                    "nicks_seen", "notes"])
        w.writerows(rows)
    os.replace(tmp, path)
    return len(rows)


# ---- state file ---------------------------------------------------------------------------

def repair_state(path):
    """A crash can leave a torn last line: make sure the file ends with a newline before appending."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    with open(path, "rb+") as f:
        f.seek(-1, os.SEEK_END)
        if f.read(1) != b"\n":
            f.write(b"\n")
            f.flush()
            os.fsync(f.fileno())
            return True
    return False


def sweep_work_dirs(out_root):
    """work-* / fetch-* temp dirs of a crashed run must never stay in the archive."""
    n = 0
    for entry in os.listdir(out_root):
        d = os.path.join(out_root, entry)
        if not os.path.isdir(d):
            continue
        for sub in os.listdir(d):
            if sub.startswith(("work-", "fetch-")) and os.path.isdir(os.path.join(d, sub)):
                shutil.rmtree(os.path.join(d, sub), ignore_errors=True)
                n += 1
    return n


def _ancestors(proc_dir, pid):
    """Pids of pid's parents, grandparents, ... (from <proc_dir>/<pid>/stat)."""
    out, seen = set(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            with open(os.path.join(proc_dir, str(pid), "stat"), encoding="utf-8", errors="replace") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
        if pid > 1:
            out.add(pid)
    return out


def host_reachable(host=rk.HOST, user=rk.REMOTE_USER):
    """True when ssh to the other machine works."""
    try:
        r = rk.shell(host, user, ["true"], 60)
        if r.returncode:
            raise OSError("ssh rc %s: %s" % (r.returncode, (r.stderr or "").strip()[-200:]))
        return True
    except subprocess.TimeoutExpired:
        raise OSError("ssh timed out")


def _is_lease_client(args):
    """A leftover lease tool process whose command is a pj64kve job (run_one.sh / run_playback.sh)."""
    words = shlex.split(rk.LEASE_COMMAND)
    if not words or not any(os.path.basename(a) == os.path.basename(words[0]) for a in args[:3]):
        return False
    text = " ".join(args)
    return any(w in text for w in ("run_one.sh", "run_playback.sh", "pj64kve"))


def _script_of(args, name):
    """True when args is a python (maybe behind nice, env, timeout, ...) running the script `name`,
    whatever interpreter flags come before it. -c and -m programs are not scripts."""
    i = next((k for k, a in enumerate(args) if os.path.basename(a).startswith("python")), None)
    if i is None:
        return False
    rest, k = args[i + 1:], 0
    while k < len(rest):
        a = rest[k]
        if a in ("-W", "-X", "-Q"):          # flags with a separate value
            k += 2
        elif a.startswith("-") and a != "-":
            if not a.startswith("--") and a[-1] in "cm" and a[1:].isalpha() and not a.startswith(("-W", "-X")):
                return False                  # -c / -m (maybe in a cluster such as -Im): not a script
            k += 1
        else:
            return os.path.basename(a) == name
    return False


def other_runs(ssh=None, proc_dir="/proc", host=rk.HOST, user=rk.REMOTE_USER):
    """Reasons not to start: another run_batch.py alive on this machine (any folder) or a run_one.sh
    alive where the krecs are played. -> list of messages (empty: all clear)."""
    msgs = []
    me = os.getpid()
    skip = {me} | _ancestors(proc_dir, me)       # `timeout ... python3 run_batch.py`, a wrapper shell
    try:
        pids = [p for p in os.listdir(proc_dir) if p.isdigit()]
    except OSError:
        pids = []
    for p in pids:
        if int(p) in skip:
            continue
        try:
            with open(os.path.join(proc_dir, p, "cmdline"), "rb") as f:
                args = [a.decode("utf-8", "replace") for a in f.read().split(b"\0") if a]
        except OSError:
            continue
        if _script_of(args, "run_batch.py"):
            msgs.append("another run_batch.py is running here (pid %s: %s)" % (p, " ".join(args)[:200]))
        elif _is_lease_client(args):
            msgs.append("a lease client of a pj64kve job is still alive here (pid %s: %s)" % (p, " ".join(args)[:200]))
    ssh = ssh or (lambda *cmd: rk.shell(host, user, cmd, 60))
    where = host or "this machine"
    try:
        r = ssh("pgrep", "-af", "[r]un_one.sh")
        if r.returncode == 0 and r.stdout.strip():
            msgs.append("a run_one.sh is running on %s: %s" % (where, r.stdout.strip().splitlines()[0][:200]))
        elif r.returncode not in (0, 1):
            msgs.append("could not check %s for a running run_one.sh (rc %s: %s)" % (
                where, r.returncode, (r.stderr or "").strip()[:150]))
    except Exception as e:  # noqa: BLE001
        msgs.append("could not check %s for a running run_one.sh (%s)" % (where, e))
    return msgs


class BatchLocked(Exception):
    pass


def lock_out_dir(out):
    os.makedirs(out, exist_ok=True)
    f = open(os.path.join(out, ".batch.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise BatchLocked("another run_batch already holds %s/.batch.lock" % out)
    f.write("%d\n" % os.getpid())
    f.flush()
    return f


# ---- the batch ----------------------------------------------------------------------------

class Batch:
    def __init__(self, sessions, out, max_slots, *, board=None, runner=None, retry_errors=False,
                 src_dir=rk.DEFAULT_SRC_DIR, cf_table=None, renew_every_s=RENEW_EVERY_S,
                 reclaim_min_s=60.0, allow_check_s=60.0, infra_backoff_s=300.0, infra_max=5,
                 sleep=time.sleep, clock=time.time, log=None, sources=None, keep_krec=True,
                 keep_tape=False, cf_retry=False, cf_first="hint", min_free_bytes=0, disk_free=None, disk_wait_s=60.0,
                 reachable=None, host_wait_s=60.0, host_wait_max_s=600.0, isolate=False, draw=None):
        self.sessions, self.out, self.max_slots = list(sessions), out, max(1, max_slots)
        self.board = board
        self.runner = runner or rk.run_krec
        self.retry_errors = retry_errors
        self.src_dir, self.cf_table = src_dir, cf_table
        self.sources, self.keep_krec, self.keep_tape, self.cf_retry = sources or {}, keep_krec, keep_tape, cf_retry
        self.cf_first = cf_first
        self.min_free_bytes, self.disk_wait_s = min_free_bytes, disk_wait_s
        self.disk_free = disk_free or (lambda: shutil.disk_usage(self.out).free)
        self._disk_low, self._disk_since, self._disk_remind = False, 0.0, 0.0
        self.renew_every_s, self.reclaim_min_s = renew_every_s, reclaim_min_s
        self.infra_backoff_s, self.infra_max = infra_backoff_s, infra_max
        self.allow_check_s, self._allowed, self._allowed_at = allow_check_s, None, -1e18
        self.sleep, self.clock = sleep, clock
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.stop_reason = None
        self.yielded = False                 # stopped by a yield or release request
        self.setup_failures, self.setup_failed = 0, False
        self.queue = []
        self.active = 0
        self.infra_count = {}
        self.dropped = {}                    # session -> infrastructure failures it was given up after
        self.draw = draw                     # None: run_krec's configured default
        self.isolate = isolate               # tape work in short-lived subprocesses (run_krec._phase)
        self.reachable = reachable           # () -> bool: is the other machine up? (None: never waits for it)
        self.host_wait_s, self.host_wait_max_s = host_wait_s, host_wait_max_s
        self._host_down_posted = False
        os.makedirs(out, exist_ok=True)
        self.state_path = os.path.join(out, "state.jsonl")
        self._log_f = open(os.path.join(out, "pj64kve-archive.log"), "a", encoding="utf-8", buffering=1)
        self.log = log or self._log

    def _log(self, msg):
        with self.lock:
            try:
                self._log_f.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
            except OSError:
                pass                          # a full disk must not kill a worker for want of a log line

    def should_stop(self):
        if self.stop.is_set():
            return True
        if self.board is not None:
            try:
                if self.board.release_requested():
                    self.request_stop("release request for %s" % HOST_DESC, yielded=True)
            except Exception as e:  # noqa: BLE001
                self.log("release check failed: %s" % e)
        return self.stop.is_set()

    def request_stop(self, why, yielded=False):
        if not self.stop.is_set():
            self.stop_reason, self.yielded = why, yielded
            self.log("stopping (no new krecs): " + why)
            self.stop.set()

    def append_state(self, rec):
        """Write the session's state line. A failed write (disk full) is logged, waited out under the
        disk guard and retried; it never raises. Only a stop request ends the retrying, and then the
        session stays out of state.jsonl, so the next run does it again."""
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        tries = 0
        prefix = ""
        while True:
            try:
                with self.lock:
                    with open(self.state_path, "a", encoding="utf-8") as f:
                        f.write(prefix + line)
                        f.flush()
                        os.fsync(f.fileno())
                break
            except OSError as e:
                tries += 1
                self.log("%s: state write failed (%s); waiting for room, try %d" % (rec.get("session"), e, tries))
                prefix = "\n"                # a torn line must not swallow the retry (blank lines are skipped)
                try:
                    repair_state(self.state_path)
                except Exception as e2:  # noqa: BLE001
                    self.log("state repair failed: %s" % e2)
                self._interruptible_sleep(self.disk_wait_s)
                if self.stop.is_set() and tries >= 3:
                    self.log("%s: state line NOT written (stopping): %s" % (rec.get("session"), line.strip()[:300]))
                    return False
        try:
            with self.lock:
                write_manifest_csv(self.out)
                write_names_tsv(self.out)
        except Exception as e:  # noqa: BLE001
            self.log("csv rebuild failed: %s" % e)
        return True

    def process(self, sid, slot):
        """Run one session (a playback error is retried once). Returns the state record."""
        man = None
        for attempt in (1, 2):
            self.log("%s: slot %d attempt %d" % (sid, slot, attempt))
            extra = {}
            if self.sources.get(sid):
                extra["source"] = self.sources[sid]
            if not self.keep_krec:
                extra["keep_krec"] = False
            if self.keep_tape:
                extra["keep_tape"] = True
            if self.cf_retry:
                extra["cf_retry"] = True
            if self.cf_first != "hint":
                extra["cf_first"] = self.cf_first
            if self.isolate:
                extra["isolate"] = True
            if self.draw is not None:
                extra["draw"] = self.draw
            man = self.runner(sid, slot, self.out, None, src_dir=self.src_dir, cf_table=self.cf_table,
                              attempt=attempt, klass=rk.DEFAULT_CLASS, should_stop=self.should_stop, **extra)
            if man.get("status") != "error":
                break
            self.log("%s: error (%s)%s" % (sid, man.get("error") or man.get("abnormal_detail"),
                                          "; retrying once" if attempt == 1 else ""))
            if self.stop.is_set() or man.get("yield_rc") == 10:
                break
        first_cf = man.get("cf")
        if (man.get("status") == "error" and attempt == 2 and self.cf_retry and not self.stop.is_set()
                and man.get("yield_rc") != 10 and not (self.cf_table or {}).get(sid)
                and rk.OTHER_CF.get(first_cf)):
            alt = rk.OTHER_CF[first_cf]
            note = "retry at cf%d: two playbacks at cf%d ended in errors (%s)" % (
                alt, first_cf, (man.get("error") or man.get("abnormal_detail") or "")[:120])
            self.log("%s: errored twice at cf%d; trying cf%d once" % (sid, first_cf, alt))
            attempt = 3
            man3 = self.runner(sid, slot, self.out, None, src_dir=self.src_dir, cf_table=self.cf_table,
                               attempt=3, klass=rk.DEFAULT_CLASS, should_stop=self.should_stop, cf_force=alt,
                               cf_force_note=note, **extra)
            man = man3                       # run_krec kept the earlier files unless this one had more good matches
            if man.get("status") == "error" and not man.get("cf_check"):
                man = dict(man, cf_check={"state": "replayed", "why": note + "; the cf%d playback errored too" % alt,
                                          "kept_cf": first_cf})
        rec = {"session": sid, "status": man.get("status"), "elapsed_sec": man.get("elapsed_sec"),
               "match_count": man.get("match_count", 0), "categories": man.get("categories", {}),
               "cf": man.get("cf"), "cf_source": man.get("cf_source"), "slot": slot, "attempts": attempt,
               "finished": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        if man.get("no_matches"):
            rec["no_matches"] = True
        if man.get("cf_retry"):
            rec["cf_retry"] = man["cf_retry"]
        if man.get("cf_check"):
            rec["cf_check"] = man["cf_check"]
        if man.get("status") in ("error", "infra_error"):
            rec["error"] = (man.get("error") or man.get("abnormal_detail") or "")[:500]
        if man.get("setup_failure"):
            rec["setup_failure"] = True
        self.append_state(rec)
        self.log("%s: %s %s %s" % (sid, rec["status"], rec["match_count"], rec["categories"]))
        with self.lock:
            self.setup_failures = self.setup_failures + 1 if man.get("setup_failure") else 0
            give_up = self.setup_failures >= SETUP_FAILURE_LIMIT and not self.stop.is_set()
            if give_up:
                self.setup_failed = True
        if give_up:
            self.request_stop("%d playbacks in a row could not be set up; the last: %s" % (
                SETUP_FAILURE_LIMIT, rec.get("error")))
        if man.get("yield_rc") == 10:
            self.request_stop("yield requested on the lease of %s" % sid, yielded=True)
        return rec

    def allowed_workers(self):
        """Krecs allowed at once: --slots, but fewer while the priority owner (if any) holds the machine.
        Cached for allow_check_s; a failed check keeps the cautious number."""
        now = self.clock()
        if self._allowed is not None and now - self._allowed_at < self.allow_check_s:
            return self._allowed
        n = self.max_slots
        if self.board is not None:
            try:
                if self.board.priority_active():
                    n = min(n, PRIORITY_WORKERS)
            except Exception as e:  # noqa: BLE001
                self.log("priority check failed (%s): allowing %d" % (e, PRIORITY_WORKERS))
                n = min(n, PRIORITY_WORKERS)
        if n != self._allowed:
            self.log("allowed concurrent krecs: %s -> %d" % (self._allowed, n))
        self._allowed, self._allowed_at = n, now
        return n

    def _interruptible_sleep(self, seconds, step=30.0):
        """Sleep in slices of at most 30 s, waking early when the batch is told to stop; the release
        check runs every slice."""
        left = seconds
        while left > 0 and not self.should_stop():
            d = min(step, left)
            self.sleep(d)
            left -= d

    def wait_for_disk(self):
        """Block (in slices, honouring stop) while the output filesystem has less than min_free_bytes.
        Returns False when stopped meanwhile."""
        while self.min_free_bytes:
            try:
                free = self.disk_free()
            except OSError as e:
                self.log("disk guard: cannot read free space (%s); going on" % e)
                return True
            if free >= self.min_free_bytes:
                if self._disk_low:
                    self._disk_low = False
                    self.log("disk guard: %.2f GB free again; starting krecs" % (free / 1e9))
                return True
            now = self.clock()
            if not self._disk_low:
                self._disk_low = True
                self._disk_since = self._disk_remind = now
                msg = ("DISK GUARD: only %.2f GB free on the output filesystem (need %.2f GB); "
                       "no new krecs until there is room" % (free / 1e9, self.min_free_bytes / 1e9))
                self.log(msg)
                if self.board is not None and hasattr(self.board, "post_status"):
                    try:
                        self.board.post_status("PJ64KVE batch (%s): %s" % (self.out, msg))
                    except Exception as e:  # noqa: BLE001
                        self.log("board status post failed: %s" % e)
            elif now - self._disk_remind >= DISK_REMIND_S:
                self._disk_remind = now
                self.log("DISK GUARD still blocking after %d min: %.2f GB free, need %.2f GB" % (
                    (now - self._disk_since) / 60, free / 1e9, self.min_free_bytes / 1e9))
            self._interruptible_sleep(self.disk_wait_s)
            if self.should_stop():
                return False
        return True

    def wait_for_host(self, sid):
        """After an infrastructure error: while the other machine does not answer, wait (backing off to
        host_wait_max_s) without using up the session's tries (it may be switched off for hours). True when it answers (or nothing can be checked), False when stopped meanwhile."""
        if self.reachable is None:
            return True
        delay, waited, err, since, remind = self.host_wait_s, False, "no answer", None, None
        while True:
            try:
                up = bool(self.reachable())
            except Exception as e:  # noqa: BLE001
                up, err = False, str(e)[:300]
            if up:
                if waited:
                    self.log("%s answers again; going on" % HOST_DESC)
                    self._host_down_posted = False
                return True
            if self.should_stop():
                return False
            if not waited:
                waited = True
                since = remind = self.clock()
                self.log("%s: %s does not answer (%s); waiting for it (tries are not used up)" % (sid, HOST_DESC, err))
                if self.board is not None and hasattr(self.board, "post_status") and not self._host_down_posted:
                    self._host_down_posted = True
                    try:
                        self.board.post_status("PJ64KVE batch (%s): %s is unreachable; waiting" % (self.out, HOST_DESC))
                    except Exception as e:  # noqa: BLE001
                        self.log("board status post failed: %s" % e)
            elif self.clock() - remind >= DISK_REMIND_S:
                remind = self.clock()
                self.log("%s still unreachable after %d min (%s)" % (HOST_DESC, (remind - since) / 60, err))
            self._interruptible_sleep(delay)
            delay = min(delay * 2, self.host_wait_max_s)
            if self.should_stop():
                return False

    def worker(self, slot):
        """_worker_loop, kept alive: an unexpected exception is logged and the loop resumes after a pause."""
        while True:
            try:
                return self._worker_loop(slot)
            except Exception as e:  # noqa: BLE001
                self.log("worker %d: unexpected %s: %s; resuming" % (slot, type(e).__name__, e))
                if self.stop.is_set():
                    return
                self._interruptible_sleep(30.0)

    def _worker_loop(self, slot):
        while True:
            if self.should_stop():
                return
            with self.lock:
                if not self.queue:
                    return
            allowed = self.allowed_workers()
            if not self.wait_for_disk():
                return
            with self.lock:
                if not self.queue:
                    return
                if self.active >= allowed:
                    sid = None
                else:
                    sid = self.queue.pop(0)
                    self.active += 1
            if sid is None:                  # over the allowance: wait, never stop a running krec
                self._interruptible_sleep(30.0)
                continue
            rec = None
            try:
                rec = self.process(sid, slot)
            except Exception as e:  # noqa: BLE001
                self.log("%s: batch-side exception %s: %s" % (sid, type(e).__name__, e))
                full = rk.is_enospc(e)
                rec = {"session": sid, "status": "infra_error" if full else "error",
                       "error": ("infrastructure: disk full: " if full else "") + "%s: %s" % (type(e).__name__, e),
                       "slot": slot, "attempts": 1, "match_count": 0, "categories": {}}
                self.append_state(rec)
            finally:
                with self.lock:
                    self.active -= 1
            if rec and rec["status"] == "infra_error":
                if not self.wait_for_host(sid):          # stopped while the other machine was down
                    with self.lock:
                        self.queue.insert(0, sid)
                    continue
                n = self.infra_count[sid] = self.infra_count.get(sid, 0) + 1
                if n >= self.infra_max:
                    self.dropped[sid] = n
                    self.log("%s: infrastructure failed %d times; given up on (reported at the end)" % (sid, n))
                elif not self.stop.is_set():
                    wait = min(self.infra_backoff_s * (2 ** (n - 1)), 3600)
                    if rec.get("setup_failure"):
                        wait = min(wait, 10)        # waiting does not repair a setup: find out soon
                    self.log("%s: infrastructure error; retrying in %ds" % (sid, wait))
                    self._interruptible_sleep(wait)
                    with self.lock:
                        if self.should_stop():
                            self.queue.insert(0, sid)        # still counted as remaining
                        else:
                            self.queue.append(sid)
                else:
                    with self.lock:
                        self.queue.insert(0, sid)

    def run(self):
        lockf = lock_out_dir(self.out)
        try:
            return self._run()
        finally:
            lockf.close()

    def _run(self):
        repair_state(self.state_path)
        swept = sweep_work_dirs(self.out)
        if swept:
            self.log("removed %d leftover work/fetch dirs" % swept)
        done = load_state(self.state_path)
        skip = {s for s, r in done.items()
                if r.get("status") != "infra_error" and (not self.retry_errors or r.get("status") != "error")}
        self.queue = [s for s in self.sessions if s not in skip]
        self.log("batch: %d sessions, %d done, %d to do, up to %d workers" % (
            len(self.sessions), len(self.sessions) - len(self.queue), len(self.queue), self.max_slots))
        st = {"id": None, "cores": 0, "claimed_at": -1e18, "next_renew": 0.0, "fails": 0}

        def claim(cores):
            if self.board is None:
                return
            try:
                if st["id"]:
                    self.board.free(st["id"])
                    st["id"] = None
                st["id"] = self.board.claim("PJ64KVE krec conversion batch (%d workers running)" % (
                    cores // CORES_PER_WORKER), cores, self.state_path)
                st.update(cores=cores, claimed_at=self.clock(), next_renew=self.clock() + self.renew_every_s, fails=0)
                self.log("board claim %s cores=%d" % (st["id"], cores))
            except Exception as e:  # noqa: BLE001
                st["claimed_at"] = self.clock()
                self.log("board claim failed: %s" % e)

        def tend_claim():
            if self.board is None:
                return
            now = self.clock()
            want = max(1, self.active) * CORES_PER_WORKER
            if st["id"] is None or (want != st["cores"] and now - st["claimed_at"] >= self.reclaim_min_s):
                if st["id"] is None and now - st["claimed_at"] < self.reclaim_min_s:
                    return
                claim(want)
            elif now >= st["next_renew"]:
                try:
                    self.board.renew(st["id"])
                    st.update(next_renew=now + self.renew_every_s, fails=0)
                except Exception as e:  # noqa: BLE001
                    st["fails"] += 1
                    st["next_renew"] = now + min(60 * 2 ** (st["fails"] - 1), 600)
                    self.log("board renew failed (%s); next try in %ds" % (e, st["next_renew"] - now))
                    try:
                        if not self.board.claim_alive(st["id"]):
                            self.log("board claim %s is gone; claiming again" % st["id"])
                            st["id"] = None
                            claim(want)
                    except Exception as e2:  # noqa: BLE001
                        self.log("claim check failed: %s" % e2)

        threads = []
        try:
            claim(CORES_PER_WORKER)
            restarts = 0
            while True:
                threads = []
                for slot in range(1, self.max_slots + 1):
                    t = threading.Thread(target=self.worker, args=(slot,), name="worker%d" % slot, daemon=True)
                    t.start()
                    threads.append(t)
                while any(t.is_alive() for t in threads):
                    for t in threads:
                        t.join(timeout=1.0 if self.sleep is time.sleep else 0.01)
                    tend_claim()
                with self.lock:
                    left = len(self.queue)
                if self.stop.is_set() or not left:
                    break
                restarts += 1
                self.log("all workers ended with %d sessions left and no stop request (restart %d)" % (left, restarts))
                if restarts > MAX_WORKER_RESTARTS:
                    raise RuntimeError("workers keep ending with %d sessions left" % left)
        finally:
            if self.board is not None and st["id"]:
                try:
                    self.board.free(st["id"])
                    self.log("board claim %s freed" % st["id"])
                except Exception as e:  # noqa: BLE001
                    self.log("board free failed: %s" % e)
            n = write_manifest_csv(self.out)
            k = write_names_tsv(self.out)
            self.log("wrote manifest.csv (%d match rows) and NAMES.tsv (%d sessions)%s" % (
                n, k, "; stopped early: %s" % self.stop_reason if self.stop_reason else ""))
            self._log_f.flush()
        if self.dropped:
            self.log("GAVE UP on %d sessions after %d infrastructure failures each: %s" % (
                len(self.dropped), self.infra_max, " ".join(sorted(self.dropped))))
        return {"remaining": len(self.queue), "stopped": self.stop_reason,
                "yielded": self.yielded, "setup_failed": self.setup_failed,
                "gave_up": sorted(self.dropped), "gave_up_count": len(self.dropped)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Convert a list of Project64k (PJ64k) krecs to .rmgr replay files, "
                                             "resumably. Project64k krecs only, not RMG-K krecs.")
    ap.add_argument("--sessions", required=True, help="sessions.json from sessionlist.py (or ids, one per line)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--slots", type=int, required=True, help="how many krecs to play at once")
    ap.add_argument("--retry-errors", action="store_true",
                    help="retry sessions whose last state line is an error (default: they count as done)")
    ap.add_argument("--src-dir", default=rk.DEFAULT_SRC_DIR)
    ap.add_argument("--cf-from", default=rk.DEFAULT_CF_STATE)
    ap.add_argument("--no-board", action="store_true",
                    help="no claims board, release checks or check for another running batch")
    ap.add_argument("--no-sync", action="store_true", help="with [runner] host: do not copy the tools there first")
    ap.add_argument("--no-keep-krec", action="store_true",
                    help="do not copy each krec into its output folder (source path and sha256 are recorded)")
    ap.add_argument("--draw", action=argparse.BooleanOptionalAction, default=None,
                    help="let the emulator draw (watching, debugging); default: [runner] draw, else no")
    ap.add_argument("--keep-tape", action="store_true", help="copy each session's tape into its output folder")
    ap.add_argument("--no-cf-retry", action="store_true",
                    help="never replay at the other counter factor, even when the first pass looks wrong")
    ap.add_argument("--cf-first", choices=("hint", "two"), default="hint",
                    help="first counter factor to try: the nick/chat hint (default), or with 'two' the ROM's "
                         "default (2 for J, 1 for NA and 19XXTE) unless the --cf-from table says otherwise")
    ap.add_argument("--min-free-gb", type=float, default=1.5,
                    help="start no new krec while the output filesystem has less free space (0 = off)")
    a = ap.parse_args(argv)
    out = os.path.abspath(os.path.expanduser(a.out))
    try:
        lockf = lock_out_dir(out)       # fail early, before the sync
    except BatchLocked as e:
        print("run_batch: %s" % e, file=sys.stderr)
        return 3
    lockf.close()
    busy = [] if a.no_board else other_runs()
    if busy:
        print("run_batch: not starting, nothing was synced:\n  " + "\n  ".join(busy), file=sys.stderr)
        return 4
    print("run_batch: config: %s" % localconfig.describe(), file=sys.stderr)
    if not a.no_sync:
        rk.sync_tools()
    problems = rk.dll_problems()
    if problems:
        print("run_batch: not starting:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 7
    ids, sources = load_entries(a.sessions)
    b = Batch(ids, out, a.slots, board=Board() if BOARD_BIN and not a.no_board else None,
              retry_errors=a.retry_errors, src_dir=a.src_dir, cf_table=rk.load_cf_table(a.cf_from),
              sources=sources, keep_krec=not a.no_keep_krec, keep_tape=a.keep_tape,
              cf_retry=not a.no_cf_retry, cf_first=a.cf_first, min_free_bytes=int(a.min_free_gb * 1e9),
              reachable=host_reachable if rk.HOST and not a.no_board else None,
              isolate=True, draw=a.draw)
    b.log("config: %s" % localconfig.describe())
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda s, f: b.request_stop("signal %d" % s))
    try:
        res = b.run()
    except BatchLocked as e:
        print("run_batch: %s" % e, file=sys.stderr)
        return 3
    except RuntimeError as e:
        print("run_batch: %s" % e, file=sys.stderr)
        return 5
    print(json.dumps(res))
    code, last = 0, None
    if res.get("gave_up"):
        code, last = 6, "gave up on %d sessions after repeated infrastructure failures: %s" % (
            len(res["gave_up"]), " ".join(res["gave_up"]))
    if res.get("yielded") is True and res.get("remaining"):
        code, last = 10, ("STOPPED, not finished: %s; %d sessions remain, run the same command again later"
                          % (res.get("stopped"), res["remaining"]))
    if res.get("setup_failed") is True:
        code, last = 8, "STOPPED, not finished: %s" % res.get("stopped")
    if last:
        b.log("%s (exit %d)" % (last, code))
        print("run_batch: %s (exit %d)" % (last, code), file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())

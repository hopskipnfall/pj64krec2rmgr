"""ROM profiles (roms.py) and everything that goes through them. No emulator, ROM or krec is needed.
Run: python3 pj64kve/test_roms.py"""
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
for d in (HERE, os.path.join(HERE, "slot"), os.path.join(HERE, "..", "pj64k-archive"), os.path.join(HERE, "..", "rmgr-resim")):
    sys.path.insert(0, d)
import check  # noqa: E402
import convert  # noqa: E402
import fakejp  # noqa: E402
import remix  # noqa: E402
import rmgr  # noqa: E402
import rmgr_write  # noqa: E402
import roms  # noqa: E402
import run_batch  # noqa: E402
import run_krec  # noqa: E402
import scenarios  # noqa: E402
import code_table  # noqa: E402
import set_cf  # noqa: E402
import sessionlist  # noqa: E402
import slot_info  # noqa: E402
import ssb  # noqa: E402
import tape as tapemod  # noqa: E402
import testutil  # noqa: E402
import verdict  # noqa: E402
from test_convert import block, inp, make_pj64k  # noqa: E402
import test_runner  # noqa: E402

J_KREC = "Nintendo All-Star! Dairantou Smash Brothers (J)"
J_SECTION = b"[67D20729-F696774C-C:4A]"
NA_SECTION = b"[916B8B5B-780B85A4-C:45]"
TE_SECTION = b"[50BB7AAB-79719420-C:45]"
RDB = (b"; comment\r\n\r\n" + J_SECTION + b"\r\nGood Name=J\r\nCounter Factor=2\r\n\r\n"
       + NA_SECTION + b"\r\nGood Name=Super Smash Bros. (U)\r\nInternal Name=SMASH BROTHERS\r\n"
       b"RDRAM Size=4\r\nCounter Factor=2\r\nSave Type=SRAM\r\n\r\n"
       b"[NEXT]\r\nCounter Factor=2\r\n")


def krec(game):
    return make_pj64k([inp(block(), block())] * 10, game=game)


def write_tape(d, game, name="x.tape"):
    path = os.path.join(d, name)
    tapemod.write_tape(tapemod.build_tape(krec(game)), path)
    return path


def rom_bytes(key, order="z64"):
    """A file with just the header setup_slot.sh reads: magic, the two CRCs and the country of the section."""
    crc1, crc2, country = roms.PROFILES[key].section.strip("[]").replace("-C:", "-").split("-")
    head = bytearray(0x40)
    head[:4] = bytes.fromhex("80371240")
    head[0x10:0x18] = bytes.fromhex(crc1 + crc2)
    head[0x3E] = int(country, 16)
    if order == "v64":
        head[0::2], head[1::2] = head[1::2], head[0::2]
    elif order == "n64":
        head = bytearray(b"".join(bytes(head[i:i + 4][::-1]) for i in range(0, 0x40, 4)))
    return bytes(head)


def put(path, data):
    with open(path, "wb") as f:
        f.write(data)


def get(path):
    with open(path, "rb") as f:
        return f.read()


def section(data, header):
    start = data.index(header)
    nxt = data.find(b"\n[", start)
    return data[start:len(data) if nxt < 0 else nxt]


class Profiles(unittest.TestCase):
    def test_lookup_by_krec_game_name(self):
        for name, key in ((J_KREC, "j"), ("Super Smash Bros. (U)", "na"), ("Super Smash Bros. (U) [!]", "na"),
                          ("19XXTE 1.6", "te16"), ("SmashRemix1.5.2", "remix152"),
                          ("SmashRemix2.0.0", "remix200")):
            self.assertEqual(roms.profile_for_game(name).key, key, name)
            self.assertEqual(roms.profile_for_game(name.encode() + b"  ").key, key, name)
        for name in ("SmashRemix2.0.1", "", b"x", J_KREC + " [!]", " 19XXTE 1.6", "19XXTE 1.5"):
            self.assertIsNone(roms.profile_for_game(name), name)

    def test_the_table(self):
        j, na, te = (roms.PROFILES[k] for k in ("j", "na", "te16"))
        self.assertEqual((j.emulator_name, j.good_name, j.section, j.rom_file, j.addresses, j.one_shot, j.start_hold),
                         (J_KREC, J_KREC + " [!]", J_SECTION.decode(), J_KREC + " [!].z64", "JP", 0x0A2A90, 1))
        self.assertEqual((na.emulator_name, na.good_name, na.section, na.rom_file, na.addresses, na.one_shot,
                          na.start_hold),
                         ("Super Smash Bros. (U)", "Super Smash Bros. (U) [!]", NA_SECTION.decode(),
                          "Super Smash Bros. (U) [!].z64", "NA", 0x0A4AD0, 1))
        self.assertEqual((te.emulator_name, te.good_name, te.section, te.rom_file, te.addresses, te.one_shot,
                          te.start_hold, te.rdram_size),
                         ("19XXTE 1.6", "19XX TE 1.6", TE_SECTION.decode(), "19XXTE 1.6.z64", "NA", 0x0A4AD0, 31, 8))

    def test_smash_remix(self):
        for key, name, section, layout in (
                ("remix152", "SmashRemix1.5.2", "[05BA5CCD-ABB97C1E-C:45]", remix.REMIX_152),
                ("remix200", "SmashRemix2.0.0", "[D68CEFC0-0B81D955-C:45]", remix.REMIX_200)):
            p = roms.PROFILES[key]
            self.assertEqual((p.emulator_name, p.good_name, p.rom_file, p.section, p.addresses, p.default_cf,
                              p.rdram_size), (name, name, name + ".z64", section, "NA", 1, 8))
            self.assertIs(getattr(remix, p.remix_layout), layout)

    def test_selection(self):
        self.assertEqual(roms.parse_selection("j"), ("j",))
        self.assertEqual(roms.parse_selection("na, te16"), ("na", "te16"))
        self.assertEqual(roms.parse_selection("all"), ("j", "na", "te16", "remix152", "remix200"))
        for bad in ("", "remix", "j,us"):
            with self.assertRaises(ValueError):
                roms.parse_selection(bad)

    def test_cli_reads_the_profile_of_a_tape(self):
        with tempfile.TemporaryDirectory() as d:
            tape = write_tape(d, "19XXTE 1.6")
            script = os.path.join(HERE, "roms.py")

            def cli(*a):
                return subprocess.run([sys.executable, "-I", script] + list(a), capture_output=True, text=True)
            self.assertEqual(cli("key", tape).stdout, "te16\n")
            self.assertEqual(cli("rom-file", tape).stdout, "19XXTE 1.6.z64\n")
            bad = os.path.join(d, "bad")
            with open(bad, "w") as f:
                f.write("t")
            r = cli("key", bad)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not a tape", r.stderr)


class TapeNames(unittest.TestCase):
    def test_the_tape_carries_the_emulator_name(self):
        for game, want in ((J_KREC, J_KREC), ("Super Smash Bros. (U) [!]", "Super Smash Bros. (U)"),
                           ("Super Smash Bros. (U)", "Super Smash Bros. (U)"), ("19XXTE 1.6", "19XXTE 1.6")):
            self.assertEqual(tapemod.build_tape(krec(game)).game_name, want.encode(), game)

    def test_unsupported_game_is_refused(self):
        with self.assertRaisesRegex(convert.ConvertError, "unsupported game.*SmashRemix2.0.1"):
            tapemod.build_tape(krec("SmashRemix2.0.1"))


class RomDatabase(unittest.TestCase):
    def test_te16_section_is_appended_from_na(self):
        te = roms.PROFILES["te16"]
        out = set_cf.ensure_section(RDB, te)
        self.assertTrue(out.startswith(RDB))              # nothing already there is touched
        self.assertEqual(out[len(RDB):],
                         b"\r\n" + TE_SECTION + b"\r\nGood Name=19XXTE 1.6\r\nInternal Name=19XXTE 1.6\r\n"
                         b"RDRAM Size=8\r\nCounter Factor=2\r\nSave Type=SRAM\r\n")
        self.assertEqual(set_cf.ensure_section(out, te), out)      # idempotent

    def test_keys_the_na_section_lacks_are_added_and_the_file_may_end_anywhere(self):
        data = NA_SECTION + b"\r\nGood Name=N\r\nCounter Factor=1"
        out = set_cf.ensure_section(data, roms.PROFILES["te16"])
        self.assertEqual(out, data + b"\r\n\r\n" + TE_SECTION + b"\r\nGood Name=19XXTE 1.6\r\nCounter Factor=1\r\n"
                         b"Internal Name=19XXTE 1.6\r\nRDRAM Size=8\r\n")

    def test_no_na_section_or_no_j_section_is_an_error_naming_the_rom(self):
        with self.assertRaisesRegex(SystemExit, "916B8B5B"):
            set_cf.ensure_section(b"[OTHER]\r\n", roms.PROFILES["te16"])
        with self.assertRaisesRegex(SystemExit, "67D20729"):
            set_cf.set_cf(b"[OTHER]\r\n", 1, roms.PROFILES["j"])

    def test_cf_changes_only_the_profiles_section(self):
        for key, header in (("j", J_SECTION), ("na", NA_SECTION), ("te16", TE_SECTION)):
            base = set_cf.ensure_section(RDB, roms.PROFILES["te16"])
            out = set_cf.set_cf(base, 1, roms.PROFILES[key])
            self.assertEqual(out, base.replace(section(base, header), section(base, header).replace(
                b"Counter Factor=2", b"Counter Factor=1")), key)

    def test_a_section_without_a_counter_factor_line_gets_one_for_na_only(self):
        data = NA_SECTION + b"\r\nGood Name=N\r\n\r\n[NEXT]\r\nCounter Factor=2\r\n"
        self.assertEqual(set_cf.set_cf(data, 3, roms.PROFILES["na"]),
                         NA_SECTION + b"\r\nCounter Factor=3\r\nGood Name=N\r\n\r\n[NEXT]\r\nCounter Factor=2\r\n")
        with self.assertRaisesRegex(SystemExit, "no Counter Factor"):
            set_cf.set_cf(J_SECTION + b"\r\nGood Name=J\r\n", 3, roms.PROFILES["j"])

    def test_script_appends_for_a_te16_tape_and_drops_the_rom_list_cache(self):
        with tempfile.TemporaryDirectory() as d:
            rdb, cache = os.path.join(d, "Project64.rdb"), os.path.join(d, "Project64.cache")
            for path, data in ((rdb, RDB), (cache, b"old list")):
                with open(path, "wb") as f:
                    f.write(data)
            cmd = [sys.executable, os.path.join(HERE, "slot", "set_cf.py"), rdb, "1", write_tape(d, "19XXTE 1.6")]
            r = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertEqual(r.stdout, "cf=1\n")
            with open(rdb, "rb") as f:
                out = f.read()
            self.assertTrue(out.startswith(RDB))
            self.assertIn(b"Counter Factor=1", section(out, TE_SECTION))
            self.assertFalse(os.path.exists(cache))
            with open(cache, "wb") as f:
                f.write(b"new list")
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertTrue(os.path.exists(cache))        # nothing added: the list is left alone


class SectionAtLineStart(unittest.TestCase):
    DATA = (b"// see " + NA_SECTION + b"\r\nCounter Factor=5\r\n\r\n" + NA_SECTION
            + b"\r\nCounter Factor=2\r\n")

    def test_a_header_quoted_inside_a_line_is_not_a_section(self):
        na = roms.PROFILES["na"]
        self.assertEqual(set_cf.set_cf(self.DATA, 1, na),
                         self.DATA.replace(b"Counter Factor=2", b"Counter Factor=1"))
        with self.assertRaisesRegex(SystemExit, "no section"):
            set_cf.set_cf(b"// see " + NA_SECTION + b"\r\nCounter Factor=5\r\n", 1, na)

    def test_slot_info_reads_the_same_section(self):
        with tempfile.TemporaryDirectory() as d:
            emu = os.path.join(d, "slot", "emu", "Project64KVE")
            os.makedirs(emu)
            put(os.path.join(emu, "Project64.rdb"), self.DATA)
            out = io.StringIO()
            done = subprocess.CompletedProcess([], 0, b"", b"")
            with mock.patch.object(slot_info.subprocess, "run", return_value=done), redirect_stdout(out):
                slot_info.main(os.path.join(d, "slot"), write_tape(d, "Super Smash Bros. (U)"))
            self.assertEqual(json.loads(out.getvalue())["rom_database_counter_factor"], 2)


class CacheBeforeDatabase(unittest.TestCase):
    def test_a_kill_at_the_replace_cannot_leave_a_stale_cache(self):
        with tempfile.TemporaryDirectory() as d:
            rdb, cache = os.path.join(d, "Project64.rdb"), os.path.join(d, "Project64.cache")
            put(rdb, RDB)
            put(cache, b"old list")
            tape = write_tape(d, "19XXTE 1.6")
            with mock.patch.object(set_cf.os, "replace", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    set_cf.main(["set_cf.py", rdb, "1", tape])
            self.assertEqual(get(rdb), RDB)
            self.assertFalse(os.path.exists(cache))


class CounterFactorDefault(unittest.TestCase):
    def test_per_rom(self):
        for game, want in ((J_KREC, 2), ("Super Smash Bros. (U) [!]", 1), ("19XXTE 1.6", 1)):
            self.assertEqual(tapemod.choose_cf(krec(game)), (want, "default (no nick/chat hint)"), game)
            self.assertEqual(tapemod.build_tape(krec(game)).cf, want, game)
        self.assertEqual([roms.PROFILES[k].default_cf for k in ("j", "na", "te16")], [2, 1, 1])

    def test_cf_first_two_starts_at_the_roms_default(self):
        for game, hint, want in ((J_KREC, "CF1", 2), ("19XXTE 1.6", "CF2", 1), ("Super Smash Bros. (U)", "CF2", 1)):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, "x.krec")
                put(path, make_pj64k([(3, b"someone\0" + hint.encode() + b"\0"), inp(block(), block())], game=game))
                args = {"krec_path": path, "cut": False, "cf_force": None, "cf_settled": None, "cf_first": "two"}
                tape = run_krec._load_tape(args)[3]
                self.assertEqual(tape.cf, want, game)
                self.assertIn("nick/chat hint ignored", tape.cf_source, game)

    def test_a_wrong_looking_te16_replay_goes_from_cf1_to_cf2(self):
        with tempfile.TemporaryDirectory() as d:
            # two ports changing their input for 100 s and no match recorded
            records = [inp(block(bytes([0, 0, f % 7, f % 5])), block(bytes([0, 0, f % 5, f % 7])))
                       for f in range(6000)]
            path = os.path.join(d, "60aaaaaa0102.krec")
            put(path, make_pj64k(records, game="19XXTE 1.6"))
            launcher = test_runner.StubLauncher(["empty", "empty"])
            man = run_krec.run_krec("60aaaaaa0102", 1, os.path.join(d, "out"), None, launcher=launcher,
                                    source={"path": path, "file": os.path.basename(path)}, cf_retry=True)
            self.assertEqual([c["cf"] for c in launcher.calls], [1, 2], man)


class MainByPath(unittest.TestCase):
    def test_na_and_te16_krecs_given_by_path_are_accepted(self):
        for game, sid in (("Super Smash Bros. (U) [!]", "60aaaaaa0102"), ("19XXTE 1.6", "60aaaaab0102")):
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, sid + ".krec")
                put(path, krec(game))
                with mock.patch.object(run_krec, "run_krec", return_value={"status": "completed"}) as run, \
                        mock.patch.object(sys, "stderr", io.StringIO()) as err, redirect_stdout(io.StringIO()):
                    rc = run_krec.main([path, "--out", os.path.join(d, "out")])
                self.assertEqual(rc, 0, err.getvalue())
                self.assertEqual(run.call_args.args[0], sid)


class Verdict(unittest.TestCase):
    """classify_match hands the ROM's hold-to-pause length to the length estimate."""

    def classify(self, game, rows, frames):
        m = rmgr.parse(testutil.build_rmgr(frames=frames))
        return verdict.classify_match(m, tapemod.build_tape(krec(game)), 1, rows=rows, go_idx=0)

    def test_expected_length(self):
        rows = HoldToPause().rows([(600, 0, 40)])
        for game, want in ((J_KREC, 600), ("19XXTE 1.6", 630)):
            d = self.classify(game, rows, 630)["details"]
            self.assertEqual((d["expected_frames"], d["expected_mode"]), (want, "abort"), game)

    def test_start_taps_do_not_clear_a_19xxte_length_mismatch(self):
        rows = quiet_tape([(1100, 0, 1), (1140, 0, 1)], n=4000, moving=2400)
        self.assertNotIn("length_mismatch", self.classify(J_KREC, rows, 1000)["reasons"])
        self.assertIn("length_mismatch", self.classify("19XXTE 1.6", rows, 1000)["reasons"])


class SlotInfo(unittest.TestCase):
    def test_reports_the_tapes_rom_and_section(self):
        with tempfile.TemporaryDirectory() as d:
            slot = os.path.join(d, "slot")
            emu = os.path.join(slot, "emu", "Project64KVE")
            rom_dir = os.path.join(slot, "pfx32", "drive_c", "icons", "Project64k", "rom")
            os.makedirs(emu)
            os.makedirs(rom_dir)
            with open(os.path.join(emu, "Project64.rdb"), "wb") as f:
                f.write(RDB.replace(b"Save Type=SRAM", b"Save Type=SRAM\r\nx=1").replace(
                    b"RDRAM Size=4\r\nCounter Factor=2", b"RDRAM Size=4\r\nCounter Factor=3"))
            with open(os.path.join(rom_dir, "Super Smash Bros. (U) [!].z64"), "wb") as f:
                f.write(b"abc")
            out = io.StringIO()
            done = subprocess.CompletedProcess([], 0, b"", b"")
            with mock.patch.object(slot_info.subprocess, "run", return_value=done), redirect_stdout(out):
                slot_info.main(slot, write_tape(d, "Super Smash Bros. (U)"))
            info = json.loads(out.getvalue())
            self.assertEqual((info["rom"]["profile"], info["rom"]["file"], info["rom"]["good_name"]),
                             ("na", "Super Smash Bros. (U) [!].z64", "Super Smash Bros. (U) [!]"))
            self.assertEqual(info["rom"]["sha256"],
                             "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
            self.assertEqual(info["rom_database_counter_factor"], 3)
            self.assertIsNone(info["rom_database_self_modifying_code"])


class SelfModifyingCode(unittest.TestCase):
    """Remix's settings menu ignores the stick when the emulator marks compiled code in memory."""
    CHANGE = RDB.replace(b"RDRAM Size=4\r\n", b"RDRAM Size=4\r\nSelf-modifying code Method=Change Memory\r\n")
    WANTED = b"\r\nSelf-modifying code Method=Check Memory & cache\r\n"

    def run_set_cf(self, data, game):
        with tempfile.TemporaryDirectory() as d:
            rdb = os.path.join(d, "Project64.rdb")
            put(rdb, data)
            with redirect_stdout(io.StringIO()):
                set_cf.main(["set_cf.py", rdb, "1", write_tape(d, game)])
            return get(rdb)

    def test_remix_gets_its_own_method(self):
        for game, key in (("SmashRemix1.5.2", "remix152"), ("SmashRemix2.0.0", "remix200")):
            header = roms.PROFILES[key].section.encode()
            old = set_cf.ensure_section(self.CHANGE, roms.PROFILES[key])        # as slots made earlier have it
            self.assertIn(b"Change Memory", section(old, header))
            for data in (RDB, self.CHANGE, old):
                out = self.run_set_cf(data, game)
                self.assertEqual(section(out, header).count(b"Self-modifying code Method="), 1)
                self.assertIn(self.WANTED, section(out, header))
                self.assertTrue(out.startswith(data[:data.index(NA_SECTION)]))
                self.assertEqual(section(out, NA_SECTION), section(data, NA_SECTION))
                self.assertEqual(self.run_set_cf(out, game), out)               # idempotent

    def test_the_other_roms_keep_theirs(self):
        for game, header in (("Super Smash Bros. (U)", NA_SECTION), ("19XXTE 1.6", TE_SECTION)):
            self.assertIn(b"Method=Change Memory\r\n", section(self.run_set_cf(self.CHANGE, game), header))


class CodeTable(unittest.TestCase):
    """The emulator's table of compiled code blocks (slot/code_table.py)."""
    ALLOC = b"\x6a\x04\x68\0\x30\0\0\x68%s\x53\xff\x15\xa8\0\x46\0\xa3\x78\xd1\x48\0"
    COUNT = b"\x40\xa3\xf4\x13\x49\0\x3d%s\x75\x24"
    EXE = b"MZ.." + ALLOC % b"\0\x35\x0c\0" + b"\x50\xc3\0\0 other data" + COUNT % b"\x50\xc3\0\0" + b"end"
    WANTED = (b"MZ.." + ALLOC % (32_000_000).to_bytes(4, "little") + b"\x50\xc3\0\0 other data"
              + COUNT % (2_000_000).to_bytes(4, "little") + b"end")

    def run_main(self, data):
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "emu.exe")
            put(exe, data)
            with redirect_stdout(io.StringIO()) as out:
                code_table.main(["code_table.py", exe])
            self.assertEqual(os.listdir(d), ["emu.exe"])
            return get(exe), out.getvalue()

    def test_only_the_two_constants_change_and_only_once(self):
        out, said = self.run_main(self.EXE)
        self.assertEqual(out, self.WANTED)
        self.assertIn("2000000", said)
        self.assertEqual(self.run_main(out), (out, ""))

    def test_another_emulator_is_left_alone(self):
        for data in (b"", self.EXE[:40], self.EXE + self.EXE, self.EXE.replace(b"\x40\xa3", b"\x41\xa3")):
            out, said = self.run_main(data)
            self.assertEqual(out, data)
            self.assertIn("unknown emulator", said)


@unittest.skipUnless(shutil.which("rsync") and shutil.which("bash"), "needs bash and rsync")
class SetupSlot(unittest.TestCase):
    """slot/setup_slot.sh with stand-ins for Wine."""
    J_ROM = J_KREC + " [!].z64"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        bin_ = os.path.join(d, "bin")
        self.template = os.path.join(d, "template")
        self.rom_dir = os.path.join("pfx32", "drive_c", "icons", "Project64k", "rom")
        for p in (bin_, os.path.join(self.template, self.rom_dir),
                  os.path.join(self.template, "emu", "Project64KVE", "Plugin")):
            os.makedirs(p)
        for path in ("emu/Project64KVE/Project64KVE_laa.exe", "emu/Project64KVE/kailleraclient.dll",
                     "emu/Project64KVE/Plugin/Jabo.dll", "pfx32/system.reg", "pfx32/user.reg"):
            open(os.path.join(self.template, path), "w").close()
        put(os.path.join(self.template, self.rom_dir, self.J_ROM), rom_bytes("j"))
        for name, body in (("wineserver", "exit 0\n"),
                           ("wine", 'echo "    Graphics Dll    REG_SZ    Jabo.dll"\n'
                                    '[ -f "$WINEPREFIX/done" ] && echo PJ64KVEWrap.dll\n'
                                    "printf '%s\\n' 'C:\\icons\\Project64k\\rom'\n"
                                    '[ "$1" = regedit ] && : > "$WINEPREFIX/done"\nexit 0\n')):
            with open(os.path.join(bin_, name), "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(os.path.join(bin_, name), 0o755)
        dll = os.path.join(d, "x.dll")
        open(dll, "w").close()
        self.env = dict(os.environ, PATH=bin_ + os.pathsep + os.environ["PATH"], TEMPLATE=self.template,
                        STUB_DLL=dll, WRAP_DLL=dll)
        self.slot = os.path.join(d, "slot1")

    def tearDown(self):
        self.tmp.cleanup()

    def setup_slot(self, *args):
        return subprocess.run(["bash", os.path.join(HERE, "slot", "setup_slot.sh"), self.slot] + list(args),
                              capture_output=True, text=True, env=self.env, timeout=60)

    def assert_refused(self, r, *words):
        self.assertEqual(r.returncode, 8, r.stdout + r.stderr)
        for w in words:
            self.assertIn(w, r.stderr)

    def test_a_missing_or_wrong_rom_never_wipes_the_slot(self):
        self.assertEqual(self.setup_slot().returncode, 0)
        ok = os.path.join(self.slot, ".setup-ok")
        kept = os.path.join(self.slot, "emu", "Project64KVE", "kept")
        put(kept, b"x")
        tape = write_tape(self.d, "19XXTE 1.6", "te.tape")
        self.assert_refused(self.setup_slot(tape), "19XXTE 1.6.z64")
        source = os.path.join(self.template, self.rom_dir, "19XXTE 1.6.z64")
        for wrong in (rom_bytes("na"), rom_bytes("te16", "v64"), b"short"):
            put(source, wrong)
            self.assert_refused(self.setup_slot(tape), "19XXTE 1.6.z64")
            self.assertTrue(os.path.exists(ok) and os.path.exists(kept))
            self.assertFalse(os.path.exists(os.path.join(self.slot, self.rom_dir, "19XXTE 1.6.z64")))

    def test_a_slot_to_be_rebuilt_is_checked_against_the_template_first(self):
        self.assertEqual(self.setup_slot().returncode, 0)
        os.remove(os.path.join(self.slot, ".setup-ok"))
        kept = os.path.join(self.slot, "emu", "Project64KVE", "kept")
        put(kept, b"x")
        self.assert_refused(self.setup_slot(write_tape(self.d, "19XXTE 1.6", "te.tape")), "template")
        self.assertTrue(os.path.exists(kept))

    def test_j_setups_that_work_today_keep_working(self):
        rom = os.path.join(self.template, self.rom_dir, self.J_ROM)
        tape = write_tape(self.d, J_KREC, "j.tape")
        for order in ("v64", "n64"):          # the emulator reads any byte order
            put(rom, rom_bytes("j", order))
            shutil.rmtree(self.slot, ignore_errors=True)
            r = self.setup_slot(tape)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        os.rename(rom, os.path.join(self.template, self.rom_dir, "my own name.z64"))
        shutil.rmtree(self.slot)
        r = self.setup_slot(tape)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        put(os.path.join(self.template, self.rom_dir, self.J_ROM), rom_bytes("na"))
        shutil.rmtree(self.slot)
        self.assert_refused(self.setup_slot(tape), self.J_ROM)

    def test_run_one_plays_te16_in_a_slot_that_ran_j(self):
        put(os.path.join(self.template, self.rom_dir, "19XXTE 1.6.z64"), rom_bytes("te16"))
        put(os.path.join(self.template, "emu", "Project64KVE", "Project64.rdb"), RDB)
        src = os.path.join(self.d, "src")
        os.makedirs(os.path.join(src, "slot"))
        for name in ("run_one.sh", "setup_slot.sh", "set_cf.py", "code_table.py", "slot_info.py"):
            shutil.copy(os.path.join(HERE, "slot", name), os.path.join(src, "slot"))
        shutil.copy(os.path.join(HERE, "roms.py"), src)
        stub = os.path.join(src, "slot", "run_playback.sh")
        put(stub, b"#!/bin/bash\nexit 0\n")
        os.chmod(stub, 0o755)
        emu = os.path.join(self.slot, "emu", "Project64KVE")

        def run_one(game, name, cf):
            r = subprocess.run([os.path.join(src, "slot", "run_one.sh"), self.slot, write_tape(self.d, game, name),
                                name, cf, "60"], capture_output=True, text=True, env=self.env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            return json.loads(get(os.path.join(self.slot, "out", name, "slot_info.json")))

        put(os.path.join(self.template, "emu", "Project64KVE", "Project64KVE_laa.exe"), CodeTable.EXE)
        self.assertEqual(run_one(J_KREC, "j", "2")["rom"]["profile"], "j")
        self.assertEqual(get(os.path.join(emu, "Project64KVE_laa.exe")), CodeTable.WANTED)
        put(os.path.join(emu, "Project64.cache"), b"C:\\icons\\Project64k\\rom\\" + self.J_ROM.encode())
        info = run_one("19XXTE 1.6", "te", "1")
        self.assertEqual((info["rom"]["profile"], info["rom_database_counter_factor"]), ("te16", 1))
        self.assertEqual(get(os.path.join(self.slot, self.rom_dir, "19XXTE 1.6.z64")), rom_bytes("te16"))
        self.assertIn(b"Counter Factor=1", section(get(os.path.join(emu, "Project64.rdb")), TE_SECTION))
        self.assertFalse(os.path.exists(os.path.join(emu, "Project64.cache")))

    def test_a_cache_that_does_not_list_the_rom_is_dropped(self):
        put(os.path.join(self.template, self.rom_dir, "19XXTE 1.6.z64"), rom_bytes("te16"))
        self.assertEqual(self.setup_slot().returncode, 0)
        cache = os.path.join(self.slot, "emu", "Project64KVE", "Project64.cache")
        tape = write_tape(self.d, "19XXTE 1.6", "te.tape")
        listed = b"\x01\0C:\\icons\\Project64k\\rom\\19XXTE 1.6.z64\0\x02"
        for content, kept in ((b"\x01\0only J\0", False), (listed, True)):
            with open(cache, "wb") as f:
                f.write(content)
            r = self.setup_slot(tape)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(os.path.exists(os.path.join(self.slot, self.rom_dir, "19XXTE 1.6.z64")))
            self.assertEqual(os.path.exists(cache), kept, content)
        with open(cache, "wb") as f:                      # J slots are left as they are
            f.write(b"anything")
        self.assertEqual(self.setup_slot(write_tape(self.d, J_KREC, "j.tape")).returncode, 0)
        self.assertTrue(os.path.exists(cache))

    def test_a_missing_rom_is_copied_into_an_existing_slot(self):
        r = self.setup_slot()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cache = os.path.join(self.slot, "emu", "Project64KVE", "Project64.cache")
        open(cache, "w").close()
        r = self.setup_slot(write_tape(self.d, J_KREC, "j.tape"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.exists(cache))            # nothing new: the list is left alone
        tape = write_tape(self.d, "19XXTE 1.6", "te.tape")
        r = self.setup_slot(tape)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("19XXTE 1.6.z64", r.stderr)
        self.assertIn("template", r.stderr)
        put(os.path.join(self.template, self.rom_dir, "19XXTE 1.6.z64"), rom_bytes("te16"))
        r = self.setup_slot(tape)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(get(os.path.join(self.slot, self.rom_dir, "19XXTE 1.6.z64")), rom_bytes("te16"))
        self.assertFalse(os.path.exists(cache))           # the emulator has to list the ROMs again


class SessionListRom(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="slrom-")
        for i, game in enumerate((J_KREC, "Super Smash Bros. (U) [!]", "19XXTE 1.6", "SmashRemix2.0.1")):
            with open(os.path.join(self.d, "60aaaaa%d0102.krec" % i), "wb") as f:
                f.write(make_pj64k([inp(block(), block())], game=game, stamp=0x60AAAAA0 + i))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def scan(self, *args):
        out = os.path.join(self.d, "part.json")
        with redirect_stdout(io.StringIO()):
            sessionlist.main(["scan", self.d, "--out", out] + list(args))
        with open(out) as f:
            part = json.load(f)
        return [e["rom"] for e in part["sessions"]], len(part["excluded"])

    def test_default_is_j_and_others_can_be_asked_for(self):
        self.assertEqual(self.scan(), (["j"], 3))
        self.assertEqual(self.scan("--rom", "na"), (["na"], 3))
        self.assertEqual(self.scan("--rom", "na,te16"), (["na", "te16"], 2))
        self.assertEqual(self.scan("--rom", "all"), (["j", "na", "te16"], 1))

    def test_lists_without_rom_still_merge(self):
        out = sessionlist.merge([{"sessions": [{"id": "a", "file": "a.krec", "size": 1, "sha256": "0", "stamp": 1,
                                                "date": "d", "layout": "KRC1", "players": 2, "frames": 60}]}])
        self.assertEqual(len(out["sessions"]), 1)


class Reports(unittest.TestCase):
    def test_manifest_sidecar_and_csv_say_which_rom(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "60aaaaaa0102.krec")
            with open(path, "wb") as f:
                f.write(krec("19XXTE 1.6"))
            out = os.path.join(d, "out")
            man = run_krec.run_krec("60aaaaaa0102", 1, out, None, launcher=test_runner.StubLauncher(["empty"]),
                                    source={"path": path, "file": os.path.basename(path)})
            self.assertEqual((man["status"], man["rom"]), ("completed", "te16"), man)

            def load(name):
                with open(os.path.join(out, "60aaaaaa0102", name), encoding="utf-8") as f:
                    return json.load(f)
            self.assertEqual(load("manifest.json")["rom"], "te16")
            self.assertEqual(load("krec.json")["session"]["rom"], "te16")
            rom = load("sidecar.json")["rom"]
            self.assertEqual((rom["profile"], rom["good_name"]), ("te16", "19XX TE 1.6"))
            run_batch.write_manifest_csv(out)
            with open(os.path.join(out, "manifest.csv"), encoding="utf-8") as f:
                self.assertEqual([r["rom"] for r in csv.DictReader(f)], ["te16"])


START = 0x10000000


def quiet_tape(presses, n=3000, moving=1500):
    """2 players' controller words: stick motion for `moving` frames, then quiet. presses: (frame, port, length)."""
    rows = [[((f * 7) % 100) << 8 if f < moving else 0, 0] for f in range(n)]
    for frame, port, length in presses:
        for f in range(frame, frame + length):
            rows[f][port] |= START
    return rows


class RemixMatches(unittest.TestCase):
    def match(self, layout, good_name, hold):
        sim = fakejp.new_sim(addrs=ssb.NA, remix_layout=layout)
        scenarios.remix_session(sim, layout)
        m = sim.rec.matches[0]
        source, (toggles, panels, mode) = m["remix_settings"]
        toggles[rmgr.REMIX_HOLD_TO_PAUSE] = hold
        return rmgr.parse(rmgr_write.serialize_rmgr(m, {"good_name": good_name}))

    def test_the_file_says_how_long_start_is_held(self):
        for hold, frames in ((0, 1), (1, 31)):
            m = self.match(remix.REMIX_200, "SmashRemix2.0.0", hold)
            self.assertEqual(m.start_hold, frames)
            self.assertNotIn(rmgr.EV_REMIX_SETTINGS, m.unknown_events)

    def test_remix_stages_and_characters_are_valid_only_there(self):
        m = self.match(remix.REMIX_200, "SmashRemix2.0.0", 0)          # stage 0x5A, characters 0x1D and 0x49
        check_ = lambda s, key: verdict.invalid_settings(s, m.slot_types, roms.PROFILES[key])
        self.assertIsNone(check_(m.settings, "remix200"))
        self.assertIn("stage", check_(m.settings, "na"))
        self.assertIn("character", check_(dict(m.settings, stage=6), "na"))
        self.assertIsNone(check_(dict(m.settings, characters=[0x59, 0, 0, 0]), "remix152"))
        for character in (0x5A, 0x1B, 0x1C):
            self.assertIn("character", check_(dict(m.settings, characters=[character, 0, 0, 0]), "remix152"))


class HoldToPause(unittest.TestCase):
    QUIT = [(600, 0, 40), (700, 1, 1)]

    def rows(self, presses):
        rows = quiet_tape(presses)
        rows[700][0] |= 0xE0100000                        # A+B+Z+R while paused
        return rows

    def test_vanilla_pauses_on_the_press_and_19xxte_on_the_31st_frame(self):
        rows = self.rows([(600, 0, 40)])
        self.assertEqual(check.estimate_match_length(rows, 2, 0), (600, "abort"))
        self.assertEqual(check.estimate_match_length(rows, 2, 0, start_hold=31), (630, "abort"))

    def test_a_short_press_does_not_pause_19xxte(self):
        rows = self.rows([(600, 0, 30)])
        self.assertEqual(check.estimate_match_length(rows, 2, 0), (600, "abort"))
        self.assertEqual(check.estimate_match_length(rows, 2, 0, start_hold=31)[1], "quiet")

    def test_start_burst_counts_only_presses_long_enough_to_pause(self):
        taps = quiet_tape([(1100, 0, 1), (1140, 0, 1)])
        self.assertEqual(check.start_burst_after_end(taps, 2, 0, 1000, 1500), 1100)
        self.assertIsNone(check.start_burst_after_end(taps, 2, 0, 1000, 1500, start_hold=31))
        holds = quiet_tape([(1100, 0, 35), (1150, 0, 35)])
        self.assertEqual(check.start_burst_after_end(holds, 2, 0, 1000, 1500, start_hold=31), 1100)


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import keil_build


ARM_NOOP = """*** Using Compiler 'V5.06 update 6 (build 750)', folder: 'ARMCC/Bin'
Build target 'Debug'
"Objects/app.axf" - 0 Error(s), 0 Warning(s).
Build Time Elapsed:  00:00:01
"""
ARM_REBUILD = ARM_NOOP.replace("Build target", "Rebuild target").replace(
    '"Objects/app.axf"', 'linking...\nFromELF: creating hex file...\n"Objects/app.axf"'
)
C51_OK = """Rebuild target 'Debug'
compiling main.c...
linking...
*** WARNING L16: UNCALLED SEGMENT, IGNORED FOR OVERLAY PROCESS
Program Size: data=9.0 xdata=0 code=118
creating hex file from "Objects/app"...
"Objects/app" - 0 Error(s), 2 Warning(s).
"""
C51_FAILED = """Build target 'Debug'
compiling main.c...
main.c(16): error C320: fixture
Target not created.
"""
ARTIFACT_KEYS = {"hex_file", "debug_file", "flash_file", "axf_file", "bin_file", "elf_file"}


class KeilBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.home = self.workspace / "_isolated_home"
        self.home.mkdir()
        env_patch = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        if os.name == "nt":
            drive, rest = os.path.splitdrive(str(self.home))
            env_patch["HOMEDRIVE"] = drive
            env_patch["HOMEPATH"] = rest
        self._env_clean = patch.dict(os.environ, env_patch, clear=False)
        self._env_clean.start()
        self.addCleanup(self._env_clean.stop)
        prev_cfg = os.environ.pop("EMBEDDEDSKILLS_CONFIG", None)
        if prev_cfg is not None:
            self.addCleanup(os.environ.__setitem__, "EMBEDDEDSKILLS_CONFIG", prev_cfg)
        self.uv4 = self.workspace / "UV4.exe"
        self.uv4.touch()
        self.project = self.workspace / "demo.uvprojx"
        self.output = self.workspace / "Objects"
        self.output.mkdir()
        self.hex = self.output / "app.hex"
        self.axf = self.output / "app.axf"
        self.flags = []
        self.logs = []
        self.write_project()

    def write_project(self, project=None, create_hex=True, names=("Debug",), output_name="app"):
        project = project or self.project
        options = "".join(
            f"<Target><TargetName>{name}</TargetName><TargetOption><TargetCommonOption>"
            f"<OutputDirectory>Objects</OutputDirectory><OutputName>{output_name}</OutputName>"
            f"<CreateExecutable>1</CreateExecutable><CreateHexFile>{int(create_hex)}</CreateHexFile>"
            f"</TargetCommonOption></TargetOption></Target>"
            for name in names
        )
        project.write_text(f"<Project><Targets>{options}</Targets></Project>", encoding="utf-8")

    def cli(self, action, *, rc=0, log=ARM_REBUILD, write=None, target="Debug",
            project=None, log_dir="logs", flags=(), interrupted=None):
        def uv4(argv, **kwargs):
            self.flags.append(argv[1])
            path = Path(argv[argv.index("-o") + 1])
            self.logs.append(path)
            if interrupted:
                raise interrupted
            if log is not None:
                path.write_text(log, encoding="utf-8")
            if write:
                write()
            return subprocess.CompletedProcess(argv, rc, "", "")

        args = ["keil_build.py", action, "--uv4", str(self.uv4),
                "--project", str(project or self.project), "--workspace",
                str(self.workspace), "--log-dir", log_dir, "--json", *flags]
        if target is not None:
            args.extend(["--target", target])
        capture = io.StringIO()
        with patch.object(sys, "argv", args), patch.object(keil_build.shutil, "which", return_value=str(self.uv4)), \
                patch.object(keil_build.subprocess, "run", side_effect=uv4), contextlib.redirect_stdout(capture):
            try:
                keil_build.main()
            except SystemExit as exc:
                self.assertEqual(exc.code, 1)
        return json.loads(capture.getvalue())

    def firmware(self):
        self.hex.write_bytes(b"hex fixture")
        self.axf.write_bytes(b"axf fixture")

    def good_build(self, **kwargs):
        return self.cli("rebuild", write=self.firmware, **kwargs)

    def assert_no_firmware(self, result):
        for section in ("artifacts", "details"):
            self.assertFalse(ARTIFACT_KEYS.intersection(result.get(section, {})), result)

    def assert_flash_blocked(self, **kwargs):
        before = len(self.flags)
        result = self.cli("flash", **kwargs)
        self.assertEqual(result["status"], "error", result)
        self.assertEqual(result["error"]["code"], "build_not_clean", result)
        self.assertEqual(len(self.flags), before, "the UV4 stub must not receive a flash command")

    def test_hex_disabled_does_not_publish_retained_hex(self):
        self.firmware()
        self.write_project(create_hex=False)
        result = self.cli("rebuild", log=ARM_REBUILD.replace("FromELF: creating hex file...\n", ""),
                          write=lambda: self.axf.write_bytes(b"new axf"))
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("hex_file", result["details"])
        self.assertEqual(Path(result["artifacts"]["flash_file"]), self.axf)

    def test_empty_output_name_uses_uv4s_extension_only_files(self):
        self.write_project(output_name="")
        self.axf = self.output / ".axf"
        self.hex = self.output / ".hex"
        result = self.good_build(log=ARM_REBUILD.replace("Objects/app.axf", "Objects/.axf"))
        self.assertEqual(Path(result["artifacts"]["axf_file"]), self.axf)
        self.assertEqual(Path(result["artifacts"]["hex_file"]), self.hex)
        unrelated = self.output / "notes.txt"
        unrelated.touch()
        self.cli("clean")
        self.assertFalse(self.axf.exists())
        self.assertFalse(self.hex.exists())
        self.assertTrue(unrelated.exists())

    def test_failure_hides_paths_and_blocks_older_success(self):
        self.good_build()
        result = self.cli("build", rc=2, log=C51_FAILED)
        self.assertEqual(result["status"], "error")
        self.assert_no_firmware(result)
        self.assert_flash_blocked(log_dir="logs")

    def test_failed_attempt_cannot_be_escaped_with_another_log_dir(self):
        self.good_build()
        self.cli("build", rc=2, log=C51_FAILED, log_dir="other")
        self.assert_flash_blocked(log_dir="logs")

    def test_no_log_truncated_log_and_no_fresh_log_are_errors(self):
        self.good_build()
        self.cli("build", log=ARM_NOOP)
        for log in (None, "Build target 'Debug'\ncompiling main.c...\n"):
            with self.subTest(log=log):
                result = self.cli("build", log=log)
                self.assertEqual(result["status"], "error", result)
                self.assert_no_firmware(result)
                self.assert_flash_blocked()

    def test_noop_reuses_only_the_verified_artifact(self):
        self.good_build()
        before = self.hex.stat().st_mtime_ns
        result = self.cli("build", log=ARM_NOOP)
        self.assertEqual(self.hex.stat().st_mtime_ns, before)
        self.assertEqual(Path(result["artifacts"]["flash_file"]), self.hex)
        self.assertEqual(len(set(self.logs)), len(self.logs))

    def test_first_noop_does_not_adopt_existing_files(self):
        self.firmware()
        result = self.cli("build", log=ARM_NOOP)
        self.assertEqual(result["status"], "ok")
        self.assert_no_firmware(result)
        self.assert_flash_blocked()

    def test_identical_rebuild_with_generation_evidence(self):
        self.good_build()
        previous = self.hex.read_bytes()
        stamp = self.hex.stat().st_mtime_ns

        def write_same_bytes():
            self.firmware()
            os.utime(self.hex, ns=(stamp, stamp))

        result = self.cli("rebuild", write=write_same_bytes)
        self.assertEqual(previous, self.hex.read_bytes())
        self.assertEqual(Path(result["artifacts"]["flash_file"]), self.hex)

    def test_c51_warning_success_and_failure_without_summary(self):
        self.project = self.workspace / "demo.uvproj"
        self.write_project()
        program = self.output / "app"

        def c51_firmware():
            self.hex.write_bytes(b"c51 hex")
            program.write_bytes(b"c51 executable")

        result = self.cli("rebuild", rc=1, log=C51_OK, write=c51_firmware)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["metrics"]["warnings"], 2)
        self.assertEqual(Path(result["artifacts"]["flash_file"]), self.hex)
        failure = self.cli("build", rc=2, log=C51_FAILED)
        self.assertEqual(failure["status"], "error")
        self.assert_no_firmware(failure)
        self.assert_flash_blocked()

    def test_same_stem_and_other_target_cannot_share_an_attempt(self):
        self.write_project(names=("Debug", "Release"))
        self.good_build()
        other = self.workspace / "second" / self.project.name
        other.parent.mkdir()
        self.write_project(project=other)
        self.assert_flash_blocked(project=other)
        self.assert_flash_blocked(target="Release")
        previous = len(self.flags)
        result = self.cli("build", target="wrong")
        self.assertEqual(result["status"], "error")
        self.assertEqual(len(self.flags), previous)
        fresh = self.workspace / "fresh" / self.project.name
        fresh.parent.mkdir()
        self.write_project(project=fresh, names=("Debug", "Release"))
        ambiguous = self.cli("build", target=None, project=fresh)
        self.assertEqual(ambiguous["status"], "error")

    def test_flash_gate_revalidates_firmware_and_project(self):
        for action in ("overwrite", "delete", "configuration"):
            with self.subTest(action=action):
                self.write_project()
                self.good_build()
                if action == "overwrite":
                    before = self.hex.stat()
                    self.hex.write_bytes(b"bad fixture")
                    os.utime(self.hex, ns=(before.st_atime_ns, before.st_mtime_ns))
                elif action == "delete":
                    self.hex.unlink()
                else:
                    self.write_project(create_hex=False)
                self.assert_flash_blocked()

    def test_mock_flash_accepts_current_native_executable_and_keeps_result_keys(self):
        result = self.good_build()
        self.assertEqual(result["state"]["updated_keys"], ["last_build"])
        result = self.cli("flash", log=None)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(self.flags[-1], "-f")
        self.assertEqual(Path(result["artifacts"]["flash_file"]), self.hex)

    def test_explicit_log_about_other_target_cannot_publish_firmware(self):
        result = self.good_build(log=ARM_REBUILD.replace("'Debug'", "'Release'"))
        self.assertEqual(result["error"]["code"], "build_log_unverified")
        self.assert_no_firmware(result)

    def test_corrupt_record_cannot_validate_missing_firmware(self):
        self.good_build()
        state_path = self.workspace / ".embeddedskills" / "state" / "keil.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        record = next(iter(state["build_attempts"].values()))["Debug"]
        record["fingerprints"]["axf_file"] = None
        self.axf.unlink()
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self.assert_flash_blocked()

    def test_rebuild_does_not_reuse_untouched_firmware_without_generation_evidence(self):
        self.good_build()
        result = self.cli("rebuild", log=ARM_NOOP.replace("Build target", "Rebuild target"))
        self.assertEqual(result["status"], "ok")
        self.assert_no_firmware(result)
        self.assert_flash_blocked()

    def test_armclang_completion_keeps_warning_success_and_native_output(self):
        log = ARM_REBUILD.replace("V5.06 update 6 (build 750)", "V6.18").replace("0 Warning(s)", "1 Warning(s)")
        result = self.good_build(rc=1, log=log)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["metrics"]["warnings"], 1)
        self.assertEqual(Path(result["artifacts"]["flash_file"]), self.hex)

    def test_target_not_created_with_zero_exit_does_not_publish_firmware(self):
        result = self.good_build(log=ARM_REBUILD + "Target not created.\n")
        self.assertEqual(result["error"]["code"], "build_log_unverified")
        self.assert_no_firmware(result)
        self.assert_flash_blocked()

    def test_lock_failure_never_dispatches_flash(self):
        self.good_build()
        before = len(self.flags)
        with patch.object(keil_build, "json_write_lock", side_effect=OSError("busy")):
            result = self.cli("flash")
        self.assertEqual(result["error"]["code"], "keil_state_error")
        self.assertEqual(len(self.flags), before)

    def test_timeout_interruption_and_corrupt_state(self):
        self.good_build()
        timed_out = self.cli("build", interrupted=subprocess.TimeoutExpired("fake UV4", 1))
        self.assertEqual(timed_out["error"]["code"], "timeout")
        self.assert_no_firmware(timed_out)
        self.assert_flash_blocked()
        self.good_build()
        with self.assertRaises(KeyboardInterrupt):
            self.cli("build", interrupted=KeyboardInterrupt())
        self.assert_flash_blocked()
        self.good_build()
        state = self.workspace / ".embeddedskills" / "state" / "keil.json"
        state.write_text("[invalid JSON", encoding="utf-8")
        self.assert_flash_blocked()

    def test_clean_and_clean_first_invalidate_sibling_target(self):
        self.write_project(names=("Debug", "Release"))
        for action, flags in (("clean", ()), ("rebuild", ("--clean-first",))):
            with self.subTest(action=action):
                self.good_build(log=ARM_REBUILD.replace("'Debug'", "'Release'"), target="Release")
                result = self.cli(action, flags=flags, write=self.firmware)
                self.assertEqual(result["status"], "ok")
                if action == "clean":
                    self.assert_no_firmware(result)
                self.assert_flash_blocked(target="Release")


if __name__ == "__main__":
    unittest.main()

import asyncio
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package_release import build_archives


ROOT = Path(__file__).resolve().parents[3]
ENTRYPOINTS = {
    "can": ("can_decode.py", ["--json"]),
    "eide": ("eide_build.py", ["build", "--builder-exe", "skill-test-missing", "--json"]),
    "gcc": ("gcc_size.py", ["analyze", "--elf", "missing.elf", "--json"]),
    "jlink": ("jlink_exec.py", ["flash", "--json"]),
    "keil": ("keil_build.py", ["build", "--uv4", "skill-test-missing", "--json"]),
    "net": ("net_ping.py", ["--json"]),
    "openocd": ("openocd_run.py", ["flash", "--json"]),
    "probe-rs": ("probe_rs_exec.py", ["list", "--exe", "skill-test-missing", "--json"]),
    "serial": ("serial_send.py", ["--json"]),
    "terminal": ("terminal.py", ["--json", "exec", "local", "--", "skill-test-missing"]),
    "workflow": ("workflow.py", ["plan", "--json", "--workspace", "missing"]),
}


class StandaloneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory(prefix="embeddedskills isolated ")
        cls.addClassCleanup(temporary.cleanup)
        cls.base = Path(temporary.name)
        cls.skills = {}
        for zip_path in build_archives(ROOT, cls.base / "archives", "standalone"):
            if zip_path.name == "embeddedskills-standalone.zip":
                continue
            name = zip_path.name.removeprefix("embeddedskills-").removesuffix("-standalone.zip")
            parent = cls.base / "install" / name
            with ZipFile(zip_path) as archive:
                archive.extractall(parent)
            cls.skills[name] = parent / name

    def setUp(self):
        temporary = TemporaryDirectory(prefix="workspace ", dir=self.base)
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        home_temp = TemporaryDirectory(prefix="home ", dir=self.base)
        self.addCleanup(home_temp.cleanup)
        self.home = Path(home_temp.name).resolve()

    def isolated_env(self, extra: dict | None = None) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.upper().startswith("PYTHON") and key.upper() != "EMBEDDEDSKILLS_CONFIG"
        }
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["HOME"] = str(self.home)
        if os.name == "nt":
            env["USERPROFILE"] = str(self.home)
            drive, rest = os.path.splitdrive(str(self.home))
            if drive:
                env["HOMEDRIVE"] = drive
                env["HOMEPATH"] = rest
            else:
                env.pop("HOMEDRIVE", None)
                env.pop("HOMEPATH", None)
        if extra:
            for key, value in extra.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = str(value)
        return env

    def write_user_config(self, payload: dict | str) -> Path:
        path = self.home / ".embeddedskills" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=2)
        path.write_text(text, encoding="utf-8")
        return path

    def cli(self, skill, script, *args, env_extra: dict | None = None):
        env = self.isolated_env(env_extra)
        return subprocess.run([sys.executable, str(self.skills[skill] / "scripts" / script), *map(str, args)],
                              cwd=self.workspace, env=env, text=True, encoding="utf-8",
                              capture_output=True, timeout=25)

    def json_cli(self, skill, script, *args, success=True, env_extra: dict | None = None):
        call = self.cli(skill, script, *args, env_extra=env_extra)
        self.assertEqual(call.returncode == 0, success, (call.stdout, call.stderr))
        payload = json.loads(call.stdout)
        self.assertTrue({"status", "action", "summary", "details"} <= payload.keys(), payload)
        self.assertTrue(payload["summary"])
        self.assertEqual(payload["status"], "ok" if success else "error")
        if not success:
            self.assertTrue({"code", "message"} <= payload["error"].keys())
        return payload

    def terminal(self, *args, success=True, config=None):
        prefix = ["--workspace", self.workspace, "--json"]
        if config:
            prefix.extend(["--ssh-config", config])
        return self.json_cli("terminal", "terminal.py", *prefix, *args, success=success)

    def test_each_package_help_and_failure(self):
        self.assertEqual(set(self.skills), set(ENTRYPOINTS))
        for skill, (entry, args) in ENTRYPOINTS.items():
            scripts = self.skills[skill] / "scripts"
            parent_contents = {entry.name for entry in self.skills[skill].parent.iterdir()}
            self.assertEqual(parent_contents, {skill, "LICENSE"})
            for script in sorted(scripts.glob("*.py")):
                if "if __name__" not in script.read_text(encoding="utf-8"):
                    continue
                if script.name in {"terminal_sessions.py"}:
                    continue
                with self.subTest(skill=skill, entry=script.name):
                    response = self.cli(skill, script.name, "--help")
                    self.assertEqual(response.returncode, 0, response.stderr)
                    self.assertIn("usage:", response.stdout.lower())
                    self.json_cli(skill, script.name, "--unknown-skill-test-option", "--json", success=False)
            with self.subTest(skill=skill, entry=entry, failure=True):
                self.json_cli(skill, entry, *args, success=False)

    def test_local_commands_sessions_hex_timeout_and_log(self):
        result = self.terminal("exec", "local", "--", sys.executable, "-c", "print(42)")
        self.assertEqual(result["details"]["stdout"].strip(), "42")
        result = self.terminal("exec", "local", "--timeout", "0.1", "--", sys.executable,
                               "-c", "import time; time.sleep(20)", success=False)
        self.assertEqual(result["error"]["code"], "timeout")

        log = self.workspace / "capture.bin"
        self.terminal("start", "local", "--name", "echo", "--log", log, "--", sys.executable, "-u", "-c",
                      "import sys\nfor line in sys.stdin.buffer:\n sys.stdout.buffer.write(line); sys.stdout.buffer.flush()")
        try:
            self.terminal("start", "local", "--name", "echo", success=False)
            response = self.terminal("read", "echo", "--timeout", "0.05")
            self.assertTrue(response["details"]["timed_out"])
            self.terminal("send", "echo", "FF A0", "--hex", "--eol", "lf")
            response = self.terminal("read", "echo", "--timeout", "2", "--hex")
            self.assertEqual(response["details"]["hex"], "ff a0 0a")
            self.assertTrue(self.terminal("status", "echo")["details"]["alive"])
            self.assertEqual(log.read_bytes(), b"\xff\xa0\n")
        finally:
            self.terminal("stop", "echo")
        self.assertIn("session_not_found", self.terminal("status", "echo", success=False)["error"]["code"])

    def test_serial_scan_exclusive_open_hex_and_logging(self):
        test_source = r"""
import io, os, sys
from unittest.mock import MagicMock, patch
sys.path.insert(0, sys.argv[1])
import terminal_sessions as sessions
import terminal_transport as transport
import terminal
port = MagicMock(device="TEST", description="Simulated", hwid="TEST")
options = {"backend": "serial", "name": "board", "port": "TEST", "baudrate": 115200,
           "parity": "N", "bytesize": 8, "stopbits": 1}
serial, lister = MagicMock(), MagicMock()
lister.comports.return_value = [port]
with patch.object(transport, "serial_module", return_value=(serial, lister)):
    assert transport.scan_serial()[0]["port"] == "TEST"
    serial.Serial.side_effect = PermissionError("port in use")
    try:
        sessions.Session(options, None)
    except sessions.TerminalError as exc:
        assert exc.code == "serial_open_failed", exc
    else:
        raise AssertionError("port should be unavailable")
    serial.Serial.side_effect = None
    serial.Serial.return_value.read.return_value = b""
    with patch.object(transport.threading.Thread, "start"), patch.object(transport.threading.Thread, "join"):
        log = io.BytesIO()
        session = sessions.Session(options, log)
        if os.name != "nt":
            assert serial.Serial.call_args.kwargs["exclusive"] is True
        with patch.object(sessions, "MAX_BUFFER", 2):
            session.receive(bytes.fromhex("AA FF 01"))
        response = session.handle({"action": "read", "timeout": 0, "hex": True})
        assert response["details"]["hex"] == "ff 01"
        assert response["details"]["dropped_bytes"] == 1
        assert log.getvalue() == bytes.fromhex("AA FF 01")
        with patch.object(sessions, "call", side_effect=lambda _, action, **data: session.handle({"action": action, **data})):
            terminal.transmit({}, "FE", "utf-8", "crlf", hex_mode=True)
        serial.Serial.return_value.write.assert_called_once_with(b"\xfe\r\n")
        session.close()
"""
        args = [sys.executable, "-I", "-B", "-c", test_source, str(self.skills["terminal"] / "scripts")]
        response = subprocess.run(args, cwd=self.workspace, env=self.isolated_env(), capture_output=True, text=True, timeout=15)
        self.assertEqual(response.returncode, 0, response.stderr)

    def test_workflow_discovers_and_plans_three_build_backends_read_only(self):
        projects = self.workspace
        (projects / "gcc").mkdir()
        (projects / "gcc" / "CMakeLists.txt").touch()
        (projects / "gcc" / "CMakePresets.json").write_text(json.dumps({
            "version": 3,
            "configurePresets": [{"name": "configure", "generator": "Ninja", "binaryDir": "build"}],
            "buildPresets": [{"name": "debug", "configurePreset": "configure"}],
        }), encoding="utf-8")
        (projects / "board.uvprojx").write_text("<Project/>", encoding="utf-8")
        (projects / "eide" / ".eide").mkdir(parents=True)
        (projects / "eide" / ".eide" / "eide.yml").touch()
        params = projects / "eide" / "build" / "debug" / "builder.params"
        params.parent.mkdir(parents=True)
        params.write_text("{}", encoding="utf-8")
        self.write_user_config({"tools": {name: sys.executable for name in (
            "cmake", "uv4", "unify_builder", "openocd", "probe_rs", "gdb")}})
        snapshot = sorted((file.relative_to(projects), file.read_bytes()) for file in projects.rglob("*") if file.is_file())

        def call(action, *args):
            return self.json_cli("workflow", "workflow.py", action, "--json", *args)["details"]

        ambiguous = call("plan")["steps"][0]
        self.assertEqual(set(ambiguous["candidates"]), {"gcc", "keil", "eide"})
        self.assertEqual(ambiguous["status"], "blocked")
        for backend, expected in (("gcc", [["--preset", "configure"], ["--build", "--preset", "debug"]]),
                                  ("keil", [["-b", str(projects / "board.uvprojx"), "-j0", "-t", "debug"]]),
                                  ("eide", [["build", "--params-file", str(params)]])):
            step = call("plan", "--build-backend", backend, "--build-profile", "debug")["steps"][0]
            self.assertEqual(step["status"], "ready", step)
            self.assertEqual([command["argv"][1:] for command in step["commands"]], expected)
        self.assertTrue(call("diagnose")["issues"])
        self.assertEqual(snapshot, sorted((file.relative_to(projects), file.read_bytes())
                                          for file in projects.rglob("*") if file.is_file()))
        self.assertFalse((projects / ".embeddedskills").exists())

    def test_workflow_probe_rs_flash_leaves_elf_format_to_the_chip_default(self):
        config = self.workspace / ".embeddedskills" / "config.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"workflow": {"probe-rs": {"chip": "esp32c3"}}}), encoding="utf-8")
        self.write_user_config({"tools": {"probe_rs": sys.executable}})
        for name, expected in (("app.elf", []), ("app.hex", ["--binary-format", "hex"])):
            with self.subTest(name=name):
                firmware = self.workspace / name
                firmware.touch()
                steps = self.json_cli("workflow", "workflow.py", "plan", "--json", "--build-backend", "gcc",
                                      "--firmware", str(firmware), "--flash-backend", "probe-rs")["details"]["steps"]
                flash, = [step for step in steps if step["stage"] == "flash"]
                self.assertEqual(flash["status"], "ready", flash)
                self.assertEqual(flash["commands"][0]["argv"][1:], [
                    "download", "--non-interactive", "--chip", "esp32c3", *expected, str(firmware)])

    def test_eide_project_config_precedes_machine_defaults_and_preserves_error_exit(self):
        path = self.workspace / ".embeddedskills" / "config.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"eide": {"project": "selected", "config": "Selected"}}), encoding="utf-8")
        self.write_user_config({"tools": {"unify_builder": sys.executable}})
        source = r"""
import sys
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import eide_build

def mock_builder(**args):
    assert Path(args["project"]) == Path.cwd().resolve() / "selected", args
    assert args["config"] == "Selected", args
    return {"status": "error", "error": {"code": "simulated_build_failure", "message": "mock failure"}}

sys.argv = ["eide_build.py", "build", "--json"]
with patch.object(eide_build, "run_builder", side_effect=mock_builder):
    eide_build.main()
"""
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", source, str(self.skills["eide"] / "scripts")],
                              cwd=self.workspace, env=self.isolated_env(), capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertTrue(proc.stdout, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["error"]["code"], "simulated_build_failure")

    def test_skill_states_are_independent(self):
        for name in ENTRYPOINTS.keys() - {"terminal", "workflow"}:
            with self.subTest(skill=name):
                prefix = name.replace("-", "_")
                scripts = str(self.skills[name] / "scripts")
                source = (
                    "import sys, pathlib, importlib; sys.path.insert(0, sys.argv[1]); "
                    "module = importlib.import_module(sys.argv[2]); "
                    "module.save_workspace_state({'last_build': {'provider': sys.argv[3]}}, sys.argv[4]); "
                    "assert module.load_workspace_state(sys.argv[4])['last_build']['provider'] == sys.argv[3]"
                )
                proc = subprocess.run([sys.executable, "-I", "-B", "-c", source, scripts,
                                       f"{prefix}_runtime", name, str(self.workspace)],
                                      cwd=self.workspace, env=self.isolated_env(), capture_output=True, timeout=15)
                self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ENTRYPOINTS.keys() - {"terminal", "workflow"}:
            path = self.workspace / ".embeddedskills" / "state" / f"{name}.json"
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["last_build"]["provider"], name)

    def test_skill_project_config_updates_from_separate_processes(self):
        source = (
            "import sys, importlib; sys.path.insert(0, sys.argv[1]); "
            "module = importlib.import_module(sys.argv[2]); "
            "[module.save_project_config(sys.argv[3], {'setting': i}) for i in range(20)]"
        )
        processes = [subprocess.Popen([sys.executable, "-I", "-B", "-c", source,
                                       str(self.skills[name] / "scripts"), f"{name}_runtime", str(self.workspace)],
                                      cwd=self.workspace, env=self.isolated_env(), stderr=subprocess.PIPE) for name in ("can", "serial")]
        for process in processes:
            _, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, stderr)
        path = self.workspace / ".embeddedskills" / "config.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")),
                         {"can": {"setting": 19}, "serial": {"setting": 19}})

    @unittest.skipUnless(importlib.util.find_spec("asyncssh") and shutil.which("ssh") and shutil.which("scp"),
                         "需要 AsyncSSH 和 OpenSSH 客户端")
    def test_loopback_ssh_commands_session_transfer_and_tunnel(self):
        import asyncssh

        async def exercise():
            identity = asyncssh.generate_private_key("ssh-ed25519")
            host = asyncssh.generate_private_key("ssh-ed25519")
            identity_path = self.workspace / "identity"
            identity.write_private_key(identity_path)
            if os.name == "nt":
                token = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"])
                sid = re.search(rb"S-1-[0-9-]+", token)[0].decode("ascii")
                subprocess.run(["icacls", str(identity_path), "/inheritance:r", "/grant:r", f"*{sid}:(R,W)"],
                               check=True, capture_output=True)
                subprocess.run(["icacls", str(identity_path), "/remove", "*S-1-3-4"],
                               check=True, capture_output=True)
            else:
                identity_path.chmod(0o600)
            known = self.workspace / "known_hosts"
            config = self.workspace / "ssh_config"
            sftp_root = self.workspace / "remote"
            sftp_root.mkdir()

            class Server(asyncssh.SSHServer):
                def public_key_auth_supported(self):
                    return True

                def validate_public_key(self, username, key):
                    return username == "tester" and key == identity.convert_to_public()

                def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
                    return dest_host == "127.0.0.1" and dest_port == echo_port

            class SftpServer(asyncssh.SFTPServer):
                def exit(self):
                    self.channel.exit(0)

            async def process_handler(process):
                if process.command:
                    process.stdout.write("os=TestOS\n" if "value os" in process.command else "remote command ran\n")
                    process.exit(0)
                    return
                process.stdout.write("ready\n")
                async for line in process.stdin:
                    process.stdout.write("echo " + line.strip() + "\n")
                process.exit(0)

            async def echo(reader, writer):
                try:
                    if data := await reader.read(4096):
                        writer.write(data)
                        await writer.drain()
                finally:
                    writer.close()

            echo_server = await asyncio.start_server(echo, "127.0.0.1", 0)
            echo_port = echo_server.sockets[0].getsockname()[1]
            ssh_server = await asyncssh.listen(
                "127.0.0.1", 0, server_factory=Server, server_host_keys=[host],
                process_factory=process_handler,
                sftp_factory=lambda channel: SftpServer(channel, chroot=os.fsencode(sftp_root)),
            )
            ssh_port = ssh_server.get_port()
            known.write_bytes(f"[127.0.0.1]:{ssh_port} ".encode() + host.export_public_key())
            config.write_text(f'Host test\n    HostName 127.0.0.1\n    User tester\n    Port {ssh_port}\n'
                              f'    IdentityFile "{identity_path.as_posix()}"\n'
                              f'    UserKnownHostsFile "{known.as_posix()}"\n', encoding="utf-8")

            async def term(*args, success=True):
                return await asyncio.to_thread(self.terminal, *args, success=success, config=config)

            try:
                resolved = await term("ssh", "hosts", "resolve", "test")
                self.assertEqual(resolved["details"]["host"]["alias"], "test")
                response = await term("exec", "ssh", "test", "sample")
                self.assertIn("remote command ran", response["details"]["stdout"])
                self.assertEqual((await term("ssh", "probe", "test"))["details"]["environment"]["os"], "TestOS")
                await term("start", "ssh", "test", "--name", "failed", "--known-hosts-file", self.workspace / "unknown",
                           success=False)
                self.assertEqual((await term("status", "failed", success=False))["error"]["code"], "session_not_found")
                await term("start", "ssh", "test", "--name", "ssh-test")
                try:
                    await term("send", "ssh-test", "hello", "--eol", "lf")
                    output = ""
                    for _ in range(4):
                        output += (await term("read", "ssh-test", "--timeout", "1"))["details"]["text"]
                        if "echo hello" in output:
                            break
                    self.assertIn("echo hello", output)
                finally:
                    await term("stop", "ssh-test")

                uploaded = self.workspace / "upload local.bin"
                uploaded.write_bytes(b"\x00ssh\xff")
                await term("ssh", "upload", "test", uploaded, "/remote copy.bin")
                downloaded = self.workspace / "download local.bin"
                await term("ssh", "download", "test", downloaded, "/remote copy.bin")
                self.assertEqual(downloaded.read_bytes(), uploaded.read_bytes())

                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", 0))
                    local_port = probe.getsockname()[1]
                await term("ssh", "tunnel", "start", "test", "--name", "forward",
                           "--local-port", local_port, "--remote-port", echo_port)
                try:
                    self.assertTrue((await term("ssh", "tunnel", "status", "--name", "forward"))["details"]["alive"])
                    reader, writer = await asyncio.open_connection("127.0.0.1", local_port)
                    writer.write(b"forward")
                    await writer.drain()
                    self.assertEqual(await asyncio.wait_for(reader.readexactly(7), 5), b"forward")
                    writer.close()
                    await writer.wait_closed()
                finally:
                    await term("ssh", "tunnel", "stop", "--name", "forward")
            finally:
                ssh_server.close()
                await ssh_server.wait_closed()
                echo_server.close()
                await echo_server.wait_closed()

        asyncio.run(exercise())

    def test_user_config_alignment_strict_validation_and_no_legacy_skill_dir_fallback(self):
        # 1. When ~/.embeddedskills/config.json does NOT exist, <SKILL_DIR>/config.json is STILL ignored
        (self.workspace / "board.uvprojx").write_text("<Project><Targets><Target><TargetName>Debug</TargetName></Target></Targets></Project>", encoding="utf-8")
        legacy_file = self.skills["workflow"] / "config.json"
        legacy_file.write_text(json.dumps({"tools": {"uv4": sys.executable}}), encoding="utf-8")
        self.addCleanup(lambda: legacy_file.unlink(missing_ok=True))

        empty_path = self.workspace / "empty_bin"
        empty_path.mkdir()
        no_user_plan = self.json_cli(
            "workflow", "workflow.py", "plan", "--build-backend", "keil", "--json",
            env_extra={"PATH": str(empty_path)},
        )["details"]
        self.assertEqual(no_user_plan["steps"][0]["status"], "blocked", no_user_plan)

        # 2. workflow and direct skill share identical PATH candidates (e.g. gdb-multiarch)
        path_bin = self.workspace / "path_bin"
        path_bin.mkdir()
        fake_openocd = path_bin / ("openocd.bat" if os.name == "nt" else "openocd")
        fake_gdb = path_bin / ("gdb-multiarch.bat" if os.name == "nt" else "gdb-multiarch")
        for stub in (fake_openocd, fake_gdb):
            stub.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
            if os.name != "nt":
                stub.chmod(0o755)

        elf = self.workspace / "app.elf"
        elf.write_bytes(b"elf")
        ws_cfg = self.workspace / ".embeddedskills" / "config.json"
        ws_cfg.parent.mkdir(parents=True, exist_ok=True)
        ws_cfg.write_text(json.dumps({
            "workflow": {
                "debug_backend": "openocd",
                "elf": "app.elf",
                "openocd": {"board": "board/demo.cfg"},
            }
        }), encoding="utf-8")
        path_plan = self.json_cli(
            "workflow", "workflow.py", "plan", "--json",
            env_extra={"PATH": str(path_bin)},
        )["details"]
        oc_debug = [s for s in path_plan["steps"] if s["stage"] == "debug"][0]
        self.assertEqual(oc_debug["status"], "ready", oc_debug)
        self.assertEqual(Path(oc_debug["commands"][0]["argv"][0]).resolve(), fake_openocd.resolve())
        self.assertEqual(Path(oc_debug["commands"][1]["argv"][0]).resolve(), fake_gdb.resolve())

        # 3. Backend skill section overrides top-level tools for both workflow and direct skill
        ws_cfg.write_text(json.dumps({
            "workflow": {
                "debug_backend": "jlink",
                "elf": "app.elf",
                "jlink": {"device": "STM32F407VG"},
            }
        }), encoding="utf-8")
        stub_dir = self.workspace / "stubs"
        stub_dir.mkdir()
        shared_gdb = stub_dir / ("shared-gdb.bat" if os.name == "nt" else "shared-gdb")
        jlink_gdb = stub_dir / ("jlink-gdb.bat" if os.name == "nt" else "jlink-gdb")
        jlink_srv = stub_dir / ("jlink-srv.bat" if os.name == "nt" else "jlink-srv")
        for stub in (shared_gdb, jlink_gdb, jlink_srv):
            stub.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
            if os.name != "nt":
                stub.chmod(0o755)

        self.write_user_config({
            "tools": {"gdb": str(shared_gdb), "jlink_gdbserver": str(jlink_srv)},
            "jlink": {"gdb_exe": str(jlink_gdb)},
        })

        # Empty/whitespace EMBEDDEDSKILLS_CONFIG is treated as unset
        plan = self.json_cli("workflow", "workflow.py", "plan", "--json", env_extra={"EMBEDDEDSKILLS_CONFIG": "   "})["details"]
        debug_step = [s for s in plan["steps"] if s["stage"] == "debug"][0]
        self.assertEqual(debug_step["status"], "ready", debug_step)
        self.assertEqual(Path(debug_step["commands"][0]["argv"][0]).resolve(), jlink_srv.resolve())
        self.assertEqual(Path(debug_step["commands"][1]["argv"][0]).resolve(), jlink_gdb.resolve())

        # 4. Explicit broken override fails fast with non-zero exit & tool_not_found in BOTH workflow and direct skills
        override_cfg = self.workspace / "override.json"
        override_cfg.write_text(json.dumps({
            "tools": {
                "uv4": str(self.workspace / "does-not-exist-uv4.exe"),
                "jlink": str(self.workspace / "does-not-exist-jlink.exe"),
                "jlink_gdbserver": str(self.workspace / "does-not-exist-gdbserver.exe"),
            }
        }), encoding="utf-8")
        err_keil = self.json_cli("keil", "keil_build.py", "build", "--json", success=False,
                                 env_extra={"EMBEDDEDSKILLS_CONFIG": str(override_cfg)})
        self.assertEqual(err_keil["error"]["code"], "tool_not_found")
        err_wf = self.json_cli("workflow", "workflow.py", "plan", "--json", success=False,
                               env_extra={"EMBEDDEDSKILLS_CONFIG": str(override_cfg)})
        self.assertEqual(err_wf["error"]["code"], "tool_not_found")
        err_swo = self.json_cli("jlink", "jlink_swo.py", "--json", success=False,
                                env_extra={"EMBEDDEDSKILLS_CONFIG": str(override_cfg)})
        self.assertEqual(err_swo["error"]["code"], "tool_not_found")

        # 5. Non-executable plain text file (e.g. LICENSE) is rejected as tool_not_found
        plain_file = self.workspace / "LICENSE"
        plain_file.write_text("MIT", encoding="utf-8")
        plain_cfg = self.workspace / "plain_tool.json"
        plain_cfg.write_text(json.dumps({"tools": {"uv4": str(plain_file)}}), encoding="utf-8")
        err_plain = self.json_cli("keil", "keil_build.py", "build", "--config", str(plain_cfg), "--json", success=False)
        self.assertEqual(err_plain["error"]["code"], "tool_not_found", err_plain)

        # 6. CLI --config strict validation: typo section, unknown tools key, mixed keys, duplicate keys, bad version, ambiguous Windows path
        bad_cases = [
            ("typo.json", '{"kiel": {"uv4_exe": "UV4.exe"}}', "invalid_config"),
            ("unknown_tool.json", '{"tools": {"cmkae": "cmake"}}', "invalid_config"),
            ("mixed.json", '{"tools": {"uv4": "UV4.exe"}, "uv4_exe": "UV4.exe"}', "invalid_config"),
            ("dup.json", '{"tools": {"uv4": "a"}, "tools": {"uv4": "b"}}', "invalid_config"),
            ("bool_ver.json", '{"schema_version": true, "tools": {}}', "invalid_config"),
            ("float_ver.json", '{"schema_version": 1.0, "tools": {}}', "invalid_config"),
            ("win_drive_rel.json", json.dumps({"tools": {"uv4": "C:UV4.exe"}}), "invalid_config"),
            ("win_root_rel.json", json.dumps({"tools": {"uv4": r"\tools\UV4.exe"}}), "invalid_config"),
        ]
        for fname, raw, expected_code in bad_cases:
            with self.subTest(case=fname):
                p = self.workspace / fname
                p.write_text(raw, encoding="utf-8")
                res = self.json_cli("keil", "keil_build.py", "build", "--config", str(p), "--json", success=False)
                self.assertEqual(res["error"]["code"], expected_code, (fname, res))
                if fname == "win_root_rel.json":
                    self.assertIn("无盘符根相对路径", res["error"]["message"])

        # 7. Type validation for skill-specific fields (toolchain_prefix, swo_command, operation_mode)
        bad_types_cfg = self.workspace / "bad_types.json"
        bad_types_cfg.write_text(json.dumps({
            "eide": {"toolchain_prefix": 7},
            "jlink": {"swo_command": "viewer"},
            "openocd": {"exe": str(fake_openocd), "operation_mode": "bad"},
        }), encoding="utf-8")
        eide_bad = self.json_cli("eide", "eide_size.py", "analyze", "--elf", str(elf), "--json", success=False,
                                 env_extra={"EMBEDDEDSKILLS_CONFIG": str(bad_types_cfg)})
        self.assertEqual(eide_bad["error"]["code"], "invalid_config")
        swo_bad = self.json_cli("jlink", "jlink_swo.py", "--json", success=False,
                                env_extra={"EMBEDDEDSKILLS_CONFIG": str(bad_types_cfg)})
        self.assertEqual(swo_bad["error"]["code"], "invalid_config")
        oc_bad = self.json_cli("openocd", "openocd_run.py", "probe", "--board", "b.cfg", "--json", success=False,
                               env_extra={"EMBEDDEDSKILLS_CONFIG": str(bad_types_cfg)})
        self.assertEqual(oc_bad["error"]["code"], "invalid_config")

        # 8. CLI --config accepts legacy flat format for keil_build
        flat_keil = self.workspace / "flat_keil.json"
        flat_keil.write_text(json.dumps({"uv4_exe": str(self.workspace / "missing-flat-uv4.exe")}), encoding="utf-8")
        res_flat = self.json_cli("keil", "keil_build.py", "build", "--config", str(flat_keil), "--json", success=False)
        self.assertEqual(res_flat["error"]["code"], "tool_not_found")
        self.assertEqual(res_flat["details"].get("source"), "cli_config:uv4_exe")

    def test_corrupt_user_config_does_not_block_unrelated_commands(self):
        self.write_user_config("{corrupt json")
        # Also test bad workspace project config does not block terminal exec local
        ws_cfg = self.workspace / ".embeddedskills" / "config.json"
        ws_cfg.parent.mkdir(parents=True, exist_ok=True)
        ws_cfg.write_text("{corrupt project json", encoding="utf-8")

        ok_local = self.terminal("exec", "local", "--", sys.executable, "-c", "print('alive')")
        self.assertEqual(ok_local["details"]["stdout"].strip(), "alive")
        ok_keil_scan = self.json_cli("keil", "keil_project.py", "scan", "--root", str(self.workspace), "--json")
        self.assertEqual(ok_keil_scan["status"], "ok")
        # jlink_swo with explicit --viewer-cmd bypasses user env config completely
        swo_proc = self.cli("jlink", "jlink_swo.py", "--viewer-cmd", sys.executable, "-c", "print('swo_ok')", "--duration", "0.5", "--json")
        self.assertEqual(swo_proc.returncode, 0, swo_proc.stdout + swo_proc.stderr)

        # Remove corrupt workspace config so consumer assertions specifically exercise ~/.embeddedskills/config.json
        ws_cfg.unlink()

        # Consumer commands strictly fail with invalid_config
        bad_wf = self.json_cli("workflow", "workflow.py", "plan", "--json", success=False)
        self.assertEqual(bad_wf["error"]["code"], "invalid_config")
        bad_keil = self.json_cli("keil", "keil_build.py", "build", "--json", success=False)
        self.assertEqual(bad_keil["error"]["code"], "invalid_config")
        bad_gcc = self.json_cli("gcc", "gcc_build.py", "build", "--json", success=False)
        self.assertEqual(bad_gcc["error"]["code"], "invalid_config")

    def test_project_config_overrides_probe_serial_and_ports(self):
        stub = self.workspace / ("tool.bat" if os.name == "nt" else "tool")
        stub.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
        if os.name != "nt":
            stub.chmod(0o755)
        self.write_user_config({
            "tools": {"jlink": str(stub), "jlink_gdbserver": str(stub), "probe_rs": str(stub), "gdb": str(stub), "openocd": str(stub)},
            "jlink": {"rtt_exe": str(stub), "serial_no": "ENV-111", "rtt_telnet_port": 19022},
            "openocd": {"gdb_port": 3334, "telnet_port": 4445},
            "probe-rs": {"gdb_port": 3335},
        })
        ws_cfg = self.workspace / ".embeddedskills" / "config.json"
        ws_cfg.parent.mkdir(parents=True, exist_ok=True)
        ws_cfg.write_text(json.dumps({
            "jlink": {"device": "STM32F407VG", "serial_no": "PROJ-999", "rtt_telnet_port": 0},
            "openocd": {"board": "board/demo.cfg", "gdb_port": 0, "telnet_port": 4450},
            "probe-rs": {"chip": "STM32F407VGTx", "gdb_port": 0},
        }), encoding="utf-8")

        check_src = r"""
import io, sys, types
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
import jlink_exec, jlink_rtt
args = types.SimpleNamespace(
    workspace=sys.argv[4], device=None, interface=None, speed=None, exe="", serial_no=""
)
p = jlink_exec.resolve_device_params(args)
assert p["serial_no"] == "PROJ-999", p
assert p["serial_no_source"] == "project_config:serial_no", p

# Verify jlink_rtt.main() passes project rtt_telnet_port=0 & serial_no=PROJ-999 directly to start_gdbserver
captured_rtt = {}
def fake_start_gdb(**kwargs):
    captured_rtt.update(kwargs)
    raise RuntimeError("stop_after_capture")
with patch.object(sys, "argv", ["jlink_rtt.py", "--workspace", sys.argv[4], "--json"]), \
        patch.object(jlink_rtt, "start_gdbserver", side_effect=fake_start_gdb), \
        redirect_stdout(io.StringIO()):
    try:
        jlink_rtt.main()
    except (SystemExit, RuntimeError):
        pass
assert captured_rtt.get("serial_no") == "PROJ-999", captured_rtt
assert captured_rtt.get("rtt_port") == 0, captured_rtt

# Verify openocd_telnet.main() allows project gdb_port=0 & overrides telnet_port=4450 into build_openocd_cmd
sys.path.insert(0, sys.argv[2])
import openocd_telnet
captured_oc = {}
def fake_build_oc(**kwargs):
    captured_oc.update(kwargs)
    return ["openocd"]
with patch.object(sys, "argv", ["openocd_telnet.py", "halt", "--workspace", sys.argv[4], "--json"]), \
        patch.object(openocd_telnet, "build_openocd_cmd", side_effect=fake_build_oc), \
        patch.object(openocd_telnet, "start_openocd_server", side_effect=RuntimeError("stop_oc")), \
        redirect_stdout(io.StringIO()):
    try:
        openocd_telnet.main()
    except (SystemExit, RuntimeError):
        pass
assert captured_oc.get("gdb_port") == 0, captured_oc
assert captured_oc.get("telnet_port") == 4450, captured_oc

# Verify probe_rs_gdb preserves project gdb_port=0 AND CLI --gdb-port 0
sys.path.insert(0, sys.argv[3])
import _env_config as pr_env, probe_rs_gdb
pr_cfg = pr_env.load_env_config("probe-rs")
p_args = types.SimpleNamespace(
    exe=None, gdb_exe=None, chip=None, protocol=None, probe=None, speed=None,
    connect_under_reset=False, elf=None, gdb_port=None
)
pr_params, pr_sources = probe_rs_gdb.resolve_probe_params(
    p_args, pr_cfg, {"chip": "STM32F407VGTx", "gdb_port": 0}, {}, probe_rs_gdb.Path(sys.argv[4])
)
assert pr_params["gdb_port"] == 0, pr_params
assert pr_sources["gdb_port"] == "project_config:gdb_port", pr_sources

p_args.gdb_port = 0
pr_params2, pr_sources2 = probe_rs_gdb.resolve_probe_params(
    p_args, pr_cfg, {"chip": "STM32F407VGTx", "gdb_port": 3344}, {}, probe_rs_gdb.Path(sys.argv[4])
)
assert pr_params2["gdb_port"] == 0, pr_params2
assert pr_sources2["gdb_port"] == "cli", pr_sources2
"""
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", check_src,
             str(self.skills["jlink"] / "scripts"),
             str(self.skills["openocd"] / "scripts"),
             str(self.skills["probe-rs"] / "scripts"),
             str(self.workspace)],
            cwd=self.workspace, env=self.isolated_env(), capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

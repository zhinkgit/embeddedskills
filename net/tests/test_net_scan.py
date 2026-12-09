import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "net_scan.py"


class NetScanPortsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)
        self.config = self.workspace / ".embeddedskills" / "config.json"

    def scan(self, *args):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--target", "127.0.0.1", "--timeout", "300", "--json", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            cwd=self.workspace, env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return result.returncode, json.loads(result.stdout), result.stderr

    def test_invalid_ports_are_rejected_and_not_saved(self):
        for ports in ("70000", "80,abc", "80-abc", "0", "9000-8000", ","):
            with self.subTest(ports=ports):
                code, output, stderr = self.scan("--ports", ports)
                self.assertEqual(code, 1, stderr)
                self.assertEqual(output["status"], "error")
                self.assertEqual(output["error"]["code"], "invalid_ports")
                self.assertFalse(self.config.exists())

    def test_saved_invalid_ports_are_an_error_not_a_crash(self):
        self.config.parent.mkdir()
        for bad_value in ("70000", 80, ["80"], 0, False):
            with self.subTest(bad_value=bad_value):
                self.config.write_text(json.dumps({"net": {"scan_ports": bad_value}}), encoding="utf-8")
                code, output, stderr = self.scan()
                self.assertEqual(code, 1, stderr)
                self.assertEqual(output["error"]["code"], "invalid_ports")
                self.assertNotIn("Traceback", stderr)

    def test_valid_cli_ports_recover_from_saved_invalid_ports(self):
        self.config.parent.mkdir()
        self.config.write_text(json.dumps({"net": {"scan_ports": "70000"}}), encoding="utf-8")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            code, output, stderr = self.scan("--ports", str(port))
            self.assertEqual(code, 0, stderr)
            self.assertEqual([p["port"] for p in output["details"]["open_ports"]], [port])
            # 覆盖修复后，不带 --ports 再次扫描应恢复正常
            code2, output2, stderr2 = self.scan()
        self.assertEqual(code2, 0, stderr2)
        self.assertEqual([p["port"] for p in output2["details"]["open_ports"]], [port])

    def test_valid_ports_are_scanned_and_saved(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            code, output, stderr = self.scan("--ports", f"{port}, {port}-{port}")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(output["details"]["ports_scanned"], 1)
        self.assertEqual([p["port"] for p in output["details"]["open_ports"]], [port])
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(saved["net"]["scan_ports"], f"{port}, {port}-{port}")


if __name__ == "__main__":
    unittest.main()

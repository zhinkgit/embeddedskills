from contextlib import ExitStack
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import types
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import can_runtime
import can_scan


class CanDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(sys.modules, {"can": types.ModuleType("can")}))
        self.usb = self.stack.enter_context(patch.object(can_runtime, "scan_usb_can_devices", return_value=[]))
        self.socketcan = self.stack.enter_context(patch.object(can_runtime, "scan_socketcan", return_value=[]))
        self.cansub = self.stack.enter_context(patch.object(can_runtime, "scan_cansub", return_value=[]))
        self.stack.enter_context(patch.object(can_runtime, "check_interface_available", return_value=True))

    def test_registered_backends_are_not_detected_devices(self):
        interfaces, error = can_runtime.scan_can_interfaces()
        self.assertIsNone(error)
        self.assertEqual(interfaces, [])
        self.assertIn("virtual", can_runtime.list_registered_backends())

    def test_scan_json_separates_backends_from_device_count(self):
        with patch.object(sys, "argv", ["can_scan.py", "--json"]), patch.object(can_scan, "output_json") as output:
            can_scan.main()
        result = output.call_args.args[0]
        self.assertEqual(result["summary"], "发现 0 个 CAN 接口")
        self.assertEqual(result["details"]["interfaces"], [])
        self.assertIn("virtual", result["details"]["registered_backends"])

    def test_automatic_selection_ignores_registered_backends(self):
        self.socketcan.return_value = [{"interface": "socketcan", "channel": "can0", "status": "up"}]
        with patch.object(
            can_runtime, "load_project_config", return_value={}
        ), patch.object(can_runtime, "load_workspace_state", return_value={}), patch.object(can_runtime, "save_project_config") as save:
            config, sources = can_runtime.get_can_config()
        self.assertEqual((config["interface"], config["channel"]), ("socketcan", "can0"))
        self.assertNotIn("slcan_serial_port", config)
        self.assertNotIn("slcan_serial_baudrate", config)
        self.assertEqual(sources["channel"], "auto_scan")
        save.assert_called_once()

    def test_no_device_does_not_write_an_empty_channel(self):
        with patch.object(
            can_runtime, "load_project_config", return_value={}
        ), patch.object(can_runtime, "load_workspace_state", return_value={}), patch.object(can_runtime, "save_project_config") as save:
            config, sources = can_runtime.get_can_config()
        self.assertIsNone(config)
        self.assertIn("未找到", sources["error"])
        save.assert_not_called()

    def test_usb_and_socketcan_devices_are_preserved_as_candidates(self):
        self.usb.return_value = [{"interface": "pcan", "channel": "PCAN_USBBUS1", "name": "PCAN", "vid": "0C72", "pid": "000C"}]
        self.socketcan.return_value = [{"interface": "socketcan", "channel": "can0", "status": "up"}]
        interfaces, error = can_runtime.scan_can_interfaces()
        self.assertIsNone(error)
        self.assertEqual([item["channel"] for item in interfaces], ["PCAN_USBBUS1", "can0"])

    def test_cansub_devices_are_preserved_as_candidates(self):
        self.cansub.return_value = [{"interface": "cansub", "channel": "aabbccdd-usb.local@1", "status": "detected"}]
        interfaces, error = can_runtime.scan_can_interfaces()
        self.assertIsNone(error)
        self.assertEqual([(item["interface"], item["channel"]) for item in interfaces], [("cansub", "aabbccdd-usb.local@1")])


class WindowsUsbScanTests(unittest.TestCase):
    """Windows PowerShell 显式输出无 BOM UTF-8 JSON，不受控制台代码页影响。"""

    PNP_JSON = json.dumps([
        {"InstanceId": r"USB\VID_0C72&PID_000C\0001", "FriendlyName": 'PCAN-USB 介面 "A"'},
        {"InstanceId": r"USB\ROOT_HUB30\4&1", "FriendlyName": 'USB 根集線器 "3.0"'},
    ], ensure_ascii=False).encode("utf-8")

    def fake_run(self, *args, **kwargs):
        # 模拟有效 UTF-8 stdout + CP936 非 UTF-8 stderr，验证二进制捕获不会因 stderr 编码异常
        self.assertFalse(kwargs.get("text"))
        return subprocess.CompletedProcess(args[0], 0, self.PNP_JSON, "警告：中文错误".encode("cp936"))

    def test_utf8_json_with_chinese_quotes_and_cp936_stderr_is_parsed(self):
        with patch.object(can_runtime.platform, "system", return_value="Windows"), patch.object(
            can_runtime.subprocess, "run", side_effect=self.fake_run
        ) as run:
            devices = can_runtime.scan_usb_can_devices()
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:4], ["powershell", "-NoProfile", "-NonInteractive", "-Command"])
        self.assertEqual([(d["name"], d["channel"]) for d in devices], [("PEAK PCAN-USB", "PCAN_USBBUS1")])
        self.assertEqual(devices[0]["friendly_name"], 'PCAN-USB 介面 "A"')

    @unittest.skipUnless(platform.system() == "Windows" and shutil.which("powershell"), "requires Windows PowerShell")
    def test_real_powershell_production_command_handles_utf8_quotes_and_stderr(self):
        stub = (
            'function Get-PnpDevice { '
            '[Console]::Error.WriteLine("中文警告"); '
            '[pscustomobject]@{InstanceId="USB\\VID_0C72&PID_000C\\0001";FriendlyName="PCAN-USB 介面 `"中`"x"} '
            '}; '
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", stub + can_runtime._WINDOWS_PNP_JSON_COMMAND],
            capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0)
        data = json.loads(result.stdout.decode("utf-8"))
        if isinstance(data, dict):
            data = [data]
        self.assertEqual(data[0]["FriendlyName"], 'PCAN-USB 介面 "中"x')


if __name__ == "__main__":
    unittest.main()

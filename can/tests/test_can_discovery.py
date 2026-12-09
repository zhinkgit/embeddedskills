from contextlib import ExitStack
from pathlib import Path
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
    """Windows PowerShell 按 OEM 代码页输出 JSON，设备名可能含中文。"""

    PNP_JSON = (
        '[{"InstanceId":"USB\\\\VID_0C72&PID_000C\\\\0001","FriendlyName":"PCAN-USB 介面"},'
        '{"InstanceId":"USB\\\\ROOT_HUB30\\\\4&1","FriendlyName":"USB 根集線器 (USB 3.0)"}]'
    ).encode("cp950")

    def fake_run(self, *args, **kwargs):
        # 模拟 subprocess：按调用方给的编码解码；未指定时按 UTF-8 模式解码（Python 3.15 起默认）
        encoding = {"oem": "cp950"}.get(kwargs.get("encoding"), kwargs.get("encoding") or "utf-8")
        stdout = self.PNP_JSON.decode(encoding, kwargs.get("errors") or "strict")
        return subprocess.CompletedProcess(args[0], 0, stdout, "")

    def test_traditional_chinese_device_names_do_not_hide_devices(self):
        with patch.object(can_runtime.platform, "system", return_value="Windows"), patch.object(
            can_runtime.subprocess, "run", side_effect=self.fake_run
        ) as run:
            devices = can_runtime.scan_usb_can_devices()
        self.assertEqual(run.call_args.kwargs["encoding"], "oem")
        self.assertEqual([(d["name"], d["channel"]) for d in devices], [("PEAK PCAN-USB", "PCAN_USBBUS1")])
        self.assertEqual(devices[0]["friendly_name"], "PCAN-USB 介面")


if __name__ == "__main__":
    unittest.main()

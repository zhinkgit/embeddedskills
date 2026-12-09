import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import net_ping
import net_iface
import net_runtime


class PingTests(unittest.TestCase):
    def test_linux_loopback_reply_and_fractional_rtt(self):
        output = "1 packets transmitted, 1 received, 0% packet loss\nrtt min/avg/max/mdev = 0.020/0.031/0.040/0.010 ms"
        with patch.object(net_ping.platform, "system", return_value="Linux"), patch.object(
            net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
        ) as run:
            result = net_ping.icmp_ping("127.0.0.1", count=1, timeout_ms=1500)
        self.assertTrue(result["reachable"])
        self.assertEqual((result["sent"], result["received"], result["avg_ms"]), (1, 1, 0.031))
        self.assertEqual(run.call_args.args[0], ["ping", "-n", "-c", "1", "-W", "2", "127.0.0.1"])
        self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_windows_statistics_remain_supported(self):
        for output in (
            "Packets: Sent = 4, Received = 3, Lost = 1 (25% loss),\nMinimum = 1ms, Maximum = 4ms, Average = 2ms",
            "数据包: 已发送 = 4，已接收 = 3，丢失 = 1 (25% 丢失)，\n最短 = 1ms，最长 = 4ms，平均 = 2ms",
            # 繁体中文、日文、德文 Windows（德文的丢包百分比换到下一行）
            "回覆自 127.0.0.1: 位元組=32 時間=2ms TTL=128\n封包: 已傳送 = 4，已收到 = 3, 已遺失 = 1 (25% 遺失)，\n最小值 = 1ms，最大值 = 4ms，平均 = 2ms",
            "127.0.0.1 からの応答: バイト数 =32 時間 =2ms TTL=128\nパケット数: 送信 = 4、受信 = 3、損失 = 1 (25% の損失)、\n最小 = 1ms、最大 = 4ms、平均 = 2ms",
            "Antwort von 127.0.0.1: Bytes=32 Zeit=2ms TTL=128\nPakete: Gesendet = 4, Empfangen = 3, Verloren = 1\n(25% Verlust),\nMinimum = 1ms, Maximum = 4ms, Mittelwert = 2ms",
        ):
            with self.subTest(output=output), patch.object(net_ping.platform, "system", return_value="Windows"), patch.object(
                net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
            ) as run:
                result = net_ping.icmp_ping("127.0.0.1")
            self.assertTrue(result["reachable"])
            self.assertEqual(result["loss_rate"], "25%")
            self.assertEqual(result["avg_ms"], 2)
            self.assertEqual(run.call_args.args[0], ["ping", "-n", "4", "-w", "1000", "127.0.0.1"])
            self.assertEqual(run.call_args.kwargs["encoding"], "oem")

    def test_windows_russian_rtt_and_reply_lines_do_not_override_packet_stats(self):
        russian_output = (
            "Ответ от 127.0.0.1: число байт=32 время=1мсек TTL=128\n"
            "Статистика Ping для 127.0.0.1:\n"
            "    Пакетов: отправлено = 4, получено = 3, потеряно = 1\n"
            "    (25% потерь)\n"
            "Приблизительное время приема-передачи в мс:\n"
            "    Минимальное = 1мсек, Максимальное = 4 мсек, Среднее = 2 мсек\n"
        )
        uppercase_ms_output = (
            "Packets: Sent = 4, Received = 3, Lost = 1 (25% loss),\n"
            "Minimum = 1MS, Maximum = 4MS, Average = 2MS\n"
        )
        for output in (russian_output, uppercase_ms_output):
            with self.subTest(output=output), patch.object(net_ping.platform, "system", return_value="Windows"), patch.object(
                net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
            ):
                result = net_ping.icmp_ping("127.0.0.1", count=4)
            self.assertTrue(result["reachable"])
            self.assertEqual((result["sent"], result["received"], result["loss_rate"], result["avg_ms"]), (4, 3, "25%", 2))

        reply_collision_output = (
            "Ответ от 127.0.0.1: число байт=32 время=1мс TTL=31\n"
            "    Пакетов: отправлено = 32, получено = 30, потеряно = 2\n"
            "    Минимальное = 1мсек, Максимальное = 3 мсек, Среднее = 2 мсек\n"
        )
        with patch.object(net_ping.platform, "system", return_value="Windows"), patch.object(
            net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, reply_collision_output, "")
        ):
            result = net_ping.icmp_ping("127.0.0.1", count=32)
        self.assertEqual((result["sent"], result["received"], result["avg_ms"]), (32, 30, 2))

    def test_packet_loss_is_a_valid_measurement(self):
        with patch.object(net_ping.platform, "system", return_value="Linux"), patch.object(
            net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "4 packets transmitted, 0 received, 100% packet loss", "")
        ):
            result = net_ping.icmp_ping("192.0.2.1")
        self.assertFalse(result["reachable"])
        self.assertEqual(result["loss_rate"], "100%")
        self.assertNotIn("error", result)

    def test_command_errors_are_not_reported_as_packet_loss(self):
        for response in (
            subprocess.CompletedProcess([], 2, "", "ping: operation not permitted"),
            subprocess.CompletedProcess([], 0, "unexpected output", ""),
        ):
            with self.subTest(response=response), patch.object(net_ping.platform, "system", return_value="Linux"), patch.object(
                net_ping.subprocess, "run", return_value=response
            ):
                self.assertIn("error", net_ping.icmp_ping("127.0.0.1"))

    def test_missing_or_timed_out_ping_is_an_error(self):
        for error in (FileNotFoundError("ping not found"), subprocess.TimeoutExpired("ping", 10)):
            with self.subTest(error=error), patch.object(net_ping.subprocess, "run", side_effect=error):
                self.assertIn("error", net_ping.icmp_ping("127.0.0.1"))

    def test_traceroute_uses_platform_command_and_parses_hops(self):
        for system, command in (("Linux", "traceroute"), ("Windows", "tracert")):
            with self.subTest(system=system), patch.object(net_ping.platform, "system", return_value=system), patch.object(
                net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, " 1  127.0.0.1  0.1 ms\n", "")
            ) as run:
                result = net_ping.traceroute("127.0.0.1", timeout_ms=1500)
            self.assertTrue(result["reachable"])
            self.assertEqual(len(result["hops"]), 1)
            self.assertEqual(run.call_args.args[0][0], command)
            self.assertEqual(run.call_args.args[0][3], "1.5" if system == "Linux" else "1500")
            self.assertEqual(run.call_args.kwargs["encoding"], "oem" if system == "Windows" else "utf-8")

    def traceroute_with_output(self, system, target, output):
        with patch.object(net_ping.platform, "system", return_value=system), patch.object(
            net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
        ):
            return net_ping.traceroute(target)

    def test_traceroute_to_hostname_compares_resolved_address(self):
        windows = (
            "\n在上限 30 個躍點上\n追蹤 one.one.one.one [1.0.0.1] 的路由:\n\n"
            "  1    <1 ms    <1 ms    <1 ms  192.168.1.1\n"
            "  2     *        *        *     要求等候逾時。\n"
            "  3     3 ms     2 ms     2 ms  1.0.0.1\n\n追蹤完成。\n"
        )
        linux = (
            "traceroute to one.one.one.one (1.0.0.1), 30 hops max, 60 byte packets\n"
            " 1  192.168.1.1  0.412 ms  0.388 ms  0.371 ms\n"
            " 2  1.0.0.1  2.871 ms  2.840 ms  2.811 ms\n"
        )
        for system, output in (("Windows", windows), ("Linux", linux)):
            with self.subTest(system=system):
                result = self.traceroute_with_output(system, "one.one.one.one", output)
                self.assertTrue(result["reachable"], result)

    def test_traceroute_is_not_reachable_through_a_longer_address(self):
        output = (
            "\nTracing route to 10.0.0.1 over a maximum of 30 hops\n\n"
            "  1    <1 ms    <1 ms    <1 ms  10.0.0.12\n"
            "  2     *        *        *     Request timed out.\n"
        )
        result = self.traceroute_with_output("Windows", "10.0.0.1", output)
        self.assertFalse(result["reachable"], result)

    def test_traceroute_scoped_ipv6_and_multi_ip_hostname(self):
        # 1. 目标带 %9，实际 tracert hop 省略 %9，应判为可达
        win_scoped = (
            "\nTracing route to fe80::1%9 over a maximum of 30 hops\n\n"
            "  1    <1 ms    <1 ms    <1 ms  fe80::1\n\nTrace complete.\n"
        )
        self.assertTrue(self.traceroute_with_output("Windows", "fe80::1%9", win_scoped)["reachable"])

        # 2. 主机名标题带 [fe80::1%9] / (fe80::1%eth0) 应可正确提取并匹配
        win_host_scoped = (
            "\nTracing route to peer.local [fe80::1%9] over a maximum of 30 hops\n\n"
            "  1    <1 ms    <1 ms    <1 ms  fe80::1\n"
        )
        linux_host_scoped = (
            "traceroute to peer.local (fe80::1%eth0), 30 hops max, 80 byte packets\n"
            " 1  fe80::1%eth0  0.210 ms  0.190 ms  0.180 ms\n"
        )
        self.assertTrue(self.traceroute_with_output("Windows", "peer.local", win_host_scoped)["reachable"])
        self.assertTrue(self.traceroute_with_output("Linux", "peer.local", linux_host_scoped)["reachable"])

        # 3. 两侧均显式携带不同 scope_id，应保留接口区分判为不可达
        scope_mismatch = (
            "\nTracing route to fe80::1%9 over a maximum of 30 hops\n\n"
            "  1    <1 ms    <1 ms    <1 ms  fe80::1%12\n"
        )
        self.assertFalse(self.traceroute_with_output("Windows", "fe80::1%9", scope_mismatch)["reachable"])

        # 4. 多 IP 主机名：标题选中 1.0.0.1，hop 仅经过 1.1.1.1 时应判为不可达
        multi_ip = (
            "traceroute to one.one.one.one (1.0.0.1), 30 hops max, 60 byte packets\n"
            " 1  1.1.1.1  1.200 ms  1.100 ms  1.050 ms\n"
        )
        self.assertFalse(self.traceroute_with_output("Linux", "one.one.one.one", multi_ip)["reachable"])

    def test_missing_traceroute_and_nonzero_exit_are_errors(self):
        with patch.object(net_ping.subprocess, "run", side_effect=FileNotFoundError("missing")):
            self.assertIn("error", net_ping.traceroute("127.0.0.1"))
        with patch.object(net_ping.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "permission denied")):
            self.assertEqual(net_ping.traceroute("127.0.0.1")["error"], "permission denied")

    def test_other_platform_is_explicitly_unsupported(self):
        with patch.object(net_ping.platform, "system", return_value="Darwin"):
            self.assertIn("error", net_ping.icmp_ping("127.0.0.1"))
            self.assertIn("error", net_ping.traceroute("127.0.0.1"))

    def test_cli_command_failure_returns_error_and_does_not_update_state(self):
        with patch.object(sys, "argv", ["net_ping.py", "--json"]), patch.object(
            net_ping, "get_net_config", return_value=({"target": "127.0.0.1", "timeout_ms": 1000}, {})
        ), patch.object(net_ping, "save_project_config"), patch.object(
            net_ping, "icmp_ping", return_value={"target": "127.0.0.1", "reachable": False, "error": "ping missing"}
        ), patch.object(net_ping, "update_state_entry") as update, patch("builtins.print") as output:
            with self.assertRaises(SystemExit) as stopped:
                net_ping.main()
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(json.loads(output.call_args.args[0])["status"], "error")
        update.assert_not_called()

    def test_corrupt_env_config_does_not_block_ping_or_plain_iface(self):
        with tempfile.TemporaryDirectory() as directory:
            broken = Path(directory) / "broken.json"
            broken.write_text("{not valid json", encoding="utf-8")
            with patch.dict(os.environ, {"EMBEDDEDSKILLS_CONFIG": str(broken)}):
                cfg, _ = net_runtime.get_net_config(cli_target="127.0.0.1", workspace=directory)
                self.assertEqual(cfg["target"], "127.0.0.1")
                with self.assertRaises(net_runtime.EnvConfigError) as err:
                    net_runtime.get_net_config(cli_target="127.0.0.1", workspace=directory, require_tshark=True)
                self.assertEqual(err.exception.code, "invalid_config")
                with patch.object(sys, "argv", ["net_iface.py", "--json"]), patch.object(
                    net_iface, "list_network_interfaces", return_value=[]
                ), patch.object(net_iface, "output_json") as out:
                    net_iface.main()
                self.assertEqual(out.call_args.args[0]["status"], "ok")

            # Broken capinfos_exe must not block tshark-only capture/stats path
            stub = Path(directory) / ("tshark.bat" if os.name == "nt" else "tshark")
            stub.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
            if os.name != "nt":
                stub.chmod(0o755)
            bad_capinfos = Path(directory) / "bad_capinfos.json"
            bad_capinfos.write_text(json.dumps({
                "net": {"tshark_exe": str(stub), "capinfos_exe": str(Path(directory) / "missing-capinfos.exe")}
            }), encoding="utf-8")
            with patch.dict(os.environ, {"EMBEDDEDSKILLS_CONFIG": str(bad_capinfos)}):
                cfg_ts, _ = net_runtime.get_net_config(workspace=directory, require_tshark=True)
                self.assertEqual(Path(cfg_ts["tshark_exe"]).resolve(), stub.resolve())
                with self.assertRaises(net_runtime.EnvConfigError) as err2:
                    net_runtime.get_net_config(workspace=directory, require_capinfos=True)
                self.assertEqual(err2.exception.code, "tool_not_found")


class InterfaceTests(unittest.TestCase):
    def test_linux_addresses_masks_gateways_and_down_interfaces(self):
        entries = [
            {"ifname": "lo", "flags": ["UP", "LOOPBACK"], "operstate": "UNKNOWN", "link_type": "loopback", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}]},
            {"ifname": "eth0", "flags": ["UP"], "operstate": "UP", "address": "00:11:22:33:44:55", "addr_info": [
                {"family": "inet", "local": "192.0.2.2", "prefixlen": 24, "dynamic": True},
                {"family": "inet", "local": "198.51.100.2", "prefixlen": 16},
                {"family": "inet6", "local": "::1", "prefixlen": 128},
            ]},
            {"ifname": "eth1", "flags": [], "operstate": "DOWN", "addr_info": []},
        ]
        responses = [subprocess.CompletedProcess([], 0, json.dumps(data), "") for data in (
            entries, [{"dev": "eth0", "gateway": "192.0.2.1"}],
        )]
        with patch.object(net_runtime.platform, "system", return_value="Linux"), patch.object(net_runtime.subprocess, "run", side_effect=responses) as run:
            interfaces = net_runtime.list_network_interfaces()
        self.assertEqual(len(interfaces), 3)
        self.assertEqual(interfaces[0]["status"], "up")
        self.assertEqual(interfaces[1]["ipv4_list"], ["192.0.2.2", "198.51.100.2"])
        self.assertEqual(interfaces[1]["subnet_list"], ["255.255.255.0", "255.255.0.0"])
        self.assertEqual(interfaces[1]["gateway"], "192.0.2.1")
        self.assertEqual(interfaces[2]["status"], "down")
        self.assertEqual(run.call_args_list[0].args[0], ["ip", "-j", "addr"])

    def test_windows_ipconfig_is_preserved(self):
        output = "Ethernet adapter Ethernet:\n   IPv4 Address. . . . . . . . . . . : 192.0.2.2\n   Subnet Mask . . . . . . . . . . . : 255.255.255.0\n   Default Gateway . . . . . . . . . : 192.0.2.1\n"
        with patch.object(net_runtime.platform, "system", return_value="Windows"), patch.object(
            net_runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
        ):
            interfaces = net_runtime.list_network_interfaces()
        self.assertEqual(interfaces[0]["name"], "Ethernet")
        self.assertEqual(interfaces[0]["ipv4"], "192.0.2.2")

    def test_windows_ipconfig_traditional_chinese(self):
        output = (
            "Windows IP 設定\n\n"
            "乙太網路卡 VMware Network Adapter VMnet1:\n\n"
            "   描述 . . . . . . . . . . . . . . .: VMware Virtual Ethernet Adapter for VMnet1\n"
            "   實體位址 . . . . . . . . . . . . .: 00-50-56-C0-00-01\n"
            "   DHCP 已啟用 . . . . . . . . . . . : 否\n"
            "   IPv4 位址 . . . . . . . . . . . . : 192.0.2.2(偏好選項) \n"
            "   子網路遮罩 . . . . . . . . . . . .: 255.255.255.0\n"
            "   預設閘道 . . . . . . . . . . . . .: 192.0.2.1\n\n"
            "無線區域網路介面卡 Wi-Fi:\n\n"
            "   媒體狀態 . . . . . . . . . . . . .: 媒體已中斷連線\n"
            "   DHCP 已啟用 . . . . . . . . . . . : 是\n"
        )
        with patch.object(net_runtime.platform, "system", return_value="Windows"), patch.object(
            net_runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
        ) as run:
            interfaces = net_runtime.list_network_interfaces()
        self.assertEqual(run.call_args.kwargs["encoding"], "oem")
        self.assertEqual([iface["name"] for iface in interfaces], ["VMware Network Adapter VMnet1", "Wi-Fi"])
        wired, wireless = interfaces
        self.assertEqual(wired["type"], "乙太網路卡")
        self.assertEqual(wired["mac"], "00-50-56-C0-00-01")
        self.assertEqual((wired["ipv4"], wired["subnet"], wired["gateway"]), ("192.0.2.2", "255.255.255.0", "192.0.2.1"))
        self.assertEqual((wired["dhcp"], wired["status"]), ("", "up"))
        self.assertEqual((wireless["dhcp"], wireless["status"]), ("enabled", "down"))

    def test_windows_ipconfig_dhcp_disabled_is_not_enabled(self):
        output = (
            "以太网适配器 以太网:\n\n"
            "   DHCP 已启用 . . . . . . . . . . . : 否\n\n"
            "Ethernet adapter Ethernet 2:\n\n"
            "   DHCP Enabled. . . . . . . . . . . : No\n"
        )
        with patch.object(net_runtime.platform, "system", return_value="Windows"), patch.object(
            net_runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
        ):
            interfaces = net_runtime.list_network_interfaces()
        self.assertEqual([(iface["name"], iface["dhcp"]) for iface in interfaces], [("以太网", ""), ("Ethernet 2", "")])

    def test_windows_ipconfig_traditional_chinese_ppp_and_mixed_english_names(self):
        output = (
            "Windows IP 設定\n\n"
            "乙太網路卡 區網:\n\n"
            "   描述 . . . . . . . . . . . . . . .: Intel NIC\n"
            "   IPv4 位址 . . . . . . . . . . . . : 192.0.2.10(偏好選項)\n"
            "   預設閘道 . . . . . . . . . . . . .: 192.0.2.1\n\n"
            "PPP 介面卡 公司 VPN:\n\n"
            "   描述 . . . . . . . . . . . . . . .: 公司 VPN\n"
            "   IPv4 位址 . . . . . . . . . . . . : 198.51.100.20(偏好選項)\n"
            "   預設閘道 . . . . . . . . . . . . .: 198.51.100.1\n\n"
            "Ethernet adapter 我的網路卡 2:\n\n"
            "   IPv4 Address. . . . . . . . . . . : 203.0.113.5\n"
        )
        with patch.object(net_runtime.platform, "system", return_value="Windows"), patch.object(
            net_runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
        ):
            interfaces = net_runtime.list_network_interfaces()
        self.assertEqual([(i["type"], i["name"]) for i in interfaces], [
            ("乙太網路卡", "區網"),
            ("PPP 介面卡", "公司 VPN"),
            ("Ethernet", "我的網路卡 2"),
        ])
        self.assertEqual(interfaces[0]["description"], "Intel NIC")
        self.assertEqual(interfaces[0]["ipv4_list"], ["192.0.2.10"])
        self.assertEqual(interfaces[0]["gateway_list"], ["192.0.2.1"])
        self.assertEqual(interfaces[1]["ipv4_list"], ["198.51.100.20"])
        self.assertEqual(interfaces[1]["gateway_list"], ["198.51.100.1"])
        self.assertEqual(interfaces[2]["ipv4"], "203.0.113.5")

    def test_windows_ipconfig_gateway_continuation_and_dns_isolation(self):
        output = (
            "乙太網路卡 乙太網路:\n\n"
            "   描述 . . . . . . . . . . . . . . .： Intel: Demo\n"
            "   IPv4 位址 . . . . . . . . . . . . : 192.0.2.2(偏好選項)\n"
            "                                       192.0.2.3(偏好選項)\n"
            "   預設閘道 . . . . . . . . . . . . .:\n"
            "                                       fe80::1%12\n"
            "                                       192.0.2.1\n"
            "   DNS 伺服器 . . . . . . . . . . . .: 192.0.2.53\n"
            "                                       192.0.2.54\n\n"
            "Ethernet adapter Ethernet 2:\n\n"
            "   Default Gateway . . . . . . . . . : 198.51.100.1\n"
            "   DNS Servers . . . . . . . . . . . : 198.51.100.53\n"
            "                                       198.51.100.54\n"
        )
        with patch.object(net_runtime.platform, "system", return_value="Windows"), patch.object(
            net_runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output, "")
        ):
            interfaces = net_runtime.list_network_interfaces()
        self.assertEqual(interfaces[0]["description"], "Intel: Demo")
        self.assertEqual(interfaces[0]["ipv4_list"], ["192.0.2.2", "192.0.2.3"])
        self.assertEqual(interfaces[0]["gateway"], "fe80::1%12")
        self.assertEqual(interfaces[0]["gateway_list"], ["fe80::1%12", "192.0.2.1"])
        self.assertEqual(interfaces[1]["gateway_list"], ["198.51.100.1"])

    def test_missing_failed_and_malformed_commands_are_not_empty_success(self):
        for system in ("Linux", "Windows"):
            with self.subTest(system=system), patch.object(net_runtime.platform, "system", return_value=system):
                with patch.object(net_runtime.subprocess, "run", side_effect=FileNotFoundError("missing")):
                    with self.assertRaises(OSError):
                        net_runtime.list_network_interfaces()
                with patch.object(net_runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "failed")):
                    with self.assertRaises(RuntimeError):
                        net_runtime.list_network_interfaces()
        with patch.object(net_runtime.platform, "system", return_value="Linux"), patch.object(
            net_runtime.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "not json", "")
        ):
            with self.assertRaises(ValueError):
                net_runtime.list_network_interfaces()

    def test_cli_missing_interface_tool_returns_error(self):
        with patch.object(sys, "argv", ["net_iface.py", "--json"]), patch.object(
            net_iface, "list_network_interfaces", side_effect=FileNotFoundError("ip missing")
        ), patch("builtins.print") as output:
            with self.assertRaises(SystemExit) as stopped:
                net_iface.main()
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(json.loads(output.call_args.args[0])["error"]["code"], "interface_scan_failed")


@unittest.skipUnless(platform.system() in {"Windows", "Linux"}, "requires Windows or Linux")
class LocalNetworkSmokeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ping"), "ping is not installed")
    def test_real_loopback_ping(self):
        result = net_ping.icmp_ping("127.0.0.1", count=1)
        self.assertTrue(result["reachable"], result)
        self.assertEqual(result["received"], 1)

    @unittest.skipUnless(shutil.which("ipconfig" if platform.system() == "Windows" else "ip"), "interface tool is not installed")
    def test_real_interface_listing(self):
        self.assertTrue(net_runtime.list_network_interfaces())

    @unittest.skipUnless(shutil.which("tracert" if platform.system() == "Windows" else "traceroute"), "traceroute tool is not installed")
    def test_real_loopback_traceroute(self):
        result = net_ping.traceroute("127.0.0.1")
        self.assertTrue(result.get("reachable"), result)


if __name__ == "__main__":
    unittest.main()

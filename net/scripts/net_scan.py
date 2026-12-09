#!/usr/bin/env python3
"""端口扫描工具，支持 TCP 扫描和 Banner 获取。"""

import io
import os
import socket
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from net_runtime import (
    get_net_config,
    save_project_config,
    update_state_entry,
    ArgumentParser,
    run_cli,
    output_json,
)


# 嵌入式常用端口
DEFAULT_PORTS = [
    20, 21, 22, 23, 25, 53, 67, 68, 69, 80, 102, 161, 162,
    443, 502, 554, 1883, 2404, 4840, 5060, 5683, 8080, 8443,
    8883, 20000, 44818, 47808,
]


def parse_ports(port_str):
    """解析端口字符串，支持逗号分隔和范围表示。例如: '80,443,8000-8100'"""
    if port_str is None or port_str == "":
        return DEFAULT_PORTS
    if not isinstance(port_str, str):
        raise ValueError(f"无效的端口配置: {port_str!r}，端口列表应为字符串")

    def port_number(text, part):
        text = text.strip()
        if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= 65535:
            raise ValueError(f"无效的端口: '{part}'，端口应为 1-65535 的整数")
        return int(text)

    ports = set()
    for part in port_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start, end = port_number(start_text, part), port_number(end_text, part)
            if start > end:
                raise ValueError(f"无效的端口范围: '{part}'，起始端口大于结束端口")
            ports.update(range(start, end + 1))
        else:
            ports.add(port_number(part, part))
    if not ports:
        raise ValueError(f"无效的端口列表: '{port_str}'")
    return sorted(ports)


def scan_port(target, port, timeout_ms=1000, grab_banner=False):
    """扫描单个端口。"""
    timeout_sec = timeout_ms / 1000.0
    result = {"port": port, "state": "closed", "service": "", "banner": ""}

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout_sec)
        sock.connect((target, port))
        result["state"] = "open"

        if grab_banner:
            try:
                sock.settimeout(2)
                # 发送空行触发 banner
                sock.send(b"\r\n")
                banner = sock.recv(1024)
                result["banner"] = banner.decode("utf-8", errors="replace").strip()[:200]
            except (socket.timeout, OSError):
                pass

        sock.close()
    except (socket.timeout, ConnectionRefusedError):
        result["state"] = "closed"
    except OSError:
        result["state"] = "filtered"

    return result


# 常见端口服务映射
PORT_SERVICE_MAP = {
    20: "FTP-Data", 21: "FTP", 22: "SSH", 23: "Telnet", 25: "SMTP",
    53: "DNS", 67: "DHCP-Server", 68: "DHCP-Client", 69: "TFTP",
    80: "HTTP", 102: "S7comm", 161: "SNMP", 162: "SNMP-Trap",
    443: "HTTPS", 502: "Modbus", 554: "RTSP",
    1883: "MQTT", 2404: "IEC 60870-5-104", 4840: "OPC UA",
    5060: "SIP", 5683: "CoAP", 8080: "HTTP-Alt", 8443: "HTTPS-Alt",
    8883: "MQTT-TLS", 20000: "DNP3", 44818: "EtherNet/IP", 47808: "BACnet",
}


def main():
    parser = ArgumentParser(description="端口扫描")
    parser.add_argument("--target", "-t", help="目标地址")
    parser.add_argument("--ports", "-p", help="端口列表 (如 '80,443,8000-8100')")
    parser.add_argument("--timeout", type=int, default=0, help="超时(毫秒)")
    parser.add_argument("--banner", action="store_true", help="获取 Banner")
    parser.add_argument("--concurrent", type=int, default=20, help="并发线程数")
    parser.add_argument("--json", action="store_true", dest="output_json", help="JSON 输出")
    args = parser.parse_args()

    # 获取配置
    config, sources = get_net_config(
        cli_target=args.target,
        cli_timeout_ms=args.timeout if args.timeout > 0 else None,
        cli_scan_ports=args.ports,
    )

    target = config["target"]
    timeout_ms = config["timeout_ms"]
    port_str = config["scan_ports"]

    if not target:
        error = {
            "status": "error",
            "action": "scan",
            "error": {"code": "no_target", "message": "未配置目标地址，请用 --target 指定或在 .embeddedskills/config.json 中配置"},
        }
        output_json(error)
        sys.exit(1)

    # 先校验端口，避免把无效值保存进配置、影响之后的扫描
    try:
        ports = parse_ports(port_str)
    except ValueError as exc:
        error = {
            "status": "error",
            "action": "scan",
            "error": {"code": "invalid_ports", "message": str(exc)},
        }
        output_json(error)
        sys.exit(1)

    # 保存确认的配置
    save_project_config(values={
        "target": target,
        "timeout_ms": timeout_ms,
        "scan_ports": port_str,
    })

    open_ports = []

    with ThreadPoolExecutor(max_workers=args.concurrent) as pool:
        futures = {
            pool.submit(scan_port, target, port, timeout_ms, args.banner): port
            for port in ports
        }
        for future in as_completed(futures):
            result = future.result()
            if result["state"] == "open":
                result["service"] = PORT_SERVICE_MAP.get(result["port"], "")
                open_ports.append(result)

    open_ports.sort(key=lambda x: x["port"])

    output = {
        "status": "ok",
        "action": "scan",
        "summary": f"扫描 {target}，检测 {len(ports)} 个端口，发现 {len(open_ports)} 个开放端口",
        "details": {
            "target": target,
            "ports_scanned": len(ports),
            "open_count": len(open_ports),
            "open_ports": open_ports,
        },
    }

    if args.output_json:
        output_json(output)
    else:
        print(f"[net scan] {output['summary']}")
        if open_ports:
            print(f"\n  {'端口':<8} {'状态':<8} {'服务':<16} {'Banner'}")
            print(f"  {'----':<8} {'----':<8} {'----':<16} {'------'}")
            for p in open_ports:
                banner = p.get("banner", "")[:40]
                print(f"  {p['port']:<8} {p['state']:<8} {p['service']:<16} {banner}")
        else:
            print("  未发现开放端口")

    # 更新状态
    update_state_entry("last_net_scan", {
        "target": target,
        "ports_scanned": len(ports),
        "open_count": len(open_ports),
    })


if __name__ == "__main__":
    run_cli(main)

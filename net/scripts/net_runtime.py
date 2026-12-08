"""net skill 私有运行时工具。"""

from __future__ import annotations

import ipaddress
import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from time import sleep
from typing import Any


from _env_config import (
    EnvConfig,
    EnvConfigError,
    default_user_config_path,
    load_env_config,
    resolve_executable,
    resolve_tool,
)


SKILL_DIR = Path(__file__).resolve().parent.parent
SKILL_NAME = "net"
STATE_DIR_NAME = ".embeddedskills"
STATE_FILE_NAME = Path("state") / "net.json"
PROJECT_CONFIG_FILE = "config.json"

WINDOWS_TOOL_DIRS = [
    Path(r"C:\Program Files\Wireshark"),
    Path(r"C:\Program Files (x86)\Wireshark"),
]


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def is_missing(value: Any) -> bool:
    return value is None or value == ""


def decode_text(data: bytes | str | None) -> str:
    """以稳健方式解码命令输出，兼容 Windows 下工具的混合编码。"""
    if data is None:
        return ""
    if isinstance(data, str):
        return data

    for encoding in ("utf-8", "gbk", "cp1252", sys.getdefaultencoding()):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def looks_like_ipv4(value: str) -> bool:
    return bool(re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", value))


def looks_like_ip(value: str) -> bool:
    return looks_like_ipv4(value) or (":" in value and bool(re.fullmatch(r"[0-9a-fA-F:]+(?:%\d+)?", value)))


def resolve_tool_path(configured: str | None, default_name: str) -> str:
    """解析工具路径，优先使用配置，其次 PATH，最后尝试常见安装目录。"""
    candidates: list[str] = []
    if configured and configured.strip():
        candidates.append(configured.strip())
    candidates.append(default_name)

    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)

        expanded = str(Path(candidate).expanduser())
        if Path(expanded).exists():
            return expanded

        resolved = shutil.which(candidate)
        if resolved:
            return resolved

    for base_dir in WINDOWS_TOOL_DIRS:
        candidate_path = base_dir / default_name
        if candidate_path.exists():
            return str(candidate_path)

    return configured.strip() if configured and configured.strip() else default_name


def load_json_file(path: str | Path) -> dict:
    """加载 JSON 文件，不存在返回空字典"""
    file_path = Path(path)
    if not file_path.exists():
        return {}
    try:
        return json.loads(file_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


@contextmanager
def json_write_lock(path: Path):
    """Protect a read-modify-write update without locking readers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def save_json_file(path: str | Path, data: dict) -> None:
    """保存 JSON 文件，自动创建目录"""
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=file_path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        except BaseException:
            stream.close()
            temporary.unlink()
            raise
    try:
        for attempt in range(10):
            try:
                temporary.replace(file_path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 9:
                    raise
                sleep(0.025)
    finally:
        temporary.unlink(missing_ok=True)


def resolve_net_tool(
    env_cfg: EnvConfig,
    *,
    key: str,
    default_name: str,
    cli_value: str | None = None,
) -> tuple[str, str]:
    """解析网络抓包工具路径：CLI > ~/.embeddedskills/config.json (net.<key>) > PATH > Windows Wireshark 默认目录。

    若显式配置或 CLI 指定的路径/命令无效，直接抛出 EnvConfigError，不静默回退。
    """
    default_candidates = (default_name, default_name.removesuffix(".exe")) if default_name.endswith(".exe") else (default_name,)
    resolved, src = resolve_tool(
        env_cfg,
        backend_skill="net",
        backend_keys=(key,),
        cli_value=cli_value,
        default_candidates=default_candidates,
        required=False,
    )
    if resolved:
        return resolved, src

    for base_dir in WINDOWS_TOOL_DIRS:
        candidate_path = base_dir / default_name
        if candidate_path.is_file():
            return str(candidate_path.resolve()), "default_install_dir"

    return default_name, "default"


def workspace_root(workspace: str | None = None) -> Path:
    if not is_missing(workspace):
        return Path(str(workspace)).expanduser().resolve()
    return Path.cwd().resolve()


def load_project_config(workspace: str | None = None) -> dict:
    """从 workspace/.embeddedskills/config.json 读取本 skill 的工程级配置"""
    proj_config = load_json_file(workspace_root(workspace) / STATE_DIR_NAME / PROJECT_CONFIG_FILE)
    return proj_config.get(SKILL_NAME, {})


def save_project_config(workspace: str | None = None, values: dict | None = None) -> None:
    """写回工程级配置，只更新本 skill 的部分"""
    if values is None:
        return
    proj_path = workspace_root(workspace) / STATE_DIR_NAME / PROJECT_CONFIG_FILE
    with json_write_lock(proj_path):
        proj_config = load_json_file(proj_path)
        proj_config[SKILL_NAME] = {**proj_config.get(SKILL_NAME, {}), **values}
        save_json_file(proj_path, proj_config)


def load_workspace_state(workspace: str | None = None) -> dict:
    """从 workspace/.embeddedskills/state/net.json 读取状态"""
    return load_json_file(workspace_root(workspace) / STATE_DIR_NAME / STATE_FILE_NAME)


def save_workspace_state(state: dict, workspace: str | None = None) -> Path:
    """保存状态"""
    file_path = workspace_root(workspace) / STATE_DIR_NAME / STATE_FILE_NAME
    save_json_file(file_path, state)
    return file_path


def update_state_entry(category: str, record: dict, workspace: str | None = None) -> dict:
    """更新状态条目"""
    with json_write_lock(workspace_root(workspace) / STATE_DIR_NAME / STATE_FILE_NAME):
        state = load_workspace_state(workspace)
        state[category] = {**record, "timestamp": record.get("timestamp") or now_iso()}
        file_path = save_workspace_state(state, workspace)
    return {
        "workspace": str(workspace_root(workspace)),
        "file": str(file_path),
        "updated_keys": [category],
        category: state[category],
    }


def normalize_path(value: str | None, base: str | Path | None = None) -> str:
    """路径规范化"""
    if is_missing(value):
        return ""
    path = Path(str(value)).expanduser()
    if base and not path.is_absolute():
        path = Path(base) / path
    return str(path.resolve()) if path.is_absolute() else str(path)


def _first_resolved(mapping: dict, keys: list[str]) -> tuple[Any, str | None]:
    for key in keys:
        value = mapping.get(key)
        if not is_missing(value):
            return value, key
    return None, None


def resolve_param(
    name: str,
    cli_value: Any = None,
    local_config: dict | None = None,
    local_keys: list[str] | None = None,
    project_config: dict | None = None,
    project_keys: list[str] | None = None,
    state: dict | None = None,
    state_keys: list[str] | None = None,
    default: Any = None,
) -> tuple[Any, str]:
    """统一参数解析，优先级: CLI > 环境级 > 工程级 > state > default"""
    if not is_missing(cli_value):
        return cli_value, "cli"

    if local_config and local_keys:
        value, key = _first_resolved(local_config, local_keys)
        if not is_missing(value):
            return value, f"local:{key}"

    if project_config and project_keys:
        value, key = _first_resolved(project_config, project_keys)
        if not is_missing(value):
            return value, f"project:{key}"

    if state and state_keys:
        value, key = _first_resolved(state, state_keys)
        if not is_missing(value):
            return value, f"state:{key}"

    if not is_missing(default):
        return default, "default"

    return None, ""


def parameter_context(name: str, value: Any, source: str) -> dict:
    """记录参数来源"""
    return {"name": name, "value": value, "source": source}


def make_result(
    success: bool = True,
    action: str = "",
    summary: str = "",
    details: dict | None = None,
    error: dict | None = None,
) -> dict:
    """统一结果格式"""
    result = {
        "status": "ok" if success else "error",
        "action": action,
        "summary": summary,
    }
    if details:
        result["details"] = details
    if error:
        result["error"] = error
    return result


def make_timing(start_time: float) -> dict:
    """执行时间记录"""
    elapsed = datetime.now().timestamp() - start_time
    return {
        "started_at": datetime.fromtimestamp(start_time).astimezone().isoformat(timespec="seconds"),
        "finished_at": now_iso(),
        "elapsed_ms": int(elapsed * 1000),
    }


def check_tshark(exe: str = "tshark") -> bool:
    """检查 tshark 是否可用"""
    resolved_exe = resolve_tool_path(exe, "tshark.exe" if sys.platform == "win32" else "tshark")
    try:
        result = subprocess.run([resolved_exe, "--version"], capture_output=True, text=False, timeout=5)
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def parse_tshark_interfaces(tshark_exe: str = "tshark") -> list[dict] | None:
    """解析 tshark -D 获取抓包接口列表"""
    resolved_exe = resolve_tool_path(tshark_exe, "tshark.exe" if sys.platform == "win32" else "tshark")
    try:
        result = subprocess.run(
            [resolved_exe, "-D"], capture_output=True, text=False, timeout=10
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None

    if result.returncode != 0:
        return None

    interfaces = []
    for line in decode_text(result.stdout).splitlines():
        line = line.strip()
        if not line:
            continue
        # 格式: 1. \Device\NPF_{...} (描述)
        m = re.match(r"(\d+)\.\s+(.+?)(?:\s+\((.+?)\))?\s*$", line)
        if m:
            interfaces.append({
                "index": int(m.group(1)),
                "device": m.group(2).strip(),
                "description": m.group(3).strip() if m.group(3) else "",
            })
    return interfaces


def _split_ipconfig_field(line_stripped: str) -> tuple[str, str, bool]:
    """拆分 ipconfig 字段行，优先匹配带点号填充的分隔符，避免值内半角冒号误截断。"""
    m = re.match(r"^(.+?)(?:\s*\.)+\s*[:：]\s*(.*)$", line_stripped)
    if m:
        return m.group(1).strip(), m.group(2).strip(), True
    m = re.match(r"^([^:：]+?)[:：]\s*(.*)$", line_stripped)
    if m:
        return m.group(1).strip(), m.group(2).strip(), True
    return line_stripped, "", False


def parse_ipconfig() -> list[dict]:
    """解析 ipconfig /all 获取网络接口信息"""
    result = subprocess.run(
        # ipconfig 按控制台 OEM 代码页输出：简中为 GBK，繁中为 cp950，日文为 cp932
        ["ipconfig", "/all"], capture_output=True, text=True, encoding="oem", errors="replace", timeout=10,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip() or "ipconfig 执行失败")

    interfaces = []
    current = None
    current_label = ""

    for line in result.stdout.splitlines():
        # 适配器标题行
        adapter_match = re.match(r"^(\S.*?)\s*适配器\s+(.+?)\s*[:：]", line)
        if not adapter_match:
            # 繁中：乙太網路卡 乙太網路: / 無線區域網路介面卡 Wi-Fi: / PPP 介面卡 VPN:
            adapter_match = re.match(r"^((?:PPP\s+)?\S*?(?:介面卡|網路卡))\s+(.+?)\s*[:：]\s*$", line)
        if not adapter_match:
            adapter_match = re.match(r"^(\S.*?)\s+adapter\s+(.+?)\s*[:：]", line, re.IGNORECASE)
        if adapter_match:
            if current:
                interfaces.append(current)
            current = {
                "type": adapter_match.group(1).strip(),
                "name": adapter_match.group(2).strip(),
                "description": "",
                "mac": "",
                "ipv4": "",
                "ipv4_list": [],
                "subnet": "",
                "subnet_list": [],
                "gateway": "",
                "gateway_list": [],
                "dhcp": "",
                "status": "up",
            }
            current_label = ""
            continue

        if current is None:
            continue

        line_stripped = line.strip()
        if not line_stripped:
            current_label = ""
            continue

        ipv4_candidate = re.sub(r"\(.*?\)", "", line_stripped).strip()
        is_bare_ip_continuation = line.startswith(" ") and (
            looks_like_ip(line_stripped) or looks_like_ipv4(ipv4_candidate)
        )
        if is_bare_ip_continuation:
            if current_label == "gateway" and looks_like_ip(line_stripped):
                current["gateway_list"].append(line_stripped)
            elif current_label == "ipv4" and looks_like_ipv4(ipv4_candidate):
                current["ipv4_list"].append(ipv4_candidate)
            elif current_label == "subnet" and looks_like_ipv4(line_stripped):
                current["subnet_list"].append(line_stripped)
            continue

        key, value, has_sep = _split_ipconfig_field(line_stripped)
        if not has_sep:
            current_label = ""
            continue

        if re.match(r"(媒体状态|媒體狀態|Media State)", key, re.IGNORECASE):
            if "断开" in value or "中斷" in value or "disconnected" in value.lower():
                current["status"] = "down"
            current_label = ""
        elif re.match(r"(描述|Description)", key, re.IGNORECASE):
            current["description"] = value
            current_label = ""
        elif re.match(r"(物理地址|實體位址|Physical Address)", key, re.IGNORECASE):
            current["mac"] = value
            current_label = ""
        elif re.match(r"(IPv4 地址|IPv4 位址|IPv4 Address)", key, re.IGNORECASE):
            ipv4 = re.sub(r"\(.*?\)", "", value).strip()
            if looks_like_ipv4(ipv4):
                current["ipv4_list"].append(ipv4)
                current["ipv4"] = current["ipv4_list"][0]
            current_label = "ipv4"
        elif re.match(r"(子网掩码|子網路遮罩|Subnet Mask)", key, re.IGNORECASE):
            if looks_like_ipv4(value):
                current["subnet_list"].append(value)
                current["subnet"] = current["subnet_list"][0]
            current_label = "subnet"
        elif re.match(r"(默认网关|預設閘道|Default Gateway)", key, re.IGNORECASE):
            if looks_like_ip(value):
                current["gateway_list"].append(value)
                current["gateway"] = current["gateway_list"][0]
            current_label = "gateway"
        elif re.match(r"(DHCP 已启用|DHCP 已啟用|DHCP Enabled)", key, re.IGNORECASE):
            # 只看取值：“DHCP 已启用 . . . : 否”的标题本身也含“已启用”
            if value.lower() in {"是", "yes"}:
                current["dhcp"] = "enabled"
            current_label = ""
        else:
            # 遇到其他未知字段（如 DNS 服务器）时清空续行状态，避免后续地址污染当前字段
            current_label = ""

    for iface in interfaces + ([current] if current else []):
        if iface["ipv4_list"] and not iface["ipv4"]:
            iface["ipv4"] = iface["ipv4_list"][0]
        if iface["subnet_list"] and not iface["subnet"]:
            iface["subnet"] = iface["subnet_list"][0]
        if iface["gateway_list"] and not iface["gateway"]:
            iface["gateway"] = iface["gateway_list"][0]

    if current:
        interfaces.append(current)

    return interfaces


def list_network_interfaces() -> list[dict]:
    """使用平台命令枚举接口，保留统一的地址、掩码和网关字段。"""
    system = platform.system()
    if system == "Windows":
        return parse_ipconfig()
    if system != "Linux":
        raise RuntimeError(f"网络接口枚举暂不支持此平台: {system}")

    outputs = []
    for command in (["ip", "-j", "addr"], ["ip", "-j", "route", "show", "default"]):
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout).strip() or "ip 命令执行失败")
        data = json.loads(result.stdout)
        if not isinstance(data, list):
            raise ValueError("ip 命令未返回 JSON 数组")
        outputs.append(data)

    addresses, routes = outputs
    interfaces = []
    for entry in addresses:
        ipv4_entries = [addr for addr in entry.get("addr_info", []) if addr.get("family") == "inet"]
        ipv4_list = [addr["local"] for addr in ipv4_entries]
        subnet_list = [str(ipaddress.IPv4Network(f"0.0.0.0/{addr['prefixlen']}").netmask) for addr in ipv4_entries]
        gateways = [route["gateway"] for route in routes if route.get("dev") == entry["ifname"] and route.get("gateway")]
        interfaces.append({
            "name": entry["ifname"],
            "type": entry.get("link_type", ""),
            "description": entry.get("ifalias", ""),
            "mac": entry.get("address", ""),
            "ipv4": ipv4_list[0] if ipv4_list else "",
            "ipv4_list": ipv4_list,
            "subnet": subnet_list[0] if subnet_list else "",
            "subnet_list": subnet_list,
            "gateway": gateways[0] if gateways else "",
            "gateway_list": gateways,
            "dhcp": "enabled" if any(addr.get("dynamic") for addr in ipv4_entries) else "",
            "status": "up" if "UP" in entry.get("flags", []) and entry.get("operstate", "UNKNOWN").upper() in {"UP", "UNKNOWN"} else "down",
        })
    return interfaces


def get_net_config(
    cli_interface: str | None = None,
    cli_target: str | None = None,
    cli_capture_filter: str | None = None,
    cli_display_filter: str | None = None,
    cli_duration: int | None = None,
    cli_timeout_ms: int | None = None,
    cli_scan_ports: str | None = None,
    cli_capture_format: str | None = None,
    workspace: str | None = None,
    *,
    require_tshark: bool = False,
    require_capinfos: bool = False,
) -> tuple[dict, dict]:
    """
    获取网络配置，按优先级解析参数。
    仅按需读取 ~/.embeddedskills/config.json 解析实际消费的 tshark / capinfos。
    返回 (config_dict, sources_dict)
    """
    proj_cfg = load_project_config(workspace)
    state = load_workspace_state(workspace)

    sources = {}

    # 解析各个参数
    interface, src = resolve_param(
        "interface", cli_interface,
        project_config=proj_cfg, project_keys=["interface"],
        state=state, state_keys=["last_net_interface"],
    )
    sources["interface"] = src or "unknown"

    target, src = resolve_param(
        "target", cli_target,
        project_config=proj_cfg, project_keys=["target"],
        state=state, state_keys=["last_net_target"],
    )
    sources["target"] = src or "unknown"

    capture_filter, src = resolve_param(
        "capture_filter", cli_capture_filter,
        project_config=proj_cfg, project_keys=["capture_filter"],
        state=state, state_keys=["last_capture_filter"],
        default="",
    )
    sources["capture_filter"] = src or "default"

    display_filter, src = resolve_param(
        "display_filter", cli_display_filter,
        project_config=proj_cfg, project_keys=["display_filter"],
        state=state, state_keys=["last_display_filter"],
        default="",
    )
    sources["display_filter"] = src or "default"

    duration, src = resolve_param(
        "duration", cli_duration,
        project_config=proj_cfg, project_keys=["duration"],
        state=state, state_keys=["last_duration"],
        default=30,
    )
    sources["duration"] = src or "default"

    timeout_ms, src = resolve_param(
        "timeout_ms", cli_timeout_ms,
        project_config=proj_cfg, project_keys=["timeout_ms"],
        state=state, state_keys=["last_timeout_ms"],
        default=1000,
    )
    sources["timeout_ms"] = src or "default"

    scan_ports, src = resolve_param(
        "scan_ports", cli_scan_ports,
        project_config=proj_cfg, project_keys=["scan_ports"],
        state=state, state_keys=["last_scan_ports"],
        default="",
    )
    sources["scan_ports"] = src or "default"

    capture_format, src = resolve_param(
        "capture_format", cli_capture_format,
        project_config=proj_cfg, project_keys=["capture_format"],
        state=state, state_keys=["last_capture_format"],
        default="pcapng",
    )
    sources["capture_format"] = src or "default"

    log_dir, src = resolve_param(
        "log_dir", None,
        project_config=proj_cfg, project_keys=["log_dir"],
        default=".embeddedskills/logs/net",
    )
    sources["log_dir"] = src or "default"

    # 按需获取工具路径（环境级配置）
    tshark_exe = ""
    capinfos_exe = ""
    if require_tshark or require_capinfos:
        env_cfg = load_env_config("net")
        if require_tshark:
            default_tshark = "tshark.exe" if sys.platform == "win32" else "tshark"
            tshark_exe, sources["tshark_exe"] = resolve_net_tool(env_cfg, key="tshark_exe", default_name=default_tshark)
        if require_capinfos:
            default_capinfos = "capinfos.exe" if sys.platform == "win32" else "capinfos"
            capinfos_exe, sources["capinfos_exe"] = resolve_net_tool(env_cfg, key="capinfos_exe", default_name=default_capinfos)

    config = {
        "interface": interface,
        "target": target,
        "capture_filter": capture_filter,
        "display_filter": display_filter,
        "duration": duration,
        "timeout_ms": timeout_ms,
        "scan_ports": scan_ports,
        "capture_format": capture_format,
        "log_dir": log_dir,
        "tshark_exe": tshark_exe,
        "capinfos_exe": capinfos_exe,
    }

    return config, sources


def output_json(data: dict, *, indent: int | None = 2, stream=None) -> None:
    """输出 JSON 到 stdout"""
    if "status" in data:
        error = data.get("error") or {}
        if data["status"] == "error":
            message = error.get("message") or data.get("summary") or "Command failed"
            error = {**error, "code": error.get("code") or "command_failed", "message": message}
            data = {**data, "error": error}
        data = {**data, "summary": data.get("summary") or error.get("message") or str(data.get("action", SKILL_NAME)),
                "details": data.get("details") or {}}
    stream = sys.stdout if stream is None else stream
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=indent), file=stream, flush=True)


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        if "--json" in sys.argv[1:]:
            output_json({"status": "error", "action": Path(sys.argv[0]).stem, "summary": message,
                         "error": {"code": "invalid_arguments", "message": message}})
            raise SystemExit(2)
        super().error(message)


def run_cli(main) -> None:
    try:
        main()
    except EnvConfigError as exc:
        if "--json" not in sys.argv[1:]:
            print(f"错误: {exc.message}", file=sys.stderr)
            raise SystemExit(1) from exc
        output_json({
            "status": "error",
            "action": Path(sys.argv[0]).stem,
            "summary": exc.message,
            "details": exc.details,
            "error": {"code": exc.code, "message": exc.message},
        })
        raise SystemExit(1) from exc
    except (OSError, ValueError) as exc:
        if "--json" not in sys.argv[1:]:
            raise
        output_json({"status": "error", "action": Path(sys.argv[0]).stem, "summary": str(exc),
                     "error": {"code": "command_failed", "message": str(exc)}})
        raise SystemExit(1) from exc

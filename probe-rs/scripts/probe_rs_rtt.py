"""probe-rs RTT 日志读取。"""

from __future__ import annotations

import queue
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path


from probe_rs_runtime import (  # noqa: E402
    EnvConfig,
    EnvConfigError,
    emit_stream_record,
    get_state_entry,
    hidden_subprocess_kwargs,
    is_missing,
    load_env_config,
    load_project_config,
    load_workspace_state,
    make_result,
    make_timing,
    normalize_path,
    now_iso,
    output_json,
    parameter_context,
    resolve_tool,
    save_project_config,
    update_state_entry,
    workspace_root,
    ArgumentParser,
    run_cli,
)


ERROR_PATTERNS = [
    (r"no probes were found", "no_probe_found", "未检测到调试探针，请检查 USB 连接和驱动"),
    (r"multiple probes were found", "multiple_probes", "检测到多个探针，请通过 --probe 显式指定"),
    (r"chip.*not found", "chip_not_found", "未找到目标芯片描述，请确认 --chip 配置"),
    (r"failed to open probe", "probe_open_failed", "打开调试探针失败，请检查探针占用、驱动和 USB 连接"),
    (r"failed to open the debug probe", "probe_open_failed", "打开调试探针失败，请检查探针占用、驱动和 USB 连接"),
    (r"error while probing target", "probe_open_failed", "打开调试探针失败，请检查探针占用、驱动和 USB 连接"),
    (r"unexpected answer to command", "probe_protocol_error", "探针返回异常响应，请检查固件、驱动和链路稳定性"),
    (r"permission denied", "permission_denied", "访问调试探针被拒绝，请检查驱动和权限"),
    (r"timed out", "timeout", "操作超时，请检查连接和速度配置"),
]


def cleanup(proc: subprocess.Popen | None) -> None:
    if proc and proc.poll() is None:
        try:
            if sys.platform == "win32":
                proc.terminate()
            else:
                proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            proc.kill()


def start_stream_reader(stream) -> queue.Queue:
    line_queue: queue.Queue = queue.Queue()

    def _reader() -> None:
        try:
            for line in iter(stream.readline, ""):
                line_queue.put(line)
        finally:
            line_queue.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    return line_queue


def _state_lookup(state: dict) -> dict:
    last_debug = get_state_entry(state, "last_debug")
    last_flash = get_state_entry(state, "last_flash")
    last_debug_artifacts = (last_debug.get("artifacts") or {}) if isinstance(last_debug, dict) else {}
    return {
        "chip": last_debug.get("chip") or last_flash.get("chip"),
        "probe": last_debug.get("probe") or last_flash.get("probe"),
        "protocol": last_debug.get("protocol") or last_flash.get("protocol"),
        "speed": last_debug.get("speed") or last_flash.get("speed"),
        "connect_under_reset": last_debug.get("connect_under_reset") or last_flash.get("connect_under_reset"),
        "elf_file": last_debug.get("debug_file") or last_debug_artifacts.get("debug_file"),
    }


def resolve_probe_params(args, env_cfg: EnvConfig, project_config: dict, state_lookup: dict, workspace: Path) -> tuple[dict, dict]:
    parameter_sources: dict[str, str] = {}

    exe, parameter_sources["exe"] = resolve_tool(
        env_cfg,
        tool_key="probe_rs",
        backend_skill="probe-rs",
        cli_value=args.exe,
        required=True,
    )

    chip = args.chip
    chip_source = "cli"
    if is_missing(chip):
        chip = project_config.get("chip")
        chip_source = "project_config"
    if is_missing(chip):
        chip = state_lookup.get("chip")
        chip_source = "state"
    parameter_sources["chip"] = chip_source

    protocol = args.protocol
    protocol_source = "cli"
    if is_missing(protocol):
        protocol = project_config.get("protocol")
        protocol_source = "project_config"
    if is_missing(protocol):
        protocol = state_lookup.get("protocol")
        protocol_source = "state"
    if is_missing(protocol):
        protocol = "swd"
        protocol_source = "default"
    parameter_sources["protocol"] = protocol_source

    probe = args.probe
    probe_source = "cli"
    if is_missing(probe):
        probe = project_config.get("probe")
        probe_source = "project_config"
    if is_missing(probe):
        probe = state_lookup.get("probe")
        probe_source = "state"
    parameter_sources["probe"] = probe_source

    speed = args.speed
    speed_source = "cli"
    if is_missing(speed):
        speed = project_config.get("speed")
        speed_source = "project_config"
    if is_missing(speed):
        speed = state_lookup.get("speed")
        speed_source = "state"
    if is_missing(speed):
        speed = "4000"
        speed_source = "default"
    parameter_sources["speed"] = speed_source

    connect_under_reset = args.connect_under_reset
    connect_source = "cli" if args.connect_under_reset else ""
    if not connect_under_reset:
        value = project_config.get("connect_under_reset")
        if value is not None:
            connect_under_reset = bool(value)
            connect_source = "project_config"
    if not connect_under_reset:
        value = state_lookup.get("connect_under_reset")
        if value is not None:
            connect_under_reset = bool(value)
            connect_source = "state"
    if not connect_source:
        connect_source = "default"
    parameter_sources["connect_under_reset"] = connect_source

    elf_file = args.elf
    elf_source = "cli"
    if is_missing(elf_file):
        elf_file = project_config.get("elf") or project_config.get("elf_file") or project_config.get("debug_file")
        elf_source = "project_config"
    if is_missing(elf_file):
        elf_file = state_lookup.get("elf_file")
        elf_source = "state"
    if not is_missing(elf_file):
        elf_file = normalize_path(str(workspace / Path(str(elf_file)).expanduser()))
        if not Path(elf_file).is_file():
            elf_file = ""
            elf_source = "state:missing"
    parameter_sources["elf"] = elf_source

    return (
        {
            "exe": exe,
            "chip": chip,
            "protocol": protocol,
            "probe": probe,
            "speed": str(speed),
            "connect_under_reset": bool(connect_under_reset),
            "elf_file": elf_file,
        },
        parameter_sources,
    )


def build_attach_command(params: dict) -> list[str]:
    if is_missing(params["chip"]):
        raise ValueError("缺少必要参数: chip")
    if is_missing(params["elf_file"]):
        raise ValueError("缺少必要参数: elf，必须提供 --elf，或保证 本技能调试记录 中存在有效 ELF 文件")
    cmd = [
        params["exe"],
        "attach",
        "--non-interactive",
        "--chip",
        params["chip"],
        "--protocol",
        params["protocol"],
        "--speed",
        params["speed"],
    ]
    if params["probe"]:
        cmd.extend(["--probe", params["probe"]])
    if params["connect_under_reset"]:
        cmd.append("--connect-under-reset")
    cmd.append(params["elf_file"])
    return cmd


def detect_runtime_error(text: str) -> tuple[str, str] | None:
    for pattern, code, message in ERROR_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return code, message
    return None


def main() -> None:
    parser = ArgumentParser(description="probe-rs RTT 日志读取")
    parser.add_argument("--exe", default=None, help="probe-rs 可执行文件")
    parser.add_argument("--chip", default=None, help="芯片型号")
    parser.add_argument("--elf", default=None, help="ELF 文件路径")
    parser.add_argument("--protocol", default=None, choices=["swd", "jtag"], help="调试协议")
    parser.add_argument("--probe", default=None, help="探针选择器")
    parser.add_argument("--speed", default=None, help="调试速率 kHz")
    parser.add_argument("--connect-under-reset", action="store_true", help="连接时保持 reset")
    parser.add_argument("--duration", type=float, default=0, help="读取时长(秒)，0=持续运行")
    parser.add_argument("--config", default=None, help="环境配置文件路径（默认读取 ~/.embeddedskills/config.json）")
    parser.add_argument("--workspace", default=None, help="workspace 根目录，默认当前目录")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()

    started_at = now_iso()
    started_ts = time.time()
    workspace = workspace_root(args.workspace)
    state = load_workspace_state(str(workspace))
    state_lookup = _state_lookup(state)
    project_config = load_project_config(str(workspace))

    config_path: str | None = None
    try:
        env_cfg = load_env_config("probe-rs", cli_config=args.config)
        config_path = str(env_cfg.config_path) if env_cfg.config_path else None
        params, parameter_sources = resolve_probe_params(args, env_cfg, project_config, state_lookup, workspace)
    except EnvConfigError as exc:
        result = make_result(
            status="error",
            action="rtt",
            summary=exc.message,
            details=exc.details,
            context=parameter_context(provider="probe-rs", workspace=str(workspace), config_path=config_path),
            error={"code": exc.code, "message": exc.message},
            timing=make_timing(started_at, (time.time() - started_ts) * 1000),
        )
        if args.as_json:
            output_json(result)
        else:
            print(f"错误: {exc.message}", file=sys.stderr)
        sys.exit(1)
    try:
        cmd = build_attach_command(params)
    except ValueError as exc:
        result = make_result(
            status="error",
            action="rtt",
            summary=str(exc),
            context=parameter_context(provider="probe-rs", workspace=str(workspace), parameter_sources=parameter_sources, config_path=config_path),
            error={"code": "invalid_args", "message": str(exc)},
            timing=make_timing(started_at, (time.time() - started_ts) * 1000),
        )
        if args.as_json:
            output_json(result)
        else:
            print(f"错误: {exc}", file=sys.stderr)
        sys.exit(1)

    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **hidden_subprocess_kwargs(new_process_group=True),
        )
    except FileNotFoundError:
        result = make_result(
            status="error",
            action="rtt",
            summary=f"probe-rs 不存在或不在 PATH 中: {params['exe']}",
            context=parameter_context(provider="probe-rs", workspace=str(workspace), parameter_sources=parameter_sources, config_path=config_path),
            error={"code": "exe_not_found", "message": f"probe-rs 不存在或不在 PATH 中: {params['exe']}"},
            timing=make_timing(started_at, (time.time() - started_ts) * 1000),
        )
        if args.as_json:
            output_json(result)
        else:
            print(f"错误: {result['error']['message']}", file=sys.stderr)
        sys.exit(1)

    stdout_queue = start_stream_reader(proc.stdout)
    stderr_queue = start_stream_reader(proc.stderr)

    startup_deadline = time.time() + 1.5
    buffered_stdout: list[str] = []
    buffered_stderr: list[str] = []
    while time.time() < startup_deadline:
        while True:
            try:
                item = stdout_queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                break
            buffered_stdout.append(item)
        while True:
            try:
                item = stderr_queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                break
            buffered_stderr.append(item)
        combined_startup = "\n".join(buffered_stderr + buffered_stdout)
        startup_error = detect_runtime_error(combined_startup)
        if startup_error:
            cleanup(proc)
            code, message = startup_error
            result = make_result(
                status="error",
                action="rtt",
                summary=message,
                details={
                    "chip": params["chip"],
                    "command": cmd,
                    "returncode": proc.poll() if proc.poll() is not None else 1,
                    "output": combined_startup,
                },
                context=parameter_context(provider="probe-rs", workspace=str(workspace), parameter_sources=parameter_sources, config_path=config_path),
                error={"code": code, "message": message},
                timing=make_timing(started_at, (time.time() - started_ts) * 1000),
            )
            if args.as_json:
                output_json(result)
            else:
                print(f"错误: {message}", file=sys.stderr)
            sys.exit(1)
        if proc.poll() is not None:
            break
        time.sleep(0.05)

    if proc.poll() is not None:
        combined_startup = "\n".join(buffered_stderr + buffered_stdout)
        message = combined_startup or "probe-rs RTT 启动失败"
        result = make_result(
            status="error",
            action="rtt",
            summary="probe-rs RTT 启动失败",
            details={
                "chip": params["chip"],
                "command": cmd,
                "returncode": proc.returncode,
                "output": combined_startup,
            },
            context=parameter_context(provider="probe-rs", workspace=str(workspace), parameter_sources=parameter_sources, config_path=config_path),
            error={"code": "startup_failed", "message": message},
            timing=make_timing(started_at, (time.time() - started_ts) * 1000),
        )
        if args.as_json:
            output_json(result)
        else:
            print(f"错误: {message}", file=sys.stderr)
        sys.exit(1)

    state_info = update_state_entry(
        "last_observe",
        {
            "provider": "probe-rs",
            "action": "rtt",
            "chip": params["chip"],
            "probe": params["probe"] or "",
            "protocol": params["protocol"],
            "speed": params["speed"],
        },
        str(workspace),
    )
    save_project_config(str(workspace), {
        "chip": params["chip"],
        "protocol": params["protocol"],
        "probe": params["probe"] or "",
        "speed": params["speed"],
        "connect_under_reset": params["connect_under_reset"],
    })

    if args.as_json:
        header = make_result(
            status="ok",
            action="rtt",
            summary="probe-rs RTT 已启动",
            details={"command": cmd, "chip": params["chip"], "probe": params["probe"] or ""},
            context=parameter_context(provider="probe-rs", workspace=str(workspace), parameter_sources=parameter_sources, config_path=config_path),
            state=state_info,
            timing=make_timing(started_at, (time.time() - started_ts) * 1000),
        )
        output_json({**header, "event": "start", "timestamp": now_iso()}, indent=None)
    else:
        print(f"[probe-rs rtt] 已启动，chip={params['chip']}")

    deadline = time.time() + args.duration if args.duration > 0 else None
    stdout_done = False
    stderr_done = False
    lines = len(buffered_stdout)

    for item in buffered_stdout:
        emit_stream_record(source="probe-rs", channel_type="rtt", text=item, as_json=args.as_json)
    for item in buffered_stderr:
        emit_stream_record(source="probe-rs", channel_type="rtt", stream_type="stderr", text=item, as_json=args.as_json)

    try:
        while True:
            if deadline and time.time() >= deadline:
                break
            if proc.poll() is not None and stdout_done and stderr_done:
                break

            handled = False
            try:
                item = stdout_queue.get(timeout=0.1)
                handled = True
                if item is None:
                    stdout_done = True
                else:
                    lines += 1
                    emit_stream_record(source="probe-rs", channel_type="rtt", text=item, as_json=args.as_json)
            except queue.Empty:
                pass

            try:
                item = stderr_queue.get_nowait()
                handled = True
                if item is None:
                    stderr_done = True
                else:
                    emit_stream_record(source="probe-rs", channel_type="rtt", stream_type="stderr", text=item, as_json=args.as_json)
            except queue.Empty:
                pass

            if not handled:
                time.sleep(0.05)
    finally:
        cleanup(proc)

    elapsed_ms = (time.time() - started_ts) * 1000
    if args.as_json:
        footer = make_result(
            status="ok",
            action="rtt",
            summary="probe-rs RTT 已结束",
            details={"chip": params["chip"], "lines": lines},
            context=parameter_context(provider="probe-rs", workspace=str(workspace), parameter_sources=parameter_sources, config_path=config_path),
            metrics={"lines": lines},
            timing=make_timing(started_at, elapsed_ms),
        )
        output_json({**footer, "event": "summary", "timestamp": now_iso()}, indent=None)
    else:
        print(f"[probe-rs rtt] 已结束，lines={lines}")


if __name__ == "__main__":
    run_cli(main)

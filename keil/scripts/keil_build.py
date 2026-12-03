"""Keil MDK 构建 / 重建 / 清理 / 烧录。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import uuid4


from keil_runtime import (  # noqa: E402
    EnvConfigError,
    build_artifacts,
    get_state_entry,
    hidden_subprocess_kwargs,
    is_missing,
    json_write_lock,
    load_env_config,
    load_project_config,
    load_workspace_state,
    make_result,
    make_timing,
    now_iso,
    output_json,
    parameter_context,
    resolve_param,
    resolve_tool,
    save_project_config,
    update_state_entries,
    update_state_entry,
    workspace_root,
    ArgumentParser,
    run_cli,
)


ERRORLEVEL_MAP = {
    0: ("ok", "无错误或警告"),
    1: ("ok", "有警告"),
    2: ("error", "有错误"),
    3: ("error", "致命错误"),
    11: ("error", "无法打开工程文件"),
    12: ("error", "设备数据库缺失"),
    13: ("error", "写入错误"),
    15: ("error", "UV4 访问错误"),
    20: ("error", "未知错误"),
}

ACTION_FLAG = {
    "build": "-b",
    "rebuild": "-r",
    "clean": "-c",
    "flash": "-f",
}

UV4_TIMEOUT_SEC = 1800

GENERATED_OUTPUT_SUFFIXES = {
    ".axf",
    ".elf",
    ".hex",
    ".bin",
    ".o",
    ".d",
    ".crf",
    ".dep",
    ".htm",
    ".lnp",
    ".iex",
}


BUILD_SUMMARY = re.compile(
    r'^\s*"([^"\r\n]+)"\s*-\s*(\d+)\s+Error\(s\)\s*,\s*(\d+)\s+Warning\(s\)\.?[^\S\r\n]*$',
    re.MULTILINE | re.IGNORECASE,
)
TARGET_HEADING = re.compile(r"^(?:Rebuild|Build) target '(.+)'$", re.MULTILINE | re.IGNORECASE)


def parse_log(content: str) -> tuple[dict, list[re.Match]]:
    summaries = list(BUILD_SUMMARY.finditer(content))
    metrics = {
        "errors": sum(int(item[2]) for item in summaries),
        "warnings": sum(int(item[3]) for item in summaries),
        "flash_bytes": 0,
        "ram_bytes": 0,
    }
    size_match = re.search(
        r"Program Size:\s+Code=(\d+)\s+RO-data=(\d+)\s+RW-data=(\d+)\s+ZI-data=(\d+)",
        content,
    )
    if size_match:
        code_size, ro_data, rw_data, zi_data = map(int, size_match.groups())
        metrics["flash_bytes"] = code_size + ro_data + rw_data
        metrics["ram_bytes"] = rw_data + zi_data
    return metrics, summaries


def read_log(log_file: Path) -> str:
    try:
        data = log_file.read_bytes()
    except OSError:
        return ""
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = data.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")
    return content.replace("\r\n", "\n").replace("\r", "\n")


def _resolve_path(base_dir: Path, raw_path: str) -> Path:
    raw_path = (raw_path or "").strip()
    if not raw_path:
        return base_dir
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def _resolve_workspace_path(workspace: Path, raw_path: str | None, default: str) -> str:
    value = default if is_missing(raw_path) else str(raw_path)
    path = Path(value)
    return str(path.resolve() if path.is_absolute() else (workspace / path).resolve())


def _resolve_project_path(workspace: Path, raw_path: str | None) -> str:
    if is_missing(raw_path):
        return ""
    path = Path(str(raw_path)).expanduser()
    return str(path.resolve() if path.is_absolute() else (workspace / path).resolve())


def _make_relative_to_workspace(workspace: Path, path: str) -> str:
    """将绝对路径转换为相对于 workspace 的相对路径"""
    try:
        p = Path(path).resolve()
        ws = workspace.resolve()
        rel = p.relative_to(ws)
        return str(rel).replace("\\", "/")
    except ValueError:
        return path


PROJECT_SUFFIXES = (".uvprojx", ".uvproj")


def _read_target(project: Path, target: str) -> tuple[str, ET.Element | None, str]:
    data = project.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if project.suffix.lower() not in PROJECT_SUFFIXES:
        return target, None, digest
    choices = [
        (item.findtext("TargetName", "").strip(), item)
        for item in ET.fromstring(data).iter("Target")
    ]
    choices = [(name, item) for name, item in choices if name]
    matches = [(name, item) for name, item in choices if not target or name == target]
    if len(matches) != 1:
        names = ", ".join(name for name, _ in choices)
        raise ValueError(f"无法确定唯一 Keil Target：{target or '未指定'}。候选：{names or '无'}")
    name, item = matches[0]
    return name, item.find("TargetOption/TargetCommonOption"), digest


def _output_paths(project: Path, common: ET.Element) -> tuple[Path, dict[str, Path]]:
    directory = _resolve_path(project.parent, common.findtext("OutputDirectory", ""))
    name = common.findtext("OutputName", project.stem).strip()
    paths = {
        "axf_file": directory / f"{name}.axf",
        "elf_file": directory / f"{name}.elf",
        "bin_file": directory / f"{name}.bin",
    }
    if name:
        paths["program"] = directory / name  # C51 can report an extensionless executable.
    if common.findtext("CreateHexFile", "").strip() == "1":
        paths["hex_file"] = directory / f"{name}.hex"
    return directory, paths


def _fingerprint(path: Path) -> list | None:
    try:
        if not path.is_file():
            return None
        info = path.stat()
        if not info.st_size:
            return None
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        after = path.stat()
        if (info.st_size, info.st_mtime_ns) == (after.st_size, after.st_mtime_ns):
            return [info.st_size, info.st_mtime_ns, digest]
    except OSError:
        pass
    return None


def _is_noop(log: str, summary: re.Match, target: str) -> bool:
    if not re.search(r"^Build target '" + re.escape(target) + r"'$", log, re.MULTILINE):
        return False
    remaining = log[:summary.start()] + log[summary.end():]
    return all(
        not line.strip() or line == f"Build target '{target}'"
        or line.startswith(("*** Using Compiler ", "Build Time Elapsed:"))
        for line in remaining.splitlines()
    )


def _collect_target_artifacts(
    action: str, project: Path, target: str, common: ET.Element, log: str,
    summary: re.Match, before: dict, previous: dict,
) -> tuple[dict, dict, str]:
    directory, paths = _output_paths(project, common)
    reported = _resolve_path(project.parent, summary[1].replace("\\", "/")).resolve()
    native = next(
        (key for key in ("elf_file", "axf_file", "program") if key in paths and paths[key].resolve() == reported),
        "",
    )
    if not native:
        return {}, {}, ""
    verified = {}
    noop = action == "build" and _is_noop(log, summary, target)
    hex_written = bool(re.search(
        r"^FromELF:[^\S\r\n]+creating hex file\.\.\.[^\S\r\n]*$",
        log, re.MULTILINE | re.IGNORECASE,
    )) or any(
        _resolve_path(project.parent, source.replace("\\", "/")).resolve() == reported
        for source in re.findall(r'^creating hex file from "([^"\r\n]+)"\.\.\.', log, re.MULTILINE | re.IGNORECASE)
    )
    for key, path in paths.items():
        current = _fingerprint(path)
        if current is None:
            continue
        generated = current != before.get(key)
        if key == native:
            generated |= bool(re.search(r"^linking\.\.\.$", log, re.MULTILINE | re.IGNORECASE))
        elif key == "hex_file":
            generated |= hex_written
        if generated or (noop and current == previous.get(key) == before.get(key)):
            verified[key] = current

    details = _verified_artifacts(directory, paths, verified)
    return details, verified, native if native in verified else ""


def _verified_artifacts(directory: Path, paths: dict, verified: dict) -> dict:
    details = {key: str(paths[key].resolve()) for key in verified if key != "program"}
    debug_file = details.get("elf_file") or details.get("axf_file")
    if debug_file:
        details["debug_file"] = debug_file
    flash_file = details.get("hex_file") or details.get("bin_file") or debug_file
    if flash_file:
        details["flash_file"] = flash_file
    if directory.is_dir():
        details["output_dir"] = str(directory.resolve())
    return details


def _cleanup_generated_outputs(project: Path, common: ET.Element) -> dict:
    output_dir, _ = _output_paths(project, common)
    if not output_dir.is_dir():
        return {}
    output_name = common.findtext("OutputName", project.stem).strip()

    removed: list[str] = []
    prefix = output_name.lower()
    for item in output_dir.iterdir():
        if not item.is_file():
            continue
        suffix = item.suffix.lower()
        name = item.name.lower()
        should_remove = suffix in GENERATED_OUTPUT_SUFFIXES or (
            name.startswith(prefix) if prefix else name in GENERATED_OUTPUT_SUFFIXES
        )
        if not should_remove:
            continue
        try:
            item.unlink()
            removed.append(str(item.resolve()))
        except OSError:
            continue

    details: dict[str, object] = {
        "output_dir": str(output_dir.resolve()),
        "removed_files": removed,
        "removed_count": len(removed),
    }
    return details


def _build_summary(action: str, status: str, metrics: dict) -> str:
    errors = metrics.get("errors", 0)
    warnings = metrics.get("warnings", 0)
    if status == "error":
        return f"{action} 失败，errors={errors} warnings={warnings}"
    if action in ("build", "rebuild"):
        return f"{action} 成功，errors={errors} warnings={warnings}"
    return f"{action} 成功"


def _next_actions(action: str, artifacts: dict) -> list[str]:
    actions: list[str] = []
    if action in ("build", "rebuild") and artifacts.get("flash_file"):
        actions.append("可直接复用 artifacts.flash_file 继续 flash")
    if action in ("build", "rebuild") and artifacts.get("debug_file"):
        actions.append("可直接复用 artifacts.debug_file 继续 gdb 调试")
    return actions


def _extract_uv4_error(action: str, proc: subprocess.CompletedProcess[str], log_file: Path, errorlevel_desc: str) -> dict:
    log_tail = "\n".join(read_log(log_file).splitlines()[-40:])

    combined = "\n".join(part for part in (proc.stdout, proc.stderr, log_tail) if part).strip()
    if action == "flash":
        flash_failed = re.search(r"(Flash Download failed\s+-\s+.+)", combined, re.IGNORECASE)
        if flash_failed:
            return {"code": "flash_failed", "message": flash_failed.group(1).strip()}
        if re.search(r"Programming Failed!", combined, re.IGNORECASE):
            return {"code": "flash_failed", "message": "Programming Failed"}

    patterns = [
        (r"\*\*\*\s*error\s+\d+:\s+(.+)", "uv4_error"),
        (r"Error:\s+(.+)", "uv4_error"),
    ]
    for pattern, code in patterns:
        match = re.search(pattern, combined, re.IGNORECASE)
        if match:
            return {"code": code, "message": match.group(1).strip()}

    return {
        "code": f"{action}_failed",
        "message": errorlevel_desc or "UV4 执行失败",
    }


def run_uv4(
    uv4_exe: str, action: str, project: str, target: str, log_dir: str,
    clean_first: bool, common: ET.Element | None, project_digest: str, previous: dict,
) -> dict:
    project_path = Path(project).resolve()
    if not project_path.exists():
        return {
            "status": "error",
            "action": action,
            "error": {"code": "project_not_found", "message": f"工程文件不存在: {project_path}"},
        }

    if not os.path.isfile(uv4_exe):
        return {
            "status": "error",
            "action": action,
            "error": {"code": "uv4_not_found", "message": f"UV4.exe 不存在: {uv4_exe}"},
        }

    log_path = Path(log_dir).resolve()
    log_path.mkdir(parents=True, exist_ok=True)
    log_file = log_path / f"{project_path.stem}-{action}-{uuid4().hex}.log"
    build = action in ("build", "rebuild")
    before = {}
    if build and common is not None:
        _, paths = _output_paths(project_path, common)
        before = {key: _fingerprint(path) for key, path in paths.items()}
    details = {"project": str(project_path), "target": target, "log_file": str(log_file)}

    flag = ACTION_FLAG[action]
    if action == "rebuild" and clean_first:
        flag = "-cr"

    cmd = [uv4_exe, flag, str(project_path), "-j0", "-o", str(log_file)]
    if target:
        cmd.extend(["-t", target])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=UV4_TIMEOUT_SEC,
            cwd=str(project_path.parent),
            encoding="utf-8",
            errors="replace",
            **hidden_subprocess_kwargs(),
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "action": action,
            "details": details,
            "error": {"code": "timeout", "message": f"UV4.exe 执行超时({UV4_TIMEOUT_SEC}s)"},
        }
    except Exception as exc:  # pragma: no cover - 兜底异常
        return {
            "status": "error",
            "action": action,
            "details": details,
            "error": {"code": "exec_error", "message": str(exc)},
        }

    content = read_log(log_file)
    metrics, summaries = parse_log(content)
    status, errorlevel_desc = ERRORLEVEL_MAP.get(proc.returncode, ("error", f"未知返回码: {proc.returncode}"))
    details.update(errorlevel=proc.returncode, errorlevel_desc=errorlevel_desc)
    result = {"status": status, "action": action, "metrics": metrics, "details": details}
    if status == "error" or metrics["errors"]:
        result.update(status="error", error=_extract_uv4_error(action, proc, log_file, errorlevel_desc))
        return result
    if action == "clean" and common is not None:
        details.update(_cleanup_generated_outputs(project_path, common))
    if not build:
        return result

    headings = list(TARGET_HEADING.finditer(content))
    valid_summary = bool(summaries) and len(headings) <= len(summaries)
    if headings and summaries and headings[-1].start() > summaries[-1].start():
        valid_summary = False
    if common is not None:
        valid_summary &= len(summaries) == 1 and (not headings or (len(headings) == 1 and headings[0][1] == target))
    if not valid_summary or re.search(r"^Target not created\.", content, re.MULTILINE | re.IGNORECASE):
        result.update(status="error", error={
            "code": "build_log_unverified",
            "message": "当前 UV4 日志缺少匹配的构建完成摘要，无法确认结果。",
        })
        return result
    if common is not None and hashlib.sha256(project_path.read_bytes()).hexdigest() == project_digest:
        artifacts, fingerprints, native = _collect_target_artifacts(
            action, project_path, target, common, content, summaries[-1], before, previous,
        )
        details.update(artifacts)
        result.update(fingerprints=fingerprints, native=native)
    return result


def check_last_build_ok(project: Path, common: ET.Element | None, digest: str, record: dict) -> bool:
    if common is None or record.get("status") != "ok" or record.get("project_digest") != digest:
        return False
    fingerprints = get_state_entry(record, "fingerprints")
    native = record.get("native")
    if native not in ("axf_file", "elf_file", "program") or native not in fingerprints:
        return False
    _, paths = _output_paths(project, common)
    return all(key in paths and fingerprint is not None and _fingerprint(paths[key]) == fingerprint
               for key, fingerprint in fingerprints.items())


def _run_attempt(uv4_exe, action, project, target, log_dir, clean_first, common, digest, workspace):
    state = load_workspace_state(str(workspace))
    attempts = get_state_entry(state, "build_attempts")
    key = os.path.normcase(project)
    records = get_state_entry(attempts, key)
    previous = get_state_entry(records, target)
    if action == "flash":
        if Path(project).suffix.lower() == ".uvmpw":
            return {
                "status": "error", "action": action, "details": {"project": project, "target": target, "log_dir": log_dir},
                "error": {
                    "code": "build_not_clean",
                    "message": "请指定 .uvmpw 中要烧录的 .uvprojx 或 .uvproj 和 Target，先构建该子工程，再用相同参数执行 flash。",
                },
            }
        if not check_last_build_ok(Path(project), common, digest, previous):
            return {
                "status": "error", "action": action, "details": {"project": project, "target": target, "log_dir": log_dir},
                "error": {"code": "build_not_clean", "message": "无法验证此工程和 Target 的最近构建。请先执行 build 或 rebuild。"},
            }
        result = run_uv4(uv4_exe, action, project, target, log_dir, clean_first, common, digest, {})
        if result["status"] == "ok":
            directory, paths = _output_paths(Path(project), common)
            result["details"].update(_verified_artifacts(directory, paths, previous["fingerprints"]))
            artifacts = _result_artifacts(result["details"])
            _save_confirmed_config(workspace, project, target, log_dir)
            result["state"] = update_state_entry(
                "last_flash",
                {"provider": "keil", "action": action, "project": project,
                 "target": target, "artifacts": artifacts, **artifacts},
                str(workspace),
            )
        return result

    affects_project = action == "clean" or (action == "rebuild" and clean_first)
    aggregate = Path(project).suffix.lower() == ".uvmpw"
    if aggregate:
        attempts.clear()
    elif affects_project:
        records.clear()
    record = {"status": "pending", "action": action}
    if not aggregate:
        records[target] = record
        attempts[key] = records
    last_build = get_state_entry(state, "last_build")
    hint_matches = os.path.normcase(_resolve_project_path(workspace, last_build.get("project"))) == key
    if aggregate or (hint_matches and (affects_project or last_build.get("target") == target)):
        last_build = {name: last_build[name] for name in ("provider", "project", "target", "log_dir") if name in last_build}
    update_state_entries({"build_attempts": attempts, "last_build": last_build}, str(workspace))
    reuse = {}
    if previous.get("status") == "ok" and previous.get("project_digest") == digest:
        reuse = get_state_entry(previous, "fingerprints")
    result = run_uv4(uv4_exe, action, project, target, log_dir, clean_first, common, digest, reuse)
    record.update(status=result["status"], project_digest=digest, fingerprints=result.get("fingerprints", {}),
                  native=result.get("native", ""))
    artifacts = _result_artifacts(result.get("details", {})) if result["status"] == "ok" else {}
    if result["status"] == "ok":
        _save_confirmed_config(workspace, project, target, log_dir)
    if action in ("build", "rebuild") and result["status"] == "ok":
        last_build = {
            "provider": "keil", "action": action, "project": project, "target": target, "log_dir": log_dir,
            "artifacts": artifacts, **artifacts, "timestamp": now_iso(),
        }
    state_info = update_state_entries({"build_attempts": attempts, "last_build": last_build}, str(workspace))
    if action in ("build", "rebuild") and result["status"] == "ok":
        state_info.pop("build_attempts")
        state_info["updated_keys"] = ["last_build"]
        result["state"] = state_info
    return result


def _save_confirmed_config(workspace: Path, project: str, target: str, log_dir: str) -> None:
    save_project_config(str(workspace), {
        "project": _make_relative_to_workspace(workspace, project),
        "target": target,
        "log_dir": _make_relative_to_workspace(workspace, log_dir),
    })


def _result_artifacts(details: dict) -> dict:
    keys = ("axf_file", "elf_file", "hex_file", "bin_file", "flash_file", "debug_file", "output_dir", "log_file")
    return build_artifacts(**{key: details.get(key) for key in keys})


def main() -> None:
    parser = ArgumentParser(description="Keil MDK 构建/重建/清理/烧录")
    parser.add_argument("action", choices=["build", "rebuild", "clean", "flash"])
    parser.add_argument("--uv4", default=None, help="UV4.exe 路径")
    parser.add_argument("--project", default=None, help="工程文件路径")
    parser.add_argument("--target", default=None, help="Target 名称")
    parser.add_argument("--log-dir", default=None, help="日志输出目录")
    parser.add_argument("--clean-first", action="store_true", help="rebuild 时先 clean")
    parser.add_argument("--config", default=None, help="环境配置文件路径（默认读取 ~/.embeddedskills/config.json）")
    parser.add_argument("--workspace", default=None, help="workspace 根目录，默认当前目录")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()

    started_at = now_iso()
    started_ts = time.time()
    workspace = workspace_root(args.workspace)
    
    project_config = load_project_config(str(workspace))
    state = load_workspace_state(str(workspace))
    last_build = get_state_entry(state, "last_build")

    parameter_sources: dict[str, str] = {}
    config_path_str: str | None = None
    try:
        env_cfg = load_env_config("keil", cli_config=args.config)
        config_path_str = str(env_cfg.config_path) if env_cfg.config_path else None
        local_config = env_cfg.section

        # uv4_exe: CLI > keil.uv4_exe > tools.uv4 > PATH
        uv4_exe, parameter_sources["uv4"] = resolve_tool(
            env_cfg,
            tool_key="uv4",
            backend_skill="keil",
            cli_value=args.uv4,
            required=True,
            which_fn=shutil.which,
        )

        # project: CLI > 工程级配置 > 本技能状态文件 > 必需
        project, parameter_sources["project"] = resolve_param(
            "project",
            args.project,
            normalize_as_path=True,
            workspace=str(workspace),
        )
        # 工程级配置（优先于 state）
        if is_missing(project) and not is_missing(project_config.get("project")):
            project = _resolve_project_path(workspace, project_config.get("project"))
            parameter_sources["project"] = "project_config:project"
        # .embeddedskills/state/keil.json（最后 fallback）
        if is_missing(project) and not is_missing(last_build.get("project")):
            project = _resolve_project_path(workspace, str(last_build.get("project")))
            parameter_sources["project"] = "state:project"
        if is_missing(project):
            raise ValueError("缺少必要参数: project")
        
        # target: CLI > 工程级配置 > 本技能状态文件
        target, parameter_sources["target"] = resolve_param(
            "target",
            args.target,
        )
        # 工程级配置（优先于 state）
        if (
            is_missing(target) and not is_missing(project_config.get("target"))
            and _resolve_project_path(workspace, project_config.get("project")) in ("", project)
        ):
            target = project_config.get("target")
            parameter_sources["target"] = "project_config:target"
        # .embeddedskills/state/keil.json（最后 fallback）
        if (
            is_missing(target) and not is_missing(last_build.get("target"))
            and _resolve_project_path(workspace, last_build.get("project")) == project
        ):
            target = last_build.get("target")
            parameter_sources["target"] = "state:target"
        
        # log_dir: CLI > 工程级配置 > 环境级配置 > 默认值(.embeddedskills/build)
        log_dir_raw = args.log_dir or project_config.get("log_dir") or local_config.get("log_dir")
        log_dir = _resolve_workspace_path(workspace, log_dir_raw, ".embeddedskills/build")
        if args.log_dir:
            parameter_sources["log_dir"] = "cli"
        elif project_config.get("log_dir"):
            parameter_sources["log_dir"] = "project_config:log_dir"
        elif local_config.get("log_dir"):
            parameter_sources["log_dir"] = env_cfg.source_label("keil", "log_dir")
        else:
            parameter_sources["log_dir"] = "default"
        target, common, digest = _read_target(Path(project), target or "")
    except (ValueError, OSError, ET.ParseError) as exc:
        err_code = exc.code if isinstance(exc, EnvConfigError) else (
            "project_not_found" if isinstance(exc, FileNotFoundError) else "missing_param"
        )
        result = make_result(
            status="error",
            action=args.action,
            summary=str(exc),
            details=exc.details if isinstance(exc, EnvConfigError) else {},
            context=parameter_context(
                provider="keil",
                workspace=str(workspace),
                parameter_sources=parameter_sources,
                config_path=config_path_str,
            ),
            error={"code": err_code, "message": str(exc)},
            timing=make_timing(started_at, (time.time() - started_ts) * 1000),
        )
        if args.as_json:
            output_json(result)
        else:
            print(f"错误: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        with json_write_lock(workspace / ".embeddedskills" / "state" / "keil-operation"):
            # Re-read settings after taking the operation lock.
            target, common, digest = _read_target(Path(project), target)
            raw_result = _run_attempt(
                uv4_exe, args.action, project, target, log_dir, args.clean_first, common, digest, workspace,
            )
    except (OSError, ValueError, ET.ParseError) as exc:
        raw_result = {
            "status": "error", "action": args.action, "details": {"project": project, "target": target},
            "error": {"code": "keil_state_error", "message": str(exc)},
        }
    elapsed_ms = (time.time() - started_ts) * 1000

    if raw_result["status"] == "error":
        result = make_result(
            status="error",
            action=args.action,
            summary=raw_result["error"]["message"],
            details=raw_result.get("details", {}),
            context=parameter_context(
                provider="keil",
                workspace=str(workspace),
                parameter_sources=parameter_sources,
                config_path=config_path_str,
            ),
            error=raw_result["error"],
            timing=make_timing(started_at, elapsed_ms),
        )
    else:
        details = raw_result["details"]
        artifacts = _result_artifacts(details)
        summary = _build_summary(args.action, raw_result["status"], raw_result["metrics"])
        state_info = raw_result.get("state")
        result = make_result(
            status=raw_result["status"],
            action=args.action,
            summary=summary,
            details=details,
            context=parameter_context(
                provider="keil",
                workspace=str(workspace),
                parameter_sources=parameter_sources,
                config_path=config_path_str,
            ),
            artifacts=artifacts,
            metrics=raw_result["metrics"],
            state=state_info,
            next_actions=_next_actions(args.action, artifacts),
            timing=make_timing(started_at, elapsed_ms),
        )

    if args.as_json:
        output_json(result)
        if result["status"] == "error":
            sys.exit(1)
        return

    if result["status"] == "ok":
        print(f"[{args.action}] {result['summary']}")
        if result.get("artifacts", {}).get("log_file"):
            print(f"  日志: {result['artifacts']['log_file']}")
        if result.get("artifacts", {}).get("flash_file"):
            print(f"  Flash: {result['artifacts']['flash_file']}")
        if result.get("artifacts", {}).get("debug_file"):
            print(f"  Debug: {result['artifacts']['debug_file']}")
    else:
        error = result.get("error", {})
        print(f"[{args.action}] 失败 — {error.get('message', result['summary'])}", file=sys.stderr)
        if result.get("details", {}).get("log_file"):
            print(f"  日志: {result['details']['log_file']}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run_cli(main)

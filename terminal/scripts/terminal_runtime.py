from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from _env_config import EnvConfigError, load_env_config, resolve_tool


class TerminalError(ValueError):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.details = details


def result(action: str, summary: str, **details) -> dict:
    return {"status": "ok", "action": action, "summary": summary, "details": details}


def failure(action: str, code: str, message: str, **details) -> dict:
    return {
        "status": "error", "action": action, "summary": message, "details": details,
        "error": {"code": code, "message": message},
    }


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise TerminalError("invalid_arguments", message)


def read_mapping(path: Path) -> dict:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise TerminalError("invalid_config", f"应为 JSON 对象：{path}")
    return value


def project_settings(args) -> dict:
    project = read_mapping(args.workspace / ".embeddedskills" / "config.json").get("terminal", {})
    if not isinstance(project, dict):
        raise TerminalError("invalid_config", "工程配置 terminal 应为 JSON 对象")
    return project


def resolve_ssh_tool(args, program: str) -> str:
    """按需读取 ~/.embeddedskills/config.json 并解析 ssh/scp 可执行文件。"""
    try:
        env_cfg = load_env_config("terminal")
        candidates = (f"{program}.exe", program) if os.name == "nt" else (program,)
        resolved, _ = resolve_tool(
            env_cfg,
            backend_skill="terminal",
            backend_keys=(f"{program}_exe",),
            cli_value=getattr(args, f"{program}_exe", None),
            default_candidates=candidates,
            required=True,
        )
        return resolved
    except EnvConfigError as exc:
        raise TerminalError(exc.code, exc.message, **exc.details) from exc


def executable(name: str, override: str | None = None) -> str:
    candidate = override or name
    found = shutil.which(candidate)
    if found is None:
        raise TerminalError("tool_not_found", f"未找到可执行文件：{candidate}", tool=name)
    return found


def emit(payload: dict, as_json: bool) -> int:
    if as_json:
        sys.stdout.reconfigure(encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(payload["summary"], file=sys.stderr if payload["status"] == "error" else sys.stdout)
        if payload["details"]:
            print(json.dumps(payload["details"], ensure_ascii=False, indent=2))
    return 0 if payload["status"] == "ok" else 1

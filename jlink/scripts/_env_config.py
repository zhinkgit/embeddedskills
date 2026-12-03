"""Shared environment configuration loader and tool resolver for embeddedskills.

This module is intentionally self-contained (Python 3.10+ stdlib only) so each
standalone skill archive can bundle an identical copy checked by repo_checks.py.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


ENV_VAR_NAME = "EMBEDDEDSKILLS_CONFIG"
USER_CONFIG_DIR_NAME = ".embeddedskills"
USER_CONFIG_FILE_NAME = "config.json"

KNOWN_SKILLS = frozenset({
    "can",
    "eide",
    "gcc",
    "jlink",
    "keil",
    "net",
    "openocd",
    "probe-rs",
    "serial",
    "terminal",
    "workflow",
})
TOP_LEVEL_KEYS = frozenset({"schema_version", "tools"}) | KNOWN_SKILLS

# tool_key -> (default_backend_skill_or_None, backend_keys, default_path_candidates)
SHARED_TOOL_MAP: dict[str, tuple[str | None, tuple[str, ...], tuple[str, ...]]] = {
    "uv4": ("keil", ("uv4_exe",), ("UV4.exe", "UV4")),
    "cmake": ("gcc", ("cmake_exe",), ("cmake.exe", "cmake")),
    "unify_builder": ("eide", ("builder_exe",), ("unify_builder.exe", "unify_builder")),
    "jlink": ("jlink", ("exe",), ("JLink.exe", "JLinkExe", "JLink")),
    "jlink_gdbserver": ("jlink", ("gdbserver_exe",), ("JLinkGDBServerCL.exe", "JLinkGDBServerCLExe", "JLinkGDBServerCL")),
    "openocd": ("openocd", ("exe",), ("openocd.exe", "openocd")),
    "probe_rs": ("probe-rs", ("exe",), ("probe-rs.exe", "probe-rs")),
    "gdb": (None, ("gdb_exe",), ("arm-none-eabi-gdb.exe", "arm-none-eabi-gdb", "gdb-multiarch", "gdb")),
}

# Historical flat keys accepted ONLY when passed via explicit CLI --config/--config-file.
LEGACY_FLAT_KEYS: dict[str, frozenset[str]] = {
    "keil": frozenset({"uv4_exe", "operation_mode", "log_dir"}),
    "gcc": frozenset({"cmake_exe", "toolchain_prefix", "toolchain_path", "operation_mode", "log_dir"}),
    "eide": frozenset({"builder_dir", "builder_exe", "code_exe", "toolchain_prefix", "operation_mode", "log_dir"}),
    "jlink": frozenset({
        "exe", "gdbserver_exe", "rtt_exe", "gdb_exe",
        "serial_no", "rtt_telnet_port", "swo_command", "operation_mode",
    }),
    "openocd": frozenset({"exe", "scripts_dir", "gdb_port", "telnet_port", "gdb_exe", "operation_mode"}),
    "probe-rs": frozenset({"exe", "gdb_exe", "gdb_port", "dap_port", "operation_mode"}),
    "net": frozenset({"tshark_exe", "capinfos_exe"}),
    "terminal": frozenset({"ssh_exe", "scp_exe"}),
}


class EnvConfigError(ValueError):
    """Structured error raised for invalid environment config or missing tools."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = {k: v for k, v in details.items() if v is not None}


@dataclass(frozen=True)
class EnvConfig:
    skill_name: str
    source_kind: str  # "cli_config" | "env_config" | "user_config" | "none"
    config_path: Path | None
    is_segmented: bool
    tools: dict[str, Any]
    sections: dict[str, dict[str, Any]]

    @property
    def section(self) -> dict[str, Any]:
        return self.sections.get(self.skill_name, {})

    def get_section(self, name: str) -> dict[str, Any]:
        return self.sections.get(name, {})

    def source_label(self, scope: str, key: str) -> str:
        if self.source_kind == "cli_config" and not self.is_segmented:
            return f"cli_config:{key}"
        return f"{self.source_kind}:{scope}.{key}"

    def tool_base_dir(self) -> Path | None:
        if self.is_segmented and self.config_path is not None:
            return self.config_path.parent
        return None


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def default_user_config_path() -> Path:
    return Path.home() / USER_CONFIG_DIR_NAME / USER_CONFIG_FILE_NAME


def _expand_leading_tilde(raw: str) -> str:
    if raw == "~" or raw.startswith("~/") or raw.startswith("~\\"):
        return str(Path(raw).expanduser())
    return raw


def _reject_duplicate_keys(pairs: list[tuple[str, Any]], path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EnvConfigError(
                "invalid_config",
                f"配置文件包含重复键 {key!r}：{path}",
                config_path=str(path),
                key=key,
            )
        result[key] = value
    return result


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise EnvConfigError(
            "invalid_config",
            f"无法读取配置文件 {path}：{exc}",
            config_path=str(path),
        ) from exc
    except UnicodeDecodeError as exc:
        raise EnvConfigError(
            "invalid_config",
            f"配置文件编码无效（应为 UTF-8）{path}：{exc}",
            config_path=str(path),
        ) from exc

    try:
        data = json.loads(
            raw_text,
            object_pairs_hook=lambda pairs: _reject_duplicate_keys(pairs, path),
        )
    except EnvConfigError:
        raise
    except json.JSONDecodeError as exc:
        raise EnvConfigError(
            "invalid_config",
            f"配置文件 JSON 语法错误 {path}（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}",
            config_path=str(path),
        ) from exc

    if not isinstance(data, dict):
        raise EnvConfigError(
            "invalid_config",
            f"配置文件顶层必须为 JSON 对象：{path}",
            config_path=str(path),
        )
    return data


def _validate_segmented(data: dict[str, Any], path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    if "schema_version" in data:
        version = data["schema_version"]
        if type(version) is not int or version != 1:
            raise EnvConfigError(
                "invalid_config",
                f"配置文件 schema_version 必须为整数 1（当前为 {version!r}）：{path}",
                config_path=str(path),
                key="schema_version",
            )

    unknown_keys = sorted(set(data.keys()) - TOP_LEVEL_KEYS)
    if unknown_keys:
        raise EnvConfigError(
            "invalid_config",
            f"分段配置文件包含未知顶层键 {', '.join(repr(k) for k in unknown_keys)}：{path}；"
            f"请将工具路径放入 'tools' 或对应 Skill 段中",
            config_path=str(path),
            keys=unknown_keys,
        )

    tools_raw = data.get("tools", {})
    if not isinstance(tools_raw, dict):
        raise EnvConfigError(
            "invalid_config",
            f"配置文件 'tools' 必须为 JSON 对象：{path}",
            config_path=str(path),
            key="tools",
        )
    if "jlink_gdb" in tools_raw and "jlink_gdbserver" not in tools_raw:
        raise EnvConfigError(
            "invalid_config",
            f"配置文件 'tools.jlink_gdb' 已统一更名为 'tools.jlink_gdbserver'：{path}",
            config_path=str(path),
            key="tools.jlink_gdb",
        )
    unknown_tools = sorted(set(tools_raw.keys()) - set(SHARED_TOOL_MAP.keys()))
    if unknown_tools:
        raise EnvConfigError(
            "invalid_config",
            f"配置文件 'tools' 包含未知键 {', '.join(repr(k) for k in unknown_tools)}：{path}；"
            f"允许的共享工具键：{', '.join(sorted(SHARED_TOOL_MAP.keys()))}",
            config_path=str(path),
            keys=unknown_tools,
        )
    for tkey, tval in tools_raw.items():
        if tval is not None and not isinstance(tval, str):
            raise EnvConfigError(
                "invalid_config",
                f"配置文件 'tools.{tkey}' 必须为字符串：{path}",
                config_path=str(path),
                key=f"tools.{tkey}",
            )

    sections: dict[str, dict[str, Any]] = {}
    for skill in KNOWN_SKILLS:
        if skill in data:
            sec = data[skill]
            if not isinstance(sec, dict):
                raise EnvConfigError(
                    "invalid_config",
                    f"配置文件 '{skill}' 段必须为 JSON 对象：{path}",
                    config_path=str(path),
                    key=skill,
                )
            sections[skill] = sec

    return dict(tools_raw), sections


def _resolve_config_file_path(raw: str | Path, *, source: str = "config_path") -> Path:
    raw_str = str(raw)
    if _is_blank(raw_str):
        raise EnvConfigError("invalid_config", "配置文件路径不能为空", source=source)
    _check_ambiguous_windows_path(raw_str, source=source, config_path=None)
    expanded = _expand_leading_tilde(raw_str)
    path = Path(expanded)
    if not path.is_absolute():
        path = Path.cwd() / path
    return path.resolve()


def load_env_config(
    skill_name: str,
    *,
    cli_config: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> EnvConfig:
    """Load environment configuration with strict precedence:
    1. Explicit CLI config file (supports segmented or skill's legacy flat format)
    2. EMBEDDEDSKILLS_CONFIG env var (segmented only; blank treated as unset)
    3. Default ~/.embeddedskills/config.json (segmented only; missing is OK)
    """
    environ = os.environ if env is None else env

    if not _is_blank(cli_config):
        path = _resolve_config_file_path(cli_config, source="cli_config")  # type: ignore[arg-type]
        if not path.is_file():
            raise EnvConfigError(
                "config_not_found",
                f"指定的环境配置文件不存在：{path}",
                config_path=str(path),
            )
        data = _read_json_object(path)
        if "schema_version" in data:
            tools, sections = _validate_segmented(data, path)
            return EnvConfig(skill_name, "cli_config", path, True, tools, sections)
        if not data:
            return EnvConfig(skill_name, "cli_config", path, True, {}, {})

        keys = set(data.keys())
        flat_keys = LEGACY_FLAT_KEYS.get(skill_name, frozenset())
        segmented_hits = keys & TOP_LEVEL_KEYS
        if keys <= TOP_LEVEL_KEYS:
            tools, sections = _validate_segmented(data, path)
            return EnvConfig(skill_name, "cli_config", path, True, tools, sections)
        if segmented_hits:
            raise EnvConfigError(
                "invalid_config",
                f"配置文件混用了分段键与非分段键（{', '.join(sorted(keys - TOP_LEVEL_KEYS))}）：{path}",
                config_path=str(path),
            )
        if flat_keys and keys <= flat_keys:
            return EnvConfig(skill_name, "cli_config", path, False, {}, {skill_name: data})
        raise EnvConfigError(
            "invalid_config",
            f"配置文件包含无法识别的顶层键 {', '.join(repr(k) for k in sorted(keys - flat_keys))}：{path}",
            config_path=str(path),
        )

    env_raw = environ.get(ENV_VAR_NAME, "")
    if isinstance(env_raw, str) and env_raw.strip():
        path = _resolve_config_file_path(env_raw, source=ENV_VAR_NAME)
        if not path.is_file():
            raise EnvConfigError(
                "config_not_found",
                f"环境变量 {ENV_VAR_NAME} 指向的配置文件不存在：{path}",
                config_path=str(path),
            )
        data = _read_json_object(path)
        tools, sections = _validate_segmented(data, path)
        return EnvConfig(skill_name, "env_config", path, True, tools, sections)

    default_path = default_user_config_path()
    if not default_path.exists():
        return EnvConfig(skill_name, "none", None, True, {}, {})
    if not default_path.is_file():
        raise EnvConfigError(
            "invalid_config",
            f"默认用户配置路径不是文件：{default_path}",
            config_path=str(default_path),
        )
    data = _read_json_object(default_path)
    tools, sections = _validate_segmented(data, default_path)
    return EnvConfig(skill_name, "user_config", default_path.resolve(), True, tools, sections)


def _check_ambiguous_windows_path(raw: str, *, source: str, config_path: Path | None) -> None:
    if len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":" and (len(raw) == 2 or raw[2] not in ("/", "\\")):
        raise EnvConfigError(
            "invalid_config",
            f"不支持 Windows 盘符相对路径 {raw!r}（来源：{source}），请使用完整路径或 .\\相对路径",
            source=source,
            value=raw,
            config_path=str(config_path) if config_path else None,
        )
    if raw.startswith("\\") and not raw.startswith("\\\\"):
        raise EnvConfigError(
            "invalid_config",
            f"不支持无盘符根相对路径 {raw!r}（来源：{source}），请使用完整路径或 .\\相对路径",
            source=source,
            value=raw,
            config_path=str(config_path) if config_path else None,
        )


def _is_explicit_path(raw: str) -> bool:
    if raw == "~" or raw.startswith("~/") or raw.startswith("~\\"):
        return True
    if "/" in raw or "\\" in raw:
        return True
    if len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":":
        return True
    return False


_REAL_SHUTIL_WHICH = shutil.which


def _windows_executable_suffixes() -> frozenset[str]:
    raw = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    suffixes = {part.strip().lower() for part in raw.split(";") if part.strip()}
    return frozenset(suffixes or {".com", ".exe", ".bat", ".cmd"})


def _is_usable_executable_file(path: Path) -> bool:
    if not path.is_file():
        return False
    if os.name == "nt":
        return path.suffix.lower() in _windows_executable_suffixes()
    return os.access(path, os.X_OK)


def _accept_which_hit(found: str | None, which_fn) -> str | None:
    if not found:
        return None
    resolved = Path(found).resolve()
    if which_fn is _REAL_SHUTIL_WHICH and not _is_usable_executable_file(resolved):
        return None
    return str(resolved)


def resolve_executable(
    raw_value: Any,
    *,
    base_dir: Path | None,
    source: str,
    config_path: Path | None = None,
    which_fn=shutil.which,
) -> str:
    """Resolve an explicitly selected executable path or bare command name.

    Raises EnvConfigError if the value is invalid or cannot be resolved to an
    executable file. Never falls back to alternative candidates.
    """
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise EnvConfigError(
            "invalid_config",
            f"可执行程序配置必须为非空字符串（来源：{source}）",
            source=source,
            value=raw_value,
            config_path=str(config_path) if config_path else None,
        )

    _check_ambiguous_windows_path(raw_value, source=source, config_path=config_path)

    if _is_explicit_path(raw_value):
        expanded = Path(_expand_leading_tilde(raw_value))
        if not expanded.is_absolute():
            anchor = base_dir if base_dir is not None else Path.cwd()
            candidate = (anchor / expanded).resolve()
        else:
            candidate = expanded.resolve()

        found = _accept_which_hit(which_fn(str(candidate)), which_fn)
        if found:
            return found
        if _is_usable_executable_file(candidate):
            return str(candidate)
        raise EnvConfigError(
            "tool_not_found",
            f"指定的可执行程序不可用：{raw_value}（解析为 {candidate}，来源：{source}）",
            source=source,
            value=raw_value,
            resolved_path=str(candidate),
            config_path=str(config_path) if config_path else None,
        )

    found = _accept_which_hit(which_fn(raw_value), which_fn)
    if found:
        return found
    raise EnvConfigError(
        "tool_not_found",
        f"指定的命令未在 PATH 中找到：{raw_value}（来源：{source}）",
        source=source,
        value=raw_value,
        config_path=str(config_path) if config_path else None,
    )


def resolve_tool(
    env_cfg: EnvConfig,
    *,
    tool_key: str | None = None,
    backend_skill: str | None = None,
    backend_keys: tuple[str, ...] | None = None,
    cli_value: str | None = None,
    default_candidates: tuple[str, ...] | None = None,
    required: bool = False,
    which_fn=shutil.which,
) -> tuple[str, str]:
    """Resolve an executable with strict precedence:
    CLI -> backend <skill> section -> top-level tools -> PATH default candidates.
    """
    mapped_skill: str | None = None
    mapped_keys: tuple[str, ...] = ()
    mapped_candidates: tuple[str, ...] = ()
    if tool_key and tool_key in SHARED_TOOL_MAP:
        mapped_skill, mapped_keys, mapped_candidates = SHARED_TOOL_MAP[tool_key]

    eff_skill = backend_skill or mapped_skill or env_cfg.skill_name
    eff_keys = mapped_keys if backend_keys is None else backend_keys
    eff_candidates = mapped_candidates if default_candidates is None else default_candidates

    if not _is_blank(cli_value):
        resolved = resolve_executable(
            cli_value,
            base_dir=None,
            source="cli",
            which_fn=which_fn,
        )
        return resolved, "cli"

    sec = env_cfg.get_section(eff_skill)
    for key in eff_keys:
        val = sec.get(key)
        if not _is_blank(val):
            src = env_cfg.source_label(eff_skill, key)
            resolved = resolve_executable(
                val,
                base_dir=env_cfg.tool_base_dir(),
                source=src,
                config_path=env_cfg.config_path,
                which_fn=which_fn,
            )
            return resolved, src

    if tool_key:
        tval = env_cfg.tools.get(tool_key)
        if not _is_blank(tval):
            src = env_cfg.source_label("tools", tool_key)
            resolved = resolve_executable(
                tval,
                base_dir=env_cfg.tool_base_dir(),
                source=src,
                config_path=env_cfg.config_path,
                which_fn=which_fn,
            )
            return resolved, src

    for cand in eff_candidates:
        if not cand:
            continue
        found = _accept_which_hit(which_fn(cand), which_fn)
        if found:
            return found, f"path:{cand}"

    if required:
        label = tool_key or (eff_keys[0] if eff_keys else "executable")
        hint = " / ".join(eff_candidates) if eff_candidates else label
        raise EnvConfigError(
            "tool_not_found",
            f"未找到可执行程序：{hint}（可通过 CLI、~/.embeddedskills/config.json 或 PATH 提供）",
            tool=label,
            candidates=list(eff_candidates),
        )
    return "", ""


def _resolve_dir_path(raw: Any, *, base_dir: Path | None, source: str, config_path: Path | None) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise EnvConfigError(
            "invalid_config",
            f"目录路径必须为非空字符串（来源：{source}）",
            source=source,
            value=raw,
            config_path=str(config_path) if config_path else None,
        )
    _check_ambiguous_windows_path(raw, source=source, config_path=config_path)
    expanded = Path(_expand_leading_tilde(raw))
    if not expanded.is_absolute():
        anchor = base_dir if base_dir is not None else Path.cwd()
        return (anchor / expanded).resolve()
    return expanded.resolve()


def _find_eide_in_dir(
    builder_dir: Path,
    *,
    preferred_name: str | None = None,
    source: str,
    config_path: Path | None = None,
    which_fn=shutil.which,
) -> str:
    if not builder_dir.is_dir():
        raise EnvConfigError(
            "tool_not_found",
            f"EIDE builder_dir 目录不存在：{builder_dir}（来源：{source}）",
            source=source,
            value=str(builder_dir),
            config_path=str(config_path) if config_path else None,
        )

    candidates: list[Path] = []
    if preferred_name:
        candidates.extend([builder_dir / preferred_name, builder_dir / "bin" / preferred_name])
    else:
        for name in ("unify_builder.exe", "unify_builder"):
            candidates.extend([builder_dir / name, builder_dir / "bin" / name])

    for cand in candidates:
        found = _accept_which_hit(which_fn(str(cand)), which_fn)
        if found:
            return found
        if _is_usable_executable_file(cand):
            return str(cand.resolve())

    if not preferred_name:
        for scan_dir in (builder_dir, builder_dir / "bin"):
            if not scan_dir.is_dir():
                continue
            for item in sorted(scan_dir.iterdir()):
                if item.name.lower().startswith("unify_builder") and _is_usable_executable_file(item):
                    return str(item.resolve())

    detail = preferred_name or "unify_builder"
    raise EnvConfigError(
        "tool_not_found",
        f"在目录 {builder_dir} 中未找到 {detail}（来源：{source}）",
        source=source,
        value=str(builder_dir),
        config_path=str(config_path) if config_path else None,
    )


def resolve_eide_builder(
    env_cfg: EnvConfig,
    *,
    cli_exe: str | None = None,
    cli_dir: str | None = None,
    required: bool = False,
    which_fn=shutil.which,
) -> tuple[str, str]:
    """Resolve EIDE unify_builder with strict group-level selection (no cross-layer join):
    1. CLI group (--builder-exe > --builder-dir)
    2. eide section group (builder_exe / builder_dir within same config source)
    3. tools.unify_builder
    4. PATH default candidates
    """
    if not _is_blank(cli_exe):
        resolved = resolve_executable(cli_exe, base_dir=None, source="cli:builder_exe", which_fn=which_fn)
        return resolved, "cli:builder_exe"
    if not _is_blank(cli_dir):
        bdir = _resolve_dir_path(cli_dir, base_dir=None, source="cli:builder_dir", config_path=None)
        return _find_eide_in_dir(bdir, source="cli:builder_dir", which_fn=which_fn), "cli:builder_dir"

    sec = env_cfg.get_section("eide")
    cfg_exe = sec.get("builder_exe")
    cfg_dir = sec.get("builder_dir")
    has_exe = not _is_blank(cfg_exe)
    has_dir = not _is_blank(cfg_dir)

    if has_exe or has_dir:
        base_dir = env_cfg.tool_base_dir()
        if has_exe and not has_dir:
            src = env_cfg.source_label("eide", "builder_exe")
            resolved = resolve_executable(
                cfg_exe,
                base_dir=base_dir,
                source=src,
                config_path=env_cfg.config_path,
                which_fn=which_fn,
            )
            return resolved, src
        if has_dir and not has_exe:
            src = env_cfg.source_label("eide", "builder_dir")
            bdir = _resolve_dir_path(cfg_dir, base_dir=base_dir, source=src, config_path=env_cfg.config_path)
            return (
                _find_eide_in_dir(bdir, source=src, config_path=env_cfg.config_path, which_fn=which_fn),
                src,
            )
        # Both builder_dir and builder_exe set in same eide section
        if not isinstance(cfg_exe, str):
            src = env_cfg.source_label("eide", "builder_exe")
            raise EnvConfigError(
                "invalid_config",
                f"builder_exe 必须为字符串（来源：{src}）",
                source=src,
                config_path=str(env_cfg.config_path) if env_cfg.config_path else None,
            )
        _check_ambiguous_windows_path(
            cfg_exe,
            source=env_cfg.source_label("eide", "builder_exe"),
            config_path=env_cfg.config_path,
        )
        exe_expanded = Path(_expand_leading_tilde(cfg_exe))
        if exe_expanded.is_absolute():
            src = env_cfg.source_label("eide", "builder_exe")
            resolved = resolve_executable(
                cfg_exe,
                base_dir=base_dir,
                source=src,
                config_path=env_cfg.config_path,
                which_fn=which_fn,
            )
            return resolved, src
        src = env_cfg.source_label("eide", "builder_dir")
        bdir = _resolve_dir_path(cfg_dir, base_dir=base_dir, source=src, config_path=env_cfg.config_path)
        return (
            _find_eide_in_dir(
                bdir,
                preferred_name=cfg_exe,
                source=src,
                config_path=env_cfg.config_path,
                which_fn=which_fn,
            ),
            src,
        )

    return resolve_tool(
        env_cfg,
        tool_key="unify_builder",
        backend_skill="eide",
        backend_keys=(),
        required=required,
        which_fn=which_fn,
    )


def resolve_port_param(
    *,
    cli_value: Any,
    project_config: Mapping[str, Any] | None,
    env_cfg: EnvConfig,
    key: str,
    default: int,
    allow_zero: bool = False,
    state_record: Mapping[str, Any] | None = None,
) -> tuple[int, str]:
    """Resolve port with precedence: CLI > project_config > user_config > state > default.

    Explicit 0 is preserved when allow_zero=True (never treated as missing).
    """
    candidates: list[tuple[Any, str]] = []
    if cli_value is not None and cli_value != "":
        candidates.append((cli_value, "cli"))
    if project_config and key in project_config and project_config[key] is not None and project_config[key] != "":
        candidates.append((project_config[key], f"project_config:{key}"))
    sec = env_cfg.section
    if key in sec and sec[key] is not None and sec[key] != "":
        candidates.append((sec[key], env_cfg.source_label(env_cfg.skill_name, key)))
    if state_record and key in state_record and state_record[key] is not None and state_record[key] != "":
        candidates.append((state_record[key], f"state:{key}"))

    if not candidates:
        return default, "default"

    raw_val, src = candidates[0]
    if isinstance(raw_val, (bool, float)):
        raise EnvConfigError("invalid_config", f"端口 {key} 必须为整数：{raw_val!r}（来源：{src}）", source=src, key=key)
    try:
        port = int(raw_val)
    except (TypeError, ValueError) as exc:
        raise EnvConfigError("invalid_config", f"端口 {key} 必须为整数：{raw_val!r}（来源：{src}）", source=src, key=key) from exc
    min_port = 0 if allow_zero else 1
    if not (min_port <= port <= 65535):
        raise EnvConfigError(
            "invalid_config",
            f"端口 {key} 超出允许范围 {min_port}..65535：{port}（来源：{src}）",
            source=src,
            key=key,
        )
    return port, src

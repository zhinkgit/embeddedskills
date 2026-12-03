# 运行环境读取统一规范

## 目的

本文档定义 embeddedskills 各个 skill 后续统一采用的运行环境读取规范，用于替代当前各 skill 分散且不一致的参数解析逻辑。

目标：

- 统一 `CLI / ~/.embeddedskills/config.json (EMBEDDEDSKILLS_CONFIG) / .embeddedskills/config.json / .embeddedskills/state/<skill>.json / 系统 PATH` 的职责和优先级
- 明确哪些参数允许从哪些层读取
- 要求脚本主动探测系统 `PATH`，而不是仅依赖命令执行失败后的被动报错
- 统一参数来源回显、自动写回和缺失参数处理

## 适用范围

每个 Skill 包独立运行，通过本包脚本路径定位资源，并声明其 Python 库、外部程序和支持平台。工具之间可传递显式的固件、ELF 或日志文件路径。工程配置按 Skill 名称分区，运行历史分别存放于工作区的 .embeddedskills/state/<skill>.json。

## 文件职责

### 1. CLI 显式参数

最高优先级。用户本次调用显式提供的参数必须覆盖其他一切来源。

### 2. `~/.embeddedskills/config.json`（支持 `EMBEDDEDSKILLS_CONFIG` 覆写）

用户/本机环境级配置，统一存放在用户主目录下（不再自动读取 Skill 安装目录内的 `config.json`），采用顶层 `tools` 共享段 + 各 `<skill>` 分段结构（支持可选整数 `schema_version: 1`，拒绝重复键与未知顶层键）。

允许存放：

- 共享可执行文件路径（`tools` 段：`cmake`、`uv4`、`unify_builder`、`jlink`、`jlink_gdbserver`、`openocd`、`probe_rs`、`gdb`）
- 各 Skill 专用工具覆写与本机默认参数（如 `net.tshark_exe`、`terminal.ssh_exe`、`openocd.scripts_dir`、`jlink.serial_no`、本机默认端口）

不应存放：

- 工程路径
- 芯片型号、Target、board/interface/target
- 构建 preset、产物路径

> 若通过 CLI 显式传入 `--config` / `--config-file`，同时兼容分段格式与对应 Skill 的历史平面格式；若显式配置的工具路径/命令不可用，直接报错并定位到配置文件与来源键，不静默回退 `PATH`。

### 3. `<workspace>/.embeddedskills/config.json`

工程级共享配置。用于保存项目成员可共享的默认参数。

允许存放：

- 工程路径、Target、preset
- 芯片型号、接口类型、协议类型
- 共享日志目录

不应存放：

- 机器相关的绝对工具路径
- 依赖当前 Windows 用户目录的路径

### 4. `<workspace>/.embeddedskills/state/<skill>.json`

运行状态，不是配置真值源，只作为最近一次成功执行的回退来源。

允许存放：

- 最近一次成功构建/烧录/调试/观测使用的参数
- 最近一次构建产物路径
- 最近一次自动发现或自动补全得到的结果

不应用于：

- 长期保存工具路径
- 覆盖工程配置

### 5. 系统 `PATH`

用于主动发现工具命令，不属于配置文件层，但属于正式解析层级。

适用对象：

- `cmake`
- `probe-rs`
- `openocd`
- `arm-none-eabi-gdb`
- `JLink.exe`、`JLinkGDBServerCL.exe`
- `tshark.exe`、`capinfos.exe`
- 其他可执行工具

## 统一解析模型

不是所有参数都走完全相同的顺序。统一规范按参数类型定义可用来源。

### A. 可执行文件/命令参数

如：

- `exe`
- `uv4_exe`
- `cmake_exe`
- `gdb_exe`
- `gdbserver_exe`
- `tshark_exe`

统一优先级：

1. CLI 显式参数
2. `~/.embeddedskills/config.json`（或 `EMBEDDEDSKILLS_CONFIG` / CLI 指定文件）：先查对应 `<skill>` 段，再查顶层 `tools` 段
3. 系统 `PATH`（主动 `shutil.which` 探测）
4. 报错

规则：

- 不从 `.embeddedskills/config.json` 读取工具绝对路径
- 不从 `本 Skill 的状态文件` 回退工具路径
- 显式配置（CLI 或环境配置文件）指定的路径/命令若不可用，严格报错，不静默回退到系统 `PATH`
- 若 `PATH` 命中多个候选，优先使用 `shutil.which()` 返回的首个结果
- 相对工具路径在新分段配置中相对配置文件所在目录解析，仅展开开头 `~`，拒绝 Windows 歧义路径（如 `C:tool.exe`、`\tools\...`）

### B. 工程/硬件配置参数

如：

- `project`
- `target`
- `preset`
- `device`
- `chip`
- `board`
- `interface`
- `transport`
- `protocol`
- `speed`
- `adapter_speed`
- `connect_under_reset`

统一优先级：

1. CLI 显式参数
2. `.embeddedskills/config.json`
3. `.embeddedskills/state/<skill>.json`
4. 自动发现
5. 内建默认值
6. 询问用户或报错

规则：

- 不从 `~/.embeddedskills/config.json` 读取这类工程真值参数
- `本 Skill 的状态文件` 仅作为最近一次成功结果的回退
- 自动发现只能用于“可枚举且歧义可控”的参数，如单一工程、单一串口、单一 CAN 接口

### C. 产物/输入文件路径参数

如：

- `elf`
- `file`
- `flash_file`
- `debug_file`

统一优先级：

1. CLI 显式参数
2. `.embeddedskills/config.json`
3. `.embeddedskills/state/<skill>.json`
4. 工作区搜索
5. 报错

规则：

- 允许从 `本 Skill 的状态文件` 回退上次成功构建产物
- 工作区搜索必须可解释，优先搜索最近一次构建目录或约定目录，不允许无界递归猜测

### D. 探针绑定与运行时端口/日志参数

如：

- `serial_no`（J-Link 探针序列号）
- `gdb_port`
- `telnet_port`
- `rtt_telnet_port`
- `log_dir`
- `capture_format`

统一优先级：

1. CLI 显式参数
2. `<workspace>/.embeddedskills/config.json`（工程级可覆盖本机默认值）
3. `~/.embeddedskills/config.json`（本机环境默认值）
4. `.embeddedskills/state/<skill>.json`
5. 内建默认值

规则：

- `log_dir` 属于工程级优先参数，相对路径始终相对 `workspace` 解析
- 端口类参数与探针绑定在执行 Skill 中允许工程配置覆盖本机默认值；对允许 `0` 的端口（如 `jlink.rtt_telnet_port`、`probe-rs.gdb_port`，以及 OpenOCD 入口不主动连接的副端口），显式 `0` 不视作缺失
- `workflow` 与各执行 Skill 共享 `~/.embeddedskills/config.json` 中的工具路径解析，但其规划所用的工程级参数（如 `workflow.jlink` / `workflow.openocd` 端口与命令模板）仍独立取自 `.embeddedskills/config.json` 的 `workflow` 段

## 系统 PATH 主动探测规范

所有需要外部工具的 skill 必须主动探测系统 `PATH`。

### 探测要求

1. 优先使用 Python `shutil.which()`
2. Windows 下按 `PATHEXT` 规则解析 `.exe`、`.cmd`、`.bat`
3. 允许为同一工具定义候选命令名列表
4. 命中后应记录绝对路径
5. 未命中时再进入默认值或报错分支

### 候选命令示例

- `cmake`: `["cmake.exe", "cmake"]`
- `probe-rs`: `["probe-rs.exe", "probe-rs"]`
- `openocd`: `["openocd.exe", "openocd"]`
- `arm-none-eabi-gdb`: `["arm-none-eabi-gdb.exe", "arm-none-eabi-gdb"]`
- `JLink.exe`: `["JLink.exe"]`
- `JLinkGDBServerCL.exe`: `["JLinkGDBServerCL.exe"]`
- `tshark`: `["tshark.exe", "tshark"]`

### 来源标记

命中 `PATH` 时，`parameter_sources` 统一记为：

- `path:cmake.exe`
- `path:probe-rs.exe`
- `path:arm-none-eabi-gdb.exe`

不要只记录成模糊的 `path`。

## 自动写回规范

### 写回 `.embeddedskills/config.json`

仅允许写回“工程级已确认参数”：

- 单一候选自动发现成功后的工程参数
- 用户执行成功后确认有效的 `device/chip/interface/target/preset/project`

### 写回 `.embeddedskills/state/<skill>.json`

写回最近一次成功运行记录：

- `last_build`
- `last_flash`
- `last_debug`
- `last_observe`
- 技术上可复用的产物路径

### 不自动写回 `~/.embeddedskills/config.json`

即使工具通过 `PATH` 成功发现，也不自动写回 `~/.embeddedskills/config.json`（全仓不提供 `save_local_config()`）。

原因：

- `~/.embeddedskills/config.json` 是本机显式配置，不应被一次临时命中自动污染
- 仅由用户显式维护，或在需要时单独提供配置命令

## 缺失参数处理

### 允许自动发现

仅限以下场景：

- 扫描后只有一个工程
- 扫描后只有一个串口
- 扫描后只有一个 CAN 接口
- 工作区中只有一个明显匹配的构建产物

### 不允许自动猜测

以下参数缺失时必须报错或要求用户明确指定：

- 多个候选中的 `device`
- 多个候选中的探针序列号
- 多个候选中的 `board/interface/target`
- `.bin` 烧录地址

## 统一实现建议

后续应收敛为一个通用 resolver，至少支持：

- `cli_value`
- `project_config`
- `local_config`
- `state_record`
- `path_candidates`
- `default`
- `required`
- `normalize_as_path`
- `source_policy`

其中 `source_policy` 用于声明当前参数属于哪一类：

- `tool_exe`
- `project_param`
- `artifact_path`
- `runtime_option`

## 机器输出

可自动化命令使用 --json，将 UTF-8 JSON 写入 stdout，包含 status、action、summary、details。错误附带 error.code 和 error.message，退出码非零。持续数据使用 JSON Lines，每条记录包含 timestamp 和 event。

## 统一对外表述

面向用户时，推荐统一表述为：

> 参数优先级按参数类型解析。工程参数优先读取 CLI 和 `.embeddedskills/config.json`，工具路径优先读取 CLI、`~/.embeddedskills/config.json`（Skill 段 → `tools` 段）和系统 `PATH`，探针与端口支持工程配置覆盖本机默认值，运行历史只作为 `本 Skill 的状态文件` 回退来源。

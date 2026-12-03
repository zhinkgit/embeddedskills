---
name: probe-rs
description: >-
  probe-rs 下载与调试工具，用于探针发现、固件烧录、复位、内存读写、GDB Server 调试和 RTT 日志读取。
  当用户提到 probe-rs、cargo-embed、DAP、RTT、CMSIS-DAP、ST-Link、J-Link、烧录、芯片信息、
  连接 under reset、probe 选择器、probe-rs gdb、probe-rs attach 时自动触发，也兼容 /probe-rs 显式调用。
  即使用户只是说"用 probe-rs 烧进去"、"看看 RTT"或"拉个 backtrace"，只要上下文明确提到 probe-rs 的功能、CLI 命令或相关术语（如 cargo-embed、RTT、probe-rs flash）时就应触发此 skill。
argument-hint: "[list|info|flash|erase|reset|read-mem|write-mem|attach|run|gdb|rtt] ..."
---

# probe-rs 下载与调试

本 skill 提供 `probe-rs` CLI 的结构化包装，覆盖探针发现、目标信息、烧录、复位、内存读写、one-shot GDB 调试和 RTT 日志读取。

Windows 下优先使用 `py -3` 调用脚本；若 `probe-rs` 与 `arm-none-eabi-gdb` 已在 `PATH` 中，无需创建环境配置文件。

## 运行依赖

Windows 或 Linux，Python 3.10+ 和 probe-rs CLI。源码调试需要对应的 GDB。

## 配置

### 用户级环境配置（`~/.embeddedskills/config.json`）

如需覆写本机工具路径或默认 GDB 端口，可参考本目录 `config.example.json` 将片段合并进 `~/.embeddedskills/config.json`（工具已在 PATH 时可省略；支持 `EMBEDDEDSKILLS_CONFIG` 或 `--config` 覆写）：

```json
{
  "tools": {
    "probe_rs": "probe-rs",
    "gdb": "arm-none-eabi-gdb"
  },
  "probe-rs": {
    "gdb_port": 3333
  }
}
```

- `tools.probe_rs`（或 `probe-rs.exe`）：`probe-rs` 可执行文件路径或命令名
- `tools.gdb`（或 `probe-rs.gdb_exe`）：`arm-none-eabi-gdb` 路径，`gdb` 子命令需要
- `probe-rs.gdb_port`：本机默认 GDB 端口（设为 `0` 表示自动分配空闲端口；工作区 `.embeddedskills/config.json` 可覆盖）

### 工程级配置（.embeddedskills/config.json）

```json
{
  "probe-rs": {
    "chip": "STM32F407VGTx",
    "protocol": "swd",
    "probe": "",
    "speed": 4000,
    "connect_under_reset": false
  }
}
```

- `chip`：芯片型号，`probe-rs` 主后端必填
- `protocol`：`swd` 或 `jtag`
- `probe`：探针选择器，格式 `VID:PID[:Serial]`
- `speed`：调试速率 kHz
- `connect_under_reset`：连接时是否保持 reset

工程参数依次读取 CLI、工程配置和本 Skill 的状态；工具路径依次读取 CLI、`~/.embeddedskills/config.json`（`probe-rs` 段 → `tools` 段）和 `PATH`；`gdb_port` 允许工程配置覆盖本机默认值。

各层职责：`~/.embeddedskills/config.json` 提供本机工具路径与默认端口；`.embeddedskills/config.json` 提供芯片、协议、探针及工程级端口覆写；CLI 参数在单次调用中覆盖一切。

## 子命令

| 子命令 | 用途 | 风险 |
|---|---|---|
| `list` | 枚举可用探针 | 低 |
| `info` | 查看探针与目标信息 | 低 |
| `flash` | 烧录固件（elf/hex/bin/uf2） | 高 |
| `erase` | 擦除芯片非易失存储 | 高 |
| `reset` | 复位目标芯片 | 高 |
| `read-mem` | 读取内存 | 低 |
| `write-mem` | 写内存 | 高 |
| `attach` / `run` | 包装 probe-rs attach/run | 低 |
| `gdb` | 启动 GDB Server 并执行 one-shot 调试 | 低 |
| `rtt` | 读取 RTT 日志 | 低 |

## 典型调用

```bash
# 列出探针
py -3 <skill-dir>/scripts/probe_rs_exec.py list --json

# 烧录 ELF
py -3 <skill-dir>/scripts/probe_rs_exec.py flash --chip STM32F407VGTx --file build/app.elf --json

# 烧录 BIN（必须提供地址）
py -3 <skill-dir>/scripts/probe_rs_exec.py flash --chip STM32F407VGTx --file build/app.bin --address 0x08000000 --json

# 读取内存
py -3 <skill-dir>/scripts/probe_rs_exec.py read-mem --chip STM32F407VGTx --address 0x20000000 --length 16 --width b32 --json

# one-shot backtrace
py -3 <skill-dir>/scripts/probe_rs_gdb.py backtrace --chip STM32F407VGTx --elf build/app.elf --json

# RTT
py -3 <skill-dir>/scripts/probe_rs_rtt.py --chip STM32F407VGTx --json
```

## 核心规则

- 不自动猜测 `chip`，缺失时直接报错
- 多探针场景建议显式提供 `--probe`；若未检测到任何探针，应提示用户检查 USB 连接并重试；若探针配置错误（如 VID:PID 不匹配），应报告具体错误信息并建议运行 `list` 子命令确认可用探针
- `.bin` 烧录必须显式提供地址
- Windows 下若要用 `probe-rs` 驱动 `J-Link`，通常需要切换到 `WinUSB`，这会影响 SEGGER 官方工具继续使用；若仍依赖 J-Link 官方工具链，优先继续用现有 `jlink` skill

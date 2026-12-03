# openocd

通过 OpenOCD 进行探针探测、固件烧录、Flash 擦除、GDB Server 启动、目标复位、Telnet 在线调试、GDB 源码级调试以及 Semihosting/ITM 输出捕获。支持 ST-Link、CMSIS-DAP、DAPLink、FTDI 等开源调试器。

## 功能

- 探针与目标连通性探测
- 固件烧录（.elf / .hex / .bin）
- Flash 擦除（支持 `auto|mass|sector` 模式）
- GDB Server 启动（供 GDB 连接进行源码级调试）
- 目标复位（支持 halt/run 模式）
- **Telnet 在线调试**：halt / resume / step / 寄存器查看 / 内存读写 / 硬件断点 / run-to
- **GDB 调试交互**：执行自定义 GDB 命令序列、快捷调用栈查看、局部变量查看
- **Semihosting 输出捕获**：捕获目标 `printf` 输出（ARM Semihosting，类似 J-Link RTT）
- **ITM/SWO 观测**：基于 TPIU/ITM 读取 SWO 输出

## 环境要求

- [OpenOCD](https://openocd.org/) — 安装后确保 `openocd` 可执行或填写完整路径
- Python 3.x（仅标准库，无额外依赖）
- 调试器驱动（ST-Link 需要 ST 官方驱动或 WinUSB/libusb，CMSIS-DAP 免驱）
- [Arm GNU Toolchain](https://developer.arm.com/downloads/-/arm-gnu-toolchain-downloads)（GDB 调试子命令需要 `arm-none-eabi-gdb`）

## 配置

### 用户级环境配置（`~/.embeddedskills/config.json`）

若 `openocd` 与 `arm-none-eabi-gdb` 已在 `PATH` 中，无需创建环境配置文件。否则参考本目录 `config.example.json` 将片段合并进 `~/.embeddedskills/config.json`（支持 `EMBEDDEDSKILLS_CONFIG` 或 `--config` 覆写）：

```json
{
  "tools": {
    "openocd": "openocd",
    "gdb": "arm-none-eabi-gdb"
  },
  "openocd": {
    "scripts_dir": "",
    "gdb_port": 3333,
    "telnet_port": 4444,
    "operation_mode": 1
  }
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `tools.openocd` / `openocd.exe` | 否 | openocd 路径或命令名，默认从 PATH 查找 |
| `tools.gdb` / `openocd.gdb_exe` | 否 | arm-none-eabi-gdb 路径，GDB 调试子命令需要 |
| `openocd.scripts_dir` | 否 | OpenOCD 配置脚本目录，为空时使用内置路径 |
| `openocd.gdb_port` / `openocd.telnet_port` | 否 | 本机默认端口（3333 / 4444，工作区配置可覆盖） |
| `openocd.operation_mode` | 否 | `>= 3` 时阻止 `raw` 命令直接执行 |

### 工程级配置（.embeddedskills/config.json）

board/interface/target 等工程参数统一在工作区的 `.embeddedskills/config.json` 中管理：

```json
{
  "openocd": {
    "board": "",
    "interface": "interface/stlink.cfg",
    "target": "target/stm32f4x.cfg",
    "adapter_speed": "4000",
    "transport": "swd",
    "tpiu_name": "stm32f4x.tpiu",
    "traceclk": "168000000",
    "pin_freq": "2000000"
  }
}
```

工程参数依次读取 CLI、工程配置和本 Skill 的状态；工具路径依次读取 CLI、`~/.embeddedskills/config.json`（`openocd` 段 → `tools` 段）和 `PATH`；端口允许工程配置覆盖本机默认值。

成功执行后，确认过的参数会自动写回工程配置。

当前实现的基础命令还包括 `targets`、`flash-banks`、`adapter-info`、`raw` 和 `gdb-server`，观测命令除了 `semihosting` 还支持 `itm`。

## 擦除行为

- `erase --mode auto`：优先使用 target 映射到的 mass erase，未命中时回退 sector erase
- `erase --mode mass`：强制整片擦除；当前 target 没有映射时返回 `mass_erase_unsupported`
- `erase --mode sector`：强制按 bank 执行 `flash erase_sector <bank> 0 last`
- `.bin` 烧录必须显式提供地址，例如 `0x08000000`

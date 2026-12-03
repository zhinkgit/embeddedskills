# jlink

通过 J-Link 探针进行嵌入式设备的固件烧录、内存读写、寄存器查看、RTT/SWO 日志读取和在线调试。

## 功能

- 探针与目标连通性探测
- 固件烧录（.hex / .bin / .elf）
- 内存读写、寄存器查看、目标复位
- RTT 日志实时读取
- SWO 事件流包装（通过外部 viewer）
- 在线调试：暂停/恢复/单步/断点运行
- GDB 源码级调试：调用栈、局部变量查看

## 环境要求

- [SEGGER J-Link Software](https://www.segger.com/downloads/jlink/) — 提供 JLink.exe、JLinkGDBServerCL.exe、JLinkRTTClient.exe
- Python 3.x（仅标准库，无额外依赖）
- GDB 调试需要 `arm-none-eabi-gdb`（随 [Arm GNU Toolchain](https://developer.arm.com/Tools%20and%20Software/GNU%20Toolchain) 安装）

## 配置

### 用户级环境配置（`~/.embeddedskills/config.json`）

若 J-Link 工具与 GDB 已在 `PATH` 中，无需创建环境配置文件。否则参考本目录 `config.example.json` 将片段合并进 `~/.embeddedskills/config.json`（支持 `EMBEDDEDSKILLS_CONFIG` 或 `--config` 覆写）：

```json
{
  "tools": {
    "jlink": "C:\\Program Files\\SEGGER\\JLink\\JLink.exe",
    "jlink_gdbserver": "C:\\Program Files\\SEGGER\\JLink\\JLinkGDBServerCL.exe",
    "gdb": "arm-none-eabi-gdb"
  },
  "jlink": {
    "rtt_exe": "C:\\Program Files\\SEGGER\\JLink\\JLinkRTTClient.exe",
    "serial_no": "",
    "rtt_telnet_port": 0,
    "swo_command": []
  }
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `tools.jlink` / `jlink.exe` | 否 | JLink.exe 路径或命令名，默认从 PATH 查找 |
| `tools.jlink_gdbserver` / `jlink.gdbserver_exe` | 否 | JLinkGDBServerCL.exe 路径，RTT 和 GDB 调试需要 |
| `tools.gdb` / `jlink.gdb_exe` | 否 | arm-none-eabi-gdb 路径，GDB 源码级调试需要 |
| `jlink.rtt_exe` | 否 | JLinkRTTClient.exe 路径，RTT 需要 |
| `jlink.serial_no` | 否 | 本机默认探针序列号（可被工作区 `.embeddedskills/config.json` 覆盖） |
| `jlink.rtt_telnet_port` | 否 | 本机默认 RTT 端口，`0` 使用工具默认值（可被工作区配置覆盖） |
| `jlink.swo_command` | 否 | 外部 SWO viewer 的完整命令数组，供 `jlink_swo.py` 包装 |

### 工程级配置（.embeddedskills/config.json）

设备参数（device/interface/speed）及可选的工程级 `serial_no` / `rtt_telnet_port` 统一在工作区的 `.embeddedskills/config.json` 中管理：

```json
{
  "jlink": {
    "device": "STM32F407VG",
    "interface": "SWD",
    "speed": "4000"
  }
}
```

工程参数依次读取 CLI、工程配置和本 Skill 的状态；工具路径依次读取 CLI、`~/.embeddedskills/config.json`（`jlink` 段 → `tools` 段）和 `PATH`；探针绑定与 RTT 端口允许工程配置覆盖本机默认值。

成功执行后，确认过的 device/interface/speed 会自动写回工程配置。

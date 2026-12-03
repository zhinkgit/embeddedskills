# keil

驱动 Keil MDK 进行工程扫描、Target 枚举、编译构建，并返回可交给 `jlink/openocd` 的产物路径。`flash` 保留为兼容入口。

## 功能

- 扫描目录下的 .uvprojx / .uvproj / .uvmpw 工程文件
- 枚举工程中的 Target
- 增量编译 / 全量重建 / 清理
- 返回 `flash_file` / `debug_file` 等产物路径，便于继续交给 `jlink/openocd`
- 通过 Keil 下载固件到目标板（兼容入口）
- 解析构建日志，输出结构化错误/警告信息

## 环境要求

- [Keil MDK](https://www.keil.com/mdk5/) — 提供 UV4.exe
- Python 3.x（仅标准库，无额外依赖）

## 配置

### 用户级环境配置（`~/.embeddedskills/config.json`）

若 `UV4.exe` 已在 `PATH` 中，无需创建环境配置文件。否则参考本目录 `config.example.json` 将以下片段合并进 `~/.embeddedskills/config.json`（支持 `EMBEDDEDSKILLS_CONFIG` 环境变量或 `--config` 覆写；不要放到 Skill 安装目录）：

```json
{
  "tools": {
    "uv4": "C:\\Keil_v5\\UV4\\UV4.exe"
  }
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `tools.uv4`（或 `keil.uv4_exe`） | 否 | `UV4.exe` 完整路径或命令名；`keil.uv4_exe` 优先于 `tools.uv4` |

### 工程级配置（workspace/.embeddedskills/config.json）

工程级共享配置保存在工作区的 `.embeddedskills/config.json` 中：

```json
{
  "keil": {
    "project": "",
    "target": "",
    "log_dir": ".embeddedskills/build"
  }
}
```

| 字段 | 说明 |
|------|------|
| `project` | 默认工程路径（相对 workspace） |
| `target` | 默认 Target 名称 |
| `log_dir` | 构建日志输出目录，默认 `.embeddedskills/build` |

### 参数解析优先级

参数解析顺序（从高到低）：
1. CLI 显式参数
2. 工程级配置（.embeddedskills/config.json）
3. .embeddedskills/state/keil.json（上次构建记录）
4. 搜索/询问

工具路径依次读取 CLI、本机配置和 PATH。

## 构建结果与烧录门禁

- 构建返回 `ok` 表示本次 UV4 返回码及新日志确认构建成功。存在警告仍可成功。
- 只有确认有效的文件才出现在 `artifacts` 和 `details`。关闭 HEX 输出或无法确认启用状态时会省略 HEX，其他已验证产物仍可返回。
- 无变更增量可复用同一工程、同一 Target 的已验证产物。旧版本的日志或 state 不提供烧录资格。升级后若增量构建未产生可验证的产物，先重建一次。
- `clean` 和 `rebuild --clean-first` 使同一工程所有 Target 的旧资格失效。多工程批量操作也会使工作区内的既有 Keil 资格失效。
- 使用相同的 `--workspace` 执行构建与 Keil 兼容 `flash`。门禁会检查最近尝试、当前工程配置及产物指纹。此门禁适用于 Keil 入口，workflow 的磁盘扫描和外部烧录工具各有独立契约。

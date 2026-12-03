# eide

驱动 EIDE (Embedded IDE) 进行工程扫描、构建配置枚举、编译构建，并返回可交给 `jlink/openocd` 的产物路径。

## 功能

- 扫描目录下的 EIDE 工程（含 `.eide/eide.yml` 的目录）
- 枚举工程中的构建配置 (ConfigName)
- 增量编译 / 全量重建 / 清理
- 返回 `elf_file` / `hex_file` 等产物路径，便于继续交给 `jlink/openocd`
- ELF 大小分析（text/data/bss 和内存使用）
- 解析构建日志，输出结构化错误/警告信息

## 环境要求

- [VS Code](https://code.visualstudio.com/) — 提供 `code` CLI
- [EIDE 扩展](https://marketplace.visualstudio.com/items?itemName=cl.eide) — 提供 `unify_builder`
- ARM CC (AC5/AC6) 或 arm-none-eabi-gcc — 工具链
- Python 3.x — 运行脚本（需要 PyYAML）
- PyYAML — `pip install pyyaml`

## 配置

### 用户级环境配置（`~/.embeddedskills/config.json`）

若 `unify_builder` 已在 `PATH` 中，无需配置。否则参考本目录 `config.example.json` 将片段合并进 `~/.embeddedskills/config.json`（支持 `EMBEDDEDSKILLS_CONFIG` 或 `--config-file` 覆写）：

```json
{
  "tools": {
    "unify_builder": "unify_builder"
  },
  "eide": {
    "toolchain_prefix": "arm-none-eabi-"
  }
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `tools.unify_builder`（或 `eide.builder_exe` / `eide.builder_dir`） | 否 | `tools.unify_builder` 与 `eide.builder_exe` 填可执行文件路径或命令名；`eide.builder_dir` 填所在目录（`eide` 段内整组解析且优先于 `tools.unify_builder`，并与 `workflow` 共享） |
| `eide.toolchain_prefix` | 否 | `eide_size.py` 使用的工具链前缀，默认 `arm-none-eabi-` |

### 工程级配置（workspace/.embeddedskills/config.json）

工程级共享配置保存在工作区的 `.embeddedskills/config.json` 中：

```json
{
  "eide": {
    "project": "",
    "config": "",
    "log_dir": ".embeddedskills/build"
  }
}
```

| 字段 | 说明 |
|------|------|
| `project` | 默认工程根目录（相对 workspace，包含 `.eide/eide.yml`） |
| `config` | 默认构建配置名称 |
| `log_dir` | 构建日志输出目录，默认 `.embeddedskills/build` |

### 参数解析优先级

参数解析顺序（从高到低）：
1. CLI 显式参数
2. 工程级配置（.embeddedskills/config.json）
3. .embeddedskills/state/eide.json（上次构建记录）
4. 搜索/询问

工具路径依次读取 CLI、本机配置和 PATH。

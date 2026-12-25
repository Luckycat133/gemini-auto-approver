# gemini-auto-approver

[English](README.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md)

> [!NOTE]
> **非官方纯本地 macOS 工具：** 与 Google 无关，通过 macOS 辅助功能（`AXUIElement`）在本机自动处理 `Gemini.app` 本地确认卡片，100% 本地运行、零遥测；请在了解风险并遵守相关服务条款的前提下按需使用。

零第三方运行时依赖的 `Gemini.app` 本地确认卡片自动批准器。默认仅使用 Python 标准库 `ctypes` 调用 macOS `CoreFoundation` 与 `ApplicationServices` 框架，无需额外二进制、无需 PyObjC。

## 核心特性

- **原生 macOS `AXUIElement` 后端（默认）**：遍历 `Gemini.app` 窗口并在后台触发 `AXPress`，不抢占前台焦点。
- **可选 `cua-driver` 后端**：传入 `--backend cua-driver` 可将辅助功能查询与点击委托给已安装的 `cua-driver` CLI（仅限 `Gemini.app` / `com.google.GeminiMacOS`）。
- **安全优先匹配规则**：
  - 必须同时存在配对的拒绝/取消按钮与允许按钮（默认优先级：`Allow once` > `Allow` > `Always allow`）。
  - 支持通过 `GEMINI_TASK_PREFER_CONVERSATION_ALLOW=true` 或 `--prefer-conversation-allow`（`--no-prefer-conversation-allow` 可覆盖环境变量）启用对话级授权：在唯一匹配对话的已验证本地卡片上优先选择 `Allow in this conversation`，否则回退到 `Allow once`，绝不选择 `Always allow`。
  - 部分旧版本地工具可能仅提供 `Allow` 与 `Cancel`；启用该偏好后，在已核验的当前对话中仍可用于单次操作。
  - 默认拒绝包含破坏性删除分组（`删除` / `delete`）的卡片。
  - 针对定时或未解析的 Mac 任务卡片（`--chat-id` 或 `--require-local-context`），强制要求同一 `AXGroup` 中具备本机执行语境。
  - 拒绝截断的 AX 快照；`Gemini.app` 位于前台时跳过侧边栏切换；点击后重新读取 AX 树核验卡片已消失。
- **CLI 与 Python API**：支持单次扫描（`once`）、持续监听（`watch`）、演练预览（`--dry-run`）、JSON 输出（`--json`）与环境诊断（`doctor`）。

## 运行要求

- 实时辅助功能操作需要 macOS（离线单元测试可在任意系统运行）
- Python 3.11+
- 在 **系统设置 -> 隐私与安全性 -> 辅助功能** 中为所选后端（原生 AX 对应的终端/Python/App，或 `cua-driver` 对应驱动）授予权限

## 安装

```bash
uv venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

## CLI 用法

检查 macOS 与辅助功能权限状态：

```bash
gemini-auto-approve doctor
```

单次预览扫描（不实际点击）：

```bash
gemini-auto-approve once --dry-run --json
```

启用对话级授权偏好（`--no-prefer-conversation-allow` 可显式关闭）：

```bash
GEMINI_TASK_PREFER_CONVERSATION_ALLOW=true gemini-auto-approve once --dry-run
gemini-auto-approve once --prefer-conversation-allow --dry-run
```

持续监听（每 3 秒扫描一次；运行前请先停止网关内建 watcher，避免并发争抢侧边栏状态）：

```bash
gemini-auto-approve watch --interval 3.0 --restore-tab
```

指定特定定时任务会话并恢复原标签页：

```bash
gemini-auto-approve once --chat-id c_scheduled --restore-tab
```

使用可选的 `cua-driver` 后端（仅限 `Gemini.app`）：

```bash
gemini-auto-approve doctor --backend cua-driver
gemini-auto-approve once --backend cua-driver --dry-run
```

## 开发与测试

```bash
.venv/bin/python -m ruff check src tests
.venv/bin/python -m pytest -q
```

## 路线图、贡献与安全

- **生态路线图：** [ROADMAP.md](https://github.com/Luckycat133/gemini-web-app/blob/main/ROADMAP.md)
- **参与贡献：** [CONTRIBUTING.md](CONTRIBUTING.md)
- **安全与隐私：** [SECURITY.md](SECURITY.md)
- **社区讨论与问答：** [Gemini Web Ecosystem Discussions](https://github.com/Luckycat133/gemini-web-app/discussions)

## 许可证

AGPL-3.0-only，详见 [LICENSE](LICENSE)。

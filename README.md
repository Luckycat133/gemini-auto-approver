# gemini-auto-approver

[English](README.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md)

> [!NOTE]
> **Unofficial local-only macOS utility:** Not affiliated with Google. Automates local `Gemini.app` confirmation cards via macOS Accessibility (`AXUIElement`) strictly on your machine with zero telemetry—use at your own discretion and review Google Terms of Service before automating account actions.

Zero-runtime-dependency macOS Accessibility (`AXUIElement`) auto-approver for `Gemini.app` local confirmation cards.

Uses only Python stdlib `ctypes` against macOS `CoreFoundation` and `ApplicationServices` frameworks by default—no external binaries, no PyObjC, and no third-party runtime dependencies.

## Features

- **Native macOS AXUIElement backend (default)**: Walks `Gemini.app` windows and sends background `AXPress` actions without stealing focus.
- **Optional `cua-driver` backend**: Pass `--backend cua-driver` to delegate Accessibility queries and clicks to an installed `cua-driver` CLI (supports `Gemini.app` / `com.google.GeminiMacOS` only).
- **Safety-first matching**:
  - Requires a paired Deny/Cancel button alongside Allow (`Allow once` > `Allow` > `Always allow` by default).
  - Supports opt-in conversation-scoped approval via `GEMINI_TASK_PREFER_CONVERSATION_ALLOW=true` or `--prefer-conversation-allow` on `once`/`watch` (`--no-prefer-conversation-allow` overrides the env var). On a verified local Mac card in a uniquely matched conversation, selects `Allow in this conversation` when available, then falls back to `Allow once`, and never selects `Always allow` in opt-in mode.
  - Legacy local tools may present just `Allow` and `Cancel`. With the preference enabled this pair still works for a single action in the verified current conversation.
  - Rejects destructive delete groups (`删除` / `delete`) by default.
  - Enforces same-`AXGroup` local-machine phrasing when targeting scheduled/unparsed Mac task cards (`--chat-id` or `--require-local-context`).
  - Refuses truncated AX snapshots and skips sidebar switching while `Gemini.app` is frontmost.
  - Verifies post-click card dismissal by re-reading the AX tree.
- **Flexible CLI & Python API**: Supports single-shot scans (`once`), continuous polling (`watch`), dry-run previews (`--dry-run`), JSON output (`--json`), and environment diagnostics (`doctor`).

## Requirements

- macOS (`darwin`) for live Accessibility operations (offline unit tests run on any OS)
- Python 3.11+
- Accessibility permission granted to your chosen backend (the terminal or Python interpreter for native AX, or the installed driver for `cua-driver`) in **System Settings -> Privacy & Security -> Accessibility**

## Installation

```bash
uv venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

## Architecture

- Core loop & state: `approver.py`, `approver_actions.py`, `approver_sidebar.py`, `approver_state.py`
- Card matching & guards: `card_guards.py`, `card_patterns.py`, `card_matcher.py`
- Accessibility & drivers: `ax_ffi.py`, `ax_traversal.py`, `macos_ax.py`, `cua_driver.py`
- CLI & health: `cli.py`, `cli_config.py`, `cli_format.py`, `app_health.py`

## CLI Usage

Check macOS and Accessibility readiness:

```bash
gemini-auto-approve doctor
```

Run a single scan (preview without clicking):

```bash
gemini-auto-approve once --dry-run --json
```

Prefer conversation-scoped approval on verified local cards in a uniquely matched conversation:

```bash
GEMINI_TASK_PREFER_CONVERSATION_ALLOW=true gemini-auto-approve once --dry-run
# or via CLI flag (use --no-prefer-conversation-allow to override the env var):
gemini-auto-approve once --prefer-conversation-allow --dry-run
```

Approve a specific scheduled Mac task conversation and restore the original tab:

```bash
gemini-auto-approve once --chat-id c_scheduled --restore-tab
```

Continuously watch and auto-approve every 3 seconds (stop any gateway watcher first and avoid running parallel `watch` instances against the same `Gemini.app` session, as concurrent polling can race on sidebar state and clicks):

```bash
gemini-auto-approve watch --interval 3.0 --restore-tab
```

Use the optional `cua-driver` backend (`Gemini.app` only):

```bash
gemini-auto-approve doctor --backend cua-driver
gemini-auto-approve once --backend cua-driver --dry-run
```

## Python API

```python
from gemini_auto_approver import ApproverConfig, MacGeminiApprover

approver = MacGeminiApprover(ApproverConfig(restore_tab=True, dry_run=False))
result = approver.scan_and_approve_once()
print(result.to_dict())
```

## Development

```bash
.venv/bin/python -m ruff check src tests
.venv/bin/python -m pytest -q
```

## Roadmap, Contributing & Security

- **Ecosystem Roadmap:** [ROADMAP.md](https://github.com/Luckycat133/gemini-web-app/blob/main/ROADMAP.md)
- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Security & Privacy:** [SECURITY.md](SECURITY.md)
- **Discussions & Q&A:** [Gemini Web Ecosystem Discussions](https://github.com/Luckycat133/gemini-web-app/discussions)

## License

AGPL-3.0-only. See [LICENSE](LICENSE).

# gemini-auto-approver

Zero-runtime-dependency macOS Accessibility (`AXUIElement`) auto-approver for `Gemini.app` local confirmation cards.

Uses only Python stdlib `ctypes` against macOS `CoreFoundation` and `ApplicationServices` frameworks—no external binaries, no PyObjC, and no third-party runtime dependencies.

## Features

- **Native macOS AXUIElement backend**: Walks `[invalid URL]` windows and sends background `AXPress` actions without stealing focus.
- **Safety-first matching**:
  - Requires a paired Deny/Cancel button alongside Allow (`Allow once` > `Allow` > `Always allow`).
  - Rejects destructive delete groups (`删除` / `delete`) by default.
  - Enforces same-`AXGroup` local-machine phrasing when targeting scheduled/unparsed Mac task cards (`--chat-id` or `--require-local-context`).
  - Refuses truncated AX snapshots and skips sidebar switching while `[invalid URL]` is frontmost.
  - Verifies post-click card dismissal by re-reading the AX tree.
- **Flexible CLI & Python API**: Supports single-shot scans (`once`), continuous polling (`watch`), dry-run previews (`--dry-run`), JSON output (`--json`), and environment diagnostics (`doctor`).

## Requirements

- macOS (`darwin`) for live Accessibility operations (offline unit tests run on any OS)
- Python 3.11+
- Accessibility permission granted to your terminal or Python interpreter in **System Settings -> Privacy & Security -> Accessibility**

## Installation

```bash
uv venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

## CLI Usage

Check macOS and Accessibility readiness:

```bash
gemini-auto-approve doctor
```

Run a single scan (preview without clicking):

```bash
gemini-auto-approve once --dry-run --json
```

Approve a specific scheduled Mac task conversation and restore the original tab:

```bash
gemini-auto-approve once --chat-id c_scheduled --restore-tab
```

Continuously watch and auto-approve every 3 seconds:

```bash
gemini-auto-approve watch --interval 3.0 --restore-tab
```

Target by custom app name or bundle identifier:

```bash
gemini-auto-approve once --app Gemini --bundle-id com.google.Gemini
```

## Python API

```python
from gemini_auto_approver import ApproverConfig, MacGeminiApprover

approver = MacGeminiApprover(ApproverConfig(restore_tab=True, dry_run=False))
result = approver.scan_and_approve_once()
print([invalid URL]_dict())
```

## Development

```bash
.venv/bin/python -m ruff check src tests
.venv/bin/python -m pytest -q
```

## License

AGPL-3.0-only. See [LICENSE](https://www.google.com/search?q=LICENSE).

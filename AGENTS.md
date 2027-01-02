# gemini-auto-approver

Background macOS Accessibility & Web approval watcher (`com.gemini-auto-approver.watch`) for `Gemini.app` tool/action cards.

## Modules
- `approver.py`, `approver_actions.py`, `approver_sidebar.py`, `approver_state.py`: core approval loop, action helpers, sidebar switching, and persisted state
- `ax_ffi.py`, `ax_query_filter.py`, `ax_traversal.py`, `macos_ax.py`, `macos_ax_runtime.py`: macOS Accessibility FFI, query scoping, traversal, and native runtime backend
- `card_guards.py`, `card_patterns.py`, `card_matcher.py`: card safety guards, patterns, and matching
- `cli.py`, `cli_config.py`, `cli_format.py`, `app_health.py`: CLI entrypoints, config parsing, formatting, and health checks

## Rules
- Sidebar-switch approvals must use bounded settle polling, track `prev_title` across multiple candidates, and re-check `_is_frontmost(pid)` before every switch, settle retry, and approval click so focus is never stolen from an active user.
- Subprocess health probes (`pgrep`, etc.) must catch `(OSError, subprocess.SubprocessError)`; never treat a `TimeoutExpired` probe as "process exited" during `default_restart_gemini_app` (`on_error_return=True` on restart, `False` on health check).
- Route non-JSON/watchdog warnings to `sys.stderr` under `--json` mode so stdout JSONL streams stay valid.
- When deploying local changes, reinstall into BOTH `~/.local/share/uv/tools/gemini-auto-approver` and `~/.local/share/gemini-web-mcp/current`, reload `com.gemini-auto-approver.watch`, and verify live log + `gemini-auto-approve once --dry-run`.
- Verify changes with `.venv/bin/ruff check src tests && .venv/bin/python -m pytest -q` before committing.

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.17] - 2027-01-01

### Added
- **Model-Downgrade Protection Guard (`model_guard.py`, `approver.py`, `cli.py`)**: Track conversations observed on high-tier models (`Neon` / `Carbon`) across main-tab and sidebar scans (skipping generic titles such as `New Chat` / `Gemini`), and refuse auto-approval if a conversation unexpectedly downgrades to `Helium` (enabled by default via `guard_model_downgrade` / `--guard-model-downgrade`).

### Fixed
- **Stale `AXPress` `-25202` Retry & Dismissal Verification (`approver_actions.py`)**: Re-query and retry pressing the exact same approval button once on stale `AXUIElement` errors (`code=-25202` / expired snapshot) while re-checking frontmost and model-downgrade guards, avoid stringifying `None` when a backend returns `{"refused": True}`, and retry dismissal verification once when a card is still animating out.
- **App Grant-Access Card Support & Resolved-History Ignore (`card_patterns.py`, `card_local_matcher.py`)**: Support local app grant-access confirmation cards (Simplified/Traditional Chinese & English) with invisible bidi/zero-width control stripping, ignore historical `· 允许/Allow/Deny` resolved `AXStaticText` lines so old history never spoofs local context, and surface warnings on candidate rejections.
- **Multi-Window & AX IPC Hardening (`approver_scanner.py`, `ax_ffi.py`, `ax_traversal.py`, `cli_watch.py`)**: Distinguish `secondary_window_unavailable` from total window stalls when the primary window is readable, enforce finite window width bounds, cut redundant AX IPC calls with bounded `AXUIElementSetMessagingTimeout`, and cap default `watch` stall backoff at `15.0s`.

### Changed
- **Fine-Grained Modularization (`src/gemini_auto_approver/`)**: Split all `> 350L` modules into 26 cohesive, single-responsibility files all `<= 330L` (`model_guard.py`, `approver_queries.py`, `approver_scanner.py`, `card_labels.py`, `card_selector.py`, `card_local_matcher.py`, `ax_query_filter.py`, `macos_ax_runtime.py`, `cli_parser.py`, `cli_watch.py`) with zero circular imports and 100% preserved public, CLI, and monkeypatch contracts.

## [0.1.16] - 2026-12-26

### Fixed
- **Released CF Pointer-Address Reuse (`macos_ax.py`)**: Remove `visited_elements` deduplication on recycled `AXUIElementRef` pointer addresses after `CFRelease`, preventing `get_window_state()` from silently dropping entire window subtrees on live `Gemini.app` while preserving exact `CFRetain`/`CFRelease` hygiene.
- **Tail-First Long Conversation Traversal (`macos_ax.py`)**: Switch `get_window_state()` from BFS to DFS (`stack.pop()`) with `_MAX_CONVERSATION_TAIL_CHILDREN = 8`, `AXSplitGroup` conversation-pane-first ordering, and newest-row-first `AXScrollArea -> AXGroup` traversal so bottom confirmation cards are found before timeout or truncation.

## [0.1.15] - 2026-12-26

### Fixed
- **Language-Independent Structural & Shortcut Card Matching (`card_matcher.py`)**: Strip trailing keyboard shortcut suffixes/glyphs (`Esc`, `⎋`, `⌘↩`, `⌘↵`, `⌘⏎`, `Ctrl+Enter`, `Return`, `Enter`) and recognize 2–4 button confirmation cards structurally across any UI language via cancel/confirm shortcut cues while strictly enforcing `extra_deny`, `ignore_labels`, destructive command guards, and question-card skipping.
- **Long-Conversation Truncation Guard (`macos_ax.py`)**: Increase native AX traversal element/tail bounds (`_DEFAULT_MAX_ELEMENTS = 4000`, `_MAX_CONVERSATION_TAIL_CHILDREN = 32`) with tail-first traversal so bottom confirmation cards in long chats are not missed by `tree_truncated`.
- **Native AX retain & config parity (`macos_ax.py`, `cli.py`, `cua_driver.py`)**: Add `NativeAXRuntime._retain()`, preserve `verify_dismissal` from config files, and harden `subprocess.run` fallback handling.

## [0.1.14] - 2026-12-26

### Fixed
- **Security & Watchdog Hardening (`app_health.py`, `card_matcher.py`, `cli.py`)**: Validate macOS bundle IDs, reject symlinked diagnostic logs, keep destructive card rejection guards, and preserve `pgrep` timeout/restart safety and `irpc_health` reporting.

## [0.1.13] - 2026-12-25

### Fixed
- **Delayed Sidebar Conversation Render Settle (`approver.py`)**: After switching to a red-flagged (`需要注意` / `needs attention`) sidebar conversation in background, poll up to 4 bounded settle ticks with `prev_title` tracking across multiple candidates when `Gemini.app` is slow to flip the window title or mount the action card into the Accessibility tree, and re-check `_is_frontmost(pid)` before every switch, settle retry, and approval click so focus is never stolen from an active user.
- **Watchdog `pgrep` Timeout & Restart Safety (`app_health.py`, `cli.py`)**: Catch `(OSError, subprocess.SubprocessError)` (including `TimeoutExpired`) in `_default_is_process_running` (with 5s timeout) using `on_error_return=True` during `default_restart_gemini_app` (and `False` on health checks), and guard `health_monitor.maybe_heal()` inside `watch`.
- **JSON Mode Watchdog Logging (`cli.py`)**: Route non-JSON/watchdog warnings to `sys.stderr` under `--json` mode so stdout JSONL streams stay valid.
- **Local Context Enforcement (`approver.py`, `card_matcher.py`)**: Preserve strict `require_local_context` checks on scheduled/unparsed Mac task cards so non-local or ambiguous cards are not auto-approved.

## [0.1.12] - 2026-12-21

### Added
- **Automatic Gemini.app iRPC Self-Heal Watchdog (`app_health.py`, `cli.py`)**: During `gemini-auto-approve watch`, periodically inspect the tail of `~/Library/Caches/com.google.GeminiMacOS/Logs/diagnostic*.log` (once per 60s, enabled by default via `auto_heal_irpc` / `--auto-heal-irpc`). When `Gemini.app`'s internal iRPC transport permanently wedges on `domain=com.google.iRPC.Error code=14` (`RegisterDevice failed` ≥2× or repeated `code=14` over ≥2 min with no subsequent `Device registered successfully`), automatically quit and relaunch `Gemini.app` in the background (`open -g -b com.google.GeminiMacOS`) while gating on: (1) `Gemini.app` not frontmost, (2) host network online, and (3) 30-minute cooldown. Also surfaces `Gemini.app iRPC health` in `gemini-auto-approve doctor`.

## [0.1.11] - 2026-12-20

### Fixed
- **Sandbox Command Safety-Flagged Confirmation Cards (`card_matcher.py`)**: Recognize Gemini.app `"运行命令"` / `"Run command"` confirmation cards flagged with `"This action has been flagged as potentially unsafe."` / `"请审核你认为可能敏感的操作和信息"` inside Mac-bound conversations (where Web RPC must not intervene to avoid disconnecting the Mac link) so `require_local_context=True` approves them reliably instead of skipping with `missing_local_machine_context`.

## [0.1.10] - 2026-12-20

### Fixed
- **Local App & Folder Permission Card Matching (`card_matcher.py`, `approver.py`)**: Recognize macOS Gemini.app local-app integration cards (e.g., Blender `"要允许 Gemini 使用…"` / `"选择允许 Gemini 在此应用上执行操作"`) and folder access/search cards (`"关联文件夹"` / `"允许访问以下文件夹"` / `"搜索文件夹"`) instead of skipping them with `missing_local_machine_context`, and stop misclassifying 2-button `["允许", "跳过"]` / `["Allow", "Skip"]` permission cards as user questions (multi-option question cards with Skip remain safely skipped).
- **Native macOS AX Unlabeled SwiftUI Card Containers (`macos_ax.py`, `card_matcher.py`)**: Synthesize concise card group headers from direct `AXStaticText` + `AXButton` children on unlabeled SwiftUI `AXGroup` containers and support flat tail-card fallback so the zero-dependency `native` backend matches all cards consistently with `cua-driver`.

## [0.1.9] - 2026-12-19

### Fixed
- **Gemini 4 Helium model-selector guard (`approver.py`)**: Add `"helium"`, `"4 helium"`, and `"氦"` to `CHROME_OR_MODEL_LABELS` (alongside existing `"hydrogen"` and `"4 hydrogen"` compatibility entries) so model-picker buttons are never clicked as approvals.

## [0.1.8] - 2026-12-18

### Fixed
- **Hide `cua-driver` virtual agent cursor overlay (`cua_driver.py`, `cli.py`)**:
  - Call `set_agent_cursor_enabled(enabled=False)` (best-effort) before `cua-driver` window/app queries, immediately after every `click(...)` (which re-shows the overlay in `cua-driver`), and automatically re-apply after transport failures so background `gemini-auto-approve watch` polling never leaves a floating `cua-driver` cursor on screen.
  - Call `end_session` in `CuaDriverBackend.close()` on CLI exit (`doctor`, `once`, `watch`) so session overlays clean up immediately.

## [0.1.7] - 2026-12-17

### Fixed
- **CLI warning throttling (`cli.py`)**: Track warning timestamps per reason (`last_warn_ts_by_reason`) without resetting on intermittent clean scans, suppressing duplicate reasons for 300s even across clean scans and alternating `window_state_unavailable` flaps.
- **Query construction & sidebar verification (`approver.py`)**:
  - Extract a single `_build_window_query(include_local=..., include_sidebar=...)` helper used by both scan and dismissal verification, starting from `ALL_BUTTONS_QUERY` whenever `approve_all_buttons` or `prefer_persistent_allow` is enabled (appending local context terms when `include_local=True`) and appending configured `extra_*` labels when non-empty.
  - Fix sidebar dismissal verification where a non-`None` `chat_id` forced `LOCAL_CARD_QUERY` even when `require_local=False` and `approve_all_buttons=True`.
- **Local-mode question guard & press action matching (`approver.py`)**:
  - Add `skip_questions: bool = True` to `find_local_approval_button()`, forward `skip_questions` from `_local_label_kwargs()`, skip question groups, and guard positional fallback with `2 <= len(group_buttons) <= 4`.
  - Match pressable buttons and sidebar rows via `actions=` attribute regex (`\bactions=(?:\[[^\]]*\bpress\b|press\b)`) instead of raw `"press" in line` substring matching.
- **Adaptive stall backoff (`approver.py`)**: Raise backoff exponent cap from `2**5` to `2**10` so `interval=1.0` reaches `max_backoff_seconds=90.0`, and include `ax_unavailable_or_no_windows` in stall detection.
- **Native AX resource cleanup (`macos_ax.py`)**: Release `retained_elements` in `get_window_state()` on `except BaseException:` before re-raising so CoreFoundation references never leak on traversal errors.

## [0.1.6] - 2026-12-17

### Fixed
- Cap `cua-driver` `get_window_state` `timeout_ms` at `8000ms` (down from `20000ms`) and raise `watch()` adaptive stall backoff cap from `30s` to `90s` so long open transcripts do not peg `Gemini.app`'s main thread at ~100% CPU and starve its Mac Bridge heartbeats.

## [0.1.5] - 2026-12-17

### Fixed
- **Native macOS AX (`macos_ax.py`)**:
  - Sanitize `\r` and `\n` to single spaces across all emitted AX window titles, button titles/descriptions, question widget labels, group labels, and static text so multi-line AX text cannot break line-based parsing.
  - Preserve `None` for unreadable `AXFrontmost` instead of coercing to `False`, ensuring unreadable foreground state fails closed.
  - Detect Traditional Chinese `"刪除"` alongside `"删除"` and `"delete"` when emitting delete-labeled `AXGroup` rows.
  - Do not fall back to `pgrep -x <app_name>` when an explicit `bundle_id` is supplied and no matching PID is running.
- **Approver (`approver.py`)**:
  - Fail closed in `_is_frontmost()` whenever `app.get("active")` is not a `bool`.
  - Allow sidebar row lookup on `truncated=True` snapshots during `_restore_sidebar_tab()` and multi-candidate (`idx > 0`) sidebar refreshes while still rejecting approval clicks on truncated views.
  - Compute matching sidebar candidates before checking dry-run/frontmost skips so `dry_run_skip_sidebar_switch` and `app_frontmost_skip_sidebar_switch` are only recorded when candidates exist.
  - Forward `extra_*`, `ignore_labels`, `prefer_persistent_allow`, and `approve_all_buttons` through `find_local_approval_button()` and local-mode scan/verification calls.
- **`cua-driver` backend (`cua_driver.py`)**:
  - Subtract `self._deny_labels` from `self._allowed_labels` even when `allow_all_buttons=False` so `extra_deny` / `ignore_labels` always block clicks.
  - Treat valid `snapshot_id` with non-empty `tree_markdown` as ready in `status()` even when `truncated=True`.
- **CLI (`cli.py`)**:
  - Use `default=None` for `--backend` and `--app` so explicit CLI flags always override `config.json`, and apply `app_name`/`bundle_id` from `config.json` in `doctor`.
  - Handle config file `OSError`/`ValueError` cleanly via `parser.error(...)`, validate and clamp `interval >= 0.2` before printing the watch banner, and read tuning keys (`timeout_ms`, `max_elements`, `max_sidebar_candidates`, `switch_delay_seconds`, `verify_delay_seconds`) from `config.json`.
  - Reset warning deduplication (`last_warn_key`) after clean scans and prefix `watch` log lines with local ISO timestamps (`YYYY-MM-DD HH:MM:SS`).

## [0.1.4] - 2026-12-16

### Fixed
- Allow background sidebar navigation away from a truncated long-transcript conversation (`truncated=True`) to other `"需要注意"` / `"needs attention"` sidebar conversations, while keeping approval clicks strictly blocked on truncated views. This prevents one 60+ turn chat from starving all other pending approvals under the `cua-driver` backend.
- Raise native AX `_MAX_CONVERSATION_TAIL_CHILDREN` from `10` to `16` so multi-card tails are never missed.

## [0.1.3] - 2026-12-15

### Changed
- Adaptively back off `watch()` polling intervals (up to 30s) on consecutive `tree_truncated` / `window_state_unavailable` scans to avoid pegging `Gemini.app` CPU when running on `cua-driver`, resetting immediately on any clean scan or approval.
- Deduplicate repeated `skipped_reasons` in `watch` warning logs and throttle identical warnings to once every 5 minutes.

## [0.1.2] - 2026-12-15

### Added
- Support `--backend auto` (and `"backend": "auto"` in JSON config) to prefer native macOS `AXUIElement` when trusted and fall back to `cua-driver` otherwise.
- Rate-limited startup and warning logs (`tree_truncated`, `window_state_unavailable`) in `watch` mode so scan stalls are never silent.

### Fixed
- **Model-selector & app-chrome guard**: Hard-exclude `tab_stop_model_selector`, composer/toolbar chrome buttons, and model option labels (`Hydrogen`, `Neon`, `Carbon`, `Auto`, `选择模型`, etc.) from `parse_ax_buttons`, card-group extraction, and `CuaDriverBackend` token whitelisting so `approve_all_buttons` can never click the model picker or downgrade models.
- **Native AX traversal performance**: Prioritize the conversation pane (`AXSplitGroup` reverse order), bound sidebar `AXOutline` walks to `AXVisibleRows`, scan only the recent tail of long conversation `AXScrollArea` lists, prune non-interactive roles (`AXScrollBar`, `AXToolbar`, `AXTextArea`, etc.), deduplicate repeated ancestor `AXGroup` headers, and emit question-widget roles (`AXRadioButton`, `AXCheckBox`, `AXTextField`).

## [0.1.1] - 2026-12-12

### Added
- Opt-in conversation-scoped approval via `GEMINI_TASK_PREFER_CONVERSATION_ALLOW=true` or `--prefer-conversation-allow` (with `--no-prefer-conversation-allow` override) for `once` and `watch`.
- Optional `--backend cua-driver` CLI backend supporting `Gemini.app` (`com.google.GeminiMacOS`) alongside the default native `AXUIElement` backend.

### Changed
- Preserve one-step approval of legacy two-button local tool cards when the active conversation is verified.
- When opt-in conversation approval is enabled on a verified local Mac card in a uniquely matched conversation, selects `Allow in this conversation` when available and otherwise falls back to `Allow once`, never selecting `Always allow`.

## [0.1.0] - 2026-12-11

### Added
- Zero-dependency native macOS Accessibility (`AXUIElement`) scanner and auto-approver for `Gemini.app` local confirmation cards.
- CLI (`gemini-auto-approve`) with `doctor`, `once`, and `watch` subcommands, dry-run previews, JSON output, and sidebar conversation targeting.

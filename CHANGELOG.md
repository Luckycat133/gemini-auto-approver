# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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

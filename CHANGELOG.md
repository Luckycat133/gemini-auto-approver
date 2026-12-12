# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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

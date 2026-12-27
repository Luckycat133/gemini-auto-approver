"""Output formatting helpers for gemini-auto-approve CLI."""

from __future__ import annotations

import time
from typing import Any

from .approver_state import ScanResult


def _emit_line(text: str, *, flush: bool = False) -> None:
    try:
        print(text, flush=flush)
    except BrokenPipeError:
        pass


def _timestamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _format_scan_text(result: ScanResult, *, dry_run: bool) -> str:
    if not result.actions:
        suffix = f" (skipped: {', '.join(result.skipped_reasons)})" if result.skipped_reasons else ""
        return f"Scanned {result.windows_scanned} window(s): no matching approval cards found.{suffix}"
    lines = [
        f"Scanned {result.windows_scanned} window(s): "
        f"{result.matched_count} matched, {result.approved_count} approved" + (" [dry-run]" if dry_run else "")
    ]
    for action in result.actions:
        mode = "DRY-RUN" if action.dry_run else ("APPROVED" if action.clicked and not action.error else "FAILED")
        if action.clicked and action.verified_dismissed is False:
            mode = "UNVERIFIED"
        target = f" chat={action.chat_id}" if action.chat_id else ""
        verified = "" if action.verified_dismissed is None else f" dismissed={action.verified_dismissed}"
        err = f" error={action.error}" if action.error else ""
        lines.append(f"  - [{mode}] button={action.button_label!r} token={action.element_token}{target}{verified}{err}")
    return "\n".join(lines)


def _format_doctor_text(status: dict[str, Any]) -> str:
    if status.get("backend") == "cua-driver":
        return "\n".join(
            [
                f"cua-driver found: {'yes' if status['driver_found'] else 'no'}",
                f"Gemini.app windows: {status['window_count'] if status['windows_readable'] else 'unavailable'}",
                f"Status: {'READY' if status['ready'] else 'NOT READY'}",
            ]
        )
    lines = [
        f"Platform: {status['platform']} ({'macOS' if status['macos'] else 'unsupported'})",
        f"AX runtime loaded: {'yes' if status['runtime_loaded'] else 'no'}",
        f"Accessibility trusted: {'yes' if status['accessibility_trusted'] else 'no'}",
        (
            f"Target app: {status['app_name']}"
            + (f" (bundle_id={status['bundle_id']})" if status.get("bundle_id") else "")
        ),
        f"Detected PIDs: {status['app_pids'] or 'none'}",
        f"Visible windows: {status['window_count']}",
        f"Status: {'READY' if status['ready'] else 'NOT READY'}",
    ]
    if status["macos"] and not status["accessibility_trusted"]:
        lines.append(
            "Hint: Grant Accessibility access to your terminal/Python binary in "
            "System Settings -> Privacy & Security -> Accessibility."
        )
    return "\n".join(lines)

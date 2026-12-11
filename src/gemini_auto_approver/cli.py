"""Command-line interface for gemini-auto-approver."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from typing import Any

from . import __version__
from .approver import ApproverConfig, AXBackend, MacGeminiApprover, ScanResult
from .macos_ax import check_accessibility_status


def _add_common_scan_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true", help="Scan and report matching cards without clicking.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit machine-readable JSON output.")
    parser.add_argument("--app", default="Gemini", help="Target macOS application name (default: Gemini).")
    parser.add_argument("--bundle-id", default=None, help="Optional macOS bundle identifier for process targeting.")
    parser.add_argument(
        "--chat-id",
        default=None,
        help="Target a specific scheduled/unparsed Mac task conversation ID (enforces local-machine card context).",
    )
    parser.add_argument(
        "--require-local-context",
        action="store_true",
        help="Require local-machine phrasing bound to the same AXGroup before approving.",
    )
    parser.add_argument(
        "--restore-tab",
        action="store_true",
        help="Restore the original sidebar conversation after background sidebar switching.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip post-click dismissal verification re-read.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gemini-auto-approve",
        description=(
            "Zero-dependency macOS Accessibility (AXUIElement) auto-approver "
            "for Gemini.app confirmation cards."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    once_parser = subparsers.add_parser("once", help="Run a single scan-and-approve pass.")
    _add_common_scan_args(once_parser)

    watch_parser = subparsers.add_parser("watch", help="Continuously poll and auto-approve confirmation cards.")
    watch_parser.add_argument(
        "--interval",
        type=float,
        default=3.0,
        help="Polling interval in seconds (default: 3.0, minimum: 0.2).",
    )
    _add_common_scan_args(watch_parser)

    doctor_parser = subparsers.add_parser("doctor", help="Check macOS platform and Accessibility permissions.")
    doctor_parser.add_argument("--app", default="Gemini", help="Target macOS application name (default: Gemini).")
    doctor_parser.add_argument("--bundle-id", default=None, help="Optional macOS bundle identifier.")
    doctor_parser.add_argument("--json", dest="as_json", action="store_true", help="Emit machine-readable JSON output.")
    return parser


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
        target = f" chat={action.chat_id}" if action.chat_id else ""
        verified = "" if action.verified_dismissed is None else f" dismissed={action.verified_dismissed}"
        err = f" error={action.error}" if action.error else ""
        lines.append(f"  - [{mode}] button={action.button_label!r} token={action.element_token}{target}{verified}{err}")
    return "\n".join(lines)


def _format_doctor_text(status: dict[str, Any]) -> str:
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


def _config_from_args(args: argparse.Namespace) -> ApproverConfig:
    return ApproverConfig(
        app_name=args.app,
        bundle_id=args.bundle_id,
        dry_run=bool(args.dry_run),
        restore_tab=bool(args.restore_tab),
        require_local_context=bool(args.require_local_context),
        verify_dismissal=not bool(args.no_verify),
    )


def main(argv: Sequence[str] | None = None, *, backend: AXBackend | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "doctor":
        status = check_accessibility_status(app_name=args.app, bundle_id=args.bundle_id)
        if args.as_json:
            print(json.dumps(status, ensure_ascii=False, indent=2))
        else:
            print(_format_doctor_text(status))
        return 0 if status["ready"] else 1

    approver = MacGeminiApprover(_config_from_args(args), backend=backend)

    if args.command == "once":
        result = approver.scan_and_approve_once(target_chat_id=args.chat_id, dry_run=args.dry_run)
        if args.as_json:
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(_format_scan_text(result, dry_run=args.dry_run))
        return 0

    if args.command == "watch":
        def _emit(res: ScanResult) -> None:
            if args.as_json:
                print(json.dumps(res.to_dict(), ensure_ascii=False), flush=True)
            elif res.actions:
                print(_format_scan_text(res, dry_run=args.dry_run), flush=True)

        approver.watch(
            interval=args.interval,
            dry_run=args.dry_run,
            target_chat_id=args.chat_id,
            on_scan=_emit,
        )
        return 0

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

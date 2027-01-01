"""Argument parser definitions for gemini-auto-approve CLI."""

from __future__ import annotations

import argparse

from . import __version__
from .cli_config import DEFAULT_CONFIG_PATH
from .cua_driver import APP_NAME

__all__ = [
    "_add_common_scan_args",
    "_add_target_args",
    "build_parser",
]


def _add_target_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--backend",
        choices=("native", "cua-driver", "auto"),
        default=None,
        help="Use native Accessibility (default), cua-driver, or auto (native when trusted, else cua-driver).",
    )
    parser.add_argument("--app", default=None, help=f"Target macOS application name (default: {APP_NAME}).")
    parser.add_argument("--bundle-id", default=None, help="Optional macOS bundle identifier for process targeting.")
    parser.add_argument("--config", default=None, help=f"Optional JSON config file (e.g. {DEFAULT_CONFIG_PATH}).")
    parser.add_argument("--no-config", action="store_true", help="Ignore GEMINI_AUTO_APPROVER_CONFIG.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit machine-readable JSON output.")


def _add_common_scan_args(parser: argparse.ArgumentParser) -> None:
    _add_target_args(parser)
    parser.add_argument("--dry-run", action="store_true", help="Scan and report matching cards without clicking.")
    parser.add_argument(
        "--prefer-conversation-allow",
        action=argparse.BooleanOptionalAction,
        help="Prefer conversation approval on verified local cards (default: GEMINI_TASK_PREFER_CONVERSATION_ALLOW).",
    )
    parser.add_argument(
        "--prefer-persistent-allow",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Prefer persistent options (Always allow / Allow in this conversation) on all 3-button cards.",
    )
    parser.add_argument(
        "--approve-all-buttons",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Approve all confirmation card buttons across UI languages (still skips questions).",
    )
    parser.add_argument(
        "--allow-delete-group",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Allow approving cards inside delete-labeled AXGroups.",
    )
    parser.add_argument(
        "--skip-questions",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Skip clarification / multiple-choice question cards (default: true).",
    )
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
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Restore the original sidebar conversation after background sidebar switching.",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip post-click dismissal verification re-read.",
    )
    parser.add_argument(
        "--guard-model-downgrade",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Refuse auto-approval if a conversation downgrades from Neon/Carbon to Helium (default: true).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gemini-auto-approve",
        description=(
            "Zero-dependency macOS Accessibility (AXUIElement) auto-approver for Gemini.app confirmation cards."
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
        default=None,
        help="Polling interval in seconds (default: 3.0, minimum: 0.2).",
    )
    watch_parser.add_argument(
        "--max-backoff",
        type=float,
        default=None,
        help="Maximum backoff interval in seconds after stalled scans (default: 15.0).",
    )
    watch_parser.add_argument(
        "--auto-heal-irpc",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Automatically restart Gemini.app in background if its iRPC transport wedges on code=14 (default: true).",
    )
    _add_common_scan_args(watch_parser)

    doctor_parser = subparsers.add_parser("doctor", help="Check the selected Accessibility backend and target app.")
    _add_target_args(doctor_parser)
    return parser

"""Command-line interface for gemini-auto-approve."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Sequence

from . import __version__
from .app_health import GeminiAppHealthMonitor, HealthCheckResult
from .approver import AXBackend, MacGeminiApprover
from .approver_state import ScanResult, WatchWarningThrottler
from .card_matcher import normalize_label_set
from .cli_config import (
    DEFAULT_CONFIG_PATH,
    _config_from_args,
    _parse_float,
    _parse_int,
    _resolve_backend,
    _resolve_config_path,
    _resolve_target,
    _str_tuple,
    _validate_strict_positive_finite,
    load_config_file,
)
from .cli_format import (
    _emit_line,
    _format_doctor_text,
    _format_scan_text,
    _timestamp,
)
from .cua_driver import APP_NAME, BUNDLE_ID, CuaDriverBackend
from .macos_ax import check_accessibility_status, native_macos_ax_available

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "MacGeminiApprover",
    "_add_common_scan_args",
    "_add_target_args",
    "_config_from_args",
    "_emit_line",
    "_format_doctor_text",
    "_format_scan_text",
    "_parse_float",
    "_parse_int",
    "_resolve_backend",
    "_resolve_config_path",
    "_resolve_target",
    "_str_tuple",
    "_timestamp",
    "_validate_strict_positive_finite",
    "build_parser",
    "check_accessibility_status",
    "load_config_file",
    "main",
    "native_macos_ax_available",
    "time",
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


def main(argv: Sequence[str] | None = None, *, backend: AXBackend | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config_path = _resolve_config_path(args)
    try:
        file_cfg = load_config_file(config_path) if config_path is not None else {}
    except (OSError, ValueError) as exc:
        parser.error(f"Failed to load config file {config_path}: {exc}")

    selected_backend = _resolve_backend(args, file_cfg)

    if selected_backend == "auto":
        selected_backend = "native" if native_macos_ax_available() else "cua-driver"

    target_app, target_bundle = _resolve_target(args, file_cfg)
    app_config = _config_from_args(args, file_cfg) if args.command in {"once", "watch"} else None

    driver = None
    if selected_backend == "cua-driver":
        app_name = app_config.app_name if app_config else target_app
        bundle_id = app_config.bundle_id if app_config else target_bundle
        if app_name != APP_NAME or bundle_id not in (None, BUNDLE_ID):
            parser.error(f"cua-driver only supports {APP_NAME}.app ({BUNDLE_ID})")
        if app_config is not None:
            extra_allowed = normalize_label_set(
                app_config.extra_always_allow
                + app_config.extra_conversation_allow
                + app_config.extra_allow
                + app_config.extra_allow_once
            )
            extra_deny = normalize_label_set(app_config.extra_deny + app_config.ignore_labels)
            driver = CuaDriverBackend(
                allow_all_buttons=app_config.approve_all_buttons,
                extra_allowed_labels=extra_allowed,
                extra_deny_labels=extra_deny,
            )
        else:
            driver = CuaDriverBackend()

    try:
        if args.command == "doctor":
            status = (
                driver.status() if driver else check_accessibility_status(app_name=target_app, bundle_id=target_bundle)
            )
            if target_app == APP_NAME and target_bundle in (None, BUNDLE_ID):
                wedged, reg_fail, total_fail, _log_path, reason = GeminiAppHealthMonitor().inspect_log()
                status["irpc_health"] = {
                    "wedged": wedged,
                    "reason": reason,
                    "register_failures": reg_fail,
                    "total_failures": total_fail,
                }
            if args.as_json:
                _emit_line(json.dumps(status, ensure_ascii=False, indent=2))
            else:
                _emit_line(_format_doctor_text(status))
                if "irpc_health" in status:
                    h = status["irpc_health"]
                    _emit_line(
                        f"Gemini.app iRPC health: {'WEDGED' if h['wedged'] else 'OK'} "
                        f"({h['reason']}, reg_fail={h['register_failures']}, code14={h['total_failures']})"
                    )
            return 0 if status["ready"] else 1

        assert app_config is not None
        approver = MacGeminiApprover(app_config, backend=driver or backend)

        if args.command == "once":
            result = approver.scan_and_approve_once(target_chat_id=args.chat_id, dry_run=app_config.dry_run)
            if args.as_json:
                _emit_line(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                _emit_line(_format_scan_text(result, dry_run=app_config.dry_run))
            return 0

        if args.command == "watch":
            raw_interval = args.interval if args.interval is not None else file_cfg.get("interval", 3.0)
            if isinstance(raw_interval, int | float) and not isinstance(raw_interval, bool):
                try:
                    _validate_strict_positive_finite(float(raw_interval), "interval")
                except ValueError as exc:
                    parser.error(str(exc))
            interval = _parse_float(raw_interval, 3.0, minimum=0.2)
            raw_max_backoff = args.max_backoff if args.max_backoff is not None else file_cfg.get("max_backoff", 15.0)
            if isinstance(raw_max_backoff, int | float) and not isinstance(raw_max_backoff, bool):
                try:
                    _validate_strict_positive_finite(float(raw_max_backoff), "max_backoff")
                except ValueError as exc:
                    parser.error(str(exc))
            max_backoff_seconds = _parse_float(raw_max_backoff, 15.0, minimum=0.2)
            if not args.as_json:
                _emit_line(
                    f"[{_timestamp()}] gemini-auto-approve v{__version__} watching {app_config.app_name} "
                    f"(backend={selected_backend}, interval={interval:.1f}s, "
                    f"prefer_persistent={app_config.prefer_persistent_allow}, "
                    f"approve_all={app_config.approve_all_buttons}, "
                    f"auto_heal_irpc={app_config.auto_heal_irpc})",
                    flush=True,
                )
            warning_throttler = WatchWarningThrottler(cooldown_seconds=300.0)
            health_monitor: GeminiAppHealthMonitor | None = None
            if (
                app_config.auto_heal_irpc
                and not app_config.dry_run
                and app_config.app_name == APP_NAME
                and app_config.bundle_id in (None, BUNDLE_ID)
            ):

                def _is_gemini_frontmost() -> bool:
                    listed = approver.backend.list_apps(APP_NAME, bundle_id=BUNDLE_ID)
                    apps = listed.get("apps") if isinstance(listed, dict) else None
                    if not isinstance(apps, list):
                        return False
                    return any(isinstance(a, dict) and a.get("active") is True for a in apps)

                health_monitor = GeminiAppHealthMonitor(is_frontmost_fn=_is_gemini_frontmost)
            last_heal_defer_log: dict[str, float] = {}

            def _maybe_run_health_check() -> None:
                if health_monitor is None:
                    return
                try:
                    hr: HealthCheckResult = health_monitor.maybe_heal()
                except Exception as exc:
                    msg = f"[{_timestamp()}] AUTO-HEAL WARNING: health check failed ({exc})"
                    print(msg, file=sys.stderr if args.as_json else sys.stdout, flush=True)
                    return
                if hr.status in {"restarted", "restart_failed"}:
                    if not args.as_json:
                        verb = "restarted" if hr.restarted else "failed to restart"
                        print(
                            f"[{_timestamp()}] AUTO-HEAL: {verb} Gemini.app after persistent iRPC error "
                            f"({hr.reason}, reg_fail={hr.register_failures}, total_code14={hr.total_failures})",
                            flush=True,
                        )
                elif hr.status in {"deferred_frontmost", "deferred_offline"} and not args.as_json:
                    now_m = time.monotonic()
                    if now_m - last_heal_defer_log.get(hr.status, -math.inf) >= 300.0:
                        last_heal_defer_log[hr.status] = now_m
                        print(
                            f"[{_timestamp()}] AUTO-HEAL: Gemini.app iRPC wedged ({hr.reason}), "
                            f"deferring restart ({hr.status})",
                            flush=True,
                        )

            def _emit(res: ScanResult) -> None:
                if args.as_json:
                    _emit_line(json.dumps(res.to_dict(), ensure_ascii=False), flush=True)
                    _maybe_run_health_check()
                    return
                if res.actions:
                    _emit_line(f"[{_timestamp()}] {_format_scan_text(res, dry_run=app_config.dry_run)}", flush=True)
                else:
                    to_emit = warning_throttler.due_reasons(res.skipped_reasons)
                    if to_emit:
                        _emit_line(
                            f"[{_timestamp()}] WARNING: scan skipped ({', '.join(to_emit)}) "
                            f"[backend={selected_backend}, windows={res.windows_scanned}]",
                            flush=True,
                        )
                _maybe_run_health_check()

            approver.watch(
                interval=interval,
                max_backoff_seconds=max_backoff_seconds,
                dry_run=app_config.dry_run,
                target_chat_id=args.chat_id,
                on_scan=_emit,
            )
            return 0

        parser.error(f"Unknown command: {args.command}")
        return 2
    finally:
        if driver is not None:
            driver.close()


if __name__ == "__main__":
    raise SystemExit(main())

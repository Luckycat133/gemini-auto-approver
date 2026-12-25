"""Command-line interface for gemini-auto-approver."""

from __future__ import annotations

import argparse
import json
import math
import os
import stat
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import __version__
from .app_health import GeminiAppHealthMonitor, HealthCheckResult
from .approver import AXBackend, MacGeminiApprover
from .approver_state import (
    DEFAULT_MAX_STATE_BYTES,
    ApproverConfig,
    ScanResult,
    SymlinkSecurityError,
    WatchWarningThrottler,
    _reject_ancestor_symlinks,
)
from .card_matcher import normalize_label_set
from .cua_driver import APP_NAME, BUNDLE_ID, CuaDriverBackend
from .macos_ax import check_accessibility_status, native_macos_ax_available

DEFAULT_CONFIG_PATH = Path.home() / ".config/gemini-auto-approver/config.json"


def _str_tuple(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item).strip() for item in raw if isinstance(item, str) and item.strip())


def _emit_line(text: str, *, flush: bool = False) -> None:
    try:
        print(text, flush=flush)
    except BrokenPipeError:
        pass


def _parse_float(raw: Any, default: float, *, minimum: float | None = None) -> float:
    if raw is None or isinstance(raw, bool):
        val = default
    else:
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = default
        if not math.isfinite(val):
            val = default
    if minimum is not None:
        val = max(minimum, val)
    return val


def _validate_strict_positive_finite(value: float, name: str) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite number greater than 0, got {value!r}")
    return value


def _parse_int(raw: Any, default: int, *, minimum: int | None = None) -> int:
    if raw is None or isinstance(raw, bool):
        val = default
    else:
        try:
            if isinstance(raw, float) and not math.isfinite(raw):
                val = default
            else:
                val = int(raw)
        except (TypeError, ValueError):
            val = default
    if minimum is not None:
        val = max(minimum, val)
    return val


def _timestamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _resolve_backend(args: argparse.Namespace, file_cfg: dict[str, Any] | None = None) -> str:
    cfg = file_cfg or {}
    if args.backend is not None:
        return str(args.backend)
    cfg_backend = cfg.get("backend")
    if cfg_backend in {"native", "cua-driver", "auto"}:
        return str(cfg_backend)
    return "native"


def _resolve_target(args: argparse.Namespace, file_cfg: dict[str, Any] | None = None) -> tuple[str, str | None]:
    cfg = file_cfg or {}
    if args.app is not None:
        app_name = str(args.app)
    else:
        raw_app = cfg.get("app_name")
        app_name = str(raw_app).strip() if isinstance(raw_app, str) and raw_app.strip() else APP_NAME
    if args.bundle_id is not None:
        bundle_id: str | None = args.bundle_id
    else:
        raw_bundle = cfg.get("bundle_id")
        bundle_id = str(raw_bundle).strip() if isinstance(raw_bundle, str) and raw_bundle.strip() else None
    return app_name, bundle_id


def load_config_file(path: Path | None, *, max_bytes: int = DEFAULT_MAX_STATE_BYTES) -> dict[str, Any]:
    """Load optional JSON configuration file with strict error reporting and symlink checks."""
    if path is None:
        return {}
    target = Path(path)
    _reject_ancestor_symlinks(target.parent)
    if target.is_symlink():
        raise SymlinkSecurityError(f"Refusing to load symlinked config file: {target}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Config path is not a regular file: {target}")
        if st.st_size > max_bytes:
            raise ValueError(f"Config file exceeds max size ({max_bytes} bytes): {target}")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            data = json.load(handle)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        raise
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in config file: {target}")
    return data


def _resolve_config_path(args: argparse.Namespace) -> Path | None:
    if getattr(args, "no_config", False):
        return None
    explicit = getattr(args, "config", None)
    if explicit:
        return Path(explicit).expanduser()
    env_path = os.getenv("GEMINI_AUTO_APPROVER_CONFIG", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    return None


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
        "--auto-heal-irpc",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Automatically restart Gemini.app in background if its iRPC transport wedges on code=14 (default: true).",
    )
    _add_common_scan_args(watch_parser)

    doctor_parser = subparsers.add_parser("doctor", help="Check the selected Accessibility backend and target app.")
    _add_target_args(doctor_parser)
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


def _config_from_args(args: argparse.Namespace, file_cfg: dict[str, Any] | None = None) -> ApproverConfig:
    cfg = file_cfg or {}

    def _bool(cli_val: bool | None, key: str, default: bool) -> bool:
        if cli_val is not None:
            return bool(cli_val)
        if key in cfg:
            return bool(cfg[key])
        return default

    app_name, bundle_id = _resolve_target(args, cfg)
    config = ApproverConfig(
        app_name=app_name,
        bundle_id=bundle_id,
        dry_run=bool(args.dry_run or cfg.get("dry_run", False)),
        restore_tab=_bool(getattr(args, "restore_tab", None), "restore_tab", False),
        allow_delete_group=_bool(getattr(args, "allow_delete_group", None), "allow_delete_group", False),
        require_local_context=bool(args.require_local_context or cfg.get("require_local_context", False)),
        verify_dismissal=(
            False
            if args.no_verify
            else _bool(getattr(args, "verify_dismissal", None), "verify_dismissal", True)
        ),
        switch_delay_seconds=_parse_float(cfg.get("switch_delay_seconds"), 0.8, minimum=0.0),
        verify_delay_seconds=_parse_float(cfg.get("verify_delay_seconds"), 0.8, minimum=0.0),
        timeout_ms=_parse_int(cfg.get("timeout_ms"), 20000, minimum=1),
        max_elements=_parse_int(cfg.get("max_elements"), 2000, minimum=1),
        max_sidebar_candidates=_parse_int(cfg.get("max_sidebar_candidates"), 3, minimum=0),
        prefer_persistent_allow=_bool(getattr(args, "prefer_persistent_allow", None), "prefer_persistent_allow", False),
        approve_all_buttons=_bool(getattr(args, "approve_all_buttons", None), "approve_all_buttons", False),
        skip_questions=_bool(getattr(args, "skip_questions", None), "skip_questions", True),
        auto_heal_irpc=_bool(getattr(args, "auto_heal_irpc", None), "auto_heal_irpc", True),
        extra_always_allow=_str_tuple(cfg.get("extra_always_allow")),
        extra_conversation_allow=_str_tuple(cfg.get("extra_conversation_allow")),
        extra_allow=_str_tuple(cfg.get("extra_allow")),
        extra_allow_once=_str_tuple(cfg.get("extra_allow_once")),
        extra_deny=_str_tuple(cfg.get("extra_deny")),
        ignore_labels=_str_tuple(cfg.get("ignore_labels")),
    )
    if args.prefer_conversation_allow is not None:
        config = replace(config, prefer_conversation_allow=args.prefer_conversation_allow)
    elif "prefer_conversation_allow" in cfg:
        config = replace(config, prefer_conversation_allow=bool(cfg["prefer_conversation_allow"]))
    return config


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
                driver.status()
                if driver
                else check_accessibility_status(app_name=target_app, bundle_id=target_bundle)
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

"""Watch-mode execution, throttled warning emission, and iRPC auto-heal runner."""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
from typing import Any

from . import __version__
from .app_health import GeminiAppHealthMonitor, HealthCheckResult
from .approver_state import APP_NAME, BUNDLE_ID, ApproverConfig, ScanResult, WatchWarningThrottler
from .cli_config import _parse_float
from .cli_contract import (
    ErrorKind,
    enrich_json_payload,
    infer_scan_error_kind,
    validate_positive_finite_option,
)
from .cli_format import _emit_line, _format_scan_text, _timestamp

__all__ = ["_configure_watch_logging", "_run_watch_command"]

_WATCH_LOG_FORMAT = "[%(asctime)s] %(levelname)s %(name)s: %(message)s"
_WATCH_LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"


class _LiveStderrHandler(logging.StreamHandler[Any]):
    """StreamHandler that always targets current sys.stderr cleanly."""

    _gemini_watch_handler = True

    def __init__(self) -> None:
        super().__init__(stream=None)

    def emit(self, record: logging.LogRecord) -> None:
        self.stream = sys.stderr
        super().emit(record)


def _configure_watch_logging() -> logging.Logger:
    """Attach a timestamped stderr handler on the package logger once for watch mode."""
    pkg_logger = logging.getLogger("gemini_auto_approver")
    if pkg_logger.level == logging.NOTSET or pkg_logger.level > logging.WARNING:
        pkg_logger.setLevel(logging.WARNING)
    if not any(getattr(h, "_gemini_watch_handler", False) for h in pkg_logger.handlers):
        handler = _LiveStderrHandler()
        handler.setFormatter(logging.Formatter(_WATCH_LOG_FORMAT, datefmt=_WATCH_LOG_DATEFMT))
        pkg_logger.addHandler(handler)
    return pkg_logger


def _parse_watch_timing(
    args: argparse.Namespace,
    file_cfg: dict[str, Any],
) -> tuple[float, float]:
    raw_interval = args.interval if args.interval is not None else file_cfg.get("interval", 3.0)
    if isinstance(raw_interval, int | float) and not isinstance(raw_interval, bool):
        err_kind = ErrorKind.MISUSE if args.interval is not None else ErrorKind.CONFIG_INVALID
        validate_positive_finite_option(float(raw_interval), "interval", error_kind=err_kind)
    interval = _parse_float(raw_interval, 3.0, minimum=0.2)

    raw_max_backoff = args.max_backoff if args.max_backoff is not None else file_cfg.get("max_backoff", 15.0)
    if isinstance(raw_max_backoff, int | float) and not isinstance(raw_max_backoff, bool):
        err_kind = ErrorKind.MISUSE if args.max_backoff is not None else ErrorKind.CONFIG_INVALID
        validate_positive_finite_option(float(raw_max_backoff), "max_backoff", error_kind=err_kind)
    max_backoff_seconds = _parse_float(raw_max_backoff, 15.0, minimum=0.2)
    return interval, max_backoff_seconds


def _build_health_monitor(app_config: ApproverConfig, approver: Any) -> GeminiAppHealthMonitor | None:
    if not (
        app_config.auto_heal_irpc
        and not app_config.dry_run
        and app_config.app_name == APP_NAME
        and app_config.bundle_id in (None, BUNDLE_ID)
    ):
        return None

    def _is_gemini_frontmost() -> bool:
        listed = approver.backend.list_apps(APP_NAME, bundle_id=BUNDLE_ID)
        apps = listed.get("apps") if isinstance(listed, dict) else None
        if not isinstance(apps, list):
            return False
        return any(isinstance(a, dict) and a.get("active") is True for a in apps)

    return GeminiAppHealthMonitor(is_frontmost_fn=_is_gemini_frontmost)


def _run_watch_command(
    *,
    args: argparse.Namespace,
    file_cfg: dict[str, Any],
    app_config: ApproverConfig,
    approver: Any,
    selected_backend: str,
    parser: argparse.ArgumentParser,
    before_click: Any = None,
) -> int:
    _configure_watch_logging()
    interval, max_backoff_seconds = _parse_watch_timing(args, file_cfg)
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
    health_monitor = _build_health_monitor(app_config, approver)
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
            verb = "restarted" if hr.restarted else "failed to restart"
            msg = (
                f"[{_timestamp()}] AUTO-HEAL: {verb} Gemini.app after persistent iRPC error "
                f"({hr.reason}, reg_fail={hr.register_failures}, total_code14={hr.total_failures})"
            )
            print(msg, file=sys.stderr if args.as_json else sys.stdout, flush=True)
        elif hr.status in {"deferred_frontmost", "deferred_offline"}:
            now_m = time.monotonic()
            if now_m - last_heal_defer_log.get(hr.status, -math.inf) >= 300.0:
                last_heal_defer_log[hr.status] = now_m
                msg = (
                    f"[{_timestamp()}] AUTO-HEAL: Gemini.app iRPC wedged ({hr.reason}), deferring restart ({hr.status})"
                )
                print(msg, file=sys.stderr if args.as_json else sys.stdout, flush=True)

    def _emit(res: ScanResult) -> None:
        if args.as_json:
            payload = enrich_json_payload(res.to_dict(), error_kind=infer_scan_error_kind(res))
            _emit_line(json.dumps(payload, ensure_ascii=False), flush=True)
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
        active_interval=min(interval, 0.35),
        dry_run=app_config.dry_run,
        target_chat_id=args.chat_id,
        on_scan=_emit,
        before_click=before_click,
    )
    return 0

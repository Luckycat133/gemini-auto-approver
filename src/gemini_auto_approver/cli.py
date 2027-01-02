"""Command-line interface for gemini-auto-approve."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Sequence

from .app_health import GeminiAppHealthMonitor
from .approver import ApproverConfig, AXBackend, MacGeminiApprover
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
from .cli_contract import (
    ERROR_KINDS,
    JSON_SCHEMA_VERSION,
    CliContractError,
    ErrorKind,
    enrich_json_payload,
    format_error_envelope,
    infer_doctor_error_kind,
    infer_scan_error_kind,
    prompt_interactive_approval,
    require_interactive_tty,
    validate_non_empty_option,
)
from .cli_format import (
    _emit_line,
    _format_doctor_text,
    _format_scan_text,
    _timestamp,
)
from .cli_parser import _add_common_scan_args, _add_target_args, build_parser
from .cli_watch import _configure_watch_logging, _run_watch_command
from .cua_driver import APP_NAME, BUNDLE_ID, CuaDriverBackend
from .macos_ax import check_accessibility_status, native_macos_ax_available

__all__ = [
    "DEFAULT_CONFIG_PATH",
    "ERROR_KINDS",
    "JSON_SCHEMA_VERSION",
    "CliContractError",
    "ErrorKind",
    "MacGeminiApprover",
    "_add_common_scan_args",
    "_add_target_args",
    "_config_from_args",
    "_configure_watch_logging",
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

_COMMAND_ALIASES = {
    "scan": "once",
    "approve": "once",
    "status": "doctor",
}


def _fail_cli(
    parser: argparse.ArgumentParser,
    message: str,
    *,
    error_kind: ErrorKind | str,
    as_json: bool,
    exit_code: int = 2,
) -> None:
    if as_json:
        _emit_line(json.dumps(format_error_envelope(message, error_kind=error_kind), ensure_ascii=False), flush=True)
        raise SystemExit(exit_code)
    parser.error(message)


def _validate_cli_options(args: argparse.Namespace) -> None:
    args.config = validate_non_empty_option(getattr(args, "config", None), "--config")
    args.app = validate_non_empty_option(getattr(args, "app", None), "--app")
    args.bundle_id = validate_non_empty_option(getattr(args, "bundle_id", None), "--bundle-id")
    if hasattr(args, "chat_id"):
        args.chat_id = validate_non_empty_option(getattr(args, "chat_id", None), "--chat-id")


def _build_cua_driver(
    *,
    app_name: str,
    bundle_id: str | None,
    app_config: ApproverConfig | None,
) -> CuaDriverBackend:
    if app_name != APP_NAME or bundle_id not in (None, BUNDLE_ID):
        raise CliContractError(
            f"cua-driver only supports {APP_NAME}.app ({BUNDLE_ID})",
            error_kind=ErrorKind.MISUSE,
            exit_code=2,
        )
    if app_config is not None:
        extra_allowed = normalize_label_set(
            app_config.extra_always_allow
            + app_config.extra_conversation_allow
            + app_config.extra_allow
            + app_config.extra_allow_once
        )
        extra_deny = normalize_label_set(app_config.extra_deny + app_config.ignore_labels)
        return CuaDriverBackend(
            allow_all_buttons=app_config.approve_all_buttons,
            extra_allowed_labels=extra_allowed,
            extra_deny_labels=extra_deny,
        )
    return CuaDriverBackend()


def main(argv: Sequence[str] | None = None, *, backend: AXBackend | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "as_json", False))
    command = _COMMAND_ALIASES.get(args.command, args.command)

    try:
        _validate_cli_options(args)
        if getattr(args, "interactive", False):
            require_interactive_tty(as_json=as_json)

        config_path = _resolve_config_path(args)
        try:
            file_cfg = load_config_file(config_path) if config_path is not None else {}
        except (OSError, ValueError) as exc:
            raise CliContractError(
                f"Failed to load config file {config_path}: {exc}",
                error_kind=ErrorKind.CONFIG_INVALID,
                exit_code=2,
            ) from exc

        selected_backend = _resolve_backend(args, file_cfg)
        if selected_backend == "auto":
            selected_backend = "native" if native_macos_ax_available() else "cua-driver"

        target_app, target_bundle = _resolve_target(args, file_cfg)
        app_config = _config_from_args(args, file_cfg) if command in {"once", "watch"} else None

        driver = None
        if selected_backend == "cua-driver":
            driver = _build_cua_driver(
                app_name=app_config.app_name if app_config else target_app,
                bundle_id=app_config.bundle_id if app_config else target_bundle,
                app_config=app_config,
            )

        try:
            if command == "doctor":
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
                if as_json:
                    payload = enrich_json_payload(status, error_kind=infer_doctor_error_kind(status))
                    _emit_line(json.dumps(payload, ensure_ascii=False, indent=2))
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

            if command == "once":
                before_click = prompt_interactive_approval if getattr(args, "interactive", False) else None
                result = approver.scan_and_approve_once(
                    target_chat_id=args.chat_id,
                    dry_run=app_config.dry_run,
                    before_click=before_click,
                )
                if as_json:
                    payload = enrich_json_payload(result.to_dict(), error_kind=infer_scan_error_kind(result))
                    _emit_line(json.dumps(payload, ensure_ascii=False, indent=2))
                else:
                    _emit_line(_format_scan_text(result, dry_run=app_config.dry_run))
                return 0

            if command == "watch":
                before_click = prompt_interactive_approval if getattr(args, "interactive", False) else None
                return _run_watch_command(
                    args=args,
                    file_cfg=file_cfg,
                    app_config=app_config,
                    approver=approver,
                    selected_backend=selected_backend,
                    parser=parser,
                    before_click=before_click,
                )

            raise CliContractError(f"Unknown command: {args.command}", error_kind=ErrorKind.MISUSE, exit_code=2)
        finally:
            if driver is not None:
                driver.close()
    except CliContractError as exc:
        _fail_cli(parser, exc.message, error_kind=exc.error_kind, as_json=as_json, exit_code=exc.exit_code)
        return exc.exit_code
    except KeyboardInterrupt:
        if as_json:
            _emit_line(
                json.dumps(
                    format_error_envelope("Interrupted by user", error_kind=ErrorKind.INTERRUPTED),
                    ensure_ascii=False,
                ),
                flush=True,
            )
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

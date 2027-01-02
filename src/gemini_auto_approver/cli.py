"""Command-line interface for gemini-auto-approve."""

from __future__ import annotations

import importlib
import sys
import time
from typing import TYPE_CHECKING

from . import __version__

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence
    from typing import Any

    from .approver import AXBackend, MacGeminiApprover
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
    from .cli_contract import ERROR_KINDS, JSON_SCHEMA_VERSION, CliContractError, ErrorKind
    from .cli_format import _emit_line, _format_doctor_text, _format_scan_text, _timestamp
    from .cli_parser import _add_common_scan_args, _add_target_args, build_parser
    from .cli_watch import _configure_watch_logging
    from .macos_ax import check_accessibility_status, native_macos_ax_available

_FAST_JSON_SCHEMA_VERSION = 1

_LAZY_ATTRS: dict[str, tuple[str, str]] = {
    "MacGeminiApprover": (".approver", "MacGeminiApprover"),
    "DEFAULT_CONFIG_PATH": (".cli_config", "DEFAULT_CONFIG_PATH"),
    "_config_from_args": (".cli_config", "_config_from_args"),
    "_parse_float": (".cli_config", "_parse_float"),
    "_parse_int": (".cli_config", "_parse_int"),
    "_resolve_backend": (".cli_config", "_resolve_backend"),
    "_resolve_config_path": (".cli_config", "_resolve_config_path"),
    "_resolve_target": (".cli_config", "_resolve_target"),
    "_str_tuple": (".cli_config", "_str_tuple"),
    "_validate_strict_positive_finite": (".cli_config", "_validate_strict_positive_finite"),
    "load_config_file": (".cli_config", "load_config_file"),
    "ERROR_KINDS": (".cli_contract", "ERROR_KINDS"),
    "JSON_SCHEMA_VERSION": (".cli_contract", "JSON_SCHEMA_VERSION"),
    "CliContractError": (".cli_contract", "CliContractError"),
    "ErrorKind": (".cli_contract", "ErrorKind"),
    "_emit_line": (".cli_format", "_emit_line"),
    "_format_doctor_text": (".cli_format", "_format_doctor_text"),
    "_format_scan_text": (".cli_format", "_format_scan_text"),
    "_timestamp": (".cli_format", "_timestamp"),
    "_add_common_scan_args": (".cli_parser", "_add_common_scan_args"),
    "_add_target_args": (".cli_parser", "_add_target_args"),
    "build_parser": (".cli_parser", "build_parser"),
    "_configure_watch_logging": (".cli_watch", "_configure_watch_logging"),
    "check_accessibility_status": (".macos_ax", "check_accessibility_status"),
    "native_macos_ax_available": (".macos_ax", "native_macos_ax_available"),
}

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


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(importlib.import_module(mod_name, __package__), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def _fail_cli(
    parser: argparse.ArgumentParser,
    message: str,
    *,
    error_kind: ErrorKind | str,
    as_json: bool,
    exit_code: int = 2,
) -> None:
    if as_json:
        import json

        from .cli_contract import format_error_envelope

        _resolve("_emit_line")(
            json.dumps(format_error_envelope(message, error_kind=error_kind), ensure_ascii=False),
            flush=True,
        )
        raise SystemExit(exit_code)
    parser.error(message)


def _validate_cli_options(args: argparse.Namespace) -> None:
    from .cli_contract import validate_non_empty_option

    args.config = validate_non_empty_option(getattr(args, "config", None), "--config")
    args.app = validate_non_empty_option(getattr(args, "app", None), "--app")
    args.bundle_id = validate_non_empty_option(getattr(args, "bundle_id", None), "--bundle-id")
    if hasattr(args, "chat_id"):
        args.chat_id = validate_non_empty_option(getattr(args, "chat_id", None), "--chat-id")


def main(argv: Sequence[str] | None = None, *, backend: AXBackend | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv == ["--version"]:
        print(f"gemini-auto-approve {__version__}")
        raise SystemExit(0)
    if raw_argv == ["--json-schema-version"]:
        print(_FAST_JSON_SCHEMA_VERSION)
        raise SystemExit(0)

    from .cli_contract import (
        CliContractError,
        ErrorKind,
        enrich_json_payload,
        format_error_envelope,
        infer_doctor_error_kind,
        infer_scan_error_kind,
        prompt_interactive_approval,
        require_interactive_tty,
    )

    parser = _resolve("build_parser")()
    args = parser.parse_args(raw_argv)
    as_json = bool(getattr(args, "as_json", False))
    command = _COMMAND_ALIASES.get(args.command, args.command)

    try:
        _validate_cli_options(args)
        if getattr(args, "interactive", False):
            require_interactive_tty(as_json=as_json)

        config_path = _resolve("_resolve_config_path")(args)
        try:
            file_cfg = _resolve("load_config_file")(config_path) if config_path is not None else {}
        except (OSError, ValueError) as exc:
            raise CliContractError(
                f"Failed to load config file {config_path}: {exc}",
                error_kind=ErrorKind.CONFIG_INVALID,
                exit_code=2,
            ) from exc

        selected_backend = _resolve("_resolve_backend")(args, file_cfg)
        target_app, target_bundle = _resolve("_resolve_target")(args, file_cfg)
        app_config = _resolve("_config_from_args")(args, file_cfg) if command in {"once", "watch"} else None

        if command == "doctor":
            import json

            from .app_health import GeminiAppHealthMonitor
            from .approver_state import APP_NAME, BUNDLE_ID

            status = _resolve("check_accessibility_status")(app_name=target_app, bundle_id=target_bundle)
            if target_app == APP_NAME and target_bundle in (None, BUNDLE_ID):
                wedged, reg_fail, total_fail, _log_path, reason = GeminiAppHealthMonitor().inspect_log()
                status["irpc_health"] = {
                    "wedged": wedged,
                    "reason": reason,
                    "register_failures": reg_fail,
                    "total_failures": total_fail,
                }
            emit = _resolve("_emit_line")
            if as_json:
                payload = enrich_json_payload(status, error_kind=infer_doctor_error_kind(status))
                emit(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                emit(_resolve("_format_doctor_text")(status))
                if "irpc_health" in status:
                    h = status["irpc_health"]
                    emit(
                        f"Gemini.app iRPC health: {'WEDGED' if h['wedged'] else 'OK'} "
                        f"({h['reason']}, reg_fail={h['register_failures']}, code14={h['total_failures']})"
                    )
            return 0 if status["ready"] else 1

        assert app_config is not None
        approver_cls = _resolve("MacGeminiApprover")
        approver = approver_cls(app_config, backend=backend)

        if command == "once":
            import json

            before_click = prompt_interactive_approval if getattr(args, "interactive", False) else None
            result = approver.scan_and_approve_once(
                target_chat_id=args.chat_id,
                dry_run=app_config.dry_run,
                before_click=before_click,
            )
            emit = _resolve("_emit_line")
            if as_json:
                payload = enrich_json_payload(result.to_dict(), error_kind=infer_scan_error_kind(result))
                emit(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                emit(_resolve("_format_scan_text")(result, dry_run=app_config.dry_run))
            return 0

        if command == "watch":
            from .cli_watch import _run_watch_command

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
    except CliContractError as exc:
        _fail_cli(parser, exc.message, error_kind=exc.error_kind, as_json=as_json, exit_code=exc.exit_code)
        return exc.exit_code
    except KeyboardInterrupt:
        if as_json:
            import json

            _resolve("_emit_line")(
                json.dumps(
                    format_error_envelope("Interrupted by user", error_kind=ErrorKind.INTERRUPTED),
                    ensure_ascii=False,
                ),
                flush=True,
            )
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

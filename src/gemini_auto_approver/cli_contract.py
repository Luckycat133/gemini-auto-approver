"""Machine-readable CLI contract: schema version, closed ERROR_KINDS, and strict guards."""

from __future__ import annotations

import math
import sys
from enum import StrEnum
from typing import Any

from .approver_state import ApprovalAction, ScanResult

JSON_SCHEMA_VERSION = 1


class ErrorKind(StrEnum):
    """Closed machine-readable error classification taxonomy for CLI envelopes."""

    MISUSE = "misuse"
    CONFIG_INVALID = "config_invalid"
    PERMISSION_DENIED = "permission_denied"
    AX_UNAVAILABLE = "ax_unavailable"
    NETWORK = "network"
    UPSTREAM_CHANGED = "upstream_changed"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


ERROR_KINDS: frozenset[str] = frozenset(kind.value for kind in ErrorKind)


class CliContractError(Exception):
    """Structured CLI error mapped to a closed ErrorKind and deterministic exit code."""

    def __init__(
        self,
        message: str,
        *,
        error_kind: ErrorKind | str = ErrorKind.MISUSE,
        exit_code: int = 2,
    ) -> None:
        super().__init__(message)
        self.message = message
        validated = validate_error_kind(error_kind)
        assert validated is not None
        self.error_kind = validated
        self.exit_code = int(exit_code)


def validate_error_kind(kind: str | ErrorKind | None) -> str | None:
    """Validate that an error kind belongs to the closed ERROR_KINDS set."""
    if kind is None:
        return None
    value = kind.value if isinstance(kind, ErrorKind) else str(kind)
    if value not in ERROR_KINDS:
        raise ValueError(f"Unknown error_kind {value!r}; expected one of {sorted(ERROR_KINDS)}")
    return value


def enrich_json_payload(
    payload: dict[str, Any],
    *,
    error_kind: str | ErrorKind | None = None,
) -> dict[str, Any]:
    """Attach canonical schema_version and validated error_kind to a JSON payload."""
    validated = validate_error_kind(error_kind)
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "error_kind": validated,
        **payload,
    }


def format_error_envelope(
    message: str,
    *,
    error_kind: str | ErrorKind,
) -> dict[str, Any]:
    """Build a machine-readable JSON error envelope."""
    validated = validate_error_kind(error_kind)
    if validated is None:
        raise ValueError("error_kind is required for error envelopes")
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "ok": False,
        "error": message,
        "error_kind": validated,
    }


def infer_doctor_error_kind(status: dict[str, Any]) -> str | None:
    """Derive canonical error_kind from doctor status dict."""
    if status.get("ready"):
        return None
    if status.get("backend") == "cua-driver":
        return ErrorKind.AX_UNAVAILABLE.value
    if status.get("macos") is False:
        return ErrorKind.AX_UNAVAILABLE.value
    if status.get("accessibility_trusted") is False:
        return ErrorKind.PERMISSION_DENIED.value
    return ErrorKind.AX_UNAVAILABLE.value


def infer_scan_error_kind(result: ScanResult) -> str | None:
    """Derive canonical error_kind from a ScanResult."""
    if result.actions:
        if all(a.error is not None and not a.clicked for a in result.actions):
            return ErrorKind.AX_UNAVAILABLE.value
        return None
    reasons = set(result.skipped_reasons)
    if "enterprise_denied_eecc" in reasons:
        return ErrorKind.PERMISSION_DENIED.value
    if "ax_unavailable_or_no_windows" in reasons or "window_state_unavailable" in reasons:
        return ErrorKind.AX_UNAVAILABLE.value
    if "tree_truncated" in reasons:
        return ErrorKind.UPSTREAM_CHANGED.value
    return None


def validate_non_empty_option(value: str | None, name: str) -> str | None:
    """Reject empty or whitespace-only string/path CLI options."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise CliContractError(f"{name} must not be empty", error_kind=ErrorKind.MISUSE, exit_code=2)
    return value.strip()


def validate_positive_finite_option(value: float, name: str, *, error_kind: ErrorKind = ErrorKind.MISUSE) -> float:
    """Reject NaN, Inf, zero, or negative numeric options."""
    if not math.isfinite(value) or value <= 0:
        raise CliContractError(
            f"{name} must be a finite number greater than 0, got {value!r}",
            error_kind=error_kind,
            exit_code=2,
        )
    return value


def require_interactive_tty(*, stream: Any | None = None, as_json: bool = False) -> None:
    """Fail fast with exit 2 (misuse) when an interactive-only flow lacks a TTY or uses --json."""
    if as_json:
        raise CliContractError(
            "--interactive cannot be combined with --json",
            error_kind=ErrorKind.MISUSE,
            exit_code=2,
        )
    target_stream = sys.stdin if stream is None else stream
    is_tty = bool(getattr(target_stream, "isatty", lambda: False)())
    if not is_tty:
        raise CliContractError(
            "Interactive mode requires a TTY on stdin (non-interactive stdin detected)",
            error_kind=ErrorKind.MISUSE,
            exit_code=2,
        )


def prompt_interactive_approval(action: ApprovalAction) -> bool:
    """Prompt on stderr/stdin for explicit confirmation before clicking an approval card."""
    sys.stderr.write(f"Approve button {action.button_label!r} ({action.element_token})? [y/N]: ")
    sys.stderr.flush()
    try:
        answer = input().strip().casefold()
    except EOFError:
        return False
    return answer in {"y", "yes"}


__all__ = [
    "ERROR_KINDS",
    "JSON_SCHEMA_VERSION",
    "CliContractError",
    "ErrorKind",
    "enrich_json_payload",
    "format_error_envelope",
    "infer_doctor_error_kind",
    "infer_scan_error_kind",
    "prompt_interactive_approval",
    "require_interactive_tty",
    "validate_error_kind",
    "validate_non_empty_option",
    "validate_positive_finite_option",
]

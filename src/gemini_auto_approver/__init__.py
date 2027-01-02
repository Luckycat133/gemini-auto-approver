"""Zero-dependency macOS Accessibility auto-approver for Gemini.app."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

    from .app_health import GeminiAppHealthMonitor, HealthCheckResult
    from .approver import (
        ApprovalAction,
        ApproverConfig,
        AXBackend,
        MacGeminiApprover,
        NativeAXBackend,
        ScanResult,
        current_conversation_id,
        extract_window_conversation_title,
        find_approval_button,
        find_local_approval_button,
        parse_ax_buttons,
        parse_sidebar_conversations,
        prefer_conversation_allow_enabled,
        sidebar_title_matches,
    )
    from .macos_ax import (
        NativeAXRuntime,
        check_accessibility_status,
        native_macos_ax_available,
        run_native_ax_tool,
    )

__version__ = "0.1.17"

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "GeminiAppHealthMonitor": (".app_health", "GeminiAppHealthMonitor"),
    "HealthCheckResult": (".app_health", "HealthCheckResult"),
    "AXBackend": (".approver", "AXBackend"),
    "ApprovalAction": (".approver", "ApprovalAction"),
    "ApproverConfig": (".approver", "ApproverConfig"),
    "MacGeminiApprover": (".approver", "MacGeminiApprover"),
    "NativeAXBackend": (".approver", "NativeAXBackend"),
    "ScanResult": (".approver", "ScanResult"),
    "current_conversation_id": (".approver", "current_conversation_id"),
    "extract_window_conversation_title": (".approver", "extract_window_conversation_title"),
    "find_approval_button": (".approver", "find_approval_button"),
    "find_local_approval_button": (".approver", "find_local_approval_button"),
    "parse_ax_buttons": (".approver", "parse_ax_buttons"),
    "parse_sidebar_conversations": (".approver", "parse_sidebar_conversations"),
    "prefer_conversation_allow_enabled": (".approver", "prefer_conversation_allow_enabled"),
    "sidebar_title_matches": (".approver", "sidebar_title_matches"),
    "NativeAXRuntime": (".macos_ax", "NativeAXRuntime"),
    "check_accessibility_status": (".macos_ax", "check_accessibility_status"),
    "native_macos_ax_available": (".macos_ax", "native_macos_ax_available"),
    "run_native_ax_tool": (".macos_ax", "run_native_ax_tool"),
}

__all__ = [
    "__version__",
    "AXBackend",
    "ApprovalAction",
    "ApproverConfig",
    "GeminiAppHealthMonitor",
    "HealthCheckResult",
    "MacGeminiApprover",
    "NativeAXBackend",
    "NativeAXRuntime",
    "ScanResult",
    "check_accessibility_status",
    "current_conversation_id",
    "extract_window_conversation_title",
    "find_approval_button",
    "find_local_approval_button",
    "native_macos_ax_available",
    "parse_ax_buttons",
    "parse_sidebar_conversations",
    "prefer_conversation_allow_enabled",
    "run_native_ax_tool",
    "sidebar_title_matches",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(importlib.import_module(mod_name, __name__), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))

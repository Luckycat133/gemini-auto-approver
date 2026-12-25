"""Zero-dependency macOS Accessibility auto-approver for Gemini.app."""

from __future__ import annotations

__version__ = "0.1.13"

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
    "run_native_ax_tool",
    "prefer_conversation_allow_enabled",
    "sidebar_title_matches",
]

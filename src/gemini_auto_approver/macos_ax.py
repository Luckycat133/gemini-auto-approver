"""Native zero-dependency macOS Accessibility (AXUIElement) backend.

Uses only Python stdlib ``ctypes`` against system ``CoreFoundation`` and
``ApplicationServices`` frameworks to inspect and press confirmation buttons
in macOS ``Gemini.app`` without external binaries.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from typing import Any

from .ax_ffi import (
    _DEFAULT_MAX_ELEMENTS,
    _DEFAULT_TIMEOUT_MS,
    _K_AX_VALUE_CGSIZE_TYPE,
    _K_CF_STRING_ENCODING_UTF8,
    _LINE_BREAK_RE,
    _LSAPPINFO_PID_RE,
    _MAX_AX_DEPTH,
    _MAX_CONVERSATION_TAIL_CHILDREN,
    _MAX_OUTLINE_FALLBACK_ROWS,
    _MAX_SNAPSHOTS,
    _QUESTION_WIDGET_ROLES,
    _SKIP_DESCEND_ROLES,
    AXFFIBindings,
    _CGSize,
    _LegacyFFIProxy,
    _sanitize_single_line,
)
from .macos_ax_runtime import NativeAXRuntime

logger = logging.getLogger(__name__)

_RUNTIME_LOCK = threading.Lock()
_RUNTIME_INSTANCE: NativeAXRuntime | None = None
_RUNTIME_UNAVAILABLE = False


def _get_runtime() -> NativeAXRuntime | None:
    global _RUNTIME_INSTANCE, _RUNTIME_UNAVAILABLE
    if sys.platform != "darwin" or _RUNTIME_UNAVAILABLE:
        return None
    with _RUNTIME_LOCK:
        if _RUNTIME_INSTANCE is not None:
            return _RUNTIME_INSTANCE
        if _RUNTIME_UNAVAILABLE:
            return None
        try:
            runtime = NativeAXRuntime()
        except Exception as exc:
            logger.debug("Native macOS AX runtime unavailable: %s", exc)
            _RUNTIME_UNAVAILABLE = True
            return None
        _RUNTIME_INSTANCE = runtime
        return runtime


def native_macos_ax_available() -> bool:
    """Return True on macOS when Accessibility permission is granted for this process."""
    runtime = _get_runtime()
    return bool(runtime is not None and runtime.is_trusted())


def check_accessibility_status(
    app_name: str = "Gemini",
    bundle_id: str | None = None,
) -> dict[str, Any]:
    """Return diagnostic information about macOS Accessibility readiness."""
    is_darwin = sys.platform == "darwin"
    if not is_darwin:
        return {
            "platform": sys.platform,
            "macos": False,
            "runtime_loaded": False,
            "accessibility_trusted": False,
            "app_name": app_name,
            "bundle_id": bundle_id,
            "app_pids": [],
            "window_count": 0,
            "ready": False,
        }
    runtime = _get_runtime()
    runtime_loaded = runtime is not None
    trusted = bool(runtime is not None and runtime.is_trusted())
    pids = runtime._find_app_pids(app_name, bundle_id=bundle_id) if runtime is not None else []
    windows = runtime.list_windows(app_name, bundle_id=bundle_id).get("windows", []) if trusted and runtime else []
    return {
        "platform": sys.platform,
        "macos": True,
        "runtime_loaded": runtime_loaded,
        "accessibility_trusted": trusted,
        "app_name": app_name,
        "bundle_id": bundle_id,
        "app_pids": pids,
        "window_count": len(windows),
        "ready": trusted,
    }


def run_native_ax_tool(tool: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Execute one macOS Accessibility query or action natively via ctypes."""
    runtime = _get_runtime()
    if runtime is None or not runtime.is_trusted():
        return None
    app_name = str(payload.get("app") or "Gemini")
    raw_bundle = payload.get("bundle_id")
    bundle_id = str(raw_bundle).strip() if isinstance(raw_bundle, str) and raw_bundle.strip() else None
    if tool == "list_windows":
        return runtime.list_windows(app_name, bundle_id=bundle_id)
    if tool == "list_apps":
        return runtime.list_apps(app_name, bundle_id=bundle_id)
    if tool == "get_window_state":
        pid = payload.get("pid")
        wid = payload.get("window_id")
        if not isinstance(pid, int) or not isinstance(wid, int):
            return None
        return runtime.get_window_state(
            pid=pid,
            window_id=wid,
            query=str(payload.get("query") or ""),
            max_elements=int(payload.get("max_elements") or _DEFAULT_MAX_ELEMENTS),
            timeout_ms=int(payload.get("timeout_ms") or _DEFAULT_TIMEOUT_MS),
        )
    if tool == "click":
        token = payload.get("element_token")
        if not isinstance(token, str) or not token:
            return {"error": "missing element_token"}
        return runtime.click(token)
    return None


__all__ = [
    "AXFFIBindings",
    "NativeAXRuntime",
    "_CGSize",
    "_DEFAULT_MAX_ELEMENTS",
    "_DEFAULT_TIMEOUT_MS",
    "_K_AX_VALUE_CGSIZE_TYPE",
    "_K_CF_STRING_ENCODING_UTF8",
    "_LINE_BREAK_RE",
    "_LSAPPINFO_PID_RE",
    "_LegacyFFIProxy",
    "_MAX_AX_DEPTH",
    "_MAX_CONVERSATION_TAIL_CHILDREN",
    "_MAX_OUTLINE_FALLBACK_ROWS",
    "_MAX_SNAPSHOTS",
    "_QUESTION_WIDGET_ROLES",
    "_SKIP_DESCEND_ROLES",
    "_get_runtime",
    "_sanitize_single_line",
    "check_accessibility_status",
    "native_macos_ax_available",
    "run_native_ax_tool",
    "subprocess",
]

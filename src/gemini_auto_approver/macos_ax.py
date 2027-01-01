"""Native zero-dependency macOS Accessibility (AXUIElement) backend.

Uses only Python stdlib ``ctypes`` against system ``CoreFoundation`` and
``ApplicationServices`` frameworks to inspect and press confirmation buttons
in macOS ``Gemini.app`` without external binaries.
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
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
    _sanitize_single_line,
)
from .ax_traversal import AXTreeTraverser

logger = logging.getLogger(__name__)


class _LegacyFFIProxy:
    """Adapter for tests that monkeypatch legacy FFI attributes directly on NativeAXRuntime."""

    def __init__(self, runtime: NativeAXRuntime) -> None:
        self._rt = runtime

    def _create_application(self, pid: int) -> int:
        return int(self._rt._asvc.AXUIElementCreateApplication(pid) or 0)

    def _retain(self, ref: int | None) -> int | None:
        return self._rt._retain(ref)

    def _release(self, ref: int | None) -> None:
        self._rt._release(ref)

    def _is_cf_array(self, ref: int | None) -> bool:
        arr_tid = getattr(self._rt, "_cf_arr_tid", 1)
        return bool(ref and self._rt._cf.CFGetTypeID(ctypes.c_void_p(ref)) == arr_tid)

    def _array_count(self, arr_ref: int) -> int:
        return int(self._rt._cf.CFArrayGetCount(ctypes.c_void_p(arr_ref)))

    def _array_item(self, arr_ref: int, idx: int) -> int:
        return int(self._rt._cf.CFArrayGetValueAtIndex(ctypes.c_void_p(arr_ref), idx) or 0)

    def _ax_attr(self, elem: int, attr: str) -> int | None:
        return self._rt._ax_attr(elem, attr)

    def _ax_str(self, elem: int, attr: str) -> str:
        return self._rt._ax_str(elem, attr)

    def _ax_bool(self, elem: int, attr: str) -> bool | None:
        return self._rt._ax_bool(elem, attr)

    def _ax_size(self, elem: int) -> tuple[float, float]:
        ax_size = getattr(self._rt, "_ax_size", None)
        return ax_size(elem) if callable(ax_size) else (0.0, 0.0)

    def _ax_supports_press(self, elem: int) -> bool:
        return bool(self._rt._ax_supports_press(elem))

    def _perform_press(self, elem: int) -> int:
        action_key = self._rt._cfstr("AXPress")
        try:
            return int(self._rt._asvc.AXUIElementPerformAction(ctypes.c_void_p(elem), ctypes.c_void_p(action_key)))
        finally:
            self._rt._release(action_key)


class NativeAXRuntime:
    """Thin AXUIElement runtime built on CoreFoundation + ApplicationServices FFI."""

    def __init__(self, ffi: AXFFIBindings | None = None) -> None:
        self._ffi_binding = ffi if ffi is not None else AXFFIBindings()
        self._lock = threading.Lock()
        self._snapshots: OrderedDict[str, dict[int, int]] = OrderedDict()

    @property
    def _ffi(self) -> Any:
        if "_ax_attr" in self.__dict__:
            return _LegacyFFIProxy(self)
        binding = self.__dict__.get("_ffi_binding")
        if binding is None:
            binding = AXFFIBindings()
            self.__dict__["_ffi_binding"] = binding
        return binding

    @_ffi.setter
    def _ffi(self, value: Any) -> None:
        self.__dict__["_ffi_binding"] = value

    def is_trusted(self) -> bool:
        return self._ffi.is_trusted()

    def _ax_child_static_text(self, elem: int) -> str:
        return AXTreeTraverser(self._ffi).child_static_text(elem)

    def _ax_card_group_label(self, elem: int) -> str:
        """Derive a concise card header from direct children of an unlabeled SwiftUI AXGroup."""
        return AXTreeTraverser(self._ffi).card_group_label(elem)

    def _find_pids_by_bundle_id(self, bundle_id: str) -> list[int]:
        try:
            proc = subprocess.run(
                ["/usr/bin/lsappinfo", "info", "-only", "pid", bundle_id],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=3.0,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode != 0:
            return []
        output = proc.stdout.decode("utf-8", errors="replace")
        pids: list[int] = []
        for match in _LSAPPINFO_PID_RE.finditer(output):
            pid = int(match.group(1))
            if pid > 0 and pid not in pids:
                pids.append(pid)
        return pids

    def _find_app_pids(self, app_name: str, bundle_id: str | None = None) -> list[int]:
        if bundle_id:
            return self._find_pids_by_bundle_id(bundle_id)
        try:
            proc = subprocess.run(
                ["/usr/bin/pgrep", "-x", app_name],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=3.0,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode != 0:
            return []
        pids = []
        for token in proc.stdout.decode("utf-8", errors="replace").split():
            try:
                pid = int(token)
            except ValueError:
                continue
            if pid not in pids:
                pids.append(pid)
        return pids

    def close(self) -> None:
        """Release all retained AX element references across cached snapshots."""
        with self._lock:
            snapshots = list(self._snapshots.values())
            self._snapshots.clear()
        for snap_map in snapshots:
            for ref in snap_map.values():
                self._ffi._release(ref)

    def _store_snapshot(self, elements: dict[int, int]) -> str:
        snap_id = f"ax-{uuid.uuid4().hex[:12]}"
        evicted: list[dict[int, int]] = []
        with self._lock:
            self._snapshots[snap_id] = elements
            while len(self._snapshots) > _MAX_SNAPSHOTS:
                _, old_map = self._snapshots.popitem(last=False)
                evicted.append(old_map)
        for old_map in evicted:
            for ref in old_map.values():
                self._ffi._release(ref)
        return snap_id

    def _copy_windows_attr(self, app_ref: int) -> int | None:
        wins_ref = self._ffi._ax_attr(app_ref, "AXWindows")
        if wins_ref:
            return wins_ref
        sleep_fn = getattr(self, "_retry_sleep", time.sleep)
        sleep_fn(0.15)
        return self._ffi._ax_attr(app_ref, "AXWindows")

    def list_windows(self, app_name: str = "Gemini", bundle_id: str | None = None) -> dict[str, Any]:
        windows: list[dict[str, Any]] = []
        for pid in self._find_app_pids(app_name, bundle_id=bundle_id):
            app_ref = self._ffi._create_application(pid)
            if not app_ref:
                continue
            try:
                wins_ref = self._copy_windows_attr(app_ref)
                if not wins_ref:
                    continue
                try:
                    if not self._ffi._is_cf_array(wins_ref):
                        continue
                    count = self._ffi._array_count(wins_ref)
                    for idx in range(count):
                        win_ref = self._ffi._array_item(wins_ref, idx)
                        if not win_ref:
                            continue
                        width, height = self._ffi._ax_size(win_ref)
                        windows.append(
                            {
                                "pid": pid,
                                "window_id": idx,
                                "layer": 0,
                                "title": self._ffi._ax_str(win_ref, "AXTitle"),
                                "bounds": {"width": width, "height": height},
                            }
                        )
                finally:
                    self._ffi._release(wins_ref)
            finally:
                self._ffi._release(app_ref)
        return {"windows": windows}

    def list_apps(self, app_name: str = "Gemini", bundle_id: str | None = None) -> dict[str, Any]:
        apps: list[dict[str, Any]] = []
        for pid in self._find_app_pids(app_name, bundle_id=bundle_id):
            app_ref = self._ffi._create_application(pid)
            if not app_ref:
                continue
            try:
                frontmost = self._ffi._ax_bool(app_ref, "AXFrontmost")
                apps.append({"pid": pid, "name": app_name, "bundle_id": bundle_id, "active": frontmost})
            finally:
                self._ffi._release(app_ref)
        return {"apps": apps}

    def _copy_window_root(self, pid: int, window_id: int) -> int | None:
        app_ref = self._ffi._create_application(pid)
        if not app_ref:
            return None
        try:
            wins_ref = self._copy_windows_attr(app_ref)
            if not wins_ref:
                return None
            try:
                if not self._ffi._is_cf_array(wins_ref):
                    return None
                count = self._ffi._array_count(wins_ref)
                if window_id < 0 or window_id >= count:
                    return None
                root = self._ffi._array_item(wins_ref, window_id)
                if not root:
                    return None
                self._ffi._retain(root)
                return root
            finally:
                self._ffi._release(wins_ref)
        finally:
            self._ffi._release(app_ref)

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str = "",
        max_elements: int = _DEFAULT_MAX_ELEMENTS,
        timeout_ms: int = _DEFAULT_TIMEOUT_MS,
    ) -> dict[str, Any] | None:
        root = self._copy_window_root(pid, window_id)
        if not root:
            return None
        traverser = AXTreeTraverser(self._ffi)
        return traverser.collect_window_state(
            root,
            query=query,
            max_elements=max_elements,
            timeout_ms=timeout_ms,
            store_snapshot=self._store_snapshot,
        )

    def click(self, element_token: str) -> dict[str, Any]:
        if ":" not in element_token:
            return {"error": "invalid element_token"}
        snap_id, raw_row = element_token.rsplit(":", 1)
        try:
            row = int(raw_row)
        except ValueError:
            return {"error": "invalid row index"}
        with self._lock:
            snap = self._snapshots.get(snap_id)
            elem = snap.get(row) if snap is not None else None
            if elem:
                self._ffi._retain(elem)
        if not elem:
            return {"error": "snapshot or element expired"}
        try:
            err = self._ffi._perform_press(elem)
        finally:
            self._ffi._release(elem)
        if err != 0:
            return {"error": f"AXPress failed (code={err})"}
        return {"ok": True, "delivery_mode": "background", "backend": "native_macos_ax"}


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
]

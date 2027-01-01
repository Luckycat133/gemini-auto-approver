"""Stateful AXUIElement runtime: process lookup, snapshot retention, and actions."""

from __future__ import annotations

import subprocess
import threading
import time
import uuid
from collections import OrderedDict
from typing import Any

from .ax_ffi import (
    _DEFAULT_MAX_ELEMENTS,
    _DEFAULT_TIMEOUT_MS,
    _LSAPPINFO_PID_RE,
    _MAX_SNAPSHOTS,
    AXFFIBindings,
    _LegacyFFIProxy,
)
from .ax_traversal import AXTreeTraverser

__all__ = ["NativeAXRuntime"]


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

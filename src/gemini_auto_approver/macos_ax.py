"""Native zero-dependency macOS Accessibility (AXUIElement) backend.

Uses only Python stdlib ``ctypes`` against system ``CoreFoundation`` and
``ApplicationServices`` frameworks to inspect and press confirmation buttons
in macOS ``Gemini.app`` without external binaries.
"""

from __future__ import annotations

import ctypes
import logging
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from ctypes import byref, c_bool, c_char_p, c_double, c_int32, c_int64, c_uint32, c_void_p
from typing import Any

logger = logging.getLogger(__name__)

_K_CF_STRING_ENCODING_UTF8 = 0x08000100
_K_AX_VALUE_CGSIZE_TYPE = 2
_MAX_SNAPSHOTS = 4
_DEFAULT_MAX_ELEMENTS = 4000
_MAX_AX_DEPTH = 48
_DEFAULT_TIMEOUT_MS = 20000
_MAX_OUTLINE_FALLBACK_ROWS = 48
_MAX_CONVERSATION_TAIL_CHILDREN = 32
_SKIP_DESCEND_ROLES = frozenset(
    {
        "AXScrollBar",
        "AXMenuBar",
        "AXToolbar",
        "AXSplitter",
        "AXTextArea",
        "AXImage",
        "AXUnknown",
        "AXStaticText",
        "AXButton",
        "AXColumn",
        "AXWebArea",
    }
)
_QUESTION_WIDGET_ROLES = frozenset({"AXRadioButton", "AXCheckBox", "AXTextField"})
_LSAPPINFO_PID_RE = re.compile(r'"?pid"?\s*=\s*(\d+)', re.IGNORECASE)
_LINE_BREAK_RE = re.compile(r"[\r\n]+")


def _sanitize_single_line(text: str) -> str:
    return _LINE_BREAK_RE.sub(" ", text).strip()


class _CGSize(ctypes.Structure):
    _fields_ = [("width", c_double), ("height", c_double)]


class NativeAXRuntime:
    """Thin ctypes wrapper over CoreFoundation + ApplicationServices AXUIElement."""

    def __init__(self) -> None:
        self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self._asvc = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")

        self._cf.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, c_uint32]
        self._cf.CFStringCreateWithCString.restype = c_void_p
        self._cf.CFStringGetLength.argtypes = [c_void_p]
        self._cf.CFStringGetLength.restype = c_int64
        self._cf.CFStringGetCString.argtypes = [c_void_p, c_char_p, c_int64, c_uint32]
        self._cf.CFStringGetCString.restype = c_bool
        self._cf.CFGetTypeID.argtypes = [c_void_p]
        self._cf.CFGetTypeID.restype = c_int64
        self._cf.CFStringGetTypeID.argtypes = []
        self._cf.CFStringGetTypeID.restype = c_int64
        self._cf.CFArrayGetTypeID.argtypes = []
        self._cf.CFArrayGetTypeID.restype = c_int64
        self._cf.CFBooleanGetTypeID.argtypes = []
        self._cf.CFBooleanGetTypeID.restype = c_int64
        self._cf.CFBooleanGetValue.argtypes = [c_void_p]
        self._cf.CFBooleanGetValue.restype = c_bool
        self._cf.CFArrayGetCount.argtypes = [c_void_p]
        self._cf.CFArrayGetCount.restype = c_int64
        self._cf.CFArrayGetValueAtIndex.argtypes = [c_void_p, c_int64]
        self._cf.CFArrayGetValueAtIndex.restype = c_void_p
        self._cf.CFRetain.argtypes = [c_void_p]
        self._cf.CFRetain.restype = c_void_p
        self._cf.CFRelease.argtypes = [c_void_p]
        self._cf.CFRelease.restype = None

        self._asvc.AXIsProcessTrusted.argtypes = []
        self._asvc.AXIsProcessTrusted.restype = c_bool
        self._asvc.AXUIElementCreateApplication.argtypes = [c_int32]
        self._asvc.AXUIElementCreateApplication.restype = c_void_p
        self._asvc.AXUIElementCopyAttributeValue.argtypes = [c_void_p, c_void_p, ctypes.POINTER(c_void_p)]
        self._asvc.AXUIElementCopyAttributeValue.restype = c_int32
        self._asvc.AXUIElementCopyActionNames.argtypes = [c_void_p, ctypes.POINTER(c_void_p)]
        self._asvc.AXUIElementCopyActionNames.restype = c_int32
        self._asvc.AXUIElementPerformAction.argtypes = [c_void_p, c_void_p]
        self._asvc.AXUIElementPerformAction.restype = c_int32
        self._asvc.AXValueGetValue.argtypes = [c_void_p, c_int32, c_void_p]
        self._asvc.AXValueGetValue.restype = c_bool

        self._cf_str_tid = int(self._cf.CFStringGetTypeID())
        self._cf_arr_tid = int(self._cf.CFArrayGetTypeID())
        self._cf_bool_tid = int(self._cf.CFBooleanGetTypeID())

        self._lock = threading.Lock()
        self._snapshots: OrderedDict[str, dict[int, int]] = OrderedDict()

    def is_trusted(self) -> bool:
        try:
            return bool(self._asvc.AXIsProcessTrusted())
        except Exception:
            return False

    def _cfstr(self, text: str) -> int:
        return int(self._cf.CFStringCreateWithCString(None, text.encode("utf-8"), _K_CF_STRING_ENCODING_UTF8) or 0)

    def _retain(self, ref: int | None) -> int | None:
        if ref:
            self._cf.CFRetain(c_void_p(ref))
        return ref

    def _release(self, ref: int | None) -> None:
        if ref:
            self._cf.CFRelease(c_void_p(ref))

    def _py_str(self, ref: int | None) -> str | None:
        if not ref or int(self._cf.CFGetTypeID(c_void_p(ref))) != self._cf_str_tid:
            return None
        length = int(self._cf.CFStringGetLength(c_void_p(ref)))
        buf_size = max(32, length * 4 + 16)
        buf = ctypes.create_string_buffer(buf_size)
        if self._cf.CFStringGetCString(c_void_p(ref), buf, buf_size, _K_CF_STRING_ENCODING_UTF8):
            return buf.value.decode("utf-8", errors="replace")
        return None

    def _py_bool(self, ref: int | None) -> bool | None:
        if not ref or int(self._cf.CFGetTypeID(c_void_p(ref))) != self._cf_bool_tid:
            return None
        return bool(self._cf.CFBooleanGetValue(c_void_p(ref)))

    def _ax_attr(self, elem: int, attr: str) -> int | None:
        key = self._cfstr(attr)
        if not key:
            return None
        out = c_void_p()
        try:
            err = int(self._asvc.AXUIElementCopyAttributeValue(c_void_p(elem), c_void_p(key), byref(out)))
        finally:
            self._release(key)
        if err != 0 or not out.value:
            return None
        return int(out.value)

    def _ax_str(self, elem: int, attr: str) -> str:
        ref = self._ax_attr(elem, attr)
        if not ref:
            return ""
        try:
            return self._py_str(ref) or ""
        finally:
            self._release(ref)

    def _ax_bool(self, elem: int, attr: str) -> bool | None:
        ref = self._ax_attr(elem, attr)
        if not ref:
            return None
        try:
            return self._py_bool(ref)
        finally:
            self._release(ref)

    def _ax_size(self, elem: int) -> tuple[float, float]:
        ref = self._ax_attr(elem, "AXSize")
        if not ref:
            return 0.0, 0.0
        try:
            size = _CGSize()
            if self._asvc.AXValueGetValue(c_void_p(ref), _K_AX_VALUE_CGSIZE_TYPE, byref(size)):
                return float(size.width), float(size.height)
            return 0.0, 0.0
        finally:
            self._release(ref)

    def _ax_supports_press(self, elem: int) -> bool:
        out = c_void_p()
        err = int(self._asvc.AXUIElementCopyActionNames(c_void_p(elem), byref(out)))
        if err != 0 or not out.value:
            return False
        arr = int(out.value)
        try:
            if int(self._cf.CFGetTypeID(c_void_p(arr))) != self._cf_arr_tid:
                return False
            count = int(self._cf.CFArrayGetCount(c_void_p(arr)))
            for idx in range(count):
                item = int(self._cf.CFArrayGetValueAtIndex(c_void_p(arr), idx) or 0)
                if self._py_str(item) == "AXPress":
                    return True
            return False
        finally:
            self._release(arr)

    def _ax_child_static_text(self, elem: int) -> str:
        children_ref = self._ax_attr(elem, "AXChildren")
        if not children_ref:
            return ""
        parts: list[str] = []
        try:
            if int(self._cf.CFGetTypeID(c_void_p(children_ref))) != self._cf_arr_tid:
                return ""
            count = int(self._cf.CFArrayGetCount(c_void_p(children_ref)))
            for cidx in range(count):
                child = int(self._cf.CFArrayGetValueAtIndex(c_void_p(children_ref), cidx) or 0)
                if not child:
                    continue
                if self._ax_str(child, "AXRole") == "AXStaticText":
                    text = (
                        self._ax_str(child, "AXValue")
                        or self._ax_str(child, "AXTitle")
                        or self._ax_str(child, "AXDescription")
                    ).strip()
                    if text:
                        parts.append(text)
        finally:
            self._release(children_ref)
        return " ".join(parts)

    def _ax_card_group_label(self, elem: int) -> str:
        """Derive a concise card header from direct children of an unlabeled SwiftUI AXGroup."""
        children_ref = self._ax_attr(elem, "AXChildren")
        if not children_ref:
            return ""
        first_text = ""
        has_button = False
        try:
            if int(self._cf.CFGetTypeID(c_void_p(children_ref))) != self._cf_arr_tid:
                return ""
            count = int(self._cf.CFArrayGetCount(c_void_p(children_ref)))
            if count < 2 or count > 12:
                return ""
            for cidx in range(count):
                child = int(self._cf.CFArrayGetValueAtIndex(c_void_p(children_ref), cidx) or 0)
                if not child:
                    continue
                crole = self._ax_str(child, "AXRole")
                if crole in {"AXTextArea", "AXOutline", "AXScrollArea", "AXSplitGroup"}:
                    return ""
                if crole == "AXButton":
                    has_button = True
                elif crole == "AXStaticText" and not first_text:
                    text = _sanitize_single_line(
                        self._ax_str(child, "AXValue")
                        or self._ax_str(child, "AXTitle")
                        or self._ax_str(child, "AXDescription")
                    )
                    if text:
                        first_text = text[:120]
                elif crole == "AXGroup" and not has_button:
                    sub_ref = self._ax_attr(child, "AXChildren")
                    if sub_ref:
                        try:
                            if int(self._cf.CFGetTypeID(c_void_p(sub_ref))) == self._cf_arr_tid:
                                sub_count = int(self._cf.CFArrayGetCount(c_void_p(sub_ref)))
                                if 1 <= sub_count <= 6:
                                    for sidx in range(sub_count):
                                        sub = int(self._cf.CFArrayGetValueAtIndex(c_void_p(sub_ref), sidx) or 0)
                                        if sub and self._ax_str(sub, "AXRole") == "AXButton":
                                            has_button = True
                                            break
                        finally:
                            self._release(sub_ref)
        finally:
            self._release(children_ref)
        return first_text if (first_text and has_button) else ""

    def _find_pids_by_bundle_id(self, bundle_id: str) -> list[int]:
        try:
            proc = subprocess.run(
                ["/usr/bin/lsappinfo", "info", "-only", "pid", bundle_id],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=3.0,
            )
        except Exception:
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
        except Exception:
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
                self._release(ref)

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
                self._release(ref)
        return snap_id

    def list_windows(self, app_name: str = "Gemini", bundle_id: str | None = None) -> dict[str, Any]:
        windows: list[dict[str, Any]] = []
        for pid in self._find_app_pids(app_name, bundle_id=bundle_id):
            app_ref = int(self._asvc.AXUIElementCreateApplication(pid) or 0)
            if not app_ref:
                continue
            try:
                wins_ref = self._ax_attr(app_ref, "AXWindows")
                if not wins_ref:
                    continue
                try:
                    if int(self._cf.CFGetTypeID(c_void_p(wins_ref))) != self._cf_arr_tid:
                        continue
                    count = int(self._cf.CFArrayGetCount(c_void_p(wins_ref)))
                    for idx in range(count):
                        win_ref = int(self._cf.CFArrayGetValueAtIndex(c_void_p(wins_ref), idx) or 0)
                        if not win_ref:
                            continue
                        width, height = self._ax_size(win_ref)
                        windows.append(
                            {
                                "pid": pid,
                                "window_id": idx,
                                "layer": 0,
                                "title": self._ax_str(win_ref, "AXTitle"),
                                "bounds": {"width": width, "height": height},
                            }
                        )
                finally:
                    self._release(wins_ref)
            finally:
                self._release(app_ref)
        return {"windows": windows}

    def list_apps(self, app_name: str = "Gemini", bundle_id: str | None = None) -> dict[str, Any]:
        apps: list[dict[str, Any]] = []
        for pid in self._find_app_pids(app_name, bundle_id=bundle_id):
            app_ref = int(self._asvc.AXUIElementCreateApplication(pid) or 0)
            if not app_ref:
                continue
            try:
                frontmost = self._ax_bool(app_ref, "AXFrontmost")
                apps.append({"pid": pid, "name": app_name, "bundle_id": bundle_id, "active": frontmost})
            finally:
                self._release(app_ref)
        return {"apps": apps}

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str = "",
        max_elements: int = _DEFAULT_MAX_ELEMENTS,
        timeout_ms: int = _DEFAULT_TIMEOUT_MS,
    ) -> dict[str, Any] | None:
        app_ref = int(self._asvc.AXUIElementCreateApplication(pid) or 0)
        if not app_ref:
            return None
        query_terms = [term.strip().casefold() for term in query.split("|") if term.strip()]
        deadline = time.monotonic() + max(0.5, timeout_ms / 1000.0)
        try:
            wins_ref = self._ax_attr(app_ref, "AXWindows")
            if not wins_ref:
                return None
            try:
                if int(self._cf.CFGetTypeID(c_void_p(wins_ref))) != self._cf_arr_tid:
                    return None
                count = int(self._cf.CFArrayGetCount(c_void_p(wins_ref)))
                if window_id < 0 or window_id >= count:
                    return None
                root = int(self._cf.CFArrayGetValueAtIndex(c_void_p(wins_ref), window_id) or 0)
                if not root:
                    return None
                self._retain(root)
            finally:
                self._release(wins_ref)
        finally:
            self._release(app_ref)

        retained_elements: dict[int, int] = {}
        queue: deque[tuple[int, tuple[str, ...], str, int]] = deque([(root, (), "", 0)])
        visited_elements: set[int] = set()
        lines: list[str] = []
        visited = 0
        row_idx = 0
        depth_capped = False
        last_groups: tuple[str, ...] = ()
        element_cap = max(1, int(max_elements))

        def append_context(groups: tuple[str, ...], line: str) -> None:
            nonlocal last_groups
            common = 0
            while common < len(groups) and common < len(last_groups) and groups[common] == last_groups[common]:
                common += 1
            for depth in range(common, len(groups)):
                lines.append("  " * depth + f"- AXGroup ({groups[depth]})")
            lines.append("  " * len(groups) + line)
            last_groups = groups

        def enqueue_array(
            arr_ref: int,
            groups: tuple[str, ...],
            parent_role: str,
            depth: int,
            *,
            reverse: bool = False,
            tail_limit: int | None = None,
            head_limit: int | None = None,
        ) -> None:
            nonlocal depth_capped
            if depth >= _MAX_AX_DEPTH:
                depth_capped = True
                return
            if int(self._cf.CFGetTypeID(c_void_p(arr_ref))) != self._cf_arr_tid:
                return
            child_count = int(self._cf.CFArrayGetCount(c_void_p(arr_ref)))
            if child_count <= 0:
                return
            start = 0
            stop = child_count
            if tail_limit is not None and child_count > tail_limit:
                start = child_count - tail_limit
            elif head_limit is not None and child_count > head_limit:
                stop = head_limit
            indices = range(stop - 1, start - 1, -1) if reverse else range(start, stop)
            for cidx in indices:
                child = int(self._cf.CFArrayGetValueAtIndex(c_void_p(arr_ref), cidx) or 0)
                if child and child not in visited_elements:
                    self._retain(child)
                    queue.append((child, groups, parent_role, depth + 1))

        try:
            win_title = _sanitize_single_line(self._ax_str(root, "AXTitle")).replace('"', "'")
            lines.append(f'- [0] AXWindow "{win_title}"')
            while queue and visited < element_cap and time.monotonic() < deadline:
                cur, groups, parent_role, depth = queue.popleft()
                if cur in visited_elements:
                    self._release(cur)
                    continue
                visited_elements.add(cur)
                visited += 1
                keep_cur = False
                try:
                    role = self._ax_str(cur, "AXRole")
                    if role == "AXButton":
                        title = _sanitize_single_line(self._ax_str(cur, "AXTitle"))
                        desc = _sanitize_single_line(self._ax_str(cur, "AXDescription"))
                        ident = _sanitize_single_line(self._ax_str(cur, "AXIdentifier"))
                        if not title and not desc:
                            desc = _sanitize_single_line(self._ax_child_static_text(cur))
                        label = title or desc
                        haystack = f"{role} {label} {ident}".casefold()
                        if not query_terms or any(term in haystack for term in query_terms):
                            enabled = self._ax_bool(cur, "AXEnabled")
                            pressable = self._ax_supports_press(cur)
                            row_idx += 1
                            if title and not ident.startswith("sidebar.conversation."):
                                safe_title = title.replace('"', "'")
                                label_part = f'"{safe_title}"'
                            else:
                                safe_desc = (desc or title).replace("(", "[").replace(")", "]")
                                label_part = f"({safe_desc})"
                            meta_parts: list[str] = []
                            if ident:
                                meta_parts.append(f"id={ident}")
                            if pressable:
                                meta_parts.append("actions=press")
                            if enabled is False:
                                meta_parts.append("disabled=true")
                            meta = f" [{' '.join(meta_parts)}]" if meta_parts else ""
                            append_context(groups, f"- [{row_idx}] AXButton {label_part}{meta}")
                            if pressable and enabled is not False:
                                retained_elements[row_idx] = cur
                                keep_cur = True
                    elif role in _QUESTION_WIDGET_ROLES:
                        label = _sanitize_single_line(
                            self._ax_str(cur, "AXTitle") or self._ax_str(cur, "AXDescription")
                        )
                        safe_label = label.replace("(", "[").replace(")", "]")
                        haystack = f"{role} {label}".casefold()
                        if not query_terms or any(term in haystack for term in query_terms):
                            row_idx += 1
                            append_context(groups, f"- [{row_idx}] {role} ({safe_label})")
                    elif role == "AXGroup":
                        group_label = _sanitize_single_line(
                            self._ax_str(cur, "AXDescription") or self._ax_str(cur, "AXTitle")
                        )
                        if not group_label:
                            group_label = self._ax_card_group_label(cur)
                        lowered = group_label.casefold()
                        safe_group = group_label.replace("(", "[").replace(")", "]")
                        if group_label and ("删除" in group_label or "刪除" in group_label or "delete" in lowered):
                            row_idx += 1
                            append_context(groups, f"- [{row_idx}] AXGroup ({safe_group})")
                        if group_label:
                            groups = (*groups, safe_group)
                    elif role == "AXStaticText":
                        text = _sanitize_single_line(
                            self._ax_str(cur, "AXValue")
                            or self._ax_str(cur, "AXTitle")
                            or self._ax_str(cur, "AXDescription")
                        )
                        if text and (not query_terms or any(term in text.casefold() for term in query_terms)):
                            safe_text = text.replace('"', "'")
                            append_context(groups, f'- AXStaticText = "{safe_text}"')

                    if role in _SKIP_DESCEND_ROLES:
                        continue

                    if role == "AXOutline":
                        # Bound large sidebars (400+ rows) to currently visible rows first so polling stays <200ms.
                        vis_ref = self._ax_attr(cur, "AXVisibleRows")
                        if vis_ref:
                            try:
                                if (
                                    int(self._cf.CFGetTypeID(c_void_p(vis_ref))) == self._cf_arr_tid
                                    and int(self._cf.CFArrayGetCount(c_void_p(vis_ref))) > 0
                                ):
                                    enqueue_array(vis_ref, groups, role, depth)
                                    continue
                            finally:
                                self._release(vis_ref)
                        children_ref = self._ax_attr(cur, "AXChildren")
                        if children_ref:
                            try:
                                enqueue_array(
                                    children_ref,
                                    groups,
                                    role,
                                    depth,
                                    head_limit=_MAX_OUTLINE_FALLBACK_ROWS,
                                )
                            finally:
                                self._release(children_ref)
                        continue

                    children_ref = self._ax_attr(cur, "AXChildren")
                    if children_ref:
                        try:
                            if role == "AXSplitGroup":
                                # Inspect conversation pane before sidebar.
                                enqueue_array(children_ref, groups, role, depth, reverse=True)
                            elif role == "AXGroup" and parent_role == "AXScrollArea":
                                # Active confirmation cards sit at the tail of long conversations.
                                enqueue_array(
                                    children_ref,
                                    groups,
                                    role,
                                    depth,
                                    tail_limit=_MAX_CONVERSATION_TAIL_CHILDREN,
                                )
                            else:
                                enqueue_array(children_ref, groups, role, depth)
                        finally:
                            self._release(children_ref)
                finally:
                    if not keep_cur:
                        self._release(cur)
        except BaseException:
            for elem in retained_elements.values():
                self._release(elem)
            retained_elements.clear()
            while queue:
                self._release(queue.popleft()[0])
            raise
        finally:
            truncated = bool(queue) or depth_capped
            while queue:
                self._release(queue.popleft()[0])

        snap_id = self._store_snapshot(retained_elements)
        return {"snapshot_id": snap_id, "tree_markdown": "\n".join(lines), "truncated": truncated}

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
                self._retain(elem)
        if not elem:
            return {"error": "snapshot or element expired"}
        action_key = self._cfstr("AXPress")
        try:
            err = int(self._asvc.AXUIElementPerformAction(c_void_p(elem), c_void_p(action_key)))
        finally:
            self._release(action_key)
            self._release(elem)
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

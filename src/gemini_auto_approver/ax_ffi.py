"""Low-level CoreFoundation and ApplicationServices ctypes bindings for macOS AX."""

from __future__ import annotations

import ctypes
import re
from ctypes import byref, c_bool, c_char_p, c_double, c_int32, c_int64, c_uint32, c_void_p
from typing import Any

_K_CF_STRING_ENCODING_UTF8 = 0x08000100
_K_AX_VALUE_CGSIZE_TYPE = 2
_MAX_SNAPSHOTS = 4
_DEFAULT_MAX_ELEMENTS = 4000
_MAX_AX_DEPTH = 48
_DEFAULT_TIMEOUT_MS = 20000
_MAX_OUTLINE_FALLBACK_ROWS = 48
_MAX_CONVERSATION_TAIL_CHILDREN = 8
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


class AXFFIBindings:
    """Typed ctypes bindings and CFTypeRef ownership helpers for AXUIElement."""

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
        create_sys_wide = getattr(self._asvc, "AXUIElementCreateSystemWide", None)
        if create_sys_wide is not None:
            create_sys_wide.argtypes = []
            create_sys_wide.restype = c_void_p
        set_timeout = getattr(self._asvc, "AXUIElementSetMessagingTimeout", None)
        if set_timeout is not None:
            set_timeout.argtypes = [c_void_p, ctypes.c_float]
            set_timeout.restype = c_int32

        self._cf_str_tid = int(self._cf.CFStringGetTypeID())
        self._cf_arr_tid = int(self._cf.CFArrayGetTypeID())
        self._cf_bool_tid = int(self._cf.CFBooleanGetTypeID())

        if create_sys_wide is not None and set_timeout is not None:
            try:
                sys_wide_ref = int(create_sys_wide() or 0)
            except Exception:
                sys_wide_ref = 0
            if sys_wide_ref:
                try:
                    self._set_messaging_timeout(sys_wide_ref, 2.0)
                finally:
                    self._release(sys_wide_ref)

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

    def _is_cf_array(self, ref: int | None) -> bool:
        return bool(ref and int(self._cf.CFGetTypeID(c_void_p(ref))) == self._cf_arr_tid)

    def _array_count(self, arr_ref: int) -> int:
        return int(self._cf.CFArrayGetCount(c_void_p(arr_ref)))

    def _array_item(self, arr_ref: int, idx: int) -> int:
        return int(self._cf.CFArrayGetValueAtIndex(c_void_p(arr_ref), idx) or 0)

    def _create_application(self, pid: int) -> int:
        app_ref = int(self._asvc.AXUIElementCreateApplication(pid) or 0)
        if app_ref:
            self._set_messaging_timeout(app_ref, 2.0)
        return app_ref

    def _set_messaging_timeout(self, elem: int, timeout_seconds: float) -> int:
        set_timeout = getattr(self._asvc, "AXUIElementSetMessagingTimeout", None)
        if set_timeout is None or not elem:
            return 0
        try:
            res = set_timeout(c_void_p(elem), ctypes.c_float(timeout_seconds))
            if res is None:
                return 0
            return int(res)
        except Exception:
            return 0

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
            if not self._is_cf_array(arr):
                return False
            count = self._array_count(arr)
            for idx in range(count):
                item = self._array_item(arr, idx)
                if self._py_str(item) == "AXPress":
                    return True
            return False
        finally:
            self._release(arr)

    def _perform_press(self, elem: int) -> int:
        action_key = self._cfstr("AXPress")
        try:
            return int(self._asvc.AXUIElementPerformAction(c_void_p(elem), c_void_p(action_key)))
        finally:
            self._release(action_key)


class _LegacyFFIProxy:
    """Adapter for tests that monkeypatch legacy FFI attributes directly on NativeAXRuntime."""

    def __init__(self, runtime: Any) -> None:
        self._rt = runtime

    def _create_application(self, pid: int) -> int:
        return int(self._rt._asvc.AXUIElementCreateApplication(pid) or 0)

    def _retain(self, ref: int | None) -> int | None:
        return self._rt._retain(ref)

    def _release(self, ref: int | None) -> None:
        self._rt._release(ref)

    def _is_cf_array(self, ref: int | None) -> bool:
        arr_tid = getattr(self._rt, "_cf_arr_tid", 1)
        return bool(ref and self._rt._cf.CFGetTypeID(c_void_p(ref)) == arr_tid)

    def _array_count(self, arr_ref: int) -> int:
        return int(self._rt._cf.CFArrayGetCount(c_void_p(arr_ref)))

    def _array_item(self, arr_ref: int, idx: int) -> int:
        return int(self._rt._cf.CFArrayGetValueAtIndex(c_void_p(arr_ref), idx) or 0)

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
            return int(self._rt._asvc.AXUIElementPerformAction(c_void_p(elem), c_void_p(action_key)))
        finally:
            self._rt._release(action_key)


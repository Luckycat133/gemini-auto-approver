"""Unit tests for AX stall mitigation, query scoping, verify retry, and watch backoff."""

from __future__ import annotations

import ctypes
import math
from types import SimpleNamespace
from typing import Any

import pytest

from gemini_auto_approver.approver_actions import build_window_query, execute_approval
from gemini_auto_approver.approver_state import ApproverConfig
from gemini_auto_approver.ax_ffi import AXFFIBindings
from gemini_auto_approver.ax_traversal import (
    AXTreeTraverser,
    _can_skip_static_text_ipc,
    _should_skip_outline,
)
from gemini_auto_approver.card_patterns import ALL_BUTTONS_CHAT_QUERY, ALL_BUTTONS_QUERY, APPROVAL_QUERY
from gemini_auto_approver.cli import main
from gemini_auto_approver.macos_ax import NativeAXRuntime


class _RecordingFFI:
    def __init__(self, nodes: dict[int, dict[str, Any]], *, children_none_for: set[int] | None = None) -> None:
        self.nodes = nodes
        self.children_none_for = children_none_for or set()
        self.attr_calls: list[tuple[int, str]] = []
        self.retained: list[int] = []
        self.released: list[int] = []
        self._next_array = 9000
        self._arrays: dict[int, list[int]] = {}

    def _cfstr(self, text: str) -> int:
        return 1

    def _retain(self, ref: int | None) -> int | None:
        if ref:
            self.retained.append(ref)
        return ref

    def _release(self, ref: int | None) -> None:
        if ref:
            self.released.append(ref)

    def _is_cf_array(self, ref: int | None) -> bool:
        return bool(ref and ref in self._arrays)

    def _array_count(self, arr_ref: int) -> int:
        return len(self._arrays.get(arr_ref, []))

    def _array_item(self, arr_ref: int, idx: int) -> int:
        return self._arrays[arr_ref][idx]

    def _ax_attr(self, elem: int, attr: str) -> int | None:
        self.attr_calls.append((elem, attr))
        if attr == "AXChildren":
            if elem in self.children_none_for:
                return None
            children = self.nodes.get(elem, {}).get("children", [])
            arr_id = self._next_array
            self._next_array += 1
            self._arrays[arr_id] = list(children)
            return arr_id
        if attr == "AXVisibleRows":
            rows = self.nodes.get(elem, {}).get("visible_rows")
            if not rows:
                return None
            arr_id = self._next_array
            self._next_array += 1
            self._arrays[arr_id] = list(rows)
            return arr_id
        return None

    def _ax_str(self, elem: int, attr: str) -> str:
        self.attr_calls.append((elem, attr))
        val = self.nodes.get(elem, {}).get(attr, "")
        return val if isinstance(val, str) else ""

    def _ax_bool(self, elem: int, attr: str) -> bool | None:
        val = self.nodes.get(elem, {}).get("enabled", True)
        return bool(val)

    def _ax_supports_press(self, elem: int) -> bool:
        return bool(self.nodes.get(elem, {}).get("pressable", False))


def test_traverser_reuses_axchildren_and_releases_once() -> None:
    nodes = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini", "children": [2]},
        2: {"AXRole": "AXGroup", "children": [3, 4]},
        3: {"AXRole": "AXStaticText", "AXValue": "Run command?"},
        4: {"AXRole": "AXButton", "AXTitle": "Allow", "pressable": True},
    }
    ffi = _RecordingFFI(nodes)
    traverser = AXTreeTraverser(ffi)  # type: ignore[arg-type]
    snaps: list[dict[int, int]] = []

    res = traverser.collect_window_state(
        1,
        query="",
        store_snapshot=lambda m: (snaps.append(m), "snap-1")[1],
    )
    assert "Run command?" in res["tree_markdown"]
    children_calls_for_2 = [c for c in ffi.attr_calls if c == (2, "AXChildren")]
    assert len(children_calls_for_2) == 1
    arr_id = ffi.attr_calls[[i for i, c in enumerate(ffi.attr_calls) if c == (2, "AXChildren")][0]]
    assert arr_id == (2, "AXChildren")
    array_refs = [ref for ref in ffi._arrays]
    assert len(array_refs) == 2
    for ref in array_refs:
        assert ffi.released.count(ref) == 1


def test_traverser_does_not_refetch_children_when_none() -> None:
    nodes = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini", "children": [2]},
        2: {"AXRole": "AXGroup"},
    }
    ffi = _RecordingFFI(nodes, children_none_for={2})
    traverser = AXTreeTraverser(ffi)  # type: ignore[arg-type]

    traverser.collect_window_state(1, query="", store_snapshot=lambda _m: "snap-1")
    children_calls_for_2 = [c for c in ffi.attr_calls if c == (2, "AXChildren")]
    assert len(children_calls_for_2) == 1


def test_traverser_in_outline_skips_card_group_label_and_static_text() -> None:
    nodes = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini", "children": [10]},
        10: {"AXRole": "AXOutline", "visible_rows": [11]},
        11: {"AXRole": "AXGroup", "children": [12, 13]},
        12: {"AXRole": "AXStaticText", "AXValue": "Sidebar Title"},
        13: {"AXRole": "AXButton", "AXTitle": "Chat 1", "AXIdentifier": "sidebar.conversation.c_1", "pressable": True},
    }
    ffi = _RecordingFFI(nodes)
    traverser = AXTreeTraverser(ffi)  # type: ignore[arg-type]

    res = traverser.collect_window_state(1, query="", store_snapshot=lambda _m: "snap-1")
    assert "Sidebar Title" not in res["tree_markdown"]
    static_value_calls = [c for c in ffi.attr_calls if c == (12, "AXValue")]
    assert static_value_calls == []


def test_should_skip_outline_and_can_skip_static_text_ipc() -> None:
    cfg_all = ApproverConfig(approve_all_buttons=True, guard_model_downgrade=True)
    q_chat = build_window_query(cfg_all, include_local=False, include_sidebar=False)
    q_sidebar = build_window_query(cfg_all, include_local=False, include_sidebar=True)
    q_local = build_window_query(cfg_all, include_local=True, include_sidebar=False)

    assert _should_skip_outline([t.casefold() for t in q_chat.split("|")]) is True
    assert _should_skip_outline([t.casefold() for t in APPROVAL_QUERY.split("|")]) is True
    assert _should_skip_outline([t.casefold() for t in q_sidebar.split("|")]) is False
    assert _should_skip_outline([t.casefold() for t in ALL_BUTTONS_QUERY.split("|")]) is False
    assert _should_skip_outline([]) is False
    assert _should_skip_outline(["c_123"]) is False

    assert _can_skip_static_text_ipc([t.casefold() for t in q_chat.split("|")]) is True
    assert _can_skip_static_text_ipc([t.casefold() for t in q_local.split("|")]) is False
    assert _can_skip_static_text_ipc([]) is False


def test_ax_ffi_system_wide_timeout_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, Any, Any]] = []

    class _FakeFunc:
        def __init__(self, fn: Any) -> None:
            self._fn = fn
            self.argtypes: Any = None
            self.restype: Any = None

        def __call__(self, *args: Any) -> Any:
            val = self._fn(*args)
            if self.restype is ctypes.c_void_p:
                return ctypes.c_void_p(int(val or 0)).value or 0
            return val

    class FakeCF:
        def __init__(self) -> None:
            self.CFStringCreateWithCString = _FakeFunc(lambda *args: 1)
            self.CFStringGetTypeID = _FakeFunc(lambda: 1)
            self.CFArrayGetTypeID = _FakeFunc(lambda: 2)
            self.CFBooleanGetTypeID = _FakeFunc(lambda: 3)
            self.CFRetain = _FakeFunc(lambda ref: ref)
            self.CFRelease = _FakeFunc(lambda ref: calls.append(("release", getattr(ref, "value", ref), None)))
            self.CFGetTypeID = _FakeFunc(lambda ref: 1)
            self.CFStringGetLength = _FakeFunc(lambda ref: 0)
            self.CFStringGetCString = _FakeFunc(lambda *args: False)
            self.CFBooleanGetValue = _FakeFunc(lambda ref: False)
            self.CFArrayGetCount = _FakeFunc(lambda ref: 0)
            self.CFArrayGetValueAtIndex = _FakeFunc(lambda ref, idx: 0)

    class FakeAsvc:
        def __init__(self) -> None:
            self.AXIsProcessTrusted = _FakeFunc(lambda: True)
            self.AXUIElementCreateSystemWide = _FakeFunc(
                lambda: (calls.append(("syswide", None, None)), 77)[1]
            )
            self.AXUIElementSetMessagingTimeout = _FakeFunc(
                lambda elem, timeout: (calls.append(("timeout", getattr(elem, "value", elem), float(timeout))), 0)[1]
            )
            self.AXUIElementCreateApplication = _FakeFunc(lambda pid: 88)
            self.AXUIElementCopyAttributeValue = _FakeFunc(lambda *args: 0)
            self.AXUIElementCopyActionNames = _FakeFunc(lambda *args: 0)
            self.AXUIElementPerformAction = _FakeFunc(lambda *args: 0)
            self.AXValueGetValue = _FakeFunc(lambda *args: False)

    fake_cf = FakeCF()
    fake_asvc = FakeAsvc()

    def fake_cdll(path: str) -> Any:
        return fake_cf if "CoreFoundation" in path else fake_asvc

    monkeypatch.setattr(ctypes, "CDLL", fake_cdll)
    monkeypatch.setattr(ctypes, "c_void_p", lambda v=0: v)
    monkeypatch.setattr(ctypes, "c_float", lambda v=0.0: v)
    ffi = AXFFIBindings()
    assert ("syswide", None, None) in calls
    timeout_calls = [c for c in calls if c[0] == "timeout"]
    assert len(timeout_calls) == 1
    assert timeout_calls[0][1] == 77
    assert math.isclose(timeout_calls[0][2], 2.0, abs_tol=1e-5)
    assert ("release", 77, None) in calls

    app_ref = ffi._create_application(1234)
    assert app_ref == 88
    app_timeout_calls = [c for c in calls if c[0] == "timeout" and c[1] == 88]
    assert len(app_timeout_calls) == 1 and math.isclose(app_timeout_calls[0][2], 2.0, abs_tol=1e-5)

    # Fallback when AXUIElementSetMessagingTimeout is absent
    ffi._asvc = SimpleNamespace(AXUIElementSetMessagingTimeout=None)
    assert ffi._set_messaging_timeout(88, 2.0) == 0


def test_copy_windows_attr_retries_transient_none() -> None:
    rt = NativeAXRuntime(ffi=SimpleNamespace())  # type: ignore[arg-type]
    attempts = 0
    sleep_calls: list[float] = []

    def fake_ax_attr(app_ref: int, attr: str) -> int | None:
        nonlocal attempts
        attempts += 1
        return None if attempts == 1 else 555

    rt._ffi = SimpleNamespace(_ax_attr=fake_ax_attr)
    rt._retry_sleep = lambda s: sleep_calls.append(s)  # type: ignore[attr-defined]

    assert rt._copy_windows_attr(10) == 555
    assert attempts == 2
    assert sleep_calls == [0.15]


def test_build_window_query_honors_include_sidebar_false() -> None:
    cfg_all = ApproverConfig(approve_all_buttons=True, guard_model_downgrade=False)
    q_all = build_window_query(cfg_all, include_local=False, include_sidebar=False)
    assert q_all == ALL_BUTTONS_CHAT_QUERY
    assert "sidebar.conversation." not in q_all

    cfg_persist = ApproverConfig(prefer_persistent_allow=True, guard_model_downgrade=False)
    q_persist = build_window_query(cfg_persist, include_local=False, include_sidebar=False)
    assert q_persist == ALL_BUTTONS_CHAT_QUERY


def test_execute_approval_retries_verify_dismissal_on_truncation() -> None:
    cfg = ApproverConfig(verify_dismissal=True, verify_delay_seconds=0.2)
    sleeps: list[float] = []
    queries: list[str] = []
    call_num = 0

    class FakeBackend:
        def click(self, token: str) -> dict[str, Any]:
            return {"ok": True}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            nonlocal call_num
            call_num += 1
            queries.append(kwargs["query"])
            if call_num == 1:
                return {"snapshot_id": "s1", "tree_markdown": "- [0] AXWindow \"Gemini\"", "truncated": True}
            return {"snapshot_id": "s2", "tree_markdown": "- [0] AXWindow \"Gemini\"", "truncated": False}

    approver = SimpleNamespace(config=cfg, backend=FakeBackend(), _sleep=lambda s: sleeps.append(s))
    action = execute_approval(
        approver,
        pid=100,
        wid=0,
        token="s0:1",
        label="allow",
        chat_id=None,
        window_title="Gemini",
        via_sidebar=False,
        dry_run=False,
        require_local=False,
        before_click=None,
    )
    assert action.clicked is True
    assert action.verified_dismissed is True
    assert call_num == 2
    assert sleeps == [0.2, 0.2]
    assert all("sidebar.conversation." not in q for q in queries)


def test_cli_watch_max_backoff_default_override_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[float | None] = []

    class FakeApprover:
        def __init__(self, config: Any, backend: Any = None) -> None:
            self.config = config
            self.backend = backend

        def watch(self, **kwargs: Any) -> None:
            recorded.append(kwargs.get("max_backoff_seconds"))

    monkeypatch.setattr("gemini_auto_approver.cli.MacGeminiApprover", FakeApprover)

    assert main(["watch", "--backend", "native"]) == 0
    assert recorded[-1] == 15.0

    assert main(["watch", "--backend", "native", "--max-backoff", "30"]) == 0
    assert recorded[-1] == 30.0

    for bad in ("0", "-1", "nan", "inf"):
        with pytest.raises(SystemExit):
            main(["watch", "--backend", "native", "--max-backoff", bad])

    monkeypatch.setattr("gemini_auto_approver.cli.load_config_file", lambda _p: {"max_backoff": 22.5})
    assert main(["watch", "--backend", "native", "--config", "/tmp/cfg.json"]) == 0
    assert recorded[-1] == 22.5

    assert math.isfinite(15.0)

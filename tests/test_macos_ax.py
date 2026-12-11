"""Offline unit tests for the native macOS ctypes AXUIElement backend."""

from __future__ import annotations

import collections
import subprocess
import threading
from types import SimpleNamespace

from gemini_auto_approver import macos_ax
from gemini_auto_approver.approver import find_local_approval_button
from gemini_auto_approver.macos_ax import NativeAXRuntime


def _mock_runtime():
    nodes = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Scheduled"},
        2: {
            "AXRole": "AXButton",
            "AXDescription": "“Scheduled”，需要注意",
            "AXIdentifier": "sidebar.conversation.c_scheduled",
        },
        3: {"AXRole": "AXGroup", "AXDescription": "要运行“Run Script”吗？"},
        4: {"AXRole": "AXStaticText", "AXValue": "Allow Gemini to run Run Script on your machine?"},
        5: {"AXRole": "AXButton", "AXDescription": "取消", "AXIdentifier": "tab_stop_取消"},
        6: {"AXRole": "AXButton", "AXDescription": "允许", "AXIdentifier": "tab_stop_允许"},
    }
    arrays = {200: [1], 1001: [2, 3], 1003: [4, 5, 6]}
    released: list[int] = []
    pressed: list[int] = []

    runtime = NativeAXRuntime.__new__(NativeAXRuntime)
    runtime._cf_arr_tid = 1
    runtime._lock = threading.Lock()
    runtime._snapshots = collections.OrderedDict()
    runtime._asvc = SimpleNamespace(
        AXUIElementCreateApplication=lambda _pid: 100,
        AXUIElementPerformAction=lambda elem, _action: pressed.append(elem.value) or 0,
    )
    runtime._cf = SimpleNamespace(
        CFGetTypeID=lambda _ref: 1,
        CFArrayGetCount=lambda ref: len(arrays[ref.value]),
        CFArrayGetValueAtIndex=lambda ref, index: arrays[ref.value][index],
    )
    runtime._ax_attr = lambda elem, attr: (
        (200 if elem == 100 else None)
        if attr == "AXWindows"
        else (1000 + elem if attr == "AXChildren" and 1000 + elem in arrays else None)
    )
    runtime._ax_str = lambda elem, attr: nodes.get(elem, {}).get(attr, "")
    runtime._ax_bool = lambda *_: True
    runtime._ax_supports_press = lambda *_: True
    runtime._cfstr = lambda _text: 999
    runtime._retain = lambda elem: elem
    runtime._release = lambda elem: released.append(elem) if elem else None
    return runtime, released, pressed


def test_native_ax_keeps_local_group_text_and_buttons_bound_to_snapshot():
    runtime, _released, pressed = _mock_runtime()
    result = runtime.get_window_state(pid=1, window_id=0, query="允许|取消|Allow|sidebar.conversation.")
    assert result is not None
    assert result["truncated"] is False
    found = find_local_approval_button(result["tree_markdown"], result["snapshot_id"])
    assert found is not None and found[1] == "允许"

    click_res = runtime.click(found[0])
    assert click_res["ok"] is True
    assert pressed == [6]


def test_native_ax_reports_truncation_instead_of_implying_card_disappeared():
    runtime, _released, _pressed = _mock_runtime()
    result = runtime.get_window_state(pid=1, window_id=0, query="允许|取消|Allow", max_elements=2)
    assert result is not None
    assert result["truncated"] is True


def test_snapshot_eviction_releases_old_elements():
    runtime, released, _pressed = _mock_runtime()
    first = runtime._store_snapshot({1: 111})
    for idx in range(macos_ax._MAX_SNAPSHOTS):
        runtime._store_snapshot({1: 200 + idx})
    assert 111 in released
    assert runtime.click(f"{first}:1") == {"error": "snapshot or element expired"}


def test_click_validation_and_error_code():
    runtime, _released, _pressed = _mock_runtime()
    assert runtime.click("no-colon") == {"error": "invalid element_token"}
    assert runtime.click("snap:abc") == {"error": "invalid row index"}

    snap = runtime._store_snapshot({1: 42})
    runtime._asvc.AXUIElementPerformAction = lambda _elem, _action: -25200
    assert runtime.click(f"{snap}:1") == {"error": "AXPress failed (code=-25200)"}


def test_find_app_pids_prefers_bundle_id_and_falls_back_to_pgrep(monkeypatch):
    runtime, _released, _pressed = _mock_runtime()
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        if cmd[0] == "/usr/bin/lsappinfo":
            return subprocess.CompletedProcess(cmd, 0, stdout=b'"pid"=4321\n')
        return subprocess.CompletedProcess(cmd, 0, stdout=b"9876\n")

    monkeypatch.setattr(macos_ax.subprocess, "run", fake_run)
    assert runtime._find_app_pids("Gemini", bundle_id="com.google.Gemini") == [4321]
    assert calls[0][0] == "/usr/bin/lsappinfo"
    assert runtime._find_app_pids("Gemini") == [9876]
    assert calls[1][0] == "/usr/bin/pgrep"


def test_check_accessibility_status_non_macos(monkeypatch):
    monkeypatch.setattr(macos_ax.sys, "platform", "linux")
    status = macos_ax.check_accessibility_status()
    assert status["macos"] is False
    assert status["ready"] is False
    assert status["accessibility_trusted"] is False

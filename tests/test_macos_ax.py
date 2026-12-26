"""Offline unit tests for the native macOS ctypes AXUIElement backend."""

from __future__ import annotations

import collections
import subprocess
import threading
from types import SimpleNamespace

from gemini_auto_approver import macos_ax
from gemini_auto_approver.approver import find_approval_button, find_local_approval_button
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


def test_get_window_state_survives_cf_pointer_address_reuse_after_release():
    runtime, released, _pressed = _mock_runtime()
    free_pool: list[int] = []

    def release_to_pool(elem: int) -> None:
        if elem:
            released.append(elem)
            free_pool.append(elem)

    nodes = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Reuse"},
        2: {"AXRole": "AXGroup", "AXDescription": "First card"},
        3: {"AXRole": "AXButton", "AXTitle": "允许", "AXIdentifier": "tab_stop_允许"},
        4: {"AXRole": "AXGroup", "AXDescription": "Second card"},
        5: {"AXRole": "AXButton", "AXTitle": "取消", "AXIdentifier": "tab_stop_取消"},
    }
    arrays = {200: [1], 1001: [2, 4], 1002: [3], 1004: [5]}
    recycled = False

    def ax_attr(elem: int, attr: str):
        nonlocal recycled
        if attr == "AXWindows" and elem == 100:
            return 200
        if attr == "AXChildren":
            if elem == 2 and not recycled and free_pool:
                recycled = True
                reused_ref = free_pool.pop(0)
                arrays[1000 + reused_ref] = [3]
                return 1000 + reused_ref
            return 1000 + elem if 1000 + elem in arrays else None
        return None

    runtime._ax_attr = ax_attr
    runtime._ax_str = lambda elem, attr: nodes.get(elem, {}).get(attr, "")
    runtime._cf.CFArrayGetCount = lambda ref: len(arrays.get(ref.value, []))
    runtime._cf.CFArrayGetValueAtIndex = lambda ref, idx: arrays[ref.value][idx]
    runtime._release = release_to_pool

    result = runtime.get_window_state(pid=1, window_id=0, query="允许|取消")
    assert result is not None
    assert "允许" in result["tree_markdown"]
    assert "取消" in result["tree_markdown"]


def test_scroll_area_group_dfs_visits_newest_row_first_under_tight_budget():
    runtime, _released, _pressed = _mock_runtime()
    nodes: dict[int, dict[str, str]] = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Long Chat"},
        2: {"AXRole": "AXScrollArea"},
        3: {"AXRole": "AXGroup"},
    }
    arrays: dict[int, list[int]] = {200: [1], 1001: [2], 1002: [3]}
    next_id = 100

    row_ids: list[int] = []
    for r in range(35):
        row_id = next_id
        next_id += 1
        row_ids.append(row_id)
        nodes[row_id] = {"AXRole": "AXGroup", "AXDescription": f"Row {r}"}
        if r < 34:
            heavy_children = []
            for _ in range(4):
                child_id = next_id
                next_id += 1
                nodes[child_id] = {"AXRole": "AXStaticText", "AXValue": "Old turn"}
                heavy_children.append(child_id)
            arrays[1000 + row_id] = heavy_children
        else:
            card_id = next_id
            cancel_id = next_id + 1
            allow_id = next_id + 2
            next_id += 3
            nodes[card_id] = {
                "AXRole": "AXGroup",
                "AXDescription": "要授予对“train_a_model, gemini-web-mcp”的访问权限吗？",
            }
            nodes[cancel_id] = {"AXRole": "AXButton", "AXTitle": "取消", "AXIdentifier": "tab_stop_取消"}
            nodes[allow_id] = {"AXRole": "AXButton", "AXTitle": "允许", "AXIdentifier": "tab_stop_允许"}
            arrays[1000 + row_id] = [card_id]
            arrays[1000 + card_id] = [cancel_id, allow_id]

    arrays[1003] = row_ids
    runtime._ax_attr = lambda elem, attr: (
        200
        if attr == "AXWindows" and elem == 100
        else (1000 + elem if attr == "AXChildren" and 1000 + elem in arrays else None)
    )
    runtime._ax_str = lambda elem, attr: nodes.get(elem, {}).get(attr, "")
    runtime._cf.CFArrayGetCount = lambda ref: len(arrays.get(ref.value, []))
    runtime._cf.CFArrayGetValueAtIndex = lambda ref, idx: arrays[ref.value][idx]

    result = runtime.get_window_state(pid=1, window_id=0, query="允许|取消", max_elements=60)
    assert result is not None
    tree = result["tree_markdown"]
    assert "取消" in tree and "允许" in tree
    assert tree.index("取消") < tree.index("允许")
    found = find_approval_button(
        tree,
        result["snapshot_id"],
        approve_all_buttons=True,
        prefer_persistent_allow=True,
    )
    assert found is not None and found[1] == "允许"


def test_native_ax_bounds_large_sidebar_and_reads_conversation_tail():
    nodes: dict[int, dict[str, str]] = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Busy"},
        2: {"AXRole": "AXSplitGroup"},
        3: {"AXRole": "AXGroup"},  # sidebar
        4: {"AXRole": "AXOutline"},
        5: {"AXRole": "AXGroup"},  # conversation pane
        6: {"AXRole": "AXScrollArea"},
        7: {"AXRole": "AXGroup"},  # 80 historical turns + 1 active card at tail
    }
    arrays: dict[int, list[int]] = {
        200: [1],
        1001: [2],
        1002: [3, 5],
        1003: [4],
        1005: [6],
        1006: [7],
    }
    # 100 sidebar rows, only 2 visible
    sidebar_rows = list(range(2000, 2100))
    for r in sidebar_rows:
        nodes[r] = {"AXRole": "AXButton", "AXDescription": f"Chat {r}", "AXIdentifier": f"sidebar.conversation.c_{r}"}
    arrays[1004] = sidebar_rows
    visible_rows_ref = 9004
    arrays[visible_rows_ref] = sidebar_rows[:2]

    # 80 old conversation turns + active approval card at the end
    conv_children: list[int] = []
    for idx in range(80):
        nid = 3000 + idx
        nodes[nid] = {"AXRole": "AXStaticText", "AXValue": f"old turn {idx}"}
        conv_children.append(nid)
    card_group = 4000
    nodes[card_group] = {"AXRole": "AXGroup", "AXDescription": "要运行命令吗？"}
    nodes[4001] = {"AXRole": "AXButton", "AXDescription": "取消", "AXIdentifier": "tab_stop_取消"}
    nodes[4002] = {"AXRole": "AXButton", "AXDescription": "在此对话中允许"}
    arrays[1000 + card_group] = [4001, 4002]
    conv_children.append(card_group)
    arrays[1007] = conv_children

    runtime = NativeAXRuntime.__new__(NativeAXRuntime)
    runtime._cf_arr_tid = 1
    runtime._lock = threading.Lock()
    runtime._snapshots = collections.OrderedDict()
    runtime._asvc = SimpleNamespace(
        AXUIElementCreateApplication=lambda _pid: 100,
        AXUIElementPerformAction=lambda _elem, _action: 0,
    )
    runtime._cf = SimpleNamespace(
        CFGetTypeID=lambda _ref: 1,
        CFArrayGetCount=lambda ref: len(arrays[ref.value]),
        CFArrayGetValueAtIndex=lambda ref, index: arrays[ref.value][index],
    )

    def fake_ax_attr(elem, attr):
        if attr == "AXWindows":
            return 200 if elem == 100 else None
        if attr == "AXVisibleRows":
            return visible_rows_ref if elem == 4 else None
        if attr == "AXChildren":
            return 1000 + elem if 1000 + elem in arrays else None
        return None

    runtime._ax_attr = fake_ax_attr
    runtime._ax_str = lambda elem, attr: nodes.get(elem, {}).get(attr, "")
    runtime._ax_bool = lambda *_: True
    runtime._ax_supports_press = lambda *_: True
    runtime._cfstr = lambda _text: 999
    runtime._retain = lambda elem: elem
    runtime._release = lambda _elem: None

    result = runtime.get_window_state(
        pid=1,
        window_id=0,
        query="AXButton|sidebar.conversation.",
        max_elements=80,
        timeout_ms=5000,
    )
    assert result is not None
    assert result["truncated"] is False
    assert "在此对话中允许" in result["tree_markdown"]
    assert "c_2000" in result["tree_markdown"]
    assert "c_2099" not in result["tree_markdown"]


def test_find_app_pids_with_explicit_bundle_id_does_not_fallback_to_pgrep(monkeypatch):
    runtime, _released, _pressed = _mock_runtime()
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        if cmd[0] == "/usr/bin/lsappinfo":
            return subprocess.CompletedProcess(cmd, 1, stdout=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"9876\n")

    monkeypatch.setattr(macos_ax.subprocess, "run", fake_run)
    assert runtime._find_app_pids("Gemini", bundle_id="com.google.GeminiMacOS") == []
    assert [cmd[0] for cmd in calls] == ["/usr/bin/lsappinfo"]


def test_list_apps_preserves_none_when_frontmost_unreadable(monkeypatch):
    runtime, _released, _pressed = _mock_runtime()
    monkeypatch.setattr(runtime, "_find_app_pids", lambda _app, bundle_id=None: [42])
    runtime._ax_bool = lambda _elem, _attr: None
    result = runtime.list_apps("Gemini", bundle_id="com.google.GeminiMacOS")
    assert result == {
        "apps": [{"pid": 42, "name": "Gemini", "bundle_id": "com.google.GeminiMacOS", "active": None}]
    }


def test_native_ax_sanitizes_line_breaks_and_emits_traditional_chinese_delete_group():
    nodes: dict[int, dict[str, str]] = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Multi\r\nLine Title"},
        2: {"AXRole": "AXGroup", "AXDescription": "確認刪除此\n任務嗎？"},
        3: {"AXRole": "AXButton", "AXTitle": "Allow\r\nOnce"},
        4: {"AXRole": "AXButton", "AXDescription": "Cancel\nNow"},
        5: {"AXRole": "AXRadioButton", "AXTitle": "Option\rA"},
        6: {"AXRole": "AXStaticText", "AXValue": "Run on\r\nyour machine"},
    }
    arrays: dict[int, list[int]] = {200: [1], 1001: [2], 1002: [3, 4, 5, 6]}

    runtime = NativeAXRuntime.__new__(NativeAXRuntime)
    runtime._cf_arr_tid = 1
    runtime._lock = threading.Lock()
    runtime._snapshots = collections.OrderedDict()
    runtime._asvc = SimpleNamespace(
        AXUIElementCreateApplication=lambda _pid: 100,
        AXUIElementPerformAction=lambda _elem, _action: 0,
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
    runtime._release = lambda _elem: None

    result = runtime.get_window_state(pid=1, window_id=0, query="")
    assert result is not None
    tree = result["tree_markdown"]
    assert "\r" not in tree
    assert '- [0] AXWindow "Gemini - Multi Line Title"' in tree
    assert "- [1] AXGroup (確認刪除此 任務嗎？)" in tree
    assert 'AXButton "Allow Once"' in tree
    assert "AXButton (Cancel Now)" in tree
    assert "AXRadioButton (Option A)" in tree
    assert 'AXStaticText = "Run on your machine"' in tree
    # Every emitted line is properly structured (no broken continuation lines)
    assert all(line.lstrip().startswith("- ") for line in tree.splitlines())


def test_get_window_state_releases_retained_elements_on_base_exception():
    import pytest

    runtime, released, _pressed = _mock_runtime()
    orig_ax_str = runtime._ax_str

    def failing_ax_str(elem, attr):
        # Node 2 is a pressable sidebar button retained in retained_elements;
        # raise when visiting node 5 so both retained_elements (2) and queued (6) must be released.
        if elem == 5 and attr == "AXRole":
            raise RuntimeError("simulated traversal failure")
        return orig_ax_str(elem, attr)

    runtime._ax_str = failing_ax_str
    with pytest.raises(RuntimeError, match="simulated traversal failure"):
        runtime.get_window_state(pid=1, window_id=0, query="")

    # Node 2 was in retained_elements, node 5 was cur, node 6 was still queued: all must be released.
    assert 2 in released
    assert 5 in released
    assert 6 in released
    assert len(runtime._snapshots) == 0


def test_get_window_state_enforces_max_ax_depth_and_cycle_guard():
    nodes = {1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Deep"}}
    arrays = {200: [1], 1001: [11]}
    for depth in range(1, macos_ax._MAX_AX_DEPTH + 6):
        nid = 10 + depth
        nodes[nid] = {"AXRole": "AXGroup", "AXDescription": f"d{depth}"}
        arrays[1000 + nid] = [nid + 1]
    # Add a cycle back to node 12
    last_nid = 10 + macos_ax._MAX_AX_DEPTH + 5
    arrays[1000 + last_nid] = [12]

    runtime, released, _pressed = _mock_runtime()
    runtime._cf.CFArrayGetCount = lambda ref: len(arrays[ref.value])
    runtime._cf.CFArrayGetValueAtIndex = lambda ref, index: arrays[ref.value][index]
    runtime._ax_attr = lambda elem, attr: (
        (200 if elem == 100 else None)
        if attr == "AXWindows"
        else (1000 + elem if attr == "AXChildren" and 1000 + elem in arrays else None)
    )
    runtime._ax_str = lambda elem, attr: nodes.get(elem, {}).get(attr, "")

    result = runtime.get_window_state(pid=1, window_id=0, query="", max_elements=macos_ax._MAX_AX_DEPTH + 10)
    assert result is not None
    assert result["truncated"] is True
    assert f"d{macos_ax._MAX_AX_DEPTH + 5}" not in result["tree_markdown"]
    assert released


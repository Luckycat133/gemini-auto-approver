"""Tests for hot-path performance optimizations: lazy imports, FFI interning/pruning, and adaptive polling."""

from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from typing import Any

from gemini_auto_approver.approver_state import ApprovalAction, ScanResult, StallBackoffTracker
from gemini_auto_approver.ax_ffi import AXFFIBindings, _LiveScanFFICache
from gemini_auto_approver.ax_traversal import AXTreeTraverser
from gemini_auto_approver.card_matcher import LOCAL_CARD_QUERY


def test_lazy_imports_keep_cli_version_free_of_heavy_modules() -> None:
    code = (
        "import sys, gemini_auto_approver, gemini_auto_approver.cli as cli\n"
        "try:\n"
        "    cli.main(['--version'])\n"
        "except SystemExit as e:\n"
        "    assert e.code == 0\n"
        "heavy = [m for m in ('ctypes', 'urllib', 'ssl', 'gemini_auto_approver.app_health', "
        "'gemini_auto_approver.macos_ax', 'gemini_auto_approver.card_regexes') if m in sys.modules]\n"
        "assert not heavy, f'Unexpected heavy imports: {heavy}'\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr + res.stdout
    assert "gemini-auto-approve" in res.stdout


def test_ax_ffi_interns_attribute_cfstring_keys() -> None:
    created: list[bytes] = []
    released: list[int] = []
    next_ref = [1000]

    def fake_cfstr(_alloc: Any, raw: bytes, _enc: int) -> int:
        created.append(raw)
        next_ref[0] += 1
        return next_ref[0]

    ffi = AXFFIBindings.__new__(AXFFIBindings)
    ffi._cf = SimpleNamespace(
        CFStringCreateWithCString=fake_cfstr,
        CFRelease=lambda ref: released.append(ref.value),
    )
    ffi._asvc = SimpleNamespace(
        AXUIElementCopyAttributeValue=lambda _elem, _key, _out: -25212,
        AXUIElementPerformAction=lambda _elem, _key: 0,
    )
    ffi._cf_key_cache = {}

    for _ in range(10):
        ffi._ax_attr(1, "AXRole")
        ffi._ax_attr(2, "AXTitle")
        ffi._perform_press(3)

    # Each distinct key created exactly once and never churned via CFRelease
    assert created == [b"AXRole", b"AXTitle", b"AXPress"]
    assert released == []


def test_live_scan_ffi_cache_memoizes_and_evicts_on_release() -> None:
    calls: list[tuple[int, str]] = []
    values = {(1, "AXRole"): "AXButton"}

    raw = SimpleNamespace(
        _ax_str=lambda elem, attr: (calls.append((elem, attr)), values.get((elem, attr), ""))[1],
        _release=lambda _ref: None,
    )
    cache = _LiveScanFFICache(raw)
    assert cache._ax_str(1, "AXRole") == "AXButton"
    assert cache._ax_str(1, "AXRole") == "AXButton"
    assert len(calls) == 1

    # Releasing elem 1 evicts cached attributes so pointer reuse returns fresh value
    cache._release(1)
    values[(1, "AXRole")] = "AXGroup"
    assert cache._ax_str(1, "AXRole") == "AXGroup"
    assert len(calls) == 2


def test_traverser_prunes_chrome_button_groups_and_non_conversation_outline_buttons() -> None:
    nodes: dict[int, dict[str, Any]] = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Chat", "children": [2, 10]},
        2: {"AXRole": "AXGroup", "children": [3, 4]},
        3: {"AXRole": "AXStaticText", "AXValue": "Old turn prose"},
        4: {"AXRole": "AXGroup", "children": [5, 6]},
        5: {"AXRole": "AXButton", "AXTitle": "Copy response", "AXIdentifier": "copy-button", "pressable": True},
        6: {"AXRole": "AXButton", "AXTitle": "Good response", "AXIdentifier": "thumb-up", "pressable": True},
        10: {"AXRole": "AXOutline", "visible_rows": [11, 12]},
        11: {"AXRole": "AXButton", "AXTitle": "Notebooks", "AXIdentifier": "notebooks/1", "pressable": True},
        12: {
            "AXRole": "AXButton",
            "AXDescription": "Chat",
            "AXIdentifier": "sidebar.conversation.c_chat",
            "pressable": True,
        },
    }
    str_calls: list[tuple[int, str]] = []
    arrays: dict[int, list[int]] = {}
    next_arr = [9000]

    def ax_attr(elem: int, attr: str) -> int | None:
        key = "children" if attr == "AXChildren" else ("visible_rows" if attr == "AXVisibleRows" else None)
        vals = nodes.get(elem, {}).get(key) if key else None
        if not vals:
            return None
        next_arr[0] += 1
        arrays[next_arr[0]] = list(vals)
        return next_arr[0]

    ffi = SimpleNamespace(
        _retain=lambda ref: ref,
        _release=lambda _ref: None,
        _is_cf_array=lambda ref: ref in arrays,
        _array_count=lambda ref: len(arrays[ref]),
        _array_item=lambda ref, i: arrays[ref][i],
        _ax_attr=ax_attr,
        _ax_str=lambda elem, attr: (str_calls.append((elem, attr)), nodes.get(elem, {}).get(attr, ""))[1],
        _ax_bool=lambda *_: True,
        _ax_supports_press=lambda *_: True,
    )
    res = AXTreeTraverser(ffi).collect_window_state(1, query=LOCAL_CARD_QUERY, store_snapshot=lambda _m: "s1")  # type: ignore[arg-type]
    assert "copy-button" not in res["tree_markdown"]
    assert "notebooks/1" not in res["tree_markdown"]
    assert "c_chat" in res["tree_markdown"]
    # Non-conversation outline button 11 skipped AXTitle & AXDescription completely
    assert (11, "AXTitle") not in str_calls
    assert (11, "AXDescription") not in str_calls
    # Pruned chrome group 4 never fetched AXDescription or AXTitle when popped
    assert (4, "AXDescription") not in str_calls


def test_stall_backoff_tracker_adaptive_active_burst_and_idle_decay() -> None:
    tracker = StallBackoffTracker(poll_interval=3.0, backoff_cap=15.0, active_poll_interval=0.35, active_burst_ticks=2)
    idle = ScanResult(windows_scanned=1)
    approved = ScanResult(
        windows_scanned=1,
        actions=[ApprovalAction(pid=1, window_id=0, element_token="s1:2", button_label="allow", clicked=True)],
    )
    stalled = ScanResult(windows_scanned=0, skipped_reasons=["window_state_unavailable"])

    # Idle stays at full poll_interval
    assert tracker.next_sleep(idle) == 3.0
    # After approval, bursts fast for active_burst_ticks then decays back to idle
    assert tracker.next_sleep(approved) == 0.35
    assert tracker.next_sleep(idle) == 0.35
    assert tracker.next_sleep(idle) == 3.0
    # Stall cancels active burst and applies exponential backoff
    assert tracker.next_sleep(approved) == 0.35
    assert tracker.next_sleep(stalled) == 6.0

"""Unit tests for Wave 3 optimizations: PID caching, AX IPC dedup, unverified cooldown, and watch logging."""

from __future__ import annotations

import logging
import re
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from gemini_auto_approver import cli, macos_ax, macos_ax_runtime
from gemini_auto_approver.approver import MacGeminiApprover
from gemini_auto_approver.approver_state import (
    STALL_SKIP_REASONS,
    WARNED_SKIP_REASONS,
    ApproverConfig,
    ScanResult,
    WatchWarningThrottler,
)
from gemini_auto_approver.ax_traversal import AXTreeTraverser
from gemini_auto_approver.card_matcher import COMBINED_QUERY, current_conversation_id
from gemini_auto_approver.macos_ax import NativeAXRuntime


class _CountingFFI:
    def __init__(self, nodes: dict[int, dict[str, Any]]) -> None:
        self.nodes = nodes
        self.str_calls: list[tuple[int, str]] = []
        self.bool_calls: list[tuple[int, str]] = []
        self.press_calls: list[int] = []
        self._next_array = 9000
        self._arrays: dict[int, list[int]] = {}

    def _retain(self, ref: int | None) -> int | None:
        return ref

    def _release(self, ref: int | None) -> None:
        pass

    def _is_cf_array(self, ref: int | None) -> bool:
        return bool(ref and ref in self._arrays)

    def _array_count(self, arr_ref: int) -> int:
        return len(self._arrays.get(arr_ref, []))

    def _array_item(self, arr_ref: int, idx: int) -> int:
        return self._arrays[arr_ref][idx]

    def _ax_attr(self, elem: int, attr: str) -> int | None:
        if attr == "AXChildren":
            children = self.nodes.get(elem, {}).get("children")
            if not children:
                return None
            aid = self._next_array
            self._next_array += 1
            self._arrays[aid] = list(children)
            return aid
        if attr == "AXVisibleRows":
            rows = self.nodes.get(elem, {}).get("visible_rows")
            if not rows:
                return None
            aid = self._next_array
            self._next_array += 1
            self._arrays[aid] = list(rows)
            return aid
        return None

    def _ax_str(self, elem: int, attr: str) -> str:
        self.str_calls.append((elem, attr))
        val = self.nodes.get(elem, {}).get(attr, "")
        return val if isinstance(val, str) else ""

    def _ax_bool(self, elem: int, attr: str) -> bool | None:
        self.bool_calls.append((elem, attr))
        return bool(self.nodes.get(elem, {}).get("enabled", True))

    def _ax_supports_press(self, elem: int) -> bool:
        self.press_calls.append(elem)
        return bool(self.nodes.get(elem, {}).get("pressable", True))


def test_native_ax_pid_cache_reuses_live_pids_and_invalidates_on_exit_ttl_and_ax_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    alive_pids = {4321}
    pgrep_calls: list[list[str]] = []
    discovered_pids = [[4321], [5432], [6543]]

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        pgrep_calls.append(cmd)
        batch = discovered_pids.pop(0) if discovered_pids else [6543]
        return subprocess.CompletedProcess(cmd, 0, stdout=(" ".join(str(p) for p in batch) + "\n").encode("utf-8"))

    def fake_kill(pid: int, sig: int) -> None:
        assert sig == 0
        if pid not in alive_pids:
            raise ProcessLookupError(pid)

    monkeypatch.setattr(macos_ax.subprocess, "run", fake_run)
    monkeypatch.setattr(macos_ax_runtime.os, "kill", fake_kill)
    monkeypatch.setattr(macos_ax_runtime.time, "monotonic", lambda: clock[0])

    rt = NativeAXRuntime(ffi=SimpleNamespace(_release=lambda _r: None), pid_cache_ttl_seconds=8.0)  # type: ignore[arg-type]
    # First discovery spawns pgrep
    assert rt._find_app_pids("Gemini") == [4321]
    assert len(pgrep_calls) == 1

    # Within TTL while alive -> cache hit, zero extra pgrep calls
    clock[0] = 104.0
    assert rt._find_app_pids("Gemini") == [4321]
    assert len(pgrep_calls) == 1

    # Process exits -> os.kill fails -> immediate invalidation & rediscovery
    alive_pids.clear()
    alive_pids.add(5432)
    assert rt._find_app_pids("Gemini") == [5432]
    assert len(pgrep_calls) == 2

    # TTL expires -> rediscovery
    alive_pids.add(6543)
    clock[0] = 120.0
    assert rt._find_app_pids("Gemini") == [6543]
    assert len(pgrep_calls) == 3

    # clear_pid_cache() forces fresh probe
    rt.clear_pid_cache("Gemini")
    assert rt._find_app_pids("Gemini") == [6543]
    assert len(pgrep_calls) == 4


def test_list_windows_invalidates_stale_cached_pid_and_reprobes_on_empty_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [10.0]
    pgrep_calls = 0
    pids_seq = [[111], [222]]

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        nonlocal pgrep_calls
        pgrep_calls += 1
        batch = pids_seq.pop(0) if pids_seq else [222]
        return subprocess.CompletedProcess(cmd, 0, stdout=(f"{batch[0]}\n").encode())

    monkeypatch.setattr(macos_ax.subprocess, "run", fake_run)
    monkeypatch.setattr(macos_ax_runtime.os, "kill", lambda _pid, _sig: None)
    monkeypatch.setattr(macos_ax_runtime.time, "monotonic", lambda: clock[0])

    # PID 111 has no windows (e.g. crashed/restarted), PID 222 has window 1
    fake_ffi = SimpleNamespace(
        _create_application=lambda pid: pid,
        _ax_attr=lambda elem, attr: 900 if (elem == 222 and attr == "AXWindows") else None,
        _is_cf_array=lambda ref: ref == 900,
        _array_count=lambda _ref: 1,
        _array_item=lambda _ref, _idx: 901,
        _ax_size=lambda _ref: (1200.0, 800.0),
        _ax_str=lambda _ref, _attr: "Gemini - Live",
        _release=lambda _ref: None,
    )
    rt = NativeAXRuntime(ffi=fake_ffi, pid_cache_ttl_seconds=8.0)  # type: ignore[arg-type]
    rt._retry_sleep = lambda _s: None  # type: ignore[attr-defined]
    # Seed cache with stale PID 111
    assert rt._find_app_pids("Gemini") == [111]
    assert pgrep_calls == 1

    # list_windows hits empty windows for cached PID 111, invalidates cache, and immediately re-discovers PID 222
    res = rt.list_windows("Gemini")
    assert pgrep_calls == 2
    assert len(res["windows"]) == 1
    assert res["windows"][0]["pid"] == 222


def test_traverser_avoids_duplicate_ipc_on_unlabeled_group_and_idle_sidebar_rows() -> None:
    nodes: dict[int, dict[str, Any]] = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Active Chat", "children": [2, 10]},
        # Unlabeled AXGroup (card container) inspected by card_group_label
        2: {"AXRole": "AXGroup", "children": [3, 4, 5]},
        3: {"AXRole": "AXStaticText", "AXValue": "Allow Gemini on your machine?"},
        4: {"AXRole": "AXButton", "AXTitle": "Cancel", "pressable": True},
        5: {"AXRole": "AXButton", "AXTitle": "Allow", "pressable": True},
        # AXOutline sidebar with 3 rows: active row, needs-attention row, and idle row
        10: {"AXRole": "AXOutline", "visible_rows": [11, 12, 13]},
        11: {
            "AXRole": "AXButton",
            "AXDescription": "Active Chat",
            "AXIdentifier": "sidebar.conversation.c_active",
            "pressable": True,
        },
        12: {
            "AXRole": "AXButton",
            "AXDescription": "Other Chat, needs attention",
            "AXIdentifier": "sidebar.conversation.c_attn",
            "pressable": True,
        },
        13: {
            "AXRole": "AXButton",
            "AXDescription": "Idle Old Chat",
            "AXIdentifier": "sidebar.conversation.c_idle",
            "pressable": True,
        },
    }
    ffi = _CountingFFI(nodes)
    traverser = AXTreeTraverser(ffi)  # type: ignore[arg-type]
    retained_snaps: list[dict[int, int]] = []

    res = traverser.collect_window_state(
        1,
        query=COMBINED_QUERY,
        store_snapshot=lambda m: (retained_snaps.append(m), "snap-1")[1],
    )
    tree = res["tree_markdown"]

    # 1. Each child of unlabeled AXGroup 2 had AXRole queried ONLY ONCE (reused from card_group_label cache)
    assert ffi.str_calls.count((3, "AXRole")) == 1
    assert ffi.str_calls.count((4, "AXRole")) == 1
    assert ffi.str_calls.count((5, "AXRole")) == 1
    # And AXStaticText node 3's AXValue was queried ONLY ONCE
    assert ffi.str_calls.count((3, "AXValue")) == 1

    # 2. Idle sidebar row 13 skipped AXEnabled and _ax_supports_press IPC completely
    assert (13, "AXEnabled") not in ffi.bool_calls
    assert 13 not in ffi.press_calls
    assert "c_idle" in tree

    # 3. Active row 11 and needs-attention row 12 WERE probed and remain clickable/bindable
    assert (11, "AXEnabled") in ffi.bool_calls
    assert 11 in ffi.press_calls
    assert (12, "AXEnabled") in ffi.bool_calls
    assert 12 in ffi.press_calls
    assert current_conversation_id(tree) == "c_active"

    # 4. Targeted chat_id in query DOES probe that specific idle sidebar row
    ffi_target = _CountingFFI(nodes)
    AXTreeTraverser(ffi_target).collect_window_state(  # type: ignore[arg-type]
        1,
        query=f"{COMBINED_QUERY}|c_idle",
        store_snapshot=lambda _m: "snap-2",
    )
    assert (13, "AXEnabled") in ffi_target.bool_calls
    assert 13 in ffi_target.press_calls


def test_unverified_click_cooldown_prevents_hammering_but_allows_new_cards_and_expiry() -> None:
    windows = {"windows": [{"pid": 100, "window_id": 0, "layer": 0, "bounds": {"width": 1200}}]}
    card_a = (
        '- [0] AXWindow "Gemini - Build"\n'
        "  - AXGroup (Run command)\n"
        '    - AXStaticText = "Run npm test on your machine"\n'
        '    - [1] AXButton "Cancel" [actions=press]\n'
        '    - [2] AXButton "Allow" [actions=press]\n'
    )
    card_b = (
        '- [0] AXWindow "Gemini - Build"\n'
        "  - AXGroup (Run command)\n"
        '    - AXStaticText = "Run pytest on your machine"\n'
        '    - [1] AXButton "Cancel" [actions=press]\n'
        '    - [2] AXButton "Allow" [actions=press]\n'
    )

    class StuckBackend:
        def __init__(self) -> None:
            self.tree = card_a
            self.clicks: list[str] = []
            self.snap_seq = 0

        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return windows

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": [{"pid": 100, "active": False}]}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            self.snap_seq += 1
            return {"snapshot_id": f"s{self.snap_seq}", "tree_markdown": self.tree, "truncated": False}

        def click(self, token: str) -> dict[str, Any]:
            self.clicks.append(token)
            return {"ok": True}

    clock = [1000.0]
    backend = StuckBackend()
    approver = MacGeminiApprover(
        ApproverConfig(verify_dismissal=True, verify_delay_seconds=0.0, unverified_cooldown_seconds=30.0),
        backend=backend,
        sleep_fn=lambda _s: None,
        clock_fn=lambda: clock[0],
    )

    # First scan clicks card_a, verification sees it still present -> verified_dismissed=False -> enters cooldown
    r1 = approver.scan_and_approve_once()
    assert len(r1.actions) == 1
    assert r1.actions[0].clicked is True
    assert r1.actions[0].verified_dismissed is False
    assert len(backend.clicks) == 1

    # Next scan 3s later -> cooled down, zero extra clicks!
    clock[0] = 1003.0
    r2 = approver.scan_and_approve_once()
    assert r2.actions == []
    assert "unverified_click_cooldown" in r2.skipped_reasons
    assert len(backend.clicks) == 1

    # Genuinely NEW card_b in the same chat -> clicked immediately despite card_a cooldown!
    backend.tree = card_b
    clock[0] = 1006.0
    r3 = approver.scan_and_approve_once()
    assert len(r3.actions) == 1
    assert len(backend.clicks) == 2

    # Back to card_a after 30s cooldown expires -> retried!
    backend.tree = card_a
    clock[0] = 1031.0
    r4 = approver.scan_and_approve_once()
    assert len(r4.actions) == 1
    assert len(backend.clicks) == 3

    # Verify dismissed=True cards never enter cooldown (can be clicked again immediately)
    class DismissingBackend:
        def __init__(self) -> None:
            self.clicks = 0
            self.reads = 0

        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return windows

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": [{"pid": 100, "active": False}]}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any]:
            self.reads += 1
            # Odd reads return card_a, even reads (verification) show card dismissed
            tree = card_a if self.reads % 2 == 1 else '- [0] AXWindow "Gemini - Build"'
            return {"snapshot_id": f"d{self.reads}", "tree_markdown": tree, "truncated": False}

        def click(self, token: str) -> dict[str, Any]:
            self.clicks += 1
            return {"ok": True}

    d_backend = DismissingBackend()
    d_approver = MacGeminiApprover(
        ApproverConfig(verify_dismissal=True, verify_delay_seconds=0.0, unverified_cooldown_seconds=30.0),
        backend=d_backend,
        sleep_fn=lambda _s: None,
        clock_fn=lambda: 2000.0,
    )
    first = d_approver.scan_and_approve_once()
    second = d_approver.scan_and_approve_once()
    assert first.actions[0].verified_dismissed is True
    assert second.actions[0].verified_dismissed is True
    assert d_backend.clicks == 2


def test_warned_skip_reasons_watch_exception_callback_and_timestamped_stderr_logging(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. model_downgraded_to_helium & secondary_window_unavailable are warned, without making secondary a stall
    assert "model_downgraded_to_helium" in WARNED_SKIP_REASONS
    assert "secondary_window_unavailable" in WARNED_SKIP_REASONS
    assert "secondary_window_unavailable" not in STALL_SKIP_REASONS

    throttler = WatchWarningThrottler(cooldown_seconds=300.0)
    due = throttler.due_reasons(["model_downgraded_to_helium", "secondary_window_unavailable"], now=10.0)
    assert due == ("model_downgraded_to_helium", "secondary_window_unavailable")
    assert throttler.due_reasons(["model_downgraded_to_helium", "secondary_window_unavailable"], now=20.0) == ()

    # 2. Transient scan exceptions in watch() still invoke on_scan(result)
    class FailingBackend:
        def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            raise RuntimeError("transient ax boom")

        def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any]:
            return {"apps": []}

        def get_window_state(self, **kwargs: Any) -> dict[str, Any] | None:
            return None

        def click(self, element_token: str) -> dict[str, Any] | None:
            return None

    seen_results: list[ScanResult] = []
    approver = MacGeminiApprover(ApproverConfig(), backend=FailingBackend(), sleep_fn=lambda _s: None)
    approver.watch(interval=1.0, max_iterations=1, on_scan=seen_results.append)
    assert len(seen_results) == 1
    assert seen_results[0].skipped_reasons == ["window_state_unavailable"]

    # 3. _configure_watch_logging emits timestamped lines to stderr (idempotently) and leaves stdout empty
    pkg_logger = cli._configure_watch_logging()
    cli._configure_watch_logging()
    watch_handlers = [h for h in pkg_logger.handlers if getattr(h, "_gemini_watch_handler", False)]
    assert len(watch_handlers) == 1

    logging.getLogger("gemini_auto_approver.model_guard").warning("Refusing auto-approval: test downgrade")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert re.search(
        r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] WARNING gemini_auto_approver\.model_guard: Refusing auto-approval",
        captured.err,
        re.MULTILINE,
    )

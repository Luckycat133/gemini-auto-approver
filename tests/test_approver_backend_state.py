"""Offline unit tests for MacGeminiApprover, button matching, safety rules, and watch loop."""

from __future__ import annotations

from typing import Any

from gemini_auto_approver.approver import (
    ApproverConfig,
    MacGeminiApprover,
)


def _build_tree(
    title: str = "Other",
    *,
    local: bool = True,
    pending: bool = True,
    local_phrase: str = "Allow Gemini to run Run Script on your machine?",
    other_title: str = "Other",
    delete_group: bool = False,
) -> str:
    tree = (
        f'- [0] AXWindow "Gemini - {title}" [actions=[raise]]\n'
        f"  - [10] AXButton (“{other_title}”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n"
        "  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n"
    )
    if pending and title == "Scheduled":
        if delete_group:
            tree += "  - [19] AXGroup (确认删除此任务吗？)\n"
        tree += "  - AXGroup (要运行“Run Script”吗？)\n"
        if local:
            tree += f'    - AXStaticText = "{local_phrase}"\n'
        tree += (
            "    - [20] AXButton (取消，键盘快捷键为 Escape) [id=tab_stop_取消 actions=[press]]\n"
            "    - [21] AXButton (允许，键盘快捷键为 Command Return) [id=tab_stop_允许 actions=[press]]\n"
        )
    return tree


class MockAXBackend:
    """Stateful in-memory AXBackend for deterministic offline testing."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        self.clicks: list[int] = []
        self.snapshots = 0

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        if self.state.get("no_windows"):
            return {"windows": []}
        return {
            "windows": [
                {"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080, "height": 720}},
            ]
        }

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        return {"apps": [{"pid": 1, "name": app_name, "bundle_id": bundle_id, "active": self.state["active"]}]}

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str,
        max_elements: int,
        timeout_ms: int,
    ) -> dict[str, Any] | None:
        self.snapshots += 1
        tree = _build_tree(
            self.state["title"],
            local=self.state["local"],
            pending=self.state["pending"],
            local_phrase=self.state["local_phrase"],
            other_title=self.state.get("other_title", "Other"),
            delete_group=self.state.get("delete_group", False),
        )
        terms = [t for t in query.casefold().split("|") if t]
        filtered = "\n".join(
            line
            for line in tree.splitlines()
            if "AXStaticText" not in line or not terms or any(term in line.casefold() for term in terms)
        )
        return {
            "snapshot_id": f"s{self.snapshots}",
            "truncated": self.state["truncated"],
            "tree_markdown": filtered,
        }

    def click(self, element_token: str) -> dict[str, Any] | None:
        row = int(element_token.rsplit(":", 1)[-1])
        self.clicks.append(row)
        if row == 11:
            self.state["title"] = "Scheduled"
        elif row == 10:
            self.state["title"] = self.state.get("other_title", "Other")
        elif row == 21 and not self.state.get("ineffective_click"):
            self.state["pending"] = False
        return {"ok": True, "delivery_mode": "background"}


def _make_state(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "Other",
        "other_title": "Other",
        "local": True,
        "pending": True,
        "active": False,
        "truncated": False,
        "local_phrase": "Allow Gemini to run Run Script on your machine?",
    }
    base.update(overrides)
    return base


def test_watch_loop_runs_bounded_iterations():
    state = _make_state(title="Scheduled")
    backend = MockAXBackend(state)
    sleeps: list[float] = []
    seen: list[int] = []
    approver = MacGeminiApprover(
        ApproverConfig(switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=sleeps.append,
    )
    total = approver.watch(
        interval=1.5,
        max_iterations=2,
        on_scan=lambda res: seen.append(res.approved_count),
    )
    assert total == 1
    assert seen == [1, 0]
    assert sleeps == [1.5]


def test_query_enforcing_backend_verifies_sidebar_local_and_extra_labels():
    class QueryEnforcingBackend:
        def __init__(self, *, active_chat: str, card_lines: list[str], ineffective: bool = False) -> None:
            self.active_chat = active_chat
            self.card_lines = card_lines
            self.ineffective = ineffective
            self.pending = True
            self.clicks: list[int] = []
            self.queries: list[str] = []
            self.snapshots = 0

        def list_windows(self, app_name: str, bundle_id: str | None = None):
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "active": False}]}

        def get_window_state(self, *, pid: int, window_id: int, query: str, max_elements: int, timeout_ms: int):
            self.snapshots += 1
            self.queries.append(query)
            title = "Other" if self.active_chat == "c_other" else "Scheduled"
            lines = [
                f'- [0] AXWindow "Gemini - {title}" [actions=[raise]]',
                "  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]",
                "  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]",
            ]
            if self.pending and self.active_chat == "c_scheduled":
                lines.extend(self.card_lines)
            terms = [t.strip().casefold() for t in query.split("|") if t.strip()]

            def _matches(line: str) -> bool:
                if "AXGroup" in line or not terms:
                    return True
                low = line.casefold()
                return any(term in low for term in terms)

            filtered = "\n".join(line for line in lines if _matches(line))
            return {"snapshot_id": f"s{self.snapshots}", "truncated": False, "tree_markdown": filtered}

        def click(self, element_token: str):
            row = int(element_token.rsplit(":", 1)[1])
            self.clicks.append(row)
            if row == 11:
                self.active_chat = "c_scheduled"
            elif row == 21 and not self.ineffective:
                self.pending = False
            return {"ok": True}

    # 1. Sidebar switch with require_local=False and approve_all_buttons=True on Japanese card:
    #    Previously chat_id != None forced LOCAL_CARD_QUERY during verify, dropping Japanese buttons.
    jp_card = [
        "  - AXGroup (確認)",
        "    - [20] AXButton (キャンセル) [actions=[press]]",
        "    - [21] AXButton (常に許可) [actions=[press]]",
    ]
    jp_backend = QueryEnforcingBackend(active_chat="c_other", card_lines=jp_card, ineffective=True)
    jp_approver = MacGeminiApprover(
        ApproverConfig(
            require_local_context=False,
            approve_all_buttons=True,
            prefer_persistent_allow=True,
            switch_delay_seconds=0,
            verify_delay_seconds=0,
        ),
        backend=jp_backend,
        sleep_fn=lambda _s: None,
    )
    jp_res = jp_approver.scan_and_approve_once()
    assert jp_backend.clicks == [11, 21]
    assert jp_res.matched_count == 1
    # Because verify query kept ALL_BUTTONS_QUERY (AXButton), ineffective click is properly detected!
    assert jp_res.actions[0].verified_dismissed is False
    assert all("AXButton" in q and "sidebar.conversation." in q for q in jp_backend.queries)
    assert all("on your" not in q for q in jp_backend.queries)

    # 2. Local mode + approve_all_buttons=True must include both AXButton AND local static text phrases.
    local_jp_card = [
        "  - AXGroup (Run Script?)",
        '    - AXStaticText = "Allow Gemini to run Run Script on your machine?"',
        "    - [20] AXButton (キャンセル) [actions=[press]]",
        "    - [21] AXButton (常に許可) [actions=[press]]",
    ]
    local_backend = QueryEnforcingBackend(active_chat="c_scheduled", card_lines=local_jp_card)
    local_approver = MacGeminiApprover(
        ApproverConfig(
            require_local_context=True,
            approve_all_buttons=True,
            switch_delay_seconds=0,
            verify_delay_seconds=0,
        ),
        backend=local_backend,
        sleep_fn=lambda _s: None,
    )
    local_res = local_approver.scan_and_approve_once()
    assert local_res.approved_count == 1
    assert local_res.actions[0].verified_dismissed is True
    assert all("AXButton" in q and "on your" in q for q in local_backend.queries)

    # 3. Configured extra_* labels are appended to queries even when approve_all/prefer_persistent are False.
    extra_card = [
        "  - AXGroup (Run Script?)",
        '    - AXStaticText = "Allow Gemini to run Run Script on your machine?"',
        "    - [20] AXButton (NoWay) [actions=[press]]",
        "    - [21] AXButton (GoNow) [actions=[press]]",
    ]
    extra_backend = QueryEnforcingBackend(active_chat="c_scheduled", card_lines=extra_card, ineffective=True)
    extra_approver = MacGeminiApprover(
        ApproverConfig(
            require_local_context=True,
            extra_deny=("NoWay",),
            extra_allow=("GoNow",),
            switch_delay_seconds=0,
            verify_delay_seconds=0,
        ),
        backend=extra_backend,
        sleep_fn=lambda _s: None,
    )
    extra_res = extra_approver.scan_and_approve_once()
    assert extra_backend.clicks == [21]
    assert extra_res.actions[0].verified_dismissed is False
    assert all("GoNow" in q and "NoWay" in q for q in extra_backend.queries)


def test_bounded_approval_dedup_cache():
    from gemini_auto_approver.approver_state import ApprovalDedupCache

    cache = ApprovalDedupCache(max_entries=3)
    cache.record("a", now=10.0)
    cache.record("b", now=11.0)
    cache.record("c", now=12.0)
    cache.record("d", now=13.0)
    assert len(cache) == 3
    assert cache.seen_recently("a", ttl_seconds=60.0, now=14.0) is False
    assert cache.seen_recently("d", ttl_seconds=60.0, now=14.0) is True
    assert cache.seen_recently("d", ttl_seconds=1.0, now=20.0) is False


def test_native_ax_backend_runner_returns_native_ax_tool() -> None:
    from gemini_auto_approver.approver_sidebar import NativeAXBackend
    from gemini_auto_approver.macos_ax import run_native_ax_tool

    backend = NativeAXBackend()
    runner = backend._runner()
    assert callable(runner)
    assert runner is run_native_ax_tool


def test_native_ax_backend_honors_approver_monkeypatch(monkeypatch) -> None:
    from gemini_auto_approver import approver as approver_mod
    from gemini_auto_approver.approver_sidebar import NativeAXBackend

    calls: list[tuple[str, dict[str, object]]] = []

    def fake_runner(tool: str, payload: dict[str, object]) -> dict[str, object]:
        calls.append((tool, payload))
        return {"windows": [{"id": 1}]}

    monkeypatch.setattr(approver_mod, "run_native_ax_tool", fake_runner)
    backend = NativeAXBackend()
    assert backend._runner() is fake_runner
    result = backend.list_windows("Gemini", bundle_id="com.google.Gemini")
    assert result == {"windows": [{"id": 1}]}
    assert calls == [("list_windows", {"app": "Gemini", "bundle_id": "com.google.Gemini"})]


def test_watch_backoff_reaches_90s_at_1s_interval_and_handles_ax_unavailable():
    class _StallingBackend:
        def __init__(self, *, mode: str) -> None:
            self.mode = mode
            self.calls = 0

        def list_windows(self, app_name: str, bundle_id: str | None = None):
            self.calls += 1
            if self.mode == "ax_unavailable" and self.calls <= 8:
                return None
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "active": False}]}

        def get_window_state(self, **kwargs):
            return {
                "snapshot_id": f"s{self.calls}",
                "truncated": self.mode == "truncated" and self.calls <= 8,
                "tree_markdown": '- [0] AXWindow "Gemini - Chat"\n',
            }

        def click(self, element_token: str):
            return {"ok": True}

    sleeps_trunc: list[float] = []
    approver_trunc = MacGeminiApprover(
        ApproverConfig(verify_dismissal=False),
        backend=_StallingBackend(mode="truncated"),
        sleep_fn=sleeps_trunc.append,
    )
    approver_trunc.watch(interval=1.0, max_iterations=10, max_backoff_seconds=90.0)
    # 8 truncated stalls -> 2, 4, 8, 16, 32, 64, 90, 90; 9th clean scan resets to 1.0; 10th exits
    assert sleeps_trunc == [2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 90.0, 90.0, 1.0]

    sleeps_unavail: list[float] = []
    approver_unavail = MacGeminiApprover(
        ApproverConfig(verify_dismissal=False),
        backend=_StallingBackend(mode="ax_unavailable"),
        sleep_fn=sleeps_unavail.append,
    )
    approver_unavail.watch(interval=1.0, max_iterations=10, max_backoff_seconds=90.0)
    assert sleeps_unavail == [2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 90.0, 90.0, 1.0]


def test_watch_warning_throttler_and_candidate_missing_local_context():
    from gemini_auto_approver.approver_state import WatchWarningThrottler

    throttler = WatchWarningThrottler(cooldown_seconds=60.0)
    assert throttler.due_reasons(["missing_local_machine_context"], now=100.0) == ()
    emitted_first = throttler.due_reasons(
        [
            "local_group_or_safety_rejected",
            "delete_group_rejected",
            "candidate_missing_local_machine_context",
        ],
        now=100.0,
    )
    assert emitted_first == (
        "local_group_or_safety_rejected",
        "delete_group_rejected",
        "candidate_missing_local_machine_context",
    )
    assert throttler.due_reasons(["local_group_or_safety_rejected"], now=130.0) == ()
    assert throttler.due_reasons(["local_group_or_safety_rejected"], now=161.0) == ("local_group_or_safety_rejected",)

    class _SidebarMissingContextBackend:
        def list_windows(self, app_name: str, bundle_id: str | None = None):
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080, "height": 720}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "active": False}]}

        def get_window_state(self, *, pid: int, window_id: int, query: str, max_elements: int, timeout_ms: int):
            return {
                "snapshot_id": "s1",
                "truncated": False,
                "tree_markdown": (
                    '- [0] AXWindow "Gemini - Other"\n'
                    "  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n"
                ),
            }

        def click(self, element_token: str):
            return {"ok": True, "delivery_mode": "background"}

    approver = MacGeminiApprover(
        ApproverConfig(require_local_context=True, verify_dismissal=False),
        backend=_SidebarMissingContextBackend(),
    )
    result = approver.scan_and_approve_once()
    assert "candidate_missing_local_machine_context" in result.skipped_reasons

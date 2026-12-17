"""Offline unit tests for MacGeminiApprover, button matching, safety rules, and watch loop."""

from __future__ import annotations

from typing import Any

import pytest

from gemini_auto_approver.approver import (
    ApproverConfig,
    MacGeminiApprover,
    find_approval_button,
    find_local_approval_button,
    sidebar_title_matches,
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
        f'  - [10] AXButton (“{other_title}”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n'
        '  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n'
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


def test_find_approval_button_priority_and_paired_deny_requirement():
    tree = (
        '- [0] AXWindow "Gemini - Test"\n'
        '  - [1] AXButton "Cancel" [actions=press]\n'
        '  - [2] AXButton "Always allow" [actions=press]\n'
        '  - [3] AXButton "Allow" [actions=press]\n'
        '  - [4] AXButton "Allow once" [actions=press]\n'
    )
    assert find_approval_button(tree, "s1") == ("s1:2", "always allow")

    no_deny = '- [0] AXWindow "Gemini"\n  - [3] AXButton "Allow" [actions=press]\n'
    assert find_approval_button(no_deny, "s1") is None

    disabled = (
        '- [0] AXWindow "Gemini"\n'
        '  - [1] AXButton "Cancel" [actions=press]\n'
        '  - [2] AXButton "Allow" [actions=press disabled=true]\n'
    )
    assert find_approval_button(disabled, "s1") is None


def test_delete_group_is_rejected_by_default():
    tree = (
        '- [0] AXWindow "Gemini - Cleanup"\n'
        '  - [5] AXGroup (Delete this task?)\n'
        '  - [6] AXButton "Cancel" [actions=press]\n'
        '  - [7] AXButton "Allow" [actions=press]\n'
    )
    assert find_approval_button(tree, "s1") is None
    assert find_approval_button(tree, "s1", allow_delete_group=True) == ("s1:7", "allow")


def test_historical_local_tool_header_does_not_authorize_other_group():
    tree = (
        "- AXGroup (Run Script?)\n"
        '  - AXStaticText = "Allow Gemini to run Run Script on your machine?"\n'
        "- AXGroup (Connect account?)\n"
        "  - [20] AXButton (取消) [actions=[press]]\n"
        "  - [21] AXButton (允许) [actions=[press]]\n"
    )
    assert find_approval_button(tree, "s1") is not None
    assert find_local_approval_button(tree, "s1") is None

    wrapped = "- AXGroup (Conversation)\n" + "\n".join("  " + line for line in tree.splitlines())
    assert find_local_approval_button(wrapped, "s1") is None

    same_group = tree.replace("AXGroup (Connect account?)", "AXGroup (Run Script?)")
    assert find_local_approval_button(same_group, "s1") == ("s1:21", "允许")


def test_scheduled_mac_task_approves_via_sidebar_and_restores_tab():
    state = _make_state()
    backend = MockAXBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(restore_tab=True, switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once(target_chat_id="c_scheduled")
    assert backend.clicks == [11, 21, 10]
    assert state["title"] == "Other" and state["pending"] is False
    assert res.approved_count == 1
    assert res.actions[0].verified_dismissed is True
    assert res.actions[0].via_sidebar is True


def test_prefix_title_does_not_false_match_sidebar_row():
    assert sidebar_title_matches("“Scheduled Other”，需要注意", "Scheduled") is False
    state = _make_state(title="Sched", other_title="Sched")
    backend = MockAXBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(restore_tab=True, switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once(target_chat_id="c_scheduled")
    assert backend.clicks == [11, 21, 10]
    assert res.approved_count == 1


@pytest.mark.parametrize("case", ["not_local", "truncated", "foreground_other", "delete_group"])
def test_scheduled_mac_task_refuses_unsafe_or_unverified_card(case: str):
    overrides: dict[str, Any] = {}
    if case == "not_local":
        overrides["local"] = False
    elif case == "truncated":
        overrides["truncated"] = True
    elif case == "foreground_other":
        overrides["active"] = True
    elif case == "delete_group":
        overrides["delete_group"] = True
        overrides["title"] = "Scheduled"
    state = _make_state(**overrides)
    backend = MockAXBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once(target_chat_id="c_scheduled")
    assert 21 not in backend.clicks
    assert res.approved_count == 0


def test_ineffective_click_is_detected_by_dismissal_verification():
    state = _make_state(
        title="Scheduled",
        local_phrase="Gemini 将在您的电脑上运行此工具",
        ineffective_click=True,
    )
    backend = MockAXBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once(target_chat_id="c_scheduled")
    assert backend.clicks == [21]
    assert res.matched_count == 1
    assert res.approved_count == 0
    assert res.actions[0].verified_dismissed is False
    assert state["pending"] is True


def test_dry_run_matches_without_clicking_approval_button():
    state = _make_state(title="Scheduled")
    backend = MockAXBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(dry_run=True, switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once()
    assert backend.clicks == []
    assert res.matched_count == 1
    assert res.approved_count == 0
    assert res.actions[0].dry_run is True
    assert res.actions[0].clicked is False


def test_general_scan_approves_background_sidebar_needs_attention():
    state = _make_state(title="Other", active=False)
    backend = MockAXBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(restore_tab=True, switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once()
    assert backend.clicks == [11, 21, 10]
    assert res.approved_count == 1
    assert res.actions[0].chat_id == "c_scheduled"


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


def test_truncated_active_chat_still_switches_to_untruncated_sidebar_chat():
    state = _make_state(title="Other", active=False, truncated=True)

    class SwitchingBackend(MockAXBackend):
        def click(self, element_token: str):
            res = super().click(element_token)
            if element_token.endswith(":11"):
                # Switched away from the huge truncated chat to the shorter pending chat.
                self.state["truncated"] = False
            return res

    backend = SwitchingBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(restore_tab=False, switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once()
    assert backend.clicks == [11, 21]
    assert res.approved_count == 1
    assert res.actions[0].chat_id == "c_scheduled"
    assert "tree_truncated" in res.skipped_reasons


@pytest.mark.parametrize("bad_active", [None, 0, "false", ""])
def test_is_frontmost_fails_closed_when_active_is_not_bool(bad_active: Any):
    state = _make_state(title="Other", active=bad_active)
    backend = MockAXBackend(state)
    approver = MacGeminiApprover(
        ApproverConfig(switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    assert approver._is_frontmost(1) is True
    res = approver.scan_and_approve_once()
    assert backend.clicks == []
    assert "app_frontmost_skip_sidebar_switch" in res.skipped_reasons


def test_restore_tab_and_multi_candidate_refresh_work_when_truncated():
    class MultiCandidateBackend:
        def __init__(self) -> None:
            self.active_chat = "c_other"
            self.clicks: list[int] = []
            self.snapshots = 0

        def list_windows(self, app_name: str, bundle_id: str | None = None):
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080, "height": 720}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "name": app_name, "bundle_id": bundle_id, "active": False}]}

        def get_window_state(self, *, pid: int, window_id: int, query: str, max_elements: int, timeout_ms: int):
            self.snapshots += 1
            title = {"c_other": "Other", "c_first": "First", "c_second": "Second"}[self.active_chat]
            tree = (
                f'- [0] AXWindow "Gemini - {title}"\n'
                '  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n'
                '  - [11] AXButton (“First”，需要注意) [id=sidebar.conversation.c_first actions=[press]]\n'
                '  - [12] AXButton (“Second”，需要注意) [id=sidebar.conversation.c_second actions=[press]]\n'
            )
            if self.active_chat == "c_second" and 21 not in self.clicks:
                tree += (
                    "  - AXGroup (要运行命令吗？)\n"
                    '    - AXStaticText = "Allow Gemini to run command on your machine?"\n'
                    "    - [20] AXButton (取消) [actions=[press]]\n"
                    "    - [21] AXButton (允许) [actions=[press]]\n"
                )
            # Active chat "Other" and candidate "First" are truncated; "Second" is untruncated.
            # Refresh for c_second (while on c_first) and restore query (if truncated) must still work.
            truncated = self.active_chat in {"c_other", "c_first"} or query == "Other"
            return {"snapshot_id": f"s{self.snapshots}", "truncated": truncated, "tree_markdown": tree}

        def click(self, element_token: str):
            row = int(element_token.rsplit(":", 1)[-1])
            self.clicks.append(row)
            if row == 10:
                self.active_chat = "c_other"
            elif row == 11:
                self.active_chat = "c_first"
            elif row == 12:
                self.active_chat = "c_second"
            return {"ok": True}

    backend = MultiCandidateBackend()
    approver = MacGeminiApprover(
        ApproverConfig(restore_tab=True, switch_delay_seconds=0, verify_delay_seconds=0),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once()
    # Switched to c_first (11, truncated -> skipped approval), refreshed & switched to c_second (12),
    # approved (21), and restored c_other (10) even though restore query returned truncated=True.
    assert backend.clicks == [11, 12, 21, 10]
    assert backend.active_chat == "c_other"
    assert res.approved_count == 1
    assert res.actions[0].chat_id == "c_second"


def test_skip_sidebar_reasons_only_appended_when_candidates_exist():
    no_candidate_tree = (
        '- [0] AXWindow "Gemini - Other"\n'
        '  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n'
    )

    class IdleBackend(MockAXBackend):
        def get_window_state(self, **kwargs):
            self.snapshots += 1
            return {"snapshot_id": f"s{self.snapshots}", "truncated": False, "tree_markdown": no_candidate_tree}

    for dry_run, active in [(True, False), (False, True)]:
        backend = IdleBackend(_make_state(active=active))
        approver = MacGeminiApprover(
            ApproverConfig(dry_run=dry_run, switch_delay_seconds=0, verify_delay_seconds=0),
            backend=backend,
            sleep_fn=lambda _s: None,
        )
        res = approver.scan_and_approve_once()
        assert "dry_run_skip_sidebar_switch" not in res.skipped_reasons
        assert "app_frontmost_skip_sidebar_switch" not in res.skipped_reasons

    # When a matching sidebar candidate exists, the appropriate skip reason is recorded.
    dry_backend = MockAXBackend(_make_state(title="Other", active=False))
    dry_res = MacGeminiApprover(ApproverConfig(dry_run=True), backend=dry_backend).scan_and_approve_once()
    assert "dry_run_skip_sidebar_switch" in dry_res.skipped_reasons

    front_backend = MockAXBackend(_make_state(title="Other", active=True))
    front_res = MacGeminiApprover(ApproverConfig(), backend=front_backend).scan_and_approve_once()
    assert "app_frontmost_skip_sidebar_switch" in front_res.skipped_reasons


def test_find_local_approval_button_forwards_extra_and_mode_options():
    tree = (
        '- [0] AXWindow "Gemini - Scheduled"\n'
        '  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n'
        "  - AXGroup (要运行命令吗？)\n"
        '    - AXStaticText = "在您的电脑上运行"\n'
        "    - [20] AXButton (取消) [actions=[press]]\n"
        "    - [21] AXButton (允许一次) [actions=[press]]\n"
        "    - [22] AXButton (在此对话中允许) [actions=[press]]\n"
    )
    assert find_local_approval_button(tree, "s1", prefer_persistent_allow=True) == ("s1:22", "在此对话中允许")
    assert find_local_approval_button(
        tree, "s1", prefer_persistent_allow=True, ignore_labels=frozenset({"在此对话中允许"})
    ) == ("s1:21", "允许一次")

    custom_tree = (
        '- [0] AXWindow "Gemini - Scheduled"\n'
        '  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n'
        "  - AXGroup (Run Script?)\n"
        '    - AXStaticText = "Allow Gemini to run Run Script on your machine?"\n'
        "    - [20] AXButton (NoWay) [actions=[press]]\n"
        "    - [21] AXButton (GoNow) [actions=[press]]\n"
    )
    assert find_local_approval_button(custom_tree, "s2") is None
    assert find_local_approval_button(
        custom_tree,
        "s2",
        extra_deny=frozenset({"noway"}),
        extra_allow=frozenset({"gonow"}),
    ) == ("s2:21", "gonow")
    assert find_local_approval_button(
        custom_tree,
        "s2",
        extra_deny=frozenset({"noway"}),
        approve_all_buttons=True,
    ) == ("s2:21", "gonow")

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
        "  - [5] AXGroup (Delete this task?)\n"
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


@pytest.mark.parametrize("bad_active", [None, 1, 0, "true", "false"])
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

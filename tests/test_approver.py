"""Offline unit tests for MacGeminiApprover, button matching, safety rules, and watch loop."""

from __future__ import annotations

from typing import Any

import pytest

from gemini_auto_approver.approver import (
    ApproverConfig,
    MacGeminiApprover,
    find_approval_button,
    find_local_approval_button,
    parse_ax_buttons,
    parse_sidebar_conversations,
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


def test_press_action_regex_rejects_wordpress_and_express_labels_without_press_action():
    tree = (
        '- [0] AXWindow "Gemini - WordPress"\n'
        '  - [10] AXButton (“WordPress”，需要注意) [id=sidebar.conversation.c_wp actions=[show_menu]]\n'
        '  - [11] AXButton (“Express”，需要注意) [id=sidebar.conversation.c_exp]\n'
        '  - [12] AXButton (“RealChat”，需要注意) [id=sidebar.conversation.c_real actions=[show_menu, press]]\n'
        '  - [13] AXButton (“CuaChat”，需要注意) [id=sidebar.conversation.c_cua, press]\n'
        '  - [20] AXButton (Cancel) [actions=[press]]\n'
        '  - [21] AXButton (WordPress) [actions=[show_menu]]\n'
        '  - [22] AXButton (Express) [id=btn_express]\n'
        '  - [23] AXButton (Allow) [actions=press]\n'
        '  - [24] AXButton (允许一次) [press]\n'
    )
    assert parse_ax_buttons(tree) == [(20, "cancel"), (23, "allow"), (24, "允许一次")]
    assert parse_sidebar_conversations(tree) == [
        (12, "c_real", "“RealChat”，需要注意"),
        (13, "c_cua", "“CuaChat”，需要注意"),
    ]


def test_local_mode_skips_question_groups_and_guards_positional_fallback():
    question_tree = (
        '- [0] AXWindow "Gemini - Scheduled"\n'
        '  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n'
        "  - AXGroup (要运行命令吗？)\n"
        '    - AXStaticText = "在您的电脑上运行"\n'
        "    - [15] AXRadioButton (Option A)\n"
        "    - [20] AXButton (取消) [actions=[press]]\n"
        "    - [21] AXButton (允许) [actions=[press]]\n"
    )
    assert find_local_approval_button(question_tree, "s1", approve_all_buttons=True, skip_questions=True) is None
    assert find_local_approval_button(question_tree, "s1", approve_all_buttons=True, skip_questions=False) == (
        "s1:21",
        "允许",
    )

    # MacGeminiApprover forwards skip_questions through _local_label_kwargs()
    class _StaticBackend:
        def __init__(self, tree: str) -> None:
            self.tree = tree
            self.clicks: list[int] = []

        def list_windows(self, app_name: str, bundle_id: str | None = None):
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "active": False}]}

        def get_window_state(self, **kwargs):
            return {"snapshot_id": "s1", "truncated": False, "tree_markdown": self.tree}

        def click(self, element_token: str):
            self.clicks.append(int(element_token.rsplit(":", 1)[1]))
            return {"ok": True}

    q_backend = _StaticBackend(question_tree)
    q_approver = MacGeminiApprover(
        ApproverConfig(require_local_context=True, approve_all_buttons=True, skip_questions=True),
        backend=q_backend,
    )
    q_res = q_approver.scan_and_approve_once()
    assert q_res.approved_count == 0
    assert q_backend.clicks == []

    # Positional fallback is guarded by 2 <= len(group_buttons) <= 4 (5 buttons must not trigger positional fallback)
    noisy_tree = (
        '- [0] AXWindow "Gemini - Scheduled"\n'
        '  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n'
        "  - AXGroup (Run Script?)\n"
        '    - AXStaticText = "Allow Gemini to run Run Script on your machine?"\n'
        "    - [20] AXButton (Cancel) [actions=[press]]\n"
        "    - [21] AXButton (Deny) [actions=[press]]\n"
        "    - [22] AXButton (Reject) [actions=[press]]\n"
        "    - [23] AXButton (CustomFoo) [actions=[press]]\n"
        "    - [24] AXButton (CustomBar) [actions=[press]]\n"
    )
    assert find_local_approval_button(noisy_tree, "s2", approve_all_buttons=True) is None


def test_local_app_blender_and_folder_skip_cards_approve_while_questions_stay_skipped():
    # Real Blender local-app permission card (title is "Blender", body says "要允许 Gemini 使用...")
    blender_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        '  - [11] AXButton (“洪荒项目策划案评估”，需要注意) [id=sidebar.conversation.c_hh actions=[press]]\n'
        "  - AXGroup (Blender)\n"
        '    - AXStaticText = "要允许 Gemini 使用“blender setup lighting”吗？"\n'
        '    - AXStaticText = "选择允许 Gemini 在此应用上执行操作，无需再询问。"\n'
        '    - [20] AXButton "始终允许" [actions=press]\n'
        '    - [21] AXButton "允许一次" [actions=press]\n'
        '    - [22] AXButton "不允许" [actions=press]\n'
    )
    assert find_local_approval_button(
        blender_tree, "s1", prefer_persistent_allow=True, approve_all_buttons=True
    ) == ("s1:20", "始终允许")

    # Real folder-access card with ["允许", "跳过"] buttons (must NOT be misclassified as a question!)
    folder_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        "  - AXGroup (关联文件夹)\n"
        '    - AXStaticText = "允许访问以下文件夹： /Users/demo/Documents/DevProjects"\n'
        '    - [30] AXButton "允许" [actions=press]\n'
        '    - [31] AXButton "跳过" [actions=press]\n'
    )
    assert find_local_approval_button(
        folder_tree, "s2", prefer_persistent_allow=True, approve_all_buttons=True
    ) == ("s2:30", "允许")

    # Flat/unwrapped native AX tail card (no AXGroup wrapper around static text & buttons)
    flat_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        '  - [10] AXButton (更多操作) [actions=press]\n'
        '  - AXStaticText = "要允许 Gemini 在你的设备上搜索文件和文件夹名称以查找相关文件夹吗？"\n'
        '  - [40] AXButton "允许" [actions=press]\n'
        '  - [41] AXButton "跳过" [actions=press]\n'
    )
    assert find_local_approval_button(
        flat_tree, "s3", prefer_persistent_allow=True, approve_all_buttons=True
    ) == ("s3:40", "允许")

    # Multi-option user question with Skip must STILL be skipped!
    multi_q = (
        '- [0] AXWindow "Gemini - Q"\n'
        "  - AXGroup (要允许 Gemini 使用哪种方案？)\n"
        '    - [50] AXButton "方案 A" [actions=press]\n'
        '    - [51] AXButton "方案 B" [actions=press]\n'
        '    - [52] AXButton "跳过" [actions=press]\n'
    )
    assert find_local_approval_button(
        multi_q, "s4", prefer_persistent_allow=True, approve_all_buttons=True, skip_questions=True
    ) is None

    # Real sandbox "运行命令" card flagged as potentially unsafe inside a Mac-bound conversation
    sandbox_cmd_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        '  - [27] AXButton (“洪荒项目策划案评估”，需要注意) [id=sidebar.conversation.c_hh actions=press]\n'
        "  - AXGroup (正在等待输入)\n"
        '    - AXStaticText = "运行命令 · 允许"\n'
        "    - AXGroup (运行命令)\n"
        '      - AXStaticText = "This action has been flagged as potentially unsafe."\n'
        '      - AXStaticText = "命令"\n'
        '      - AXStaticText = "请审核你认为可能敏感的操作和信息。了解相关风险"\n'
        "      - [70] AXButton (不允许) [id=tab_stop_不允许 actions=press]\n"
        "      - [71] AXButton (允许) [id=tab_stop_允许 actions=press]\n"
    )
    assert find_local_approval_button(
        sandbox_cmd_tree, "s5", prefer_persistent_allow=True, approve_all_buttons=True
    ) == ("s5:71", "允许")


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
                '  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]',
                '  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]',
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


def test_state_atomic_write_permissions_symlink_recovery_and_bounded_dedup(tmp_path):
    import os
    import stat

    from gemini_auto_approver.approver_state import (
        ApprovalDedupCache,
        SymlinkSecurityError,
        load_json_safe,
        save_json_atomic,
    )

    state_file = tmp_path / "nested" / "state.json"
    payload = {"history": [f"item-{i}" for i in range(20)], "meta": {f"k{i}": i for i in range(20)}}
    save_json_atomic(state_file, payload, max_entries=5)

    parent_mode = stat.S_IMODE(os.stat(state_file.parent).st_mode)
    file_mode = stat.S_IMODE(os.stat(state_file).st_mode)
    assert parent_mode == 0o700
    assert file_mode == 0o600

    loaded = load_json_safe(state_file)
    assert len(loaded["history"]) == 5
    assert len(loaded["meta"]) == 5

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    assert load_json_safe(corrupt, default={"ok": True}) == {"ok": True}

    link = tmp_path / "link.json"
    link.symlink_to(state_file)
    assert load_json_safe(link, default={"safe": True}) == {"safe": True}
    with pytest.raises(SymlinkSecurityError):
        save_json_atomic(link, {"x": 1})

    cache = ApprovalDedupCache(max_entries=3)
    cache.record("a", now=10.0)
    cache.record("b", now=11.0)
    cache.record("c", now=12.0)
    cache.record("d", now=13.0)
    assert len(cache) == 3
    assert cache.seen_recently("a", ttl_seconds=60.0, now=14.0) is False
    assert cache.seen_recently("d", ttl_seconds=60.0, now=14.0) is True
    assert cache.seen_recently("d", ttl_seconds=1.0, now=20.0) is False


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


def test_sidebar_switch_waits_for_delayed_chat_render_and_approves():
    """Slow Gemini.app renders (old title on poll 1, empty target on poll 2, card on poll 3) still approve."""

    class _DelayedRenderBackend:
        def __init__(self) -> None:
            self.switched = False
            self.polls_after_switch = 0
            self.clicks: list[str] = []

        def list_windows(self, app_name: str, bundle_id: str | None = None):
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080, "height": 720}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "name": app_name, "bundle_id": bundle_id, "active": False}]}

        def get_window_state(self, **kwargs):
            if not self.switched:
                return {
                    "snapshot_id": "s0",
                    "truncated": False,
                    "tree_markdown": _build_tree(title="Other", pending=False),
                }
            self.polls_after_switch += 1
            if self.polls_after_switch == 1:
                # Poll 1: window title still hasn't flipped
                return {
                    "snapshot_id": "s1",
                    "truncated": False,
                    "tree_markdown": _build_tree(title="Other", pending=False),
                }
            if self.polls_after_switch == 2:
                # Poll 2: title flipped to Scheduled, but card hasn't mounted yet
                return {
                    "snapshot_id": "s2",
                    "truncated": False,
                    "tree_markdown": _build_tree(title="Scheduled", pending=False),
                }
            # Poll 3: card finally mounted
            return {
                "snapshot_id": "s3",
                "truncated": False,
                "tree_markdown": _build_tree(title="Scheduled", pending=True),
            }

        def click(self, element_token: str):
            self.clicks.append(element_token)
            if element_token.endswith(":11"):
                self.switched = True
            return {"ok": True}

    backend = _DelayedRenderBackend()
    sleeps: list[float] = []
    approver = MacGeminiApprover(
        ApproverConfig(switch_delay_seconds=0.5, verify_dismissal=False, restore_tab=False),
        backend=backend,
        sleep_fn=sleeps.append,
    )
    res = approver.scan_and_approve_once()
    assert res.approved_count == 1
    assert res.actions[0].via_sidebar is True
    assert res.actions[0].button_label == "允许"
    assert backend.clicks == ["s0:11", "s3:21"]
    assert len(sleeps) == 3


def test_sidebar_switch_aborts_if_app_becomes_frontmost_mid_settle():
    class _FocusStealBackend:
        def __init__(self) -> None:
            self.active = False
            self.clicks: list[str] = []

        def list_windows(self, app_name: str, bundle_id: str | None = None):
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080, "height": 720}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "name": app_name, "bundle_id": bundle_id, "active": self.active}]}

        def get_window_state(self, **kwargs):
            if not self.clicks:
                tree = (
                    '- [0] AXWindow "Gemini - Other"\n'
                    '  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n'
                    '  - [11] AXButton (“Target”，需要注意) [id=sidebar.conversation.c_target actions=[press]]\n'
                )
                return {"snapshot_id": "s0", "truncated": False, "tree_markdown": tree}
            # User focuses Gemini.app while settle polling is running
            self.active = True
            tree = (
                '- [0] AXWindow "Gemini - Target"\n'
                '  - [11] AXButton (“Target”，需要注意) [id=sidebar.conversation.c_target actions=[press]]\n'
                "  - AXGroup (要运行命令吗？)\n"
                '    - AXStaticText = "Allow Gemini to run command on your machine?"\n'
                "    - [20] AXButton (取消) [actions=[press]]\n"
                "    - [21] AXButton (允许) [actions=[press]]\n"
            )
            return {"snapshot_id": "s1", "truncated": False, "tree_markdown": tree}

        def click(self, element_token: str):
            self.clicks.append(element_token)
            return {"ok": True}

    backend = _FocusStealBackend()
    approver = MacGeminiApprover(
        ApproverConfig(switch_delay_seconds=0, restore_tab=False),
        backend=backend,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once()
    assert res.approved_count == 0
    assert backend.clicks == ["s0:11"]
    assert "app_frontmost_skip_sidebar_switch" in res.skipped_reasons


def test_multi_candidate_prev_title_and_mid_settle_abort_and_unavailable():
    # 1) Candidate 2 waits for title flip away from Candidate 1's title (not stale orig_title)
    class _TwoCandidateDelayedBackend:
        def __init__(self) -> None:
            self.stage = "init"
            self.c2_polls = 0
            self.clicks: list[str] = []

        def list_windows(self, app_name: str, bundle_id: str | None = None):
            return {"windows": [{"pid": 1, "window_id": 2, "layer": 0, "bounds": {"width": 1080, "height": 720}}]}

        def list_apps(self, app_name: str, bundle_id: str | None = None):
            return {"apps": [{"pid": 1, "name": app_name, "bundle_id": bundle_id, "active": False}]}

        def _tree(self, title: str, *, pending_c2: bool = False) -> str:
            t = (
                f'- [0] AXWindow "Gemini - {title}"\n'
                '  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n'
                '  - [11] AXButton (“First”，需要注意) [id=sidebar.conversation.c_first actions=[press]]\n'
                '  - [12] AXButton (“Second”，需要注意) [id=sidebar.conversation.c_second actions=[press]]\n'
            )
            if pending_c2:
                t += (
                    "  - AXGroup (要运行命令吗？)\n"
                    '    - AXStaticText = "Allow Gemini to run command on your machine?"\n'
                    "    - [20] AXButton (取消) [actions=[press]]\n"
                    "    - [21] AXButton (允许) [actions=[press]]\n"
                )
            return t

        def get_window_state(self, *, query: str = "", **kwargs):
            if self.stage == "init":
                return {"snapshot_id": "s0", "truncated": False, "tree_markdown": self._tree("Other")}
            if self.stage == "c1":
                return {"snapshot_id": "s1", "truncated": False, "tree_markdown": self._tree("First")}
            self.c2_polls += 1
            if self.c2_polls == 1:
                # Still showing Candidate 1's title ("First") — must NOT treat "First" != "Other" as flipped!
                return {"snapshot_id": "s2", "truncated": False, "tree_markdown": self._tree("First")}
            return {"snapshot_id": "s3", "truncated": False, "tree_markdown": self._tree("Second", pending_c2=True)}

        def click(self, element_token: str):
            self.clicks.append(element_token)
            if element_token.endswith(":11"):
                self.stage = "c1"
            elif element_token.endswith(":12"):
                self.stage = "c2"
            return {"ok": True}

    b = _TwoCandidateDelayedBackend()
    approver = MacGeminiApprover(
        ApproverConfig(switch_delay_seconds=0.5, verify_dismissal=False, restore_tab=False),
        backend=b,
        sleep_fn=lambda _s: None,
    )
    res = approver.scan_and_approve_once()
    assert res.approved_count == 1
    assert res.actions[0].chat_id == "c_second"
    assert b.c2_polls == 2


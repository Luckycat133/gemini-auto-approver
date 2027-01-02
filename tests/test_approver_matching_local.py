"""Offline unit tests for MacGeminiApprover, button matching, safety rules, and watch loop."""

from __future__ import annotations

from typing import Any

from gemini_auto_approver.approver import (
    ApproverConfig,
    MacGeminiApprover,
    find_local_approval_button,
    parse_ax_buttons,
    parse_sidebar_conversations,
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
                "  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n"
                "  - [11] AXButton (“First”，需要注意) [id=sidebar.conversation.c_first actions=[press]]\n"
                "  - [12] AXButton (“Second”，需要注意) [id=sidebar.conversation.c_second actions=[press]]\n"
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
        "  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n"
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
        "  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n"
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
        "  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n"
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
        "  - [10] AXButton (“WordPress”，需要注意) [id=sidebar.conversation.c_wp actions=[show_menu]]\n"
        "  - [11] AXButton (“Express”，需要注意) [id=sidebar.conversation.c_exp]\n"
        "  - [12] AXButton (“RealChat”，需要注意) [id=sidebar.conversation.c_real actions=[show_menu, press]]\n"
        "  - [13] AXButton (“CuaChat”，需要注意) [id=sidebar.conversation.c_cua, press]\n"
        "  - [20] AXButton (Cancel) [actions=[press]]\n"
        "  - [21] AXButton (WordPress) [actions=[show_menu]]\n"
        "  - [22] AXButton (Express) [id=btn_express]\n"
        "  - [23] AXButton (Allow) [actions=press]\n"
        "  - [24] AXButton (允许一次) [press]\n"
    )
    assert parse_ax_buttons(tree) == [(20, "cancel"), (23, "allow"), (24, "允许一次")]
    assert parse_sidebar_conversations(tree) == [
        (12, "c_real", "“RealChat”，需要注意"),
        (13, "c_cua", "“CuaChat”，需要注意"),
    ]


def test_local_mode_skips_question_groups_and_guards_positional_fallback():
    question_tree = (
        '- [0] AXWindow "Gemini - Scheduled"\n'
        "  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n"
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
        "  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]\n"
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
        "  - [11] AXButton (“洪荒项目策划案评估”，需要注意) [id=sidebar.conversation.c_hh actions=[press]]\n"
        "  - AXGroup (Blender)\n"
        '    - AXStaticText = "要允许 Gemini 使用“blender setup lighting”吗？"\n'
        '    - AXStaticText = "选择允许 Gemini 在此应用上执行操作，无需再询问。"\n'
        '    - [20] AXButton "始终允许" [actions=press]\n'
        '    - [21] AXButton "允许一次" [actions=press]\n'
        '    - [22] AXButton "不允许" [actions=press]\n'
    )
    assert find_local_approval_button(blender_tree, "s1", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s1:20",
        "始终允许",
    )

    # Real folder-access card with ["允许", "跳过"] buttons (must NOT be misclassified as a question!)
    folder_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        "  - AXGroup (关联文件夹)\n"
        '    - AXStaticText = "允许访问以下文件夹： /Users/demo/Documents/DevProjects"\n'
        '    - [30] AXButton "允许" [actions=press]\n'
        '    - [31] AXButton "跳过" [actions=press]\n'
    )
    assert find_local_approval_button(folder_tree, "s2", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s2:30",
        "允许",
    )

    # Flat/unwrapped native AX tail card (no AXGroup wrapper around static text & buttons)
    flat_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        "  - [10] AXButton (更多操作) [actions=press]\n"
        '  - AXStaticText = "要允许 Gemini 在你的设备上搜索文件和文件夹名称以查找相关文件夹吗？"\n'
        '  - [40] AXButton "允许" [actions=press]\n'
        '  - [41] AXButton "跳过" [actions=press]\n'
    )
    assert find_local_approval_button(flat_tree, "s3", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s3:40",
        "允许",
    )

    # Multi-option user question with Skip must STILL be skipped!
    multi_q = (
        '- [0] AXWindow "Gemini - Q"\n'
        "  - AXGroup (要允许 Gemini 使用哪种方案？)\n"
        '    - [50] AXButton "方案 A" [actions=press]\n'
        '    - [51] AXButton "方案 B" [actions=press]\n'
        '    - [52] AXButton "跳过" [actions=press]\n'
    )
    assert (
        find_local_approval_button(
            multi_q, "s4", prefer_persistent_allow=True, approve_all_buttons=True, skip_questions=True
        )
        is None
    )

    # Real sandbox "运行命令" card flagged as potentially unsafe inside a Mac-bound conversation
    sandbox_cmd_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        "  - [27] AXButton (“洪荒项目策划案评估”，需要注意) [id=sidebar.conversation.c_hh actions=press]\n"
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


def test_extracted_submodules_direct_units():
    from gemini_auto_approver import card_guards, card_patterns, cli_format

    assert card_guards.is_excluded_approval_button("Allow", "allow") is False
    assert isinstance(card_guards.extract_card_groups("# Card\n- [Button: Allow]"), list)
    assert card_patterns.normalize_label("Allow once") == "allow once"
    assert cli_format._timestamp()


def test_grant_access_cards_locales_and_historical_exclusion():
    from gemini_auto_approver.card_matcher import LOCAL_QUERY_TERMS

    zh_cn_card = (
        '- [0] AXWindow "Gemini - Test"\n'
        '  - AXStaticText = "要授予对“\u2068Blender.app\u2069”的访问权限吗？"\n'
        '  - [10] AXButton "拒绝" [actions=press]\n'
        '  - [11] AXButton "允许" [actions=press]\n'
    )
    assert find_local_approval_button(zh_cn_card, "s1") == ("s1:11", "允许")

    zh_cn_persistent_card = (
        '- [0] AXWindow "Gemini - Test"\n'
        '  - AXStaticText = "要授予对“\u2068Blender.app\u2069”的访问权限吗？"\n'
        '  - [12] AXButton "取消" [actions=press]\n'
        '  - [13] AXButton "允许一次" [actions=press]\n'
        '  - [14] AXButton "始终允许" [actions=press]\n'
    )
    assert find_local_approval_button(zh_cn_persistent_card, "s2", prefer_persistent_allow=True) == (
        "s2:14",
        "始终允许",
    )

    zh_tw_card = (
        '- [0] AXWindow "Gemini - Test"\n'
        '  - AXStaticText = "要授予對「\u2068Blender.app\u2069」的存取權限嗎？"\n'
        '  - [20] AXButton "拒絕" [actions=press]\n'
        '  - [21] AXButton "允許" [actions=press]\n'
    )
    assert find_local_approval_button(zh_tw_card, "s3") == ("s3:21", "允許")

    en_card = (
        '- [0] AXWindow "Gemini - Test"\n'
        '  - AXStaticText = "Grant access to "Blender.app"?"\n'
        '  - [30] AXButton "Deny" [actions=press]\n'
        '  - [31] AXButton "Allow" [actions=press]\n'
    )
    assert find_local_approval_button(en_card, "s4") == ("s4:31", "allow")

    resolved_flat_tree = (
        '- [0] AXWindow "Gemini - Test"\n'
        '  - AXStaticText = "要授予对“\u2068Blender.app\u2069”的访问权限吗？ · 允许"\n'
        '  - [40] AXButton "取消" [actions=press]\n'
        '  - [41] AXButton "继续" [actions=press]\n'
    )
    assert find_local_approval_button(resolved_flat_tree, "s5") is None
    assert find_local_approval_button(resolved_flat_tree, "s5", approve_all_buttons=True) is None

    query_terms = set(LOCAL_QUERY_TERMS.split("|"))
    for sample in (
        "要授予对“Blender.app”的访问权限吗？",
        "要授予對「Blender.app」的存取權限嗎？",
        'Grant access to "Blender.app"?',
    ):
        folded = sample.casefold()
        assert any(term.casefold() in folded for term in query_terms)

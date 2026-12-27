"""Tests for multilingual buttons, persistent-allow priority, question skipping, and JSON config."""

from __future__ import annotations

import json

from gemini_auto_approver import cli
from gemini_auto_approver.approver import ApproverConfig, MacGeminiApprover, find_approval_button


class _SimpleBackend:
    def __init__(self, tree_markdown: str, *, snapshot_id: str = "snap") -> None:
        self.tree_markdown = tree_markdown
        self.snapshot_id = snapshot_id
        self.clicks: list[int] = []
        self.queries: list[str] = []

    def list_windows(self, app_name: str, bundle_id: str | None = None):
        return {"windows": [{"pid": 100, "window_id": 200, "layer": 0, "bounds": {"width": 900}}]}

    def list_apps(self, app_name: str, bundle_id: str | None = None):
        return {"apps": [{"pid": 100, "active": False}]}

    def get_window_state(self, *, pid: int, window_id: int, query: str, max_elements: int, timeout_ms: int):
        self.queries.append(query)
        return {"snapshot_id": self.snapshot_id, "tree_markdown": self.tree_markdown, "truncated": False}

    def click(self, element_token: str):
        self.clicks.append(int(element_token.rsplit(":", 1)[1]))
        return {"ok": True}


def test_three_button_card_picks_conversation_allow_without_local_text():
    tree = """- [0] AXWindow "Gemini - Tool Chat"
  - [10] AXGroup (工具授权)
    - [20] AXButton (取消) [actions=[press]]
    - [21] AXButton (允许一次) [actions=[press]]
    - [22] AXButton (在此对话中允许) [actions=[press]]"""
    found = find_approval_button(tree, "snap", prefer_persistent_allow=True, approve_all_buttons=True)
    assert found == ("snap:22", "在此对话中允许")


def test_three_button_card_picks_always_allow_over_conversation_allow():
    tree = """- [0] AXWindow "Gemini - Tool Chat"
  - [10] AXGroup (Tool Permission)
    - [20] AXButton (Deny) [actions=[press]]
    - [21] AXButton (Allow in this conversation) [actions=[press]]
    - [22] AXButton (Always allow) [actions=[press]]"""
    found = find_approval_button(tree, "snap", prefer_persistent_allow=True, approve_all_buttons=True)
    assert found == ("snap:22", "always allow")


def test_multilingual_and_extended_buttons_supported():
    ja_tree = """- [0] AXWindow "Gemini - JP"
  - [10] AXGroup (確認)
    - [20] AXButton (キャンセル) [actions=[press]]
    - [21] AXButton (1回のみ許可) [actions=[press]]
    - [22] AXButton (常に許可) [actions=[press]]"""
    assert find_approval_button(ja_tree, "s1", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s1:22",
        "常に許可",
    )

    ko_tree = """- [0] AXWindow "Gemini - KO"
  - [10] AXGroup (권한)
    - [20] AXButton (취소) [actions=[press]]
    - [21] AXButton (한 번만 허용) [actions=[press]]
    - [22] AXButton (이 대화에서 허용) [actions=[press]]"""
    assert find_approval_button(ko_tree, "s2", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s2:22",
        "이 대화에서 허용",
    )

    extended_tree = """- [0] AXWindow "Gemini - Send"
  - [10] AXGroup (发送邮件)
    - [20] AXButton (取消) [actions=[press]]
    - [21] AXButton (发送) [actions=[press]]"""
    assert find_approval_button(extended_tree, "s3", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s3:21",
        "发送",
    )


def test_unknown_language_three_button_card_uses_positional_fallback():
    tree = """- [0] AXWindow "Gemini - Unknown"
  - [10] AXGroup (Confirmation)
    - [20] AXButton (Cancel) [actions=[press]]
    - [21] AXButton (LokalniJednom) [actions=[press]]
    - [22] AXButton (LokalniUvek) [actions=[press]]"""
    found = find_approval_button(tree, "s4", prefer_persistent_allow=True, approve_all_buttons=True)
    assert found == ("s4:22", "lokalniuvek")


def test_question_cards_are_skipped_even_in_approve_all_mode():
    radio_question = """- [0] AXWindow "Gemini - Question"
  - [10] AXGroup (Which option?)
    - [11] AXRadioButton (Option A)
    - [12] AXRadioButton (Option B)
    - [20] AXButton (Cancel) [actions=[press]]
    - [21] AXButton (Confirm) [actions=[press]]"""
    assert find_approval_button(radio_question, "s5", prefer_persistent_allow=True, approve_all_buttons=True) is None

    skip_question = """- [0] AXWindow "Gemini - Clarify"
  - [10] AXGroup (Clarify)
    - [20] AXButton (Skip) [actions=[press]]
    - [21] AXButton (Continue) [actions=[press]]"""
    assert find_approval_button(skip_question, "s6", prefer_persistent_allow=True, approve_all_buttons=True) is None


def test_delete_group_controlled_by_config():
    tree = """- [0] AXWindow "Gemini - Delete"
  - [10] AXGroup (删除确认)
    - [20] AXButton (取消) [actions=[press]]
    - [21] AXButton (确认) [actions=[press]]"""
    assert (
        find_approval_button(
            tree, "s7", allow_delete_group=False, prefer_persistent_allow=True, approve_all_buttons=True
        )
        is None
    )
    assert find_approval_button(
        tree, "s7", allow_delete_group=True, prefer_persistent_allow=True, approve_all_buttons=True
    ) == ("s7:21", "确认")


def test_cli_loads_json_config_file(tmp_path, capsys):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "prefer_persistent_allow": True,
                "approve_all_buttons": True,
                "allow_delete_group": True,
                "skip_questions": True,
                "restore_tab": True,
                "extra_allow": ["立刻执行"],
            }
        ),
        encoding="utf-8",
    )
    tree = """- [0] AXWindow "Gemini - Custom"
  - [10] AXGroup (删除并执行)
    - [20] AXButton (取消) [actions=[press]]
    - [21] AXButton (立刻执行) [actions=[press]]"""
    backend = _SimpleBackend(tree, snapshot_id="s8")
    exit_code = cli.main(["once", "--config", str(cfg_file), "--no-verify", "--json"], backend=backend)
    assert exit_code == 0
    assert backend.clicks == [21]
    payload = json.loads(capsys.readouterr().out)
    assert payload["approved_count"] == 1
    assert payload["actions"][0]["button_label"] == "立刻执行"


def test_approver_uses_language_agnostic_query_when_approve_all_enabled():
    tree = """- [0] AXWindow "Gemini - JP"
  - [10] AXGroup (確認)
    - [20] AXButton (キャンセル) [actions=[press]]
    - [21] AXButton (常に許可) [actions=[press]]"""
    backend = _SimpleBackend(tree, snapshot_id="s9")
    approver = MacGeminiApprover(
        ApproverConfig(prefer_persistent_allow=True, approve_all_buttons=True, verify_dismissal=False),
        backend=backend,
    )
    res = approver.scan_and_approve_once()
    assert res.approved_count == 1
    assert backend.clicks == [21]
    assert "AXButton" in backend.queries[0]


def test_model_selector_and_chrome_buttons_are_never_matched_even_with_approve_all():
    composer_with_cancel = """- [0] AXWindow "Gemini - Chat"
  - [10] AXGroup (Composer)
    - [11] AXButton (取消) [actions=[press]]
    - [12] AXButton (Neon，选择模型) [id=tab_stop_model_selector actions=[press]]
    - [13] AXButton (Hydrogen) [actions=[press]]
    - [14] AXButton (日常帮助) [actions=[press]]
    - [15] AXButton (自动) [actions=[press]]
    - [16] AXButton (使用麦克风 (⌘D)) [id=mic_button actions=[press]]"""
    assert (
        find_approval_button(
            composer_with_cancel,
            "s10",
            prefer_persistent_allow=True,
            approve_all_buttons=True,
        )
        is None
    )

    popover_menu = """- [0] AXWindow "Gemini - Chat"
  - [10] AXGroup (选择模型)
    - [20] AXButton (取消) [actions=[press]]
    - [21] AXButton (Hydrogen) [actions=[press]]
    - [22] AXButton (Carbon) [actions=[press]]
    - [23] AXButton (Helium) [actions=[press]]
    - [24] AXButton (氦) [actions=[press]]"""
    assert (
        find_approval_button(
            popover_menu,
            "s11",
            prefer_persistent_allow=True,
            approve_all_buttons=True,
        )
        is None
    )


def test_repeated_named_group_chunks_still_match_multi_button_card():
    split_tree = """- [0] AXWindow "Gemini - Native"
  - AXGroup (工具授权)
    - [1] AXButton (取消) [actions=press]
  - AXGroup (工具授权)
    - [2] AXButton (允许一次) [actions=press]
  - AXGroup (工具授权)
    - [3] AXButton (在此对话中允许) [actions=press]"""
    assert find_approval_button(split_tree, "s12", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s12:3",
        "在此对话中允许",
    )


def test_auto_backend_prefers_native_when_trusted(monkeypatch, tmp_path, capsys):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"backend": "auto"}), encoding="utf-8")
    monkeypatch.setattr(cli, "native_macos_ax_available", lambda: True)
    monkeypatch.setattr(
        cli,
        "check_accessibility_status",
        lambda **_: {
            "platform": "darwin",
            "macos": True,
            "runtime_loaded": True,
            "accessibility_trusted": True,
            "app_name": "Gemini",
            "bundle_id": None,
            "app_pids": [123],
            "window_count": 1,
            "ready": True,
        },
    )
    assert cli.main(["doctor", "--config", str(cfg_file), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["accessibility_trusted"] is True
    assert out["ready"] is True


def test_watch_applies_adaptive_backoff_on_truncation_and_resets_on_recovery():
    class _TruncatingBackend(_SimpleBackend):
        def __init__(self) -> None:
            super().__init__('- [0] AXWindow "Gemini - Chat"\n')
            self.calls = 0

        def get_window_state(self, *, pid: int, window_id: int, query: str, max_elements: int, timeout_ms: int):
            self.calls += 1
            return {
                "snapshot_id": f"s{self.calls}",
                "tree_markdown": self.tree_markdown,
                "truncated": self.calls <= 3,
            }

    sleeps: list[float] = []
    approver = MacGeminiApprover(
        ApproverConfig(verify_dismissal=False),
        backend=_TruncatingBackend(),
        sleep_fn=sleeps.append,
    )
    approver.watch(interval=3.0, max_iterations=5, max_backoff_seconds=20.0)
    # 3 truncated scans -> 6s, 12s, 20s; 4th clean scan resets to 3s; 5th exits loop
    assert sleeps == [6.0, 12.0, 20.0, 3.0]


def test_parse_ax_buttons_handles_empty_and_disabled_case_insensitive():
    from gemini_auto_approver.approver import parse_ax_buttons

    assert parse_ax_buttons("") == []
    tree = """- [0] AXWindow "Gemini - Chat"
  - [1] AXButton (Cancel) [actions=[press]]
  - [2] AXButton (Allow) [actions=[press] DISABLED=TRUE]"""
    assert parse_ax_buttons(tree) == [(1, "cancel")]

"""Conversation-scoped approvals require a current, unambiguous local card."""

import json

import pytest
from test_approver_matching import MockAXBackend, _make_state

from gemini_auto_approver import (
    ApproverConfig,
    MacGeminiApprover,
    cli,
    find_approval_button,
    find_local_approval_button,
)
from gemini_auto_approver.approver import current_conversation_id

CARD = """- [0] AXWindow "Gemini - Scheduled"
  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]
  - [12] AXGroup (要运行命令吗？)
    - [15] AXStaticText = "在您的电脑上运行"
    - [21] AXButton (在此对话中允许) [actions=press]
    - [22] AXButton (允许一次，键盘快捷键为 Return) [actions=press]
    - [23] AXButton (不允许) [actions=press]"""


def _choose(tree=CARD, **kwargs):
    return find_local_approval_button(tree, "s", prefer_conversation_allow=True, **kwargs)


def test_match_is_scoped_to_one_conversation(monkeypatch):
    monkeypatch.delenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", raising=False)
    assert current_conversation_id(CARD) == "c_scheduled"
    assert find_local_approval_button(CARD, "s") == ("s:22", "允许一次")
    assert _choose(target_chat_id="c_scheduled") == ("s:21", "在此对话中允许")
    assert _choose(target_chat_id="c_wrong") is None
    assert _choose(CARD.replace("在此对话中允许", "Allow in this chat")) == ("s:21", "allow in this chat")
    assert find_approval_button(CARD, "s", prefer_conversation_allow=True) == ("s:22", "允许一次")
    assert _choose(CARD.replace("在此对话中允许", "始终允许")) == ("s:21", "始终允许")
    assert _choose(CARD.replace("在此对话中允许", "始终允许").replace("允许一次", "other")) == ("s:21", "始终允许")


@pytest.mark.parametrize(
    "change",
    [
        CARD.replace("在您的电脑上运行", "登录"),
        CARD.replace("不允许", "unknown"),
        CARD.replace("要运行命令吗", "删除任务"),
        CARD.replace("Gemini - Scheduled", "Gemini - Scheduled other"),
        CARD.replace("Gemini - Scheduled", "Gemini - Scheduled\nother"),
        CARD + "\n  - [30] AXButton (Scheduled) [id=sidebar.conversation.c_other actions=[press]]",
        CARD.replace("    - [21]", "  - AXGroup (Connect account?)\n    - [21]"),
    ],
)
def test_refuse_unsafe_approval(change):
    assert _choose(change, target_chat_id="c_scheduled") is None


class ApprovalBackend(MockAXBackend):
    def get_window_state(self, **kwargs):
        assert "AXWindow" in kwargs["query"]
        self.snapshots += 1
        return {
            "snapshot_id": f"s{self.snapshots}",
            "tree_markdown": CARD if self.state["pending"] else "\n".join(CARD.splitlines()[:2]),
            "truncated": self.state["truncated"],
        }


def test_consume_one_snapshot_and_verify_dismissal(monkeypatch):
    monkeypatch.setenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", "true")
    backend = ApprovalBackend(_make_state(title="Scheduled"))
    scanner = MacGeminiApprover(backend=backend, sleep_fn=lambda _: None)
    result = scanner.scan_and_approve_once()
    assert result.approved_count == 1 and backend.clicks == [21] and backend.snapshots == 2
    assert result.actions[0].chat_id == "c_scheduled"
    assert result.actions[0].verified_dismissed is True


def test_truncated_scan_does_not_navigate_or_approve():
    backend = ApprovalBackend(_make_state(truncated=True))
    scanner = MacGeminiApprover(ApproverConfig(prefer_conversation_allow=True), backend=backend)
    assert scanner.scan_and_approve_once(target_chat_id="c_scheduled").approved_count == 0
    assert backend.clicks == []


@pytest.mark.parametrize(
    ("flag", "label"),
    [
        ([], "在此对话中允许"),
        (["--prefer-conversation-allow"], "在此对话中允许"),
        (["--no-prefer-conversation-allow"], "允许一次"),
    ],
)
def test_cli_opt_in_and_override(monkeypatch, capsys, flag, label):
    monkeypatch.setenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", "true" if not flag or "no-" in flag[0] else "false")
    backend = ApprovalBackend(_make_state(title="Scheduled"))
    assert cli.main(["once", "--dry-run", "--json", *flag], backend=backend) == 0
    assert json.loads(capsys.readouterr().out)["actions"][0]["button_label"] == label
    assert not backend.clicks


def test_opt_in_does_not_widen_scope_if_one_time_missing():
    assert _choose(CARD.replace("允许一次", "允许")) is None


def test_unverified_press_is_not_reported_as_approved():
    backend = ApprovalBackend(_make_state(title="Scheduled"))
    backend.click = lambda _: {"clicked": True}
    scanner = MacGeminiApprover(
        ApproverConfig(prefer_conversation_allow=True), backend=backend, sleep_fn=lambda _: None
    )
    result = scanner.scan_and_approve_once()
    assert result.approved_count == 0
    report = cli._format_scan_text(result, dry_run=False)
    assert "UNVERIFIED" in report and "APPROVED" not in report


@pytest.mark.parametrize("label", ["允许", "Allow", "允許"])
def test_legacy_two_button_pair_stays_single_action(label):
    old = CARD.replace("    - [21] AXButton (在此对话中允许) [actions=press]\n", "")
    old = old.replace("允许一次", label).replace("不允许", "取消")
    assert _choose(old, target_chat_id="c_scheduled") == ("s:22", label.casefold())
    assert _choose(old.replace("Gemini - Scheduled", "Gemini - Other")) is None
    assert _choose(old.replace(f"({label}，", "(始终允许，")) == ("s:22", "始终允许")
    assert _choose(old.replace("在您的电脑上运行", "Connect app")) is None


def test_positional_fallback_rejects_destructive_label():
    tree = """- [0] AXWindow "Gemini - Danger"
  - [10] AXGroup (Confirm)
    - [20] AXButton (Cancel) [actions=[press]]
    - [21] AXButton (Delete all files) [actions=[press]]"""
    assert find_approval_button(tree, "s", approve_all_buttons=True) is None

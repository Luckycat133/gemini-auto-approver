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
                    "  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n"
                    "  - [11] AXButton (“Target”，需要注意) [id=sidebar.conversation.c_target actions=[press]]\n"
                )
                return {"snapshot_id": "s0", "truncated": False, "tree_markdown": tree}
            # User focuses Gemini.app while settle polling is running
            self.active = True
            tree = (
                '- [0] AXWindow "Gemini - Target"\n'
                "  - [11] AXButton (“Target”，需要注意) [id=sidebar.conversation.c_target actions=[press]]\n"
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
                "  - [10] AXButton (“Other”，进行中) [id=sidebar.conversation.c_other actions=[press]]\n"
                "  - [11] AXButton (“First”，需要注意) [id=sidebar.conversation.c_first actions=[press]]\n"
                "  - [12] AXButton (“Second”，需要注意) [id=sidebar.conversation.c_second actions=[press]]\n"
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


def test_state_submodule_roundtrip(tmp_path):
    from gemini_auto_approver.approver_state import ApprovalDedupCache, load_json_safe, save_json_atomic

    target = tmp_path / "state.json"
    save_json_atomic(target, {"ok": True})
    assert load_json_safe(target) == {"ok": True}
    cache = ApprovalDedupCache(max_entries=8)
    assert cache.max_entries == 8

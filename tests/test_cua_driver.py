"""Offline transport and command-line checks. No cua-driver process is launched."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import Mock

import pytest

from gemini_auto_approver import cli, cua_driver
from gemini_auto_approver.cua_driver import BUNDLE_ID, CuaDriverBackend

WINDOW = {"pid": 12, "window_id": 34, "app_name": "Gemini", "layer": 0, "bounds": {"width": 800}}
TREE = """- [0] AXWindow "Gemini - Scheduled"
  - [11] AXButton (“Scheduled”，需要注意) [id=sidebar.conversation.c_scheduled actions=[press]]
  - [12] AXButton (Settings) [actions=[press]]
  - [13] AXButton (允许) [actions=[press] disabled=true]
  - [14] AXButton (允许) [actions=[show_menu]]
  - [15] AXGroup (要运行命令吗？)
    - [16] AXStaticText = "在您的电脑上运行"
    - [21] AXButton (在此对话中允许) [actions=[press]]
    - [22] AXButton (允许一次) [actions=[press]]
    - [23] AXButton (不允许) [actions=[press]]"""
QUERY = {"pid": 12, "window_id": 34, "query": "允许", "max_elements": 100, "timeout_ms": 2000}


@pytest.fixture
def driver(monkeypatch):
    calls = []
    responses = {
        "set_agent_cursor_enabled": {"enabled": False},
        "end_session": {"active": False},
        "list_windows": {"windows": [WINDOW]},
        "list_apps": {"apps": [{"pid": 12, "bundle_id": BUNDLE_ID, "active": False}]},
        "get_window_state": {**WINDOW, "snapshot_id": "snap", "tree_markdown": TREE, "truncated": False},
        "click": {"ok": True},
    }

    def run(command, *, timeout, check, stdout, stderr):
        assert command[:2] == ["/mock/cua-driver", "call"]
        assert timeout > 0 and check and stdout == subprocess.PIPE and stderr == subprocess.DEVNULL
        tool = command[2]
        calls.append((tool, json.loads(command[3])))
        payload = responses[tool]
        if isinstance(payload, Exception):
            raise payload
        output = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return subprocess.CompletedProcess(command, 0, stdout=output)

    monkeypatch.setattr(cua_driver.shutil, "which", lambda _: "/mock/cua-driver")
    monkeypatch.setattr(cua_driver.subprocess, "run", run)
    return calls, responses


def test_doctor_is_read_only_and_uses_separate_sessions(driver, capsys):
    calls, _ = driver
    assert cli.main(["doctor", "--backend", "cua-driver", "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["ready"] and info["window_count"] == 1
    assert info["app_pids"] == [12] and "Scheduled" not in str(info)
    assert [tool for tool, _ in calls] == [
        "set_agent_cursor_enabled",
        "list_windows",
        "get_window_state",
        "end_session",
    ]
    assert calls[0][1]["enabled"] is False
    assert calls[1][1]["app"] == BUNDLE_ID
    assert calls[2][1]["include_screenshot"] is False
    assert calls[0][1]["session"] == calls[1][1]["session"] == calls[2][1]["session"] == calls[3][1]["session"]
    assert cli.main(["once", "--backend", "cua-driver", "--prefer-conversation-allow", "--dry-run", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["approved_count"] == 0
    assert result["actions"][0]["button_label"] == "在此对话中允许"
    assert [tool for tool, _ in calls[4:]] == [
        "set_agent_cursor_enabled",
        "list_windows",
        "get_window_state",
        "end_session",
    ]
    assert calls[4][1]["session"] != calls[0][1]["session"]


def test_missing_driver_never_falls_back_to_native(driver, monkeypatch, capsys):
    calls, _ = driver
    monkeypatch.setattr(cua_driver.shutil, "which", lambda _: None)
    monkeypatch.setattr(cli, "check_accessibility_status", Mock(side_effect=AssertionError))
    assert cli.main(["doctor", "--backend", "cua-driver"]) == 1
    assert "NOT READY" in capsys.readouterr().out
    assert not calls


def test_watch_native_default_and_preference_override(monkeypatch):
    monkeypatch.setenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", "true")
    for flags, prefer in [([], True), (["--no-prefer-conversation-allow"], False)]:
        args = cli.build_parser().parse_args(["watch", *flags])
        assert args.backend is None
        assert cli._resolve_backend(args) == "native"
        assert cli._config_from_args(args).prefer_conversation_allow is prefer


@pytest.mark.parametrize("flags", [["--app", "Safari"], ["--bundle-id", "other.app"]])
def test_cross_app_targets_rejected_before_call(driver, flags):
    calls, _ = driver
    with pytest.raises(SystemExit, match="2"):
        cli.main(["once", "--backend", "cua-driver", *flags])
    client = CuaDriverBackend()
    assert client.list_windows("Other") is None
    assert client.list_apps("Gemini", "other.app") is None
    assert client.get_window_state(**QUERY) is None
    assert not calls


@pytest.mark.parametrize(
    "bad",
    [
        {"pid": 99},
        {"window_id": 99},
        {"app_name": "Gemini Helper"},
        {"bundle_id": "other.app"},
        {"snapshot_id": ""},
        {"invalidated_snapshot_ids": ["snap"]},
        {"session": "another-session"},
        {"truncated": True},
        {"degraded_reason": "screen_locked"},
        {"tree_markdown": None},
    ],
)
def test_invalid_snapshot_clears_previously_valid_tokens(driver, bad):
    calls, responses = driver
    client = CuaDriverBackend()
    client.list_windows("Gemini")
    assert client.get_window_state(**QUERY)
    responses["get_window_state"].update(bad)
    state = client.get_window_state(**QUERY)
    assert state is None or state["truncated"]
    assert client.click("snap:21") is None
    assert all(tool != "click" for tool, _ in calls)


@pytest.mark.parametrize("row", [11, 21, 22])
def test_background_press_requires_latest_token_and_consumes_snapshot(driver, row):
    calls, responses = driver
    client = CuaDriverBackend()
    responses["list_windows"]["windows"].append({**WINDOW, "app_name": "Other", "window_id": 45})
    assert client.list_windows("Gemini") == {"windows": [WINDOW]}
    assert client.get_window_state(**{**QUERY, "window_id": 45}) is None
    assert client.get_window_state(**QUERY)
    token = f"snap:{row}"
    assert client.click(token) == {"ok": True}
    assert calls[-2] == (
        "click",
        {
            "pid": 12,
            "window_id": 34,
            "delivery_mode": "background",
            "element_token": token,
            "session": calls[0][1]["session"],
        },
    )
    assert calls[-1] == (
        "set_agent_cursor_enabled",
        {"enabled": False, "session": calls[0][1]["session"]},
    )
    assert client.click("snap:22") is None
    assert sum(tool == "click" for tool, _ in calls) == 1


@pytest.mark.parametrize("token", ["other:21", "snap:12", "snap:13", "snap:14", "snap:23", "snap:999"])
def test_no_arbitrary_disabled_or_stale_click(driver, token):
    calls, _ = driver
    client = CuaDriverBackend()
    client.list_windows("Gemini")
    client.get_window_state(**QUERY)
    assert client.click(token) is None
    assert all(tool != "click" for tool, _ in calls)


@pytest.mark.parametrize(
    "failure",
    [
        subprocess.TimeoutExpired("driver", 5),
        subprocess.CalledProcessError(1, "driver"),
        OSError(),
        b"invalid",
        [],
        {"error": "bad"},
        {"refused": True},
        {"ok": False},
        {"clicked": False},
    ],
)
def test_driver_failures_do_not_report_a_success_or_retry_click(driver, failure):
    calls, responses = driver
    responses["click"] = failure
    client = CuaDriverBackend()
    client.list_windows("Gemini")
    client.get_window_state(**QUERY)
    assert client.click("snap:22") is None
    assert client.click("snap:22") is None
    assert sum(tool == "click" for tool, _ in calls) == 1


def test_unknown_foreground_status_is_not_background(driver):
    _, responses = driver
    client = CuaDriverBackend()
    assert client.list_apps("Gemini") == responses["list_apps"]
    del responses["list_apps"]["apps"][0]["active"]
    assert client.list_apps("Gemini") is None


def test_allow_all_buttons_never_whitelists_model_selector_or_chrome(driver):
    calls, responses = driver
    responses["get_window_state"]["tree_markdown"] = """- [0] AXWindow "Gemini - Chat"
  - [11] AXButton (Neon，选择模型) [id=tab_stop_model_selector actions=[press]]
  - [12] AXButton (Hydrogen) [actions=[press]]
  - [13] AXButton (日常帮助) [actions=[press]]
  - [14] AXButton (使用麦克风 (⌘D)) [id=mic_button actions=[press]]
  - [15] AXButton (在此对话中允许) [actions=[press]]
  - [16] AXButton (Helium) [actions=[press]]
  - [17] AXButton (氦) [actions=[press]]"""
    client = CuaDriverBackend(allow_all_buttons=True)
    client.list_windows("Gemini")
    assert client.get_window_state(**QUERY)
    for bad_row in (11, 12, 13, 14, 16, 17):
        assert client.click(f"snap:{bad_row}") is None
    assert all(tool != "click" for tool, _ in calls)
    # Re-read snapshot since rejected click clears tokens, then verify valid approval button works
    assert client.get_window_state(**QUERY)
    assert client.click("snap:15") == {"ok": True}


def test_extra_deny_blocks_approval_labels_when_allow_all_buttons_is_false(driver):
    calls, _ = driver
    client = CuaDriverBackend(
        allow_all_buttons=False,
        extra_deny_labels=frozenset({"在此对话中允许"}),
    )
    client.list_windows("Gemini")
    assert client.get_window_state(**QUERY)
    assert client.click("snap:21") is None
    assert all(tool != "click" for tool, _ in calls)
    # Non-denied approval button still works after refreshing snapshot
    assert client.get_window_state(**QUERY)
    assert client.click("snap:22") == {"ok": True}


def test_status_is_ready_when_truncated_has_valid_snapshot_and_tree(driver):
    _, responses = driver
    responses["get_window_state"]["truncated"] = True
    status = CuaDriverBackend().status()
    assert status["ready"] is True

    responses["get_window_state"]["tree_markdown"] = "   "
    status_empty = CuaDriverBackend().status()
    assert status_empty["ready"] is False


def test_get_window_state_caps_timeout_ms_at_8000_and_floors_at_1000(driver):
    calls, _ = driver
    client = CuaDriverBackend()
    client.list_windows("Gemini")
    assert client.get_window_state(**{**QUERY, "timeout_ms": 20000}) is not None
    assert calls[-1][0] == "get_window_state"
    assert calls[-1][1]["timeout_ms"] == 8000

    assert client.get_window_state(**{**QUERY, "timeout_ms": 250}) is not None
    assert calls[-1][1]["timeout_ms"] == 1000

    assert client.get_window_state(**{**QUERY, "timeout_ms": 4500}) is not None
    assert calls[-1][1]["timeout_ms"] == 4500


def test_truncated_snapshot_allows_sidebar_click_but_blocks_approval_buttons(driver):
    calls, responses = driver
    responses["get_window_state"]["truncated"] = True
    client = CuaDriverBackend(allow_all_buttons=True)
    client.list_windows("Gemini")
    state = client.get_window_state(**QUERY)
    assert state is not None and state["truncated"] is True
    # Approval buttons must never be clickable from a truncated snapshot
    assert client.click("snap:21") is None
    assert all(tool != "click" for tool, _ in calls)
    # Re-read truncated snapshot and verify sidebar row IS clickable
    state = client.get_window_state(**QUERY)
    assert state is not None and state["truncated"] is True
    assert client.click("snap:11") == {"ok": True}
    assert calls[-2][0] == "click"
    assert calls[-2][1]["element_token"] == "snap:11"
    assert calls[-1][0] == "set_agent_cursor_enabled"
    assert calls[-1][1]["enabled"] is False


def test_agent_cursor_rehidden_after_transport_failure_and_ignores_unsupported_driver(driver):
    calls, responses = driver
    client = CuaDriverBackend()
    assert client.list_windows("Gemini") == {"windows": [WINDOW]}
    assert client.list_windows("Gemini") == {"windows": [WINDOW]}
    # Hidden once on first scan, not repeated redundantly while healthy
    assert sum(tool == "set_agent_cursor_enabled" for tool, _ in calls) == 1

    # Simulate daemon restart / transport error on list_windows -> re-hides cursor on next scan
    responses["list_windows"] = subprocess.CalledProcessError(1, "driver")
    assert client.list_windows("Gemini") is None
    responses["list_windows"] = {"windows": [WINDOW]}
    assert client.list_windows("Gemini") == {"windows": [WINDOW]}
    assert sum(tool == "set_agent_cursor_enabled" for tool, _ in calls) == 2

    # Older cua-driver lacking set_agent_cursor_enabled must not break scanning or clicking
    responses["set_agent_cursor_enabled"] = subprocess.CalledProcessError(1, "driver")
    legacy_client = CuaDriverBackend()
    assert legacy_client.list_windows("Gemini") == {"windows": [WINDOW]}
    assert legacy_client.get_window_state(**QUERY) is not None
    assert legacy_client.click("snap:21") == {"ok": True}


def test_cua_driver_handles_malformed_json_and_oversized_stdout(driver):
    calls, responses = driver
    client = CuaDriverBackend()
    responses["list_windows"] = b"{not-json"
    assert client.list_windows("Gemini") is None

    responses["list_windows"] = b"x" * (cua_driver._MAX_STDOUT_BYTES + 1)
    assert client.list_windows("Gemini") is None

    responses["list_windows"] = subprocess.TimeoutExpired(["/mock/cua-driver"], 10)
    assert client.list_windows("Gemini") is None
    assert calls[-1][0] == "list_windows"
    assert client._cursor_hidden is False


def test_cua_driver_bounded_stdout_kills_on_overflow(monkeypatch):
    killed = []

    class _Pipe:
        def __init__(self):
            self._sent = False

        def read(self, _n):
            if self._sent:
                return b""
            self._sent = True
            return b"x" * (cua_driver._MAX_STDOUT_BYTES + 1)

        def close(self):
            pass

    class _Proc:
        def __init__(self):
            self.stdout = _Pipe()

        def kill(self):
            killed.append(True)

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(cua_driver.shutil, "which", lambda _: "/mock/cua-driver")
    monkeypatch.setattr(cua_driver.subprocess, "Popen", lambda *a, **kw: _Proc())
    client = CuaDriverBackend()
    assert client._read_bounded_stdout(_Proc(), timeout=1.0) is None
    assert killed == [True]


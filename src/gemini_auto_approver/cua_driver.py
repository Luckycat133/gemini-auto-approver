"""Optional, Gemini.app-only Accessibility backend for the cua-driver CLI."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .card_matcher import (
    AFFIRM_PRIORITY,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    SKIP_LABELS,
    parse_ax_buttons,
    parse_sidebar_conversations,
)

APP_NAME = "Gemini"
BUNDLE_ID = "com.google.GeminiMacOS"
_APPROVAL_LABELS = CONVERSATION_ALLOW.union(*AFFIRM_PRIORITY)
_MAX_STDOUT_BYTES = 4 * 1024 * 1024


def _gemini_window(record: Any) -> tuple[int, int] | None:
    if not isinstance(record, dict) or record.get("app_name") != APP_NAME:
        return None
    if record.get("bundle_id", BUNDLE_ID) != BUNDLE_ID:
        return None
    pid, wid = record.get("pid"), record.get("window_id")
    if type(pid) is int and type(wid) is int and pid > 0 and wid > 0:
        return pid, wid
    return None


class CuaDriverBackend:
    """Keep snapshots separate from the gateway and consume each click token once."""

    def __init__(
        self,
        *,
        allow_all_buttons: bool = False,
        extra_allowed_labels: frozenset[str] = frozenset(),
        extra_deny_labels: frozenset[str] = frozenset(),
    ) -> None:
        self._binary = shutil.which("cua-driver") or shutil.which(str(Path.home() / ".local/bin/cua-driver"))
        self._session = f"gemini-auto-approve-{uuid.uuid4().hex}"
        self._cursor_hidden = False
        self._windows: set[tuple[int, int]] = set()
        self._tokens: dict[str, tuple[int, int]] = {}
        self._allow_all_buttons = allow_all_buttons
        self._deny_labels = DENY_LABELS | SKIP_LABELS | extra_deny_labels
        self._allowed_labels = (_APPROVAL_LABELS | extra_allowed_labels) - self._deny_labels

    def _read_bounded_stdout(self, proc: subprocess.Popen[bytes], *, timeout: float) -> bytes | None:
        stdout = proc.stdout
        if stdout is None:
            return b""
        chunks: list[bytes] = []
        total = 0
        deadline = time.monotonic() + timeout
        try:
            while True:
                if time.monotonic() > deadline:
                    proc.kill()
                    proc.wait(timeout=1.0)
                    return None
                chunk = stdout.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_STDOUT_BYTES:
                    proc.kill()
                    proc.wait(timeout=1.0)
                    return None
                chunks.append(chunk)
            rc = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            if rc != 0:
                return None
            return b"".join(chunks)
        except Exception:
            proc.kill()
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
            return None
        finally:
            stdout.close()

    def _call(self, tool: str, *, timeout: float = 10, **args: Any) -> dict[str, Any] | None:
        if not self._binary:
            return None
        payload = json.dumps({"session": self._session, **args}, ensure_ascii=False)
        effective_timeout = max(0.1, float(timeout))
        cmd = [self._binary, "call", tool, payload]
        try:
            if getattr(subprocess.run, "__module__", "subprocess") != "subprocess":
                result = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=effective_timeout,
                    check=False,
                )
                if getattr(result, "returncode", 0) != 0:
                    return None
                raw_stdout = getattr(result, "stdout", b"") or b""
            else:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                raw_stdout = self._read_bounded_stdout(proc, timeout=effective_timeout)
                if raw_stdout is None:
                    return None
            if len(raw_stdout) > _MAX_STDOUT_BYTES:
                return None
            data = json.loads(raw_stdout)
        except (OSError, subprocess.SubprocessError, ValueError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict) or not data or data.get("error") or data.get("refused"):
            return None
        if data.get("session", self._session) != self._session or data.get("degraded_reason"):
            return None
        if data.get("ok") is False or data.get("success") is False or data.get("clicked") is False:
            return None
        return data

    def _hide_agent_cursor(self) -> None:
        """Best-effort hide the cua-driver virtual cursor overlay for this session."""
        if not self._binary:
            return
        res = self._call("set_agent_cursor_enabled", enabled=False)
        self._cursor_hidden = res is not None

    def _ensure_cursor_hidden(self) -> None:
        if not self._cursor_hidden:
            self._hide_agent_cursor()

    def close(self) -> None:
        """Best-effort end this cua-driver session so any cursor overlay cleans up immediately."""
        if not self._binary:
            return
        self._call("end_session")
        self._cursor_hidden = False

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        self._windows.clear()
        self._tokens.clear()
        if app_name != APP_NAME or bundle_id not in (None, BUNDLE_ID):
            return None
        self._ensure_cursor_hidden()
        # A name filter performs substring matching. Use the exact bundle ID.
        data = self._call("list_windows", app=BUNDLE_ID)
        if not data or not isinstance(data.get("windows"), list):
            self._cursor_hidden = False
            return None
        windows = []
        for window in data["windows"]:
            identity = _gemini_window(window)
            if identity is None or window.get("layer") != 0:
                continue
            bounds = window.get("bounds")
            if not isinstance(bounds, dict) or not isinstance(bounds.get("width"), int | float):
                continue
            if bounds["width"] >= 300:
                self._windows.add(identity)
                windows.append(window)
        return {"windows": windows}

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        if app_name != APP_NAME or bundle_id not in (None, BUNDLE_ID):
            return None
        self._ensure_cursor_hidden()
        data = self._call("list_apps")
        if not data or not isinstance(data.get("apps"), list):
            self._cursor_hidden = False
            return None
        # Missing or ambiguous foreground status must not permit sidebar switching.
        matches = [
            app
            for app in data["apps"]
            if isinstance(app, dict)
            and app.get("bundle_id") == BUNDLE_ID
            and type(app.get("pid")) is int
            and app["pid"] > 0
            and isinstance(app.get("active"), bool)
        ]
        return {"apps": matches} if len(matches) == 1 else None

    def get_window_state(
        self, *, pid: int, window_id: int, query: str, max_elements: int, timeout_ms: int
    ) -> dict[str, Any] | None:
        self._tokens.clear()
        if type(pid) is not int or type(window_id) is not int or (pid, window_id) not in self._windows:
            return None
        self._ensure_cursor_hidden()
        effective_timeout_ms = max(1000, min(int(timeout_ms), 8000))
        state = self._call(
            "get_window_state",
            pid=pid,
            window_id=window_id,
            include_screenshot=False,
            query=query,
            max_elements=max_elements,
            timeout_ms=effective_timeout_ms,
            timeout=effective_timeout_ms / 1000 + 5,
        )
        if not state or _gemini_window(state) != (pid, window_id):
            if not state:
                self._cursor_hidden = False
            return None
        snap, tree = state.get("snapshot_id"), state.get("tree_markdown")
        if not isinstance(snap, str) or not snap.strip() or ":" in snap or not isinstance(tree, str):
            return None
        invalidated = state.get("invalidated_snapshot_ids", [])
        if not isinstance(invalidated, list) or snap in invalidated:
            return None
        if state.get("truncated") is not False:
            if state.get("truncated") is not True:
                return None
            # Keep sidebar conversation navigation tokens valid even when a huge
            # active transcript truncates the tail, while never whitelisting
            # approval buttons inside a truncated view.
            sidebar_rows = {row for row, _, _ in parse_sidebar_conversations(tree)}
            self._tokens = {f"{snap}:{row}": (pid, window_id) for row in sidebar_rows}
            return state

        # The approver decides which card and scope are appropriate. The transport
        # only accepts pressable rows in the latest validated Gemini snapshot.
        if self._allow_all_buttons:
            rows = {row for row, label in parse_ax_buttons(tree) if label not in self._deny_labels}
        else:
            rows = {
                row
                for row, label in parse_ax_buttons(tree)
                if label in self._allowed_labels and label not in self._deny_labels
            }
        rows.update(row for row, _, _ in parse_sidebar_conversations(tree))
        self._tokens = {f"{snap}:{row}": (pid, window_id) for row in rows}
        return state

    def click(self, element_token: str) -> dict[str, Any] | None:
        target = self._tokens.get(element_token)
        self._tokens.clear()
        if target is None:
            return None
        pid, wid = target
        try:
            return self._call("click", pid=pid, window_id=wid, element_token=element_token, delivery_mode="background")
        finally:
            # Cursor-bearing actions re-show cua-driver's virtual cursor overlay;
            # re-hide it immediately so background approval never leaves a cursor on screen.
            if self._binary:
                self._hide_agent_cursor()

    def status(self) -> dict[str, Any]:
        """Probe tree access without returning window titles, content or tokens."""
        listed = self.list_windows(APP_NAME)
        ready = False
        for pid, wid in sorted(self._windows):
            state = self.get_window_state(pid=pid, window_id=wid, query="AXWindow", max_elements=2000, timeout_ms=8000)
            if (
                state
                and isinstance(state.get("snapshot_id"), str)
                and state["snapshot_id"].strip()
                and state["tree_markdown"].strip()
            ):
                ready = True
                break
        self._tokens.clear()
        return {
            "backend": "cua-driver",
            "driver_found": self._binary is not None,
            "app_name": APP_NAME,
            "bundle_id": BUNDLE_ID,
            "window_count": len(self._windows),
            "app_pids": sorted({pid for pid, _ in self._windows}),
            "windows_readable": listed is not None,
            "ready": ready,
        }

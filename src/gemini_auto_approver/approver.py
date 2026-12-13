"""Standalone macOS Gemini.app confirmation card scanner and auto-approver."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .macos_ax import run_native_ax_tool

logger = logging.getLogger(__name__)

LOCAL_MACHINE_CARD_RE = re.compile(
    r"on your (?:machine|computer|device|mac)\b|在(?:你|您)的(?:设备|电脑|计算机|Mac)上|在本机上",
    re.IGNORECASE,
)
AX_BUTTON_LINE_RE = re.compile(
    r'^\s*-\s*\[(\d+)\]\s+AXButton\s+(?:"([^"]+)"|\(([^)]+)\))',
)
AX_SHORTCUT_SUFFIX_RE = re.compile(
    r"[，,]\s*(?:键盘快捷键为|keyboard shortcut).*$",
    re.IGNORECASE,
)
AX_DELETE_GROUP_RE = re.compile(r'AXGroup\s+[("][^\n]*(?:删除|刪除|delete)', re.IGNORECASE)
AX_WINDOW_TITLE_RE = re.compile(r'^\s*-\s*\[\d+\]\s+AXWindow\s+"([^"\r\n]+)"', re.MULTILINE)
AX_SIDEBAR_CONV_RE = re.compile(
    r"^\s*-\s*\[(\d+)\]\s+AXButton\s+\((.+)\)\s+\[[^\]]*id=sidebar\.conversation\.(c_[A-Za-z0-9_-]+)\b",
)
NEEDS_ATTENTION_RE = re.compile(r"(?:需要注意|needs attention)", re.IGNORECASE)
LOCAL_GROUP_HEADER_RE = re.compile(
    r"^(?:要运行|要允许|运行命令|执行|确认|run\b|allow gemini to\b|execute\b|confirm\b)", re.IGNORECASE
)

APPROVAL_QUERY = (
    "在此对话中允许|在此對話中允許|Allow in this conversation|Allow in this chat|允許一次|不允許|拒绝|拒絕|"
    "tab_stop_允许|tab_stop_取消|tab_stop_不允许|tab_stop_拒绝|"
    "tab_stop_Allow|tab_stop_Cancel|tab_stop_Deny|"
    "允许一次|始终允许|Allow once|Always allow|允许|取消|不允许|Allow|Cancel|Deny"
)
COMBINED_QUERY = f"AXWindow|{APPROVAL_QUERY}|sidebar.conversation.|需要注意|needs attention"
LOCAL_CARD_QUERY = f"{COMBINED_QUERY}|on your|在你|在您|在本机上"

DENY_LABELS = frozenset({"取消", "不允许", "拒绝", "不允許", "拒絕", "cancel", "deny", "don't allow", "do not allow"})
CONVERSATION_ALLOW = frozenset({"在此对话中允许", "在此對話中允許", "allow in this conversation", "allow in this chat"})
ALLOW_ONCE = frozenset({"允许一次", "允許一次", "allow once"})
ALLOW = frozenset({"允许", "允許", "allow"})
ALWAYS_ALLOW = frozenset({"始终允许", "一律允許", "always allow"})
AFFIRM_PRIORITY = (ALWAYS_ALLOW, ALLOW, ALLOW_ONCE)


def prefer_conversation_allow_enabled() -> bool:
    """Read the same opt-in switch as the Task watcher."""
    return os.getenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", "").strip().lower() in {"1", "true", "yes", "on"}


class AXBackend(Protocol):
    """Minimal Accessibility backend interface used by MacGeminiApprover."""

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None: ...

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None: ...

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str,
        max_elements: int,
        timeout_ms: int,
    ) -> dict[str, Any] | None: ...

    def click(self, element_token: str) -> dict[str, Any] | None: ...


class NativeAXBackend:
    """Default AXBackend backed by native macOS ctypes AXUIElement calls."""

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"app": app_name}
        if bundle_id:
            payload["bundle_id"] = bundle_id
        return run_native_ax_tool("list_windows", payload)

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"app": app_name}
        if bundle_id:
            payload["bundle_id"] = bundle_id
        return run_native_ax_tool("list_apps", payload)

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str,
        max_elements: int,
        timeout_ms: int,
    ) -> dict[str, Any] | None:
        return run_native_ax_tool(
            "get_window_state",
            {
                "pid": pid,
                "window_id": window_id,
                "query": query,
                "max_elements": max_elements,
                "timeout_ms": timeout_ms,
            },
        )

    def click(self, element_token: str) -> dict[str, Any] | None:
        return run_native_ax_tool("click", {"element_token": element_token})


def parse_ax_buttons(tree_markdown: str) -> list[tuple[int, str]]:
    """Extract pressable (row_index, normalized_label) pairs from AX tree markdown."""
    buttons: list[tuple[int, str]] = []
    for line in tree_markdown.splitlines():
        match = AX_BUTTON_LINE_RE.match(line)
        if not match or "press" not in line or "disabled=true" in line:
            continue
        raw_label = match.group(2) or match.group(3) or ""
        cleaned = AX_SHORTCUT_SUFFIX_RE.sub("", raw_label).strip()
        label = " ".join(cleaned.casefold().replace("’", "'").split())
        if label:
            buttons.append((int(match.group(1)), label))
    return buttons


def _select_button(
    buttons: list[tuple[int, str]],
    snapshot_id: str,
    *,
    prefer: bool,
    verified_local: bool,
) -> tuple[str, str] | None:
    if not any(label in DENY_LABELS for _, label in buttons):
        return None
    always = [(row, label) for row, label in buttons if label in ALWAYS_ALLOW]
    if always:
        row, label = always[-1]
        return f"{snapshot_id}:{row}", label
    if prefer and verified_local and len(buttons) == 3:
        scoped = [(row, label) for row, label in buttons if label in CONVERSATION_ALLOW]
        if len(scoped) == 1 and any(label in ALLOW_ONCE for _, label in buttons):
            row, label = scoped[0]
            return f"{snapshot_id}:{row}", label
    # Legacy local tools present only Allow and Cancel. That pair does
    # not offer a persistent grant. Keep it bound to the current chat.
    if prefer and verified_local and len(buttons) == 2:
        for row, label in buttons:
            if label in ALLOW:
                return f"{snapshot_id}:{row}", label
    priorities = (ALLOW_ONCE,) if prefer else AFFIRM_PRIORITY
    for priority_group in priorities:
        matches = [(row, lbl) for row, lbl in buttons if lbl in priority_group]
        if matches:
            row, label = matches[-1]
            return f"{snapshot_id}:{row}", label
    return None


def find_approval_button(
    tree_markdown: str,
    snapshot_id: str,
    *,
    allow_delete_group: bool = False,
    prefer_conversation_allow: bool | None = None,
) -> tuple[str, str] | None:
    """Match a generic prompt without granting conversation scope."""
    if not allow_delete_group and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow
    return _select_button(parse_ax_buttons(tree_markdown), snapshot_id, prefer=prefer, verified_local=False)


def find_local_approval_button(
    tree_markdown: str,
    snapshot_id: str,
    *,
    allow_delete_group: bool = False,
    prefer_conversation_allow: bool | None = None,
    target_chat_id: str | None = None,
) -> tuple[str, str] | None:
    """Bind local-machine text and approval buttons to the same named AXGroup.

    Filtered AX trees repeat ancestor paths, so the header and buttons may be
    rendered in separate chunks of the same group. Historical local-tool text
    must not authorize buttons in an unrelated login/connection group.
    """
    if not allow_delete_group and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow
    current = current_conversation_id(tree_markdown) if prefer or target_chat_id is not None else None
    if target_chat_id is not None and current != target_chat_id:
        return None
    lines = tree_markdown.splitlines()
    groups: dict[str, list[str]] = {}
    for index, line in enumerate(lines):
        match = re.search(r'\bAXGroup\s+(\([^\n]+\)|"[^"\n]+")', line)
        if match is None:
            continue
        label = match[1][1:-1].strip()
        if not LOCAL_GROUP_HEADER_RE.search(label):
            continue
        indent = len(line) - len(line.lstrip())
        end = index + 1
        while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
            end += 1
        groups.setdefault(label, []).append("\n".join(lines[index:end]))
    found: tuple[str, str] | None = None
    for chunks in groups.values():
        group = "\n".join(chunks)
        if LOCAL_MACHINE_CARD_RE.search(group):
            choice = _select_button(
                parse_ax_buttons(group), snapshot_id, prefer=prefer, verified_local=current is not None
            )
            if choice is not None:
                if found is not None and choice != found:
                    return None
                found = choice
    return found


def extract_window_conversation_title(tree_markdown: str) -> str | None:
    """Extract the active conversation title from an AXWindow header line."""
    match = AX_WINDOW_TITLE_RE.search(tree_markdown)
    if not match:
        return None
    title = match.group(1).strip()
    if title.startswith("Gemini - "):
        title = title[len("Gemini - ") :].strip()
    return title or None


def parse_sidebar_conversations(tree_markdown: str) -> list[tuple[int, str, str]]:
    """Return (row_index, chat_id, label) entries for pressable sidebar conversation rows."""
    rows: list[tuple[int, str, str]] = []
    for line in tree_markdown.splitlines():
        if "press" not in line or "disabled=true" in line:
            continue
        match = AX_SIDEBAR_CONV_RE.match(line)
        if match:
            rows.append((int(match.group(1)), match.group(3), match.group(2)))
    return rows


def sidebar_title_matches(label: str, title: str) -> bool:
    """Return True when a sidebar conversation label matches the window conversation title."""
    return label == title or any(label.startswith(f"{left}{title}{right}") for left, right in (("“", "”"), ('"', '"')))


def current_conversation_id(tree_markdown: str) -> str | None:
    """Only a unique, enabled sidebar entry can bind the window to a conversation."""
    title = extract_window_conversation_title(tree_markdown)
    if not title:
        return None
    rows = parse_sidebar_conversations(tree_markdown)
    matches = [cid for _, cid, label in rows if sidebar_title_matches(label, title)]
    if len(matches) != 1 or sum(cid == matches[0] for _, cid, _ in rows) != 1:
        return None
    return matches[0]


@dataclass(frozen=True)
class ApproverConfig:
    """Configuration options for MacGeminiApprover."""

    app_name: str = "Gemini"
    bundle_id: str | None = None
    dry_run: bool = False
    restore_tab: bool = False
    allow_delete_group: bool = False
    require_local_context: bool = False
    verify_dismissal: bool = True
    switch_delay_seconds: float = 0.8
    verify_delay_seconds: float = 0.8
    timeout_ms: int = 20000
    max_elements: int = 2000
    max_sidebar_candidates: int = 3
    prefer_conversation_allow: bool = field(default_factory=prefer_conversation_allow_enabled)


@dataclass
class ApprovalAction:
    """Outcome for a single matched confirmation card."""

    pid: int
    window_id: int
    element_token: str
    button_label: str
    chat_id: str | None = None
    window_title: str | None = None
    via_sidebar: bool = False
    dry_run: bool = False
    clicked: bool = False
    verified_dismissed: bool | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "window_id": self.window_id,
            "element_token": self.element_token,
            "button_label": self.button_label,
            "chat_id": self.chat_id,
            "window_title": self.window_title,
            "via_sidebar": self.via_sidebar,
            "dry_run": self.dry_run,
            "clicked": self.clicked,
            "verified_dismissed": self.verified_dismissed,
            "error": self.error,
        }


@dataclass
class ScanResult:
    """Aggregated result of one approval scan pass."""

    windows_scanned: int = 0
    actions: list[ApprovalAction] = field(default_factory=list)
    skipped_reasons: list[str] = field(default_factory=list)

    @property
    def matched_count(self) -> int:
        return len(self.actions)

    @property
    def approved_count(self) -> int:
        return sum(
            1
            for action in self.actions
            if action.clicked and action.error is None and action.verified_dismissed is not False
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "windows_scanned": self.windows_scanned,
            "matched_count": self.matched_count,
            "approved_count": self.approved_count,
            "actions": [action.to_dict() for action in self.actions],
            "skipped_reasons": list(self.skipped_reasons),
        }


class MacGeminiApprover:
    """Scans macOS Gemini.app windows via Accessibility and approves safe confirmation cards."""

    def __init__(
        self,
        config: ApproverConfig | None = None,
        *,
        backend: AXBackend | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or ApproverConfig()
        self.backend: AXBackend = backend or NativeAXBackend()
        self._sleep = sleep_fn
        self._lock = threading.Lock()

    def _is_frontmost(self, pid: int) -> bool:
        """Return True when target app is frontmost or status cannot be determined."""
        listed = self.backend.list_apps(self.config.app_name, bundle_id=self.config.bundle_id)
        apps = listed.get("apps") if isinstance(listed, dict) else None
        if not isinstance(apps, list):
            return True
        for app in apps:
            if isinstance(app, dict) and app.get("pid") == pid:
                return bool(app.get("active"))
        return True

    def _query_window(self, pid: int, wid: int, query: str) -> tuple[str | None, str | None, bool]:
        state = self.backend.get_window_state(
            pid=pid,
            window_id=wid,
            query=query,
            max_elements=self.config.max_elements,
            timeout_ms=self.config.timeout_ms,
        )
        if not isinstance(state, dict):
            return None, None, False
        snap = state.get("snapshot_id")
        tree = state.get("tree_markdown")
        truncated = bool(state.get("truncated"))
        if not isinstance(snap, str) or not isinstance(tree, str):
            return None, None, truncated
        return snap, tree, truncated

    def _match_button(
        self,
        tree: str,
        snap: str,
        *,
        target_chat_id: str | None,
        truncated: bool,
        skipped_reasons: list[str],
    ) -> tuple[str, str] | None:
        if truncated:
            skipped_reasons.append("tree_truncated")
            return None
        prefer = self.config.prefer_conversation_allow
        if target_chat_id is not None or self.config.require_local_context or prefer:
            if target_chat_id is not None and current_conversation_id(tree) != target_chat_id:
                return None
            if not LOCAL_MACHINE_CARD_RE.search(tree):
                skipped_reasons.append("missing_local_machine_context")
                return None
            found = find_local_approval_button(
                tree,
                snap,
                allow_delete_group=self.config.allow_delete_group,
                prefer_conversation_allow=prefer,
                target_chat_id=target_chat_id,
            )
            if found is None and find_approval_button(tree, snap, allow_delete_group=True) is not None:
                skipped_reasons.append("local_group_or_safety_rejected")
            return found

        found = find_approval_button(
            tree, snap, allow_delete_group=self.config.allow_delete_group, prefer_conversation_allow=prefer
        )
        if found is None and not self.config.allow_delete_group and AX_DELETE_GROUP_RE.search(tree):
            skipped_reasons.append("delete_group_rejected")
        return found

    def _execute_approval(
        self,
        *,
        pid: int,
        wid: int,
        token: str,
        label: str,
        chat_id: str | None,
        window_title: str | None,
        via_sidebar: bool,
        dry_run: bool,
        require_local: bool,
        before_click: Callable[[ApprovalAction], bool] | None,
    ) -> ApprovalAction:
        action = ApprovalAction(
            pid=pid,
            window_id=wid,
            element_token=token,
            button_label=label,
            chat_id=chat_id,
            window_title=window_title,
            via_sidebar=via_sidebar,
            dry_run=dry_run,
        )
        if dry_run:
            return action
        if before_click is not None and not before_click(action):
            action.error = "vetoed_by_before_click"
            return action
        clicked = self.backend.click(token)
        if not isinstance(clicked, dict) or clicked.get("error") or clicked.get("refused"):
            action.error = str(clicked.get("error") if isinstance(clicked, dict) else "click_failed")
            return action
        action.clicked = True
        if self.config.verify_dismissal:
            if self.config.verify_delay_seconds > 0:
                self._sleep(self.config.verify_delay_seconds)
            verify_query = LOCAL_CARD_QUERY if (require_local or chat_id is not None) else APPROVAL_QUERY
            v_snap, v_tree, v_truncated = self._query_window(pid, wid, verify_query)
            if v_snap is None or v_tree is None or v_truncated:
                action.verified_dismissed = False
            elif chat_id is not None and current_conversation_id(v_tree) != chat_id:
                action.verified_dismissed = False
            else:
                check = find_local_approval_button if require_local else find_approval_button
                still_present = check(
                    v_tree,
                    v_snap,
                    allow_delete_group=self.config.allow_delete_group,
                    prefer_conversation_allow=self.config.prefer_conversation_allow,
                )
                action.verified_dismissed = still_present is None and not any(
                    current_label == label for _, current_label in parse_ax_buttons(v_tree)
                )
        return action

    def _restore_sidebar_tab(self, pid: int, wid: int, orig_title: str) -> None:
        if not self.config.restore_tab or self._is_frontmost(pid):
            return
        res_snap, res_tree, truncated = self._query_window(pid, wid, orig_title)
        if not res_snap or not res_tree or truncated:
            return
        orig_rows = [
            row for row, _cid, lbl in parse_sidebar_conversations(res_tree) if sidebar_title_matches(lbl, orig_title)
        ]
        if len(orig_rows) == 1:
            self.backend.click(f"{res_snap}:{orig_rows[0]}")

    def scan_and_approve_once(
        self,
        *,
        target_chat_id: str | None = None,
        dry_run: bool | None = None,
        before_click: Callable[[ApprovalAction], bool] | None = None,
    ) -> ScanResult:
        """Run one scan pass across eligible Gemini.app windows."""
        effective_dry_run = self.config.dry_run if dry_run is None else dry_run
        result = ScanResult()
        with self._lock:
            listed = self.backend.list_windows(self.config.app_name, bundle_id=self.config.bundle_id)
            windows = listed.get("windows") if isinstance(listed, dict) else None
            if not isinstance(windows, list):
                result.skipped_reasons.append("ax_unavailable_or_no_windows")
                return result

            use_local = (
                target_chat_id is not None or self.config.require_local_context or self.config.prefer_conversation_allow
            )
            query = LOCAL_CARD_QUERY if use_local else COMBINED_QUERY

            for win in windows:
                if not isinstance(win, dict) or win.get("layer") != 0:
                    continue
                bounds = win.get("bounds")
                if isinstance(bounds, dict) and float(bounds.get("width") or 0) < 300:
                    continue
                pid, wid = win.get("pid"), win.get("window_id")
                if not isinstance(pid, int) or not isinstance(wid, int):
                    continue

                result.windows_scanned += 1
                switched_from: str | None = None
                try:
                    snap, tree, truncated = self._query_window(pid, wid, query)
                    if snap is None or tree is None:
                        result.skipped_reasons.append("window_state_unavailable")
                        continue
                    if truncated:
                        result.skipped_reasons.append("tree_truncated")
                        continue
                    orig_title = extract_window_conversation_title(tree)
                    sidebar_rows = parse_sidebar_conversations(tree)

                    found = self._match_button(
                        tree,
                        snap,
                        target_chat_id=target_chat_id,
                        truncated=truncated,
                        skipped_reasons=result.skipped_reasons,
                    )
                    if found is not None:
                        action = self._execute_approval(
                            pid=pid,
                            wid=wid,
                            token=found[0],
                            label=found[1],
                            chat_id=target_chat_id or (current_conversation_id(tree) if use_local else None),
                            window_title=orig_title,
                            via_sidebar=False,
                            dry_run=effective_dry_run,
                            require_local=use_local,
                            before_click=before_click,
                        )
                        result.actions.append(action)
                        if target_chat_id is not None:
                            return result
                        # Clicking invalidates the snapshot, including any sidebar tokens.
                        continue

                    if effective_dry_run:
                        if found is None:
                            result.skipped_reasons.append("dry_run_skip_sidebar_switch")
                        continue

                    if self._is_frontmost(pid):
                        if found is None:
                            result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                        continue

                    candidates = [
                        (row, cid)
                        for row, cid, lbl in sidebar_rows
                        if (
                            (cid == target_chat_id)
                            if target_chat_id is not None
                            else bool(NEEDS_ATTENTION_RE.search(lbl))
                        )
                        and not (orig_title and sidebar_title_matches(lbl, orig_title))
                    ][: self.config.max_sidebar_candidates]

                    for idx, (row, cid) in enumerate(candidates):
                        token = f"{snap}:{row}"
                        if idx > 0:
                            ref_snap, ref_tree, partial = self._query_window(pid, wid, cid)
                            if not ref_snap or not ref_tree or partial:
                                continue
                            ref_rows = [r for r, c, _ in parse_sidebar_conversations(ref_tree) if c == cid]
                            if len(ref_rows) != 1:
                                continue
                            token = f"{ref_snap}:{ref_rows[0]}"

                        nav = self.backend.click(token)
                        if not isinstance(nav, dict) or nav.get("error") or nav.get("refused"):
                            continue
                        if switched_from is None:
                            switched_from = orig_title
                        if self.config.switch_delay_seconds > 0:
                            self._sleep(self.config.switch_delay_seconds)

                        sub_snap, sub_tree, sub_truncated = self._query_window(pid, wid, query)
                        if sub_snap is None or sub_tree is None:
                            continue
                        sub_title = extract_window_conversation_title(sub_tree)
                        found_sub = self._match_button(
                            sub_tree,
                            sub_snap,
                            target_chat_id=cid if use_local else target_chat_id,
                            truncated=sub_truncated,
                            skipped_reasons=result.skipped_reasons,
                        )
                        if found_sub is None:
                            continue
                        action = self._execute_approval(
                            pid=pid,
                            wid=wid,
                            token=found_sub[0],
                            label=found_sub[1],
                            chat_id=cid,
                            window_title=sub_title,
                            via_sidebar=True,
                            dry_run=effective_dry_run,
                            require_local=use_local,
                            before_click=before_click,
                        )
                        result.actions.append(action)
                        if target_chat_id is not None:
                            return result
                finally:
                    if switched_from:
                        self._restore_sidebar_tab(pid, wid, switched_from)
        return result

    def watch(
        self,
        *,
        interval: float = 3.0,
        dry_run: bool | None = None,
        target_chat_id: str | None = None,
        max_iterations: int | None = None,
        stop_event: threading.Event | None = None,
        on_scan: Callable[[ScanResult], None] | None = None,
    ) -> int:
        """Continuously poll Gemini.app windows and approve matching cards."""
        poll_interval = max(0.2, float(interval))
        total_approved = 0
        iterations = 0
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                result = self.scan_and_approve_once(target_chat_id=target_chat_id, dry_run=dry_run)
                total_approved += result.approved_count
                if on_scan is not None:
                    on_scan(result)
                iterations += 1
                if max_iterations is not None and iterations >= max_iterations:
                    break
                if stop_event is not None:
                    if stop_event.wait(poll_interval):
                        break
                else:
                    self._sleep(poll_interval)
        except KeyboardInterrupt:
            pass
        return total_approved

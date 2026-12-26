"""Standalone macOS Gemini.app confirmation card scanner and auto-approver."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

from .approver_state import ApprovalAction, ApproverConfig, ScanResult, StallBackoffTracker
from .card_matcher import (
    AFFIRM_PRIORITY,
    ALL_BUTTONS_QUERY,
    ALLOW,
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    APPROVAL_QUERY,
    AX_BUTTON_LINE_RE,
    AX_DELETE_GROUP_RE,
    AX_PRESS_ACTION_RE,
    AX_SHORTCUT_SUFFIX_RE,
    AX_SIDEBAR_CONV_RE,
    AX_WINDOW_TITLE_RE,
    CHROME_OR_MODEL_LABELS,
    COMBINED_QUERY,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    EXCLUDED_BUTTON_ID_RE,
    EXCLUDED_BUTTON_LABEL_RE,
    EXTENDED_ALLOW,
    LOCAL_CARD_QUERY,
    LOCAL_GROUP_HEADER_RE,
    LOCAL_MACHINE_CARD_RE,
    LOCAL_QUERY_TERMS,
    NEEDS_ATTENTION_RE,
    NON_CARD_GROUP_RE,
    QUESTION_WIDGET_RE,
    SKIP_LABELS,
    current_conversation_id,
    extract_window_conversation_title,
    find_approval_button,
    find_local_approval_button,
    normalize_label_set,
    parse_ax_buttons,
    parse_sidebar_conversations,
    prefer_conversation_allow_enabled,
    sidebar_title_matches,
)
from .macos_ax import run_native_ax_tool

logger = logging.getLogger(__name__)

__all__ = [
    "AFFIRM_PRIORITY",
    "ALL_BUTTONS_QUERY",
    "ALLOW",
    "ALLOW_ONCE",
    "ALWAYS_ALLOW",
    "APPROVAL_QUERY",
    "AXBackend",
    "AX_BUTTON_LINE_RE",
    "AX_DELETE_GROUP_RE",
    "AX_PRESS_ACTION_RE",
    "AX_SHORTCUT_SUFFIX_RE",
    "AX_SIDEBAR_CONV_RE",
    "AX_WINDOW_TITLE_RE",
    "ApprovalAction",
    "ApproverConfig",
    "CHROME_OR_MODEL_LABELS",
    "COMBINED_QUERY",
    "CONVERSATION_ALLOW",
    "DENY_LABELS",
    "EXCLUDED_BUTTON_ID_RE",
    "EXCLUDED_BUTTON_LABEL_RE",
    "EXTENDED_ALLOW",
    "LOCAL_CARD_QUERY",
    "LOCAL_GROUP_HEADER_RE",
    "LOCAL_MACHINE_CARD_RE",
    "MacGeminiApprover",
    "NEEDS_ATTENTION_RE",
    "NON_CARD_GROUP_RE",
    "NativeAXBackend",
    "QUESTION_WIDGET_RE",
    "SKIP_LABELS",
    "ScanResult",
    "current_conversation_id",
    "extract_window_conversation_title",
    "find_approval_button",
    "find_local_approval_button",
    "parse_ax_buttons",
    "parse_sidebar_conversations",
    "prefer_conversation_allow_enabled",
    "sidebar_title_matches",
]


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
                active = app.get("active")
                return active if isinstance(active, bool) else True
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

    def _extra_label_kwargs(self) -> dict[str, Any]:
        return {
            "prefer_persistent_allow": self.config.prefer_persistent_allow,
            "approve_all_buttons": self.config.approve_all_buttons,
            "skip_questions": self.config.skip_questions,
            "extra_always_allow": normalize_label_set(self.config.extra_always_allow),
            "extra_conversation_allow": normalize_label_set(self.config.extra_conversation_allow),
            "extra_allow": normalize_label_set(self.config.extra_allow),
            "extra_allow_once": normalize_label_set(self.config.extra_allow_once),
            "extra_deny": normalize_label_set(self.config.extra_deny),
            "ignore_labels": normalize_label_set(self.config.ignore_labels),
        }

    def _build_window_query(self, *, include_local: bool, include_sidebar: bool = True) -> str:
        if self.config.approve_all_buttons or self.config.prefer_persistent_allow:
            base = f"{ALL_BUTTONS_QUERY}|{LOCAL_QUERY_TERMS}" if include_local else ALL_BUTTONS_QUERY
        elif include_local:
            base = LOCAL_CARD_QUERY
        elif include_sidebar:
            base = COMBINED_QUERY
        else:
            base = APPROVAL_QUERY
        extras = (
            *self.config.extra_always_allow,
            *self.config.extra_conversation_allow,
            *self.config.extra_allow,
            *self.config.extra_allow_once,
            *self.config.extra_deny,
        )
        extra_terms = list(
            dict.fromkeys(cleaned for raw in extras if (cleaned := raw.replace("|", " ").strip()))
        )
        return f"{base}|{'|'.join(extra_terms)}" if extra_terms else base

    def _use_local_mode(self, target_chat_id: str | None) -> bool:
        return (
            target_chat_id is not None
            or self.config.require_local_context
            or (
                self.config.prefer_conversation_allow
                and not self.config.prefer_persistent_allow
                and not self.config.approve_all_buttons
            )
        )

    def _query_and_match(
        self,
        pid: int,
        wid: int,
        query: str,
        *,
        target_chat_id: str | None,
        skipped_reasons: list[str],
    ) -> tuple[str | None, str | None, bool, tuple[str, str] | None]:
        snap, tree, truncated = self._query_window(pid, wid, query)
        if snap is None or tree is None:
            skipped_reasons.append("window_state_unavailable")
            return None, None, truncated, None
        if truncated:
            skipped_reasons.append("tree_truncated")
            return snap, tree, True, None
        found = self._match_button(
            tree,
            snap,
            target_chat_id=target_chat_id,
            truncated=False,
            skipped_reasons=skipped_reasons,
        )
        return snap, tree, False, found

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
        if self._use_local_mode(target_chat_id):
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
                **self._extra_label_kwargs(),
            )
            if (
                found is None
                and find_approval_button(
                    tree,
                    snap,
                    allow_delete_group=True,
                    prefer_conversation_allow=prefer,
                    **self._extra_label_kwargs(),
                )
                is not None
            ):
                skipped_reasons.append("local_group_or_safety_rejected")
            return found

        found = find_approval_button(
            tree,
            snap,
            allow_delete_group=self.config.allow_delete_group,
            prefer_conversation_allow=prefer,
            **self._extra_label_kwargs(),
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
            verify_query = self._build_window_query(
                include_local=require_local,
                include_sidebar=chat_id is not None,
            )
            v_snap, v_tree, v_truncated = self._query_window(pid, wid, verify_query)
            if v_snap is None or v_tree is None or v_truncated:
                action.verified_dismissed = False
            elif chat_id is not None and current_conversation_id(v_tree) != chat_id:
                action.verified_dismissed = False
            else:
                if require_local:
                    still_present = find_local_approval_button(
                        v_tree,
                        v_snap,
                        allow_delete_group=self.config.allow_delete_group,
                        prefer_conversation_allow=self.config.prefer_conversation_allow,
                        target_chat_id=chat_id,
                        **self._extra_label_kwargs(),
                    )
                else:
                    still_present = find_approval_button(
                        v_tree,
                        v_snap,
                        allow_delete_group=self.config.allow_delete_group,
                        prefer_conversation_allow=self.config.prefer_conversation_allow,
                        **self._extra_label_kwargs(),
                    )
                action.verified_dismissed = still_present is None and not any(
                    current_label == label for _, current_label in parse_ax_buttons(v_tree)
                )
        return action

    def _restore_sidebar_tab(self, pid: int, wid: int, orig_title: str) -> None:
        if not self.config.restore_tab or self._is_frontmost(pid):
            return
        res_snap, res_tree, _truncated = self._query_window(pid, wid, orig_title)
        if not res_snap or not res_tree:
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

            use_local = self._use_local_mode(target_chat_id)
            query = self._build_window_query(include_local=use_local)

            for win in windows:
                if not isinstance(win, dict) or win.get("layer") != 0:
                    continue
                bounds = win.get("bounds")
                if isinstance(bounds, dict):
                    raw_width = bounds.get("width")
                    try:
                        width = float(raw_width) if raw_width is not None else 0.0
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(width) or width < 300:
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
                    orig_title = extract_window_conversation_title(tree)
                    sidebar_rows = parse_sidebar_conversations(tree)

                    found: tuple[str, str] | None = None
                    if truncated:
                        result.skipped_reasons.append("tree_truncated")
                    else:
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

                    if not candidates:
                        continue
                    if effective_dry_run:
                        result.skipped_reasons.append("dry_run_skip_sidebar_switch")
                        continue
                    if self._is_frontmost(pid):
                        result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                        continue

                    prev_title: str | None = orig_title
                    for idx, (row, cid) in enumerate(candidates):
                        token = f"{snap}:{row}"
                        if idx > 0:
                            if self._is_frontmost(pid):
                                result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                                break
                            ref_snap, ref_tree, _partial = self._query_window(pid, wid, cid)
                            if not ref_snap or not ref_tree:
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

                        max_settle_attempts = 4 if self.config.switch_delay_seconds > 0 else 1
                        settle_retry_delay = min(0.6, max(0.2, self.config.switch_delay_seconds))
                        sub_snap: str | None = None
                        sub_tree: str | None = None
                        sub_title: str | None = None
                        found_sub: tuple[str, str] | None = None
                        saw_title_flip = False
                        any_window_state = False
                        aborted_frontmost = False

                        for attempt in range(max_settle_attempts):
                            if attempt > 0:
                                if self._is_frontmost(pid):
                                    result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                                    aborted_frontmost = True
                                    break
                                self._sleep(settle_retry_delay)
                            sub_snap, sub_tree, sub_truncated = self._query_window(pid, wid, query)
                            if sub_snap is None or sub_tree is None:
                                continue
                            any_window_state = True
                            sub_title = extract_window_conversation_title(sub_tree)
                            attempt_skips: list[str] = []
                            found_sub = self._match_button(
                                sub_tree,
                                sub_snap,
                                target_chat_id=cid if use_local else target_chat_id,
                                truncated=sub_truncated,
                                skipped_reasons=attempt_skips,
                            )
                            if found_sub is not None:
                                break
                            title_changed = bool(sub_title and prev_title is not None and sub_title != prev_title)
                            # If Gemini.app is busy rendering a long chat, wait for the window title
                            # to flip plus one extra tick so SwiftUI finishes mounting the card.
                            if attempt + 1 < max_settle_attempts:
                                if not title_changed:
                                    continue
                                if not saw_title_flip:
                                    saw_title_flip = True
                                    continue
                            result.skipped_reasons.extend(attempt_skips)
                            break

                        if aborted_frontmost:
                            break
                        if sub_title is not None:
                            prev_title = sub_title
                        if found_sub is None or sub_snap is None or sub_tree is None:
                            if not any_window_state:
                                result.skipped_reasons.append("window_state_unavailable")
                            continue
                        if self._is_frontmost(pid):
                            result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                            break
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
        max_backoff_seconds: float = 90.0,
    ) -> int:
        """Continuously poll Gemini.app windows and approve matching cards."""
        poll_interval = max(0.2, float(interval))
        backoff = StallBackoffTracker(
            poll_interval=poll_interval,
            backoff_cap=max(poll_interval, float(max_backoff_seconds)),
        )
        total_approved = 0
        iterations = 0
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    result = self.scan_and_approve_once(target_chat_id=target_chat_id, dry_run=dry_run)
                    total_approved += result.approved_count
                    if on_scan is not None:
                        on_scan(result)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:
                    logger.exception("Transient error during watch scan iteration; backing off")
                    result = ScanResult(skipped_reasons=["window_state_unavailable"])
                iterations += 1
                if max_iterations is not None and iterations >= max_iterations:
                    break
                sleep_for = backoff.next_sleep(result)
                if stop_event is not None:
                    if stop_event.wait(sleep_for):
                        break
                else:
                    self._sleep(sleep_for)
        except KeyboardInterrupt:
            pass
        return total_approved

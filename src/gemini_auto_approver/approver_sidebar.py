"""Sidebar navigation, settle polling, and AX backend helpers for MacGeminiApprover."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol

from .approver_actions import (
    is_unverified_card_on_cooldown,
    record_unverified_card,
    unverified_card_key,
)
from .approver_state import TERMINAL_NON_APPROVABLE_SKIP_REASONS, ApprovalAction, ScanResult
from .card_matcher import (
    _ZERO_WIDTH_CONTROL_RE,
    LOCAL_MACHINE_CARD_RE,
    NEEDS_ATTENTION_RE,
    extract_window_conversation_title,
    parse_sidebar_conversations,
    sidebar_title_matches,
)
from .macos_ax import run_native_ax_tool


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

    def _runner(self) -> Callable[[str, dict[str, Any]], dict[str, Any] | None]:
        from . import approver as approver_mod

        return getattr(approver_mod, "run_native_ax_tool", run_native_ax_tool)

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"app": app_name}
        if bundle_id:
            payload["bundle_id"] = bundle_id
        return self._runner()("list_windows", payload)

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"app": app_name}
        if bundle_id:
            payload["bundle_id"] = bundle_id
        return self._runner()("list_apps", payload)

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str,
        max_elements: int,
        timeout_ms: int,
    ) -> dict[str, Any] | None:
        return self._runner()(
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
        return self._runner()("click", {"element_token": element_token})


def select_sidebar_candidates(
    sidebar_rows: Sequence[tuple[int, str | None, str]],
    *,
    target_chat_id: str | None,
    orig_title: str | None,
    max_candidates: int,
) -> list[tuple[int, str | None]]:
    """Filter sidebar rows to candidate conversations that may hold approval cards."""
    return [
        (row, cid)
        for row, cid, lbl in sidebar_rows
        if ((cid == target_chat_id) if target_chat_id is not None else bool(NEEDS_ATTENTION_RE.search(lbl)))
        and not (orig_title and sidebar_title_matches(lbl, orig_title))
    ][:max_candidates]


def settle_sidebar_candidate(
    approver_obj: Any,
    *,
    pid: int,
    wid: int,
    cid: str | None,
    query: str,
    target_chat_id: str | None,
    use_local: bool,
    prev_title: str | None,
    skipped_reasons: list[str],
) -> tuple[str | None, str | None, str | None, tuple[str, str] | None, bool, bool]:
    """Wait for SwiftUI to render a switched sidebar conversation and match an approval button."""
    max_settle_attempts = 4 if approver_obj.config.switch_delay_seconds > 0 else 1
    settle_retry_delay = min(0.6, max(0.2, approver_obj.config.switch_delay_seconds))
    sub_snap: str | None = None
    sub_tree: str | None = None
    sub_title: str | None = None
    found_sub: tuple[str, str] | None = None
    saw_title_flip = False
    any_window_state = False
    aborted_frontmost = False

    for attempt in range(max_settle_attempts):
        if attempt > 0:
            if approver_obj._is_frontmost(pid):
                skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                aborted_frontmost = True
                break
            approver_obj._sleep(settle_retry_delay)
        sub_snap, sub_tree, sub_truncated = approver_obj._query_window(pid, wid, query)
        if sub_snap is None or sub_tree is None:
            continue
        any_window_state = True
        sub_title = extract_window_conversation_title(sub_tree)
        attempt_skips: list[str] = []
        found_sub = approver_obj._match_button(
            sub_tree,
            sub_snap,
            target_chat_id=cid if use_local else target_chat_id,
            truncated=sub_truncated,
            skipped_reasons=attempt_skips,
        )
        if found_sub is not None:
            break
        if any(reason in TERMINAL_NON_APPROVABLE_SKIP_REASONS for reason in attempt_skips):
            skipped_reasons.extend(attempt_skips)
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
        skipped_reasons.extend(attempt_skips)
        break

    return sub_snap, sub_tree, sub_title, found_sub, any_window_state, aborted_frontmost


def restore_sidebar_tab(approver_obj: Any, pid: int, wid: int, orig_title: str) -> None:
    """Restore the previously active sidebar conversation if configured and safe."""
    if not approver_obj.config.restore_tab or approver_obj._is_frontmost(pid):
        return
    res_snap, res_tree, _truncated = approver_obj._query_window(pid, wid, orig_title)
    if not res_snap or not res_tree:
        return
    orig_rows = [
        row for row, _cid, lbl in parse_sidebar_conversations(res_tree) if sidebar_title_matches(lbl, orig_title)
    ]
    if len(orig_rows) == 1:
        approver_obj.backend.click(f"{res_snap}:{orig_rows[0]}")


def scan_sidebar_candidates(
    approver_obj: Any,
    *,
    pid: int,
    wid: int,
    snap: str,
    sidebar_rows: list[tuple[int, str, str]],
    orig_title: str | None,
    query: str,
    target_chat_id: str | None,
    use_local: bool,
    effective_dry_run: bool,
    before_click: Callable[[ApprovalAction], bool] | None,
    result: ScanResult,
) -> bool:
    """Switch to eligible sidebar candidates in background and approve matching cards.

    Returns True when a targeted chat scan should stop immediately.
    """
    candidates = select_sidebar_candidates(
        sidebar_rows,
        target_chat_id=target_chat_id,
        orig_title=orig_title,
        max_candidates=approver_obj.config.max_sidebar_candidates,
    )
    if not candidates:
        return False
    if effective_dry_run:
        result.skipped_reasons.append("dry_run_skip_sidebar_switch")
        return False
    if approver_obj._is_frontmost(pid):
        result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
        return False

    switched_from: str | None = None
    prev_title: str | None = orig_title
    try:
        for idx, (row, cid) in enumerate(candidates):
            token = f"{snap}:{row}"
            if idx > 0:
                if approver_obj._is_frontmost(pid):
                    result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                    break
                if cid is None:
                    continue
                ref_snap, ref_tree, _partial = approver_obj._query_window(pid, wid, cid)
                if not ref_snap or not ref_tree:
                    continue
                ref_rows = [r for r, c, _ in parse_sidebar_conversations(ref_tree) if c == cid]
                if len(ref_rows) != 1:
                    continue
                token = f"{ref_snap}:{ref_rows[0]}"

            nav = approver_obj.backend.click(token)
            if not isinstance(nav, dict) or nav.get("error") or nav.get("refused"):
                continue
            if switched_from is None:
                switched_from = orig_title
            if approver_obj.config.switch_delay_seconds > 0:
                approver_obj._sleep(approver_obj.config.switch_delay_seconds)

            sub_snap, sub_tree, sub_title, found_sub, any_window_state, aborted_frontmost = settle_sidebar_candidate(
                approver_obj,
                pid=pid,
                wid=wid,
                cid=cid,
                query=query,
                target_chat_id=target_chat_id,
                use_local=use_local,
                prev_title=prev_title,
                skipped_reasons=result.skipped_reasons,
            )
            if aborted_frontmost:
                break
            if sub_title is not None:
                prev_title = sub_title
            if found_sub is None or sub_snap is None or sub_tree is None:
                if not any_window_state:
                    result.skipped_reasons.append("window_state_unavailable")
                elif (
                    use_local
                    and sub_tree is not None
                    and not any(r in TERMINAL_NON_APPROVABLE_SKIP_REASONS for r in result.skipped_reasons[-1:])
                    and not LOCAL_MACHINE_CARD_RE.search(_ZERO_WIDTH_CONTROL_RE.sub("", sub_tree))
                ):
                    result.skipped_reasons.append("candidate_missing_local_machine_context")
                continue
            if approver_obj._is_frontmost(pid):
                result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                break
            if approver_obj._check_model_downgrade(
                sub_tree,
                chat_id=cid,
                window_title=sub_title,
                skipped_reasons=result.skipped_reasons,
                has_approval_card=True,
            ):
                if target_chat_id is not None:
                    return True
                continue
            card_key = unverified_card_key(
                pid=pid,
                wid=wid,
                chat_id=cid,
                window_title=sub_title,
                label=found_sub[1],
                tree=sub_tree,
            )
            if not effective_dry_run and is_unverified_card_on_cooldown(approver_obj, card_key):
                result.skipped_reasons.append("unverified_click_cooldown")
                if target_chat_id is not None:
                    return True
                continue
            action = approver_obj._execute_approval(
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
            if action.clicked and action.error is None and action.verified_dismissed is False:
                record_unverified_card(approver_obj, card_key)
            result.actions.append(action)
            if target_chat_id is not None:
                return True
    finally:
        if switched_from:
            approver_obj._restore_sidebar_tab(pid, wid, switched_from)
    return False


__all__ = [
    "AXBackend",
    "ApprovalAction",
    "NativeAXBackend",
    "restore_sidebar_tab",
    "scan_sidebar_candidates",
    "select_sidebar_candidates",
    "settle_sidebar_candidate",
]

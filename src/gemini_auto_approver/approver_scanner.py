"""Single-pass multi-window scan orchestrator for MacGeminiApprover."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from .approver_actions import (
    is_unverified_card_on_cooldown,
    record_unverified_card,
    unverified_card_key,
)
from .approver_sidebar import scan_sidebar_candidates
from .approver_state import ApprovalAction, ScanResult
from .card_matcher import (
    current_conversation_id,
    extract_selected_model,
    extract_window_conversation_title,
    parse_sidebar_conversations,
)

__all__ = [
    "eligible_window_ids",
    "scan_windows_once",
]


def eligible_window_ids(win: Any) -> tuple[int, int] | None:
    """Return (pid, window_id) for layer-0 windows with finite width >= 300px, else None."""
    if not isinstance(win, dict) or win.get("layer") != 0:
        return None
    bounds = win.get("bounds")
    if isinstance(bounds, dict):
        raw_width = bounds.get("width")
        try:
            width = float(raw_width) if raw_width is not None else 0.0
        except (TypeError, ValueError):
            return None
        if not math.isfinite(width) or width < 300:
            return None
    pid, wid = win.get("pid"), win.get("window_id")
    if not isinstance(pid, int) or not isinstance(wid, int):
        return None
    return pid, wid


def scan_windows_once(
    approver_obj: Any,
    *,
    target_chat_id: str | None = None,
    effective_dry_run: bool = False,
    before_click: Callable[[ApprovalAction], bool] | None = None,
) -> ScanResult:
    """Scan all eligible Gemini.app windows once and approve matching confirmation cards."""
    result = ScanResult()
    listed = approver_obj.backend.list_windows(
        approver_obj.config.app_name,
        bundle_id=approver_obj.config.bundle_id,
    )
    windows = listed.get("windows") if isinstance(listed, dict) else None
    if not isinstance(windows, list):
        result.skipped_reasons.append("ax_unavailable_or_no_windows")
        return result

    use_local = approver_obj._use_local_mode(target_chat_id)
    query = approver_obj._build_window_query(include_local=use_local)
    if target_chat_id and target_chat_id not in query:
        query = f"{query}|{target_chat_id}"
    readable_windows = 0
    unavailable_windows = 0

    for win in windows:
        ids = eligible_window_ids(win)
        if ids is None:
            continue
        pid, wid = ids
        result.windows_scanned += 1
        snap, tree, truncated = approver_obj._query_window(pid, wid, query)
        if snap is None or tree is None:
            unavailable_windows += 1
            continue
        readable_windows += 1
        orig_title = extract_window_conversation_title(tree)
        sidebar_rows = parse_sidebar_conversations(tree)
        active_chat_id = target_chat_id or current_conversation_id(tree)
        selected_model = extract_selected_model(tree)
        active_keys = approver_obj._conversation_keys(active_chat_id, orig_title)
        if selected_model in {"neon", "carbon"} and active_keys:
            approver_obj._record_high_tier_model(active_keys, selected_model)

        found: tuple[str, str] | None = None
        if truncated:
            result.skipped_reasons.append("tree_truncated")
        else:
            found = approver_obj._match_button(
                tree,
                snap,
                target_chat_id=target_chat_id,
                truncated=truncated,
                skipped_reasons=result.skipped_reasons,
            )
        if found is not None:
            if approver_obj._check_model_downgrade(
                tree,
                chat_id=active_chat_id,
                window_title=orig_title,
                skipped_reasons=result.skipped_reasons,
                has_approval_card=True,
                selected_model=selected_model,
            ):
                if target_chat_id is not None:
                    return result
                found = None
        if found is not None:
            resolved_chat_id = target_chat_id or (current_conversation_id(tree) if use_local else None)
            card_key = unverified_card_key(
                pid=pid,
                wid=wid,
                chat_id=resolved_chat_id,
                window_title=orig_title,
                label=found[1],
                tree=tree,
            )
            if not effective_dry_run and is_unverified_card_on_cooldown(approver_obj, card_key):
                result.skipped_reasons.append("unverified_click_cooldown")
                if target_chat_id is not None:
                    return result
            else:
                action = approver_obj._execute_approval(
                    pid=pid,
                    wid=wid,
                    token=found[0],
                    label=found[1],
                    chat_id=resolved_chat_id,
                    window_title=orig_title,
                    via_sidebar=False,
                    dry_run=effective_dry_run,
                    require_local=use_local,
                    before_click=before_click,
                )
                if action.clicked and action.error is None and action.verified_dismissed is False:
                    record_unverified_card(approver_obj, card_key)
                result.actions.append(action)
                if target_chat_id is not None:
                    return result
                continue

        if scan_sidebar_candidates(
            approver_obj,
            pid=pid,
            wid=wid,
            snap=snap,
            sidebar_rows=sidebar_rows,
            orig_title=orig_title,
            query=query,
            target_chat_id=target_chat_id,
            use_local=use_local,
            effective_dry_run=effective_dry_run,
            before_click=before_click,
            result=result,
        ):
            return result

    if unavailable_windows > 0:
        reason = "window_state_unavailable" if readable_windows == 0 else "secondary_window_unavailable"
        result.skipped_reasons.extend([reason] * unavailable_windows)
    return result

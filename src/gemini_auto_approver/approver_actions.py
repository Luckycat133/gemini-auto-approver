"""Approval click execution, stale-element retry, and dismissal verification helpers."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from typing import Any

from .approver_queries import (
    build_window_query,
    extra_label_kwargs,
    is_app_frontmost,
    match_approval_button,
    query_window_state,
    use_local_mode,
)
from .approver_state import ApprovalAction
from .card_matcher import (
    current_conversation_id,
    extract_window_conversation_title,
    find_approval_button,
    find_local_approval_button,
    parse_ax_buttons,
)

_ROW_PREFIX_RE = re.compile(r"^\s*-\s*\[\d+\]\s*")


def unverified_card_key(
    *,
    pid: int,
    wid: int,
    chat_id: str | None,
    window_title: str | None,
    label: str,
    tree: str = "",
) -> str:
    """Compute a stable per-card fingerprint ignoring ephemeral row numbers and sidebar rows."""
    scope = chat_id or (window_title or "").strip().casefold()
    card_lines = [
        _ROW_PREFIX_RE.sub("", line).strip()
        for line in tree.splitlines()
        if ("AXStaticText" in line or "AXButton" in line or "AXGroup" in line)
        and "sidebar.conversation." not in line
        and "tab_stop_model_selector" not in line
    ]
    digest = hashlib.sha256("\n".join(card_lines).encode("utf-8")).hexdigest()[:16] if card_lines else ""
    return f"{pid}:{wid}:{scope}:{label}:{digest}"


def is_unverified_card_on_cooldown(approver_obj: Any, card_key: str) -> bool:
    """Return True when the exact card recently returned verified_dismissed=False."""
    cache = getattr(approver_obj, "_unverified_cooldown_cache", None)
    ttl = float(getattr(approver_obj.config, "unverified_cooldown_seconds", 0.0))
    if cache is None or ttl <= 0:
        return False
    monotonic_fn = getattr(approver_obj, "_monotonic", time.monotonic)
    return bool(cache.seen_recently(card_key, ttl_seconds=ttl, now=monotonic_fn()))


def record_unverified_card(approver_obj: Any, card_key: str) -> None:
    """Record a card whose approval click could not be verified as dismissed."""
    cache = getattr(approver_obj, "_unverified_cooldown_cache", None)
    ttl = float(getattr(approver_obj.config, "unverified_cooldown_seconds", 0.0))
    if cache is None or ttl <= 0:
        return
    monotonic_fn = getattr(approver_obj, "_monotonic", time.monotonic)
    cache.record(card_key, now=monotonic_fn())


def _click_error_message(clicked: Any) -> str:
    if not isinstance(clicked, dict):
        return "click_failed"
    if clicked.get("error"):
        return str(clicked["error"])
    if clicked.get("refused"):
        refused = clicked["refused"]
        return "refused" if refused is True else str(refused)
    return "click_failed"


def _is_stale_element_error(error_msg: str) -> bool:
    return "code=-25202" in error_msg or "snapshot or element expired" in error_msg


def _retry_stale_click(
    approver_obj: Any,
    *,
    pid: int,
    wid: int,
    label: str,
    chat_id: str | None,
    window_title: str | None,
    via_sidebar: bool,
    require_local: bool,
) -> tuple[str | None, dict[str, Any] | None, str | None]:
    """Re-query and retry pressing the exact same button once after a stale AXUIElement error."""
    frontmost_fn = getattr(approver_obj, "_is_frontmost", None)
    if via_sidebar:
        is_front = frontmost_fn(pid) if callable(frontmost_fn) else is_app_frontmost(approver_obj, pid)
        if is_front:
            return None, None, None
    config = approver_obj.config
    retry_query = build_window_query(
        config,
        include_local=require_local,
        include_sidebar=chat_id is not None,
    )
    r_snap, r_tree, r_truncated = query_window_state(approver_obj, pid, wid, retry_query)
    if r_snap is None or r_tree is None or r_truncated:
        return None, None, None
    downgrade_fn = getattr(approver_obj, "_check_model_downgrade", None)
    if callable(downgrade_fn):
        r_title = extract_window_conversation_title(r_tree) or window_title
        if downgrade_fn(
            r_tree,
            chat_id=chat_id,
            window_title=r_title,
            skipped_reasons=[],
            has_approval_card=True,
        ):
            return None, None, "model_downgraded_to_helium"
    refound = match_approval_button(
        approver_obj,
        r_tree,
        r_snap,
        target_chat_id=chat_id if require_local else None,
        truncated=False,
        skipped_reasons=[],
    )
    if refound is None or refound[1] != label:
        return None, None, None
    if via_sidebar:
        is_front = frontmost_fn(pid) if callable(frontmost_fn) else is_app_frontmost(approver_obj, pid)
        if is_front:
            return None, None, None
    retried = approver_obj.backend.click(refound[0])
    return refound[0], retried if isinstance(retried, dict) else None, None


def _is_card_dismissed(
    config: Any,
    *,
    snap_id: str | None,
    tree_md: str | None,
    is_trunc: bool,
    chat_id: str | None,
    label: str,
    require_local: bool,
) -> bool:
    if snap_id is None or tree_md is None or is_trunc:
        return False
    if chat_id is not None and current_conversation_id(tree_md) != chat_id:
        return False
    label_kwargs = extra_label_kwargs(config)
    if require_local:
        still_present = find_local_approval_button(
            tree_md,
            snap_id,
            allow_delete_group=config.allow_delete_group,
            prefer_conversation_allow=config.prefer_conversation_allow,
            target_chat_id=chat_id,
            **label_kwargs,
        )
    else:
        still_present = find_approval_button(
            tree_md,
            snap_id,
            allow_delete_group=config.allow_delete_group,
            prefer_conversation_allow=config.prefer_conversation_allow,
            **label_kwargs,
        )
    return still_present is None and not any(current_label == label for _, current_label in parse_ax_buttons(tree_md))


def _verify_card_dismissed(
    approver_obj: Any,
    *,
    pid: int,
    wid: int,
    chat_id: str | None,
    label: str,
    require_local: bool,
) -> bool:
    config = approver_obj.config
    if config.verify_delay_seconds > 0:
        approver_obj._sleep(config.verify_delay_seconds)
    verify_query = build_window_query(
        config,
        include_local=require_local,
        include_sidebar=chat_id is not None,
    )
    v_snap, v_tree, v_truncated = query_window_state(approver_obj, pid, wid, verify_query)
    used_verify_retry = False
    if v_snap is None or v_tree is None or v_truncated:
        used_verify_retry = True
        retry_delay = min(0.4, config.verify_delay_seconds) if config.verify_delay_seconds > 0 else 0.0
        if retry_delay > 0:
            approver_obj._sleep(retry_delay)
        v_snap, v_tree, v_truncated = query_window_state(approver_obj, pid, wid, verify_query)

    dismissed = _is_card_dismissed(
        config,
        snap_id=v_snap,
        tree_md=v_tree,
        is_trunc=v_truncated,
        chat_id=chat_id,
        label=label,
        require_local=require_local,
    )
    if not dismissed and not used_verify_retry and config.verify_delay_seconds > 0:
        approver_obj._sleep(min(0.4, config.verify_delay_seconds))
        v_snap, v_tree, v_truncated = query_window_state(approver_obj, pid, wid, verify_query)
        dismissed = _is_card_dismissed(
            config,
            snap_id=v_snap,
            tree_md=v_tree,
            is_trunc=v_truncated,
            chat_id=chat_id,
            label=label,
            require_local=require_local,
        )
    return dismissed


def execute_approval(
    approver_obj: Any,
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
    """Click an approval button and optionally verify that the card was dismissed."""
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
    clicked = approver_obj.backend.click(token)
    if not isinstance(clicked, dict) or clicked.get("error") or clicked.get("refused"):
        first_error = _click_error_message(clicked)
        if _is_stale_element_error(first_error):
            fresh_token, retried, override_error = _retry_stale_click(
                approver_obj,
                pid=pid,
                wid=wid,
                label=label,
                chat_id=chat_id,
                window_title=window_title,
                via_sidebar=via_sidebar,
                require_local=require_local,
            )
            if override_error is not None:
                action.error = override_error
                return action
            if (
                fresh_token is not None
                and retried is not None
                and not retried.get("error")
                and not retried.get("refused")
            ):
                action.element_token = fresh_token
                clicked = retried
            else:
                action.error = _click_error_message(retried) if retried is not None else first_error
                return action
        else:
            action.error = first_error
            return action
    action.clicked = True
    if approver_obj.config.verify_dismissal:
        action.verified_dismissed = _verify_card_dismissed(
            approver_obj,
            pid=pid,
            wid=wid,
            chat_id=chat_id,
            label=label,
            require_local=require_local,
        )
    return action


__all__ = [
    "build_window_query",
    "execute_approval",
    "extra_label_kwargs",
    "is_app_frontmost",
    "is_unverified_card_on_cooldown",
    "match_approval_button",
    "query_window_state",
    "record_unverified_card",
    "unverified_card_key",
    "use_local_mode",
]

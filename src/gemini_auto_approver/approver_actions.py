"""Window query, button matching, and approval execution helpers for MacGeminiApprover."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .approver_state import ApprovalAction
from .card_matcher import (
    _ZERO_WIDTH_CONTROL_RE,
    ALL_BUTTONS_CHAT_QUERY,
    ALL_BUTTONS_QUERY,
    APPROVAL_QUERY,
    AX_DELETE_GROUP_RE,
    COMBINED_QUERY,
    LOCAL_CARD_QUERY,
    LOCAL_MACHINE_CARD_RE,
    LOCAL_QUERY_TERMS,
    current_conversation_id,
    extract_window_conversation_title,
    find_approval_button,
    find_local_approval_button,
    normalize_label_set,
    parse_ax_buttons,
)


def is_app_frontmost(approver_obj: Any, pid: int) -> bool:
    """Return True when target app is frontmost or status cannot be determined."""
    listed = approver_obj.backend.list_apps(approver_obj.config.app_name, bundle_id=approver_obj.config.bundle_id)
    apps = listed.get("apps") if isinstance(listed, dict) else None
    if not isinstance(apps, list):
        return True
    for app in apps:
        if isinstance(app, dict) and app.get("pid") == pid:
            active = app.get("active")
            return active if isinstance(active, bool) else True
    return True


def query_window_state(approver_obj: Any, pid: int, wid: int, query: str) -> tuple[str | None, str | None, bool]:
    """Query accessibility snapshot, tree markdown, and truncation flag for a window."""
    state = approver_obj.backend.get_window_state(
        pid=pid,
        window_id=wid,
        query=query,
        max_elements=approver_obj.config.max_elements,
        timeout_ms=approver_obj.config.timeout_ms,
    )
    if not isinstance(state, dict):
        return None, None, False
    snap = state.get("snapshot_id")
    tree = state.get("tree_markdown")
    truncated = bool(state.get("truncated"))
    if not isinstance(snap, str) or not isinstance(tree, str):
        return None, None, truncated
    return snap, tree, truncated


def extra_label_kwargs(config: Any) -> dict[str, Any]:
    """Build normalized extra label keyword arguments from ApproverConfig."""
    return {
        "prefer_persistent_allow": config.prefer_persistent_allow,
        "approve_all_buttons": config.approve_all_buttons,
        "skip_questions": config.skip_questions,
        "extra_always_allow": normalize_label_set(config.extra_always_allow),
        "extra_conversation_allow": normalize_label_set(config.extra_conversation_allow),
        "extra_allow": normalize_label_set(config.extra_allow),
        "extra_allow_once": normalize_label_set(config.extra_allow_once),
        "extra_deny": normalize_label_set(config.extra_deny),
        "ignore_labels": normalize_label_set(config.ignore_labels),
    }


def build_window_query(config: Any, *, include_local: bool, include_sidebar: bool = True) -> str:
    """Construct the accessibility query string for a window scan."""
    if config.approve_all_buttons or config.prefer_persistent_allow:
        all_buttons = ALL_BUTTONS_QUERY if include_sidebar else ALL_BUTTONS_CHAT_QUERY
        base = f"{all_buttons}|{LOCAL_QUERY_TERMS}" if include_local else all_buttons
    elif include_local:
        base = LOCAL_CARD_QUERY
    elif include_sidebar:
        base = COMBINED_QUERY
    else:
        base = APPROVAL_QUERY
    extras = (
        *config.extra_always_allow,
        *config.extra_conversation_allow,
        *config.extra_allow,
        *config.extra_allow_once,
        *config.extra_deny,
    )
    extra_terms = list(dict.fromkeys(cleaned for raw in extras if (cleaned := raw.replace("|", " ").strip())))
    query = f"{base}|{'|'.join(extra_terms)}" if extra_terms else base
    if getattr(config, "guard_model_downgrade", True):
        query = f"{query}|tab_stop_model_selector|选择模型|Select model"
    return query


def use_local_mode(config: Any, target_chat_id: str | None) -> bool:
    """Determine whether window scanning should enforce local machine card context."""
    return (
        target_chat_id is not None
        or config.require_local_context
        or (config.prefer_conversation_allow and not config.prefer_persistent_allow and not config.approve_all_buttons)
    )


def match_approval_button(
    approver_obj: Any,
    tree: str,
    snap: str,
    *,
    target_chat_id: str | None,
    truncated: bool,
    skipped_reasons: list[str],
) -> tuple[str, str] | None:
    """Match an approval button in an accessibility tree according to approver config."""
    if truncated:
        skipped_reasons.append("tree_truncated")
        return None
    config = approver_obj.config
    prefer = config.prefer_conversation_allow
    label_kwargs = extra_label_kwargs(config)
    if use_local_mode(config, target_chat_id):
        if target_chat_id is not None and current_conversation_id(tree) != target_chat_id:
            return None
        if not LOCAL_MACHINE_CARD_RE.search(_ZERO_WIDTH_CONTROL_RE.sub("", tree)):
            skipped_reasons.append("missing_local_machine_context")
            return None
        found = find_local_approval_button(
            tree,
            snap,
            allow_delete_group=config.allow_delete_group,
            prefer_conversation_allow=prefer,
            target_chat_id=target_chat_id,
            **label_kwargs,
        )
        if (
            found is None
            and find_approval_button(
                tree,
                snap,
                allow_delete_group=True,
                prefer_conversation_allow=prefer,
                **label_kwargs,
            )
            is not None
        ):
            skipped_reasons.append("local_group_or_safety_rejected")
        return found

    found = find_approval_button(
        tree,
        snap,
        allow_delete_group=config.allow_delete_group,
        prefer_conversation_allow=prefer,
        **label_kwargs,
    )
    if found is None and not config.allow_delete_group and AX_DELETE_GROUP_RE.search(tree):
        skipped_reasons.append("delete_group_rejected")
    return found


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
    config = approver_obj.config
    if config.verify_dismissal:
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

        def _is_dismissed(snap_id: str | None, tree_md: str | None, is_trunc: bool) -> bool:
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
            return still_present is None and not any(
                current_label == label for _, current_label in parse_ax_buttons(tree_md)
            )

        dismissed = _is_dismissed(v_snap, v_tree, v_truncated)
        if not dismissed and not used_verify_retry and config.verify_delay_seconds > 0:
            approver_obj._sleep(min(0.4, config.verify_delay_seconds))
            v_snap, v_tree, v_truncated = query_window_state(approver_obj, pid, wid, verify_query)
            dismissed = _is_dismissed(v_snap, v_tree, v_truncated)
        action.verified_dismissed = dismissed
    return action


__all__ = [
    "build_window_query",
    "execute_approval",
    "extra_label_kwargs",
    "is_app_frontmost",
    "match_approval_button",
    "query_window_state",
    "use_local_mode",
]

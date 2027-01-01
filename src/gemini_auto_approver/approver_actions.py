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
        action.error = str(clicked.get("error") if isinstance(clicked, dict) else "click_failed")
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
        if v_snap is None or v_tree is None or v_truncated:
            retry_delay = min(0.4, config.verify_delay_seconds) if config.verify_delay_seconds > 0 else 0.0
            if retry_delay > 0:
                approver_obj._sleep(retry_delay)
            v_snap, v_tree, v_truncated = query_window_state(approver_obj, pid, wid, verify_query)
        if v_snap is None or v_tree is None or v_truncated:
            action.verified_dismissed = False
        elif chat_id is not None and current_conversation_id(v_tree) != chat_id:
            action.verified_dismissed = False
        else:
            label_kwargs = extra_label_kwargs(config)
            if require_local:
                still_present = find_local_approval_button(
                    v_tree,
                    v_snap,
                    allow_delete_group=config.allow_delete_group,
                    prefer_conversation_allow=config.prefer_conversation_allow,
                    target_chat_id=chat_id,
                    **label_kwargs,
                )
            else:
                still_present = find_approval_button(
                    v_tree,
                    v_snap,
                    allow_delete_group=config.allow_delete_group,
                    prefer_conversation_allow=config.prefer_conversation_allow,
                    **label_kwargs,
                )
            action.verified_dismissed = still_present is None and not any(
                current_label == label for _, current_label in parse_ax_buttons(v_tree)
            )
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

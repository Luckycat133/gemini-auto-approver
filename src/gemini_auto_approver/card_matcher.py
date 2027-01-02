"""UI card detection, button normalization, and approval selection facade."""

from __future__ import annotations

from gemini_auto_approver.card_guards import (
    TERMINAL_CARD_REASON_CLOSED_MANDATE,
    TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC,
    _extract_card_groups_with_buttons,
    classify_terminal_card_payload,
    classify_terminal_non_approvable_card,
    extract_card_groups,
    is_excluded_approval_button,
    is_question_group,
)
from gemini_auto_approver.card_local_matcher import (
    _RESOLVED_CARD_MARKER_RE,
    _is_resolved_historical_line,
    find_local_approval_button,
)
from gemini_auto_approver.card_patterns import (
    _CONFIRM_SHORTCUT_RE,
    _ESCAPE_SHORTCUT_RE,
    _TRAILING_SHORTCUT_HINT_RE,
    _ZERO_WIDTH_CONTROL_RE,
    AFFIRM_PRIORITY,
    ALL_BUTTONS_CHAT_QUERY,
    ALL_BUTTONS_QUERY,
    ALLOW,
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    APPROVAL_QUERY,
    AX_BUTTON_LINE_RE,
    AX_DELETE_GROUP_RE,
    AX_DISABLED_RE,
    AX_GROUP_HEADER_RE,
    AX_PRESS_ACTION_RE,
    AX_SHORTCUT_SUFFIX_RE,
    AX_SIDEBAR_CONV_RE,
    AX_WINDOW_TITLE_RE,
    CHROME_OR_MODEL_LABELS,
    CLOSED_MANDATE_CARD_RE,
    COMBINED_QUERY,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    DESTRUCTIVE_ACTION_RE,
    DESTRUCTIVE_CARD_CONTEXT_RE,
    ENTERPRISE_DENIED_EECC_RE,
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
    _parse_button_entries,
    _strip_shortcut_hints,
    current_conversation_id,
    extract_selected_model,
    extract_window_conversation_title,
    normalize_label,
    normalize_label_set,
    parse_ax_buttons,
    parse_sidebar_conversations,
    prefer_conversation_allow_enabled,
    sidebar_title_matches,
)
from gemini_auto_approver.card_selector import _select_button_entries, select_button

__all__ = [
    "AFFIRM_PRIORITY",
    "ALL_BUTTONS_CHAT_QUERY",
    "ALL_BUTTONS_QUERY",
    "ALLOW",
    "ALLOW_ONCE",
    "ALWAYS_ALLOW",
    "APPROVAL_QUERY",
    "AX_BUTTON_LINE_RE",
    "AX_DELETE_GROUP_RE",
    "AX_DISABLED_RE",
    "AX_GROUP_HEADER_RE",
    "AX_PRESS_ACTION_RE",
    "AX_SHORTCUT_SUFFIX_RE",
    "AX_SIDEBAR_CONV_RE",
    "AX_WINDOW_TITLE_RE",
    "CHROME_OR_MODEL_LABELS",
    "CLOSED_MANDATE_CARD_RE",
    "COMBINED_QUERY",
    "CONVERSATION_ALLOW",
    "DENY_LABELS",
    "DESTRUCTIVE_ACTION_RE",
    "DESTRUCTIVE_CARD_CONTEXT_RE",
    "ENTERPRISE_DENIED_EECC_RE",
    "EXCLUDED_BUTTON_ID_RE",
    "EXCLUDED_BUTTON_LABEL_RE",
    "EXTENDED_ALLOW",
    "LOCAL_CARD_QUERY",
    "LOCAL_GROUP_HEADER_RE",
    "LOCAL_MACHINE_CARD_RE",
    "LOCAL_QUERY_TERMS",
    "NEEDS_ATTENTION_RE",
    "NON_CARD_GROUP_RE",
    "QUESTION_WIDGET_RE",
    "SKIP_LABELS",
    "TERMINAL_CARD_REASON_CLOSED_MANDATE",
    "TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC",
    "_CONFIRM_SHORTCUT_RE",
    "_ESCAPE_SHORTCUT_RE",
    "_RESOLVED_CARD_MARKER_RE",
    "_TRAILING_SHORTCUT_HINT_RE",
    "_ZERO_WIDTH_CONTROL_RE",
    "_extract_card_groups_with_buttons",
    "_is_resolved_historical_line",
    "_parse_button_entries",
    "_select_button_entries",
    "_strip_shortcut_hints",
    "classify_terminal_card_payload",
    "classify_terminal_non_approvable_card",
    "current_conversation_id",
    "extract_card_groups",
    "extract_selected_model",
    "extract_window_conversation_title",
    "find_approval_button",
    "find_local_approval_button",
    "is_excluded_approval_button",
    "is_question_group",
    "normalize_label",
    "normalize_label_set",
    "parse_ax_buttons",
    "parse_sidebar_conversations",
    "prefer_conversation_allow_enabled",
    "select_button",
    "sidebar_title_matches",
]


def find_approval_button(
    tree_markdown: str,
    snapshot_id: str,
    *,
    allow_delete_group: bool = False,
    prefer_conversation_allow: bool | None = None,
    prefer_persistent_allow: bool = False,
    approve_all_buttons: bool = False,
    skip_questions: bool = True,
    extra_always_allow: frozenset[str] = frozenset(),
    extra_conversation_allow: frozenset[str] = frozenset(),
    extra_allow: frozenset[str] = frozenset(),
    extra_allow_once: frozenset[str] = frozenset(),
    extra_deny: frozenset[str] = frozenset(),
    ignore_labels: frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    """Match a confirmation card button while skipping question/clarification cards."""
    if not allow_delete_group and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    if DESTRUCTIVE_CARD_CONTEXT_RE.search(tree_markdown):
        return None
    if classify_terminal_non_approvable_card(tree_markdown) is not None:
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow
    kwargs = dict(
        prefer=prefer,
        verified_local=False,
        prefer_persistent=prefer_persistent_allow,
        approve_all_buttons=approve_all_buttons,
        extra_always_allow=extra_always_allow,
        extra_conversation_allow=extra_conversation_allow,
        extra_allow=extra_allow,
        extra_allow_once=extra_allow_once,
        extra_deny=extra_deny,
        ignore_labels=ignore_labels,
    )
    if approve_all_buttons or prefer_persistent_allow:
        card_groups = _extract_card_groups_with_buttons(tree_markdown)
        for group, group_entries in reversed(card_groups):
            if DESTRUCTIVE_CARD_CONTEXT_RE.search(group):
                continue
            if skip_questions and is_question_group(group):
                continue
            if not (2 <= len(group_entries) <= 4):
                continue
            choice = _select_button_entries(group_entries, snapshot_id, in_card_group=True, **kwargs)
            if choice is not None:
                return choice
        if skip_questions and QUESTION_WIDGET_RE.search(tree_markdown):
            return None
        return _select_button_entries(
            _parse_button_entries(tree_markdown),
            snapshot_id,
            **{**kwargs, "allow_positional_fallback": False},
        )
    return _select_button_entries(_parse_button_entries(tree_markdown), snapshot_id, **kwargs)

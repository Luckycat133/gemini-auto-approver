"""UI card detection, button normalization, and approval selection facade."""

from __future__ import annotations

from gemini_auto_approver.card_guards import (
    TERMINAL_CARD_REASON_CLOSED_MANDATE,
    TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC,
    _extract_card_groups_with_buttons,
    _is_question_group_entries,
    classify_terminal_card_payload,
    classify_terminal_non_approvable_card,
    extract_card_groups,
    is_excluded_approval_button,
    is_question_group,
)
from gemini_auto_approver.card_local_matcher import find_local_approval_button
from gemini_auto_approver.card_patterns import (
    _ZERO_WIDTH_CONTROL_RE,
    ALL_BUTTONS_CHAT_QUERY,
    ALL_BUTTONS_QUERY,
    ALLOW_ONCE,
    APPROVAL_QUERY,
    AX_DELETE_GROUP_RE,
    COMBINED_QUERY,
    CONVERSATION_ALLOW,
    DESTRUCTIVE_CARD_CONTEXT_RE,
    LOCAL_CARD_QUERY,
    LOCAL_MACHINE_CARD_RE,
    LOCAL_QUERY_TERMS,
    NEEDS_ATTENTION_RE,
    QUESTION_WIDGET_RE,
    _parse_button_line,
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
    "ALL_BUTTONS_CHAT_QUERY",
    "ALL_BUTTONS_QUERY",
    "ALLOW_ONCE",
    "APPROVAL_QUERY",
    "AX_DELETE_GROUP_RE",
    "COMBINED_QUERY",
    "CONVERSATION_ALLOW",
    "LOCAL_CARD_QUERY",
    "LOCAL_MACHINE_CARD_RE",
    "LOCAL_QUERY_TERMS",
    "NEEDS_ATTENTION_RE",
    "TERMINAL_CARD_REASON_CLOSED_MANDATE",
    "TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC",
    "_ZERO_WIDTH_CONTROL_RE",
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
    if not tree_markdown or "AXButton" not in tree_markdown or "press" not in tree_markdown:
        return None
    lines = tree_markdown.splitlines()
    parsed_lines = [_parse_button_line(line) for line in lines]
    all_entries = [entry for entry in parsed_lines if entry is not None]
    if not all_entries:
        return None
    if not allow_delete_group and "AXGroup" in tree_markdown and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    if DESTRUCTIVE_CARD_CONTEXT_RE.search(tree_markdown):
        return None
    if classify_terminal_non_approvable_card(tree_markdown) is not None:
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow

    def _select(
        entries: list[tuple[int, str, bool, bool]],
        *,
        in_card_group: bool = False,
        allow_positional_fallback: bool | None = None,
    ) -> tuple[str, str] | None:
        return _select_button_entries(
            entries,
            snapshot_id,
            prefer=prefer,
            verified_local=False,
            prefer_persistent=prefer_persistent_allow,
            approve_all_buttons=approve_all_buttons,
            allow_positional_fallback=allow_positional_fallback,
            extra_always_allow=extra_always_allow,
            extra_conversation_allow=extra_conversation_allow,
            extra_allow=extra_allow,
            extra_allow_once=extra_allow_once,
            extra_deny=extra_deny,
            ignore_labels=ignore_labels,
            in_card_group=in_card_group,
        )

    if approve_all_buttons or prefer_persistent_allow:
        card_groups = _extract_card_groups_with_buttons(tree_markdown, lines=lines, parsed_lines=parsed_lines)
        for group, group_entries in reversed(card_groups):
            if skip_questions and _is_question_group_entries(group, group_entries):
                continue
            if not (2 <= len(group_entries) <= 4):
                continue
            choice = _select(group_entries, in_card_group=True)
            if choice is not None:
                return choice
        if (
            skip_questions
            and ("AXRadioButton" in tree_markdown or "AXCheckBox" in tree_markdown or "AXTextField" in tree_markdown)
            and QUESTION_WIDGET_RE.search(tree_markdown)
        ):
            return None
        return _select(all_entries, allow_positional_fallback=False)
    return _select(all_entries)

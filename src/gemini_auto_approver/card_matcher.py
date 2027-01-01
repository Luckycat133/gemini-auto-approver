"""UI card detection, button normalization, and approval selection helpers."""

from __future__ import annotations

import re

from gemini_auto_approver.card_guards import (
    _extract_card_groups_with_buttons,
    extract_card_groups,
    is_excluded_approval_button,
    is_question_group,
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
    COMBINED_QUERY,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    DESTRUCTIVE_ACTION_RE,
    DESTRUCTIVE_CARD_CONTEXT_RE,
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
    "COMBINED_QUERY",
    "CONVERSATION_ALLOW",
    "DENY_LABELS",
    "DESTRUCTIVE_ACTION_RE",
    "DESTRUCTIVE_CARD_CONTEXT_RE",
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
    "_CONFIRM_SHORTCUT_RE",
    "_ESCAPE_SHORTCUT_RE",
    "_TRAILING_SHORTCUT_HINT_RE",
    "_ZERO_WIDTH_CONTROL_RE",
    "_extract_card_groups_with_buttons",
    "_parse_button_entries",
    "_select_button_entries",
    "_strip_shortcut_hints",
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


def _select_button_entries(
    entries: list[tuple[int, str, bool, bool]],
    snapshot_id: str,
    *,
    prefer: bool,
    verified_local: bool,
    prefer_persistent: bool = False,
    approve_all_buttons: bool = False,
    allow_positional_fallback: bool | None = None,
    extra_always_allow: frozenset[str] = frozenset(),
    extra_conversation_allow: frozenset[str] = frozenset(),
    extra_allow: frozenset[str] = frozenset(),
    extra_allow_once: frozenset[str] = frozenset(),
    extra_deny: frozenset[str] = frozenset(),
    ignore_labels: frozenset[str] = frozenset(),
    in_card_group: bool = False,
) -> tuple[str, str] | None:
    if ignore_labels:
        entries = [(row, label, esc, confirm) for row, label, esc, confirm in entries if label not in ignore_labels]
    deny_set = DENY_LABELS | extra_deny
    core_allow_set = (
        ALWAYS_ALLOW
        | extra_always_allow
        | CONVERSATION_ALLOW
        | extra_conversation_allow
        | ALLOW
        | extra_allow
        | ALLOW_ONCE
        | extra_allow_once
    )
    has_deny = any(label in deny_set or esc for _, label, esc, _ in entries)
    is_two_button_allow_skip = (
        len(entries) == 2
        and any(label in SKIP_LABELS for _, label, _, _ in entries)
        and any(label in core_allow_set for _, label, _, _ in entries)
    )
    has_shortcut_pair = (
        2 <= len(entries) <= 4 and any(esc for _, _, esc, _ in entries) and any(confirm for _, _, _, confirm in entries)
    )
    if not has_deny and not is_two_button_allow_skip and not (in_card_group and has_shortcut_pair):
        return None
    always_set = ALWAYS_ALLOW | extra_always_allow
    always = [(row, label) for row, label, _esc, _confirm in entries if label in always_set]
    if always:
        row, label = always[-1]
        return f"{snapshot_id}:{row}", label
    conv_set = CONVERSATION_ALLOW | extra_conversation_allow
    if prefer_persistent:
        scoped = [(row, label) for row, label, _esc, _confirm in entries if label in conv_set]
        if scoped:
            row, label = scoped[-1]
            return f"{snapshot_id}:{row}", label
    if prefer and verified_local and len(entries) == 3:
        scoped = [(row, label) for row, label, _esc, _confirm in entries if label in conv_set]
        if len(scoped) == 1 and any(label in (ALLOW_ONCE | extra_allow_once) for _, label, _, _ in entries):
            row, label = scoped[0]
            return f"{snapshot_id}:{row}", label
    allow_set = ALLOW | extra_allow | (EXTENDED_ALLOW if approve_all_buttons else frozenset())
    if prefer and verified_local and len(entries) == 2:
        for row, label, _esc, _confirm in entries:
            if label in allow_set:
                return f"{snapshot_id}:{row}", label
    allow_once_set = ALLOW_ONCE | extra_allow_once
    if prefer and not prefer_persistent and not approve_all_buttons:
        priorities: tuple[frozenset[str], ...] = (allow_once_set,)
    else:
        priorities = (
            (always_set, conv_set, allow_set, allow_once_set)
            if prefer_persistent
            else (always_set, allow_set, allow_once_set)
        )
    for priority_group in priorities:
        matches = [(row, lbl) for row, lbl, _esc, _confirm in entries if lbl in priority_group and lbl not in deny_set]
        if matches:
            row, label = matches[-1]
            return f"{snapshot_id}:{row}", label
    if in_card_group and has_shortcut_pair:
        confirmed = [(row, lbl) for row, lbl, esc, confirm in entries if confirm and not esc and lbl not in deny_set]
        if confirmed:
            row, label = confirmed[-1]
            return f"{snapshot_id}:{row}", label
    use_positional = approve_all_buttons if allow_positional_fallback is None else allow_positional_fallback
    if use_positional:
        non_deny = [
            (row, lbl)
            for row, lbl, esc, _confirm in entries
            if lbl not in deny_set and not esc and lbl not in SKIP_LABELS and not DESTRUCTIVE_ACTION_RE.search(lbl)
        ]
        if 1 <= len(non_deny) <= 2:
            row, label = non_deny[-1]
            return f"{snapshot_id}:{row}", label
    return None


def select_button(
    buttons: list[tuple[int, str]],
    snapshot_id: str,
    *,
    prefer: bool,
    verified_local: bool,
    prefer_persistent: bool = False,
    approve_all_buttons: bool = False,
    allow_positional_fallback: bool | None = None,
    extra_always_allow: frozenset[str] = frozenset(),
    extra_conversation_allow: frozenset[str] = frozenset(),
    extra_allow: frozenset[str] = frozenset(),
    extra_allow_once: frozenset[str] = frozenset(),
    extra_deny: frozenset[str] = frozenset(),
    ignore_labels: frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    entries = [(row, label, False, False) for row, label in buttons]
    return _select_button_entries(
        entries,
        snapshot_id,
        prefer=prefer,
        verified_local=verified_local,
        prefer_persistent=prefer_persistent,
        approve_all_buttons=approve_all_buttons,
        allow_positional_fallback=allow_positional_fallback,
        extra_always_allow=extra_always_allow,
        extra_conversation_allow=extra_conversation_allow,
        extra_allow=extra_allow,
        extra_allow_once=extra_allow_once,
        extra_deny=extra_deny,
        ignore_labels=ignore_labels,
    )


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


_RESOLVED_CARD_MARKER_RE = re.compile(
    r"·\s*(?:允许|始终允许|允许一次|不允许|拒绝|取消|允許|始終允許|允許一次|不允許|拒絕"
    r"|Allow|Always allow|Allow once|Deny|Cancel)[\"']?\s*$",
    re.IGNORECASE,
)


def _is_resolved_historical_line(line: str) -> bool:
    return "AXStaticText" in line and bool(_RESOLVED_CARD_MARKER_RE.search(_ZERO_WIDTH_CONTROL_RE.sub("", line)))


def find_local_approval_button(
    tree_markdown: str,
    snapshot_id: str,
    *,
    allow_delete_group: bool = False,
    prefer_conversation_allow: bool | None = None,
    prefer_persistent_allow: bool = False,
    approve_all_buttons: bool = False,
    skip_questions: bool = True,
    target_chat_id: str | None = None,
    extra_always_allow: frozenset[str] = frozenset(),
    extra_conversation_allow: frozenset[str] = frozenset(),
    extra_allow: frozenset[str] = frozenset(),
    extra_allow_once: frozenset[str] = frozenset(),
    extra_deny: frozenset[str] = frozenset(),
    ignore_labels: frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    """Bind local-machine text and approval buttons to the same named or leaf AXGroup."""
    if not allow_delete_group and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    if DESTRUCTIVE_CARD_CONTEXT_RE.search(tree_markdown):
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow
    current = current_conversation_id(tree_markdown) if prefer or target_chat_id is not None else None
    if target_chat_id is not None and current != target_chat_id:
        return None
    lines = tree_markdown.splitlines()
    groups: dict[str, list[str]] = {}
    leaf_groups: list[tuple[str, list[tuple[int, str, bool, bool]]]] = []
    for index, line in enumerate(lines):
        match = AX_GROUP_HEADER_RE.search(line)
        if match is None:
            continue
        label = match[1][1:-1].strip()
        indent = len(line) - len(line.lstrip())
        end = index + 1
        while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
            end += 1
        chunk = "\n".join(lines[index:end])
        if LOCAL_GROUP_HEADER_RE.search(label):
            groups.setdefault(label, []).append(chunk)
        elif not NON_CARD_GROUP_RE.search(chunk) and not any("AXGroup" in sub for sub in lines[index + 1 : end]):
            leaf_entries = _parse_button_entries(chunk)
            if leaf_entries:
                leaf_groups.append((chunk, leaf_entries))
    candidate_groups: list[tuple[str, list[tuple[int, str, bool, bool]]]] = [
        (merged, _parse_button_entries(merged))
        for chunks in groups.values()
        if (merged := "\n".join(chunks))
    ] + leaf_groups
    found: tuple[str, str] | None = None
    for group, group_entries in candidate_groups:
        if DESTRUCTIVE_CARD_CONTEXT_RE.search(group):
            continue
        if skip_questions and is_question_group(group):
            continue
        has_local_text = any(
            not _is_resolved_historical_line(ln)
            and LOCAL_MACHINE_CARD_RE.search(_ZERO_WIDTH_CONTROL_RE.sub("", ln))
            for ln in group.splitlines()
        )
        has_shortcut_card = (
            2 <= len(group_entries) <= 4
            and any(esc for _, _, esc, _ in group_entries)
            and any(confirm for _, _, _, confirm in group_entries)
        )
        if has_local_text or (approve_all_buttons and has_shortcut_card):
            choice = _select_button_entries(
                group_entries,
                snapshot_id,
                prefer=prefer,
                verified_local=current is not None,
                prefer_persistent=prefer_persistent_allow,
                approve_all_buttons=approve_all_buttons,
                allow_positional_fallback=approve_all_buttons and (2 <= len(group_entries) <= 4),
                extra_always_allow=extra_always_allow,
                extra_conversation_allow=extra_conversation_allow,
                extra_allow=extra_allow,
                extra_allow_once=extra_allow_once,
                extra_deny=extra_deny,
                ignore_labels=ignore_labels,
                in_card_group=True,
            )
            if choice is not None:
                if found is not None and choice != found:
                    return None
                found = choice
    if found is None and not groups and not leaf_groups:
        # Flat native AX trees may emit an unlabeled SwiftUI card at the tail without an AXGroup header.
        last_local_idx = -1
        for idx, line in enumerate(lines):
            if (
                "AXStaticText" in line
                and not _is_resolved_historical_line(line)
                and LOCAL_MACHINE_CARD_RE.search(_ZERO_WIDTH_CONTROL_RE.sub("", line))
            ):
                last_local_idx = idx
        if last_local_idx >= 0:
            tail_lines = lines[last_local_idx:]
            tail_chunk = "\n".join(tail_lines)
            if (
                not any("AXGroup" in line for line in tail_lines)
                and not NON_CARD_GROUP_RE.search(tail_chunk)
                and not DESTRUCTIVE_CARD_CONTEXT_RE.search(tail_chunk)
                and not (skip_questions and is_question_group(tail_chunk))
            ):
                tail_entries = _parse_button_entries(tail_chunk)
                if 2 <= len(tail_entries) <= 4:
                    found = _select_button_entries(
                        tail_entries,
                        snapshot_id,
                        prefer=prefer,
                        verified_local=current is not None,
                        prefer_persistent=prefer_persistent_allow,
                        approve_all_buttons=approve_all_buttons,
                        allow_positional_fallback=False,
                        extra_always_allow=extra_always_allow,
                        extra_conversation_allow=extra_conversation_allow,
                        extra_allow=extra_allow,
                        extra_allow_once=extra_allow_once,
                        extra_deny=extra_deny,
                        ignore_labels=ignore_labels,
                        in_card_group=True,
                    )
    return found

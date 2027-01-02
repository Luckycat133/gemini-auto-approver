"""Local-machine AXGroup card grouping and flat SwiftUI tail matching."""

from __future__ import annotations

import re

from .card_guards import (
    _is_question_group_entries,
    classify_terminal_non_approvable_card,
)
from .card_patterns import (
    _ZERO_WIDTH_CONTROL_RE,
    AX_DELETE_GROUP_RE,
    AX_GROUP_HEADER_RE,
    DESTRUCTIVE_CARD_CONTEXT_RE,
    LOCAL_GROUP_HEADER_RE,
    LOCAL_MACHINE_CARD_RE,
    NON_CARD_GROUP_RE,
    _parse_button_line,
    current_conversation_id,
    prefer_conversation_allow_enabled,
)
from .card_selector import _select_button_entries

__all__ = [
    "_RESOLVED_CARD_MARKER_RE",
    "_is_resolved_historical_line",
    "find_local_approval_button",
]

_RESOLVED_CARD_MARKER_RE = re.compile(
    r"·\s*(?:允许|始终允许|允许一次|不允许|拒绝|取消|允許|始終允許|允許一次|不允許|拒絕|"
    r"Allow|Always allow|Allow once|Deny|Cancel|"
    r"許可|常に許可|1回のみ許可|許可しない|拒否|キャンセル|"
    r"허용|항상 허용|한 번만 허용|허용 안 함|거부|취소|"
    r"Autoriser|Toujours autoriser|Autoriser une fois|Refuser|Annuler|"
    r"Zulassen|Erlauben|Immer zulassen|Einmal zulassen|Ablehnen|Abbrechen|"
    r"Permitir|Permitir siempre|Permitir una vez|Rechazar|Cancelar)[\"']?\s*$",
    re.IGNORECASE,
)


def _strip_zero_width(text: str) -> str:
    return text if text.isascii() else _ZERO_WIDTH_CONTROL_RE.sub("", text)


def _is_resolved_historical_line(line: str) -> bool:
    return "·" in line and "AXStaticText" in line and bool(_RESOLVED_CARD_MARKER_RE.search(_strip_zero_width(line)))


def _group_has_local_text(group: str) -> bool:
    cleaned_group = _strip_zero_width(group)
    if not LOCAL_MACHINE_CARD_RE.search(cleaned_group):
        return False
    if "·" not in group:
        return True
    return any(
        not _is_resolved_historical_line(ln) and LOCAL_MACHINE_CARD_RE.search(_strip_zero_width(ln))
        for ln in group.splitlines()
    )


def _collect_local_candidate_groups(
    lines: list[str],
    parsed_lines: list[tuple[int, str, bool, bool] | None],
) -> tuple[
    dict[str, list[tuple[str, list[tuple[int, str, bool, bool]]]]],
    list[tuple[str, list[tuple[int, str, bool, bool]]]],
]:
    """Extract named local AXGroup chunks and unlabeled leaf card AXGroups in a single pass."""
    groups: dict[str, list[tuple[str, list[tuple[int, str, bool, bool]]]]] = {}
    leaf_groups: list[tuple[str, list[tuple[int, str, bool, bool]]]] = []
    indents = [len(line) - len(line.lstrip()) for line in lines]
    n_lines = len(lines)
    for index, line in enumerate(lines):
        if "AXGroup" not in line:
            continue
        match = AX_GROUP_HEADER_RE.search(line)
        if match is None:
            continue
        label = match[1][1:-1].strip()
        indent = indents[index]
        end = index + 1
        while end < n_lines and indents[end] > indent:
            end += 1
        entries = [entry for entry in parsed_lines[index:end] if entry is not None]
        if LOCAL_GROUP_HEADER_RE.search(label):
            chunk = "\n".join(lines[index:end])
            groups.setdefault(label, []).append((chunk, entries))
        elif entries and not any("AXGroup" in sub for sub in lines[index + 1 : end]):
            chunk = "\n".join(lines[index:end])
            if not NON_CARD_GROUP_RE.search(chunk):
                leaf_groups.append((chunk, entries))
    return groups, leaf_groups


def _match_flat_tail_card(
    lines: list[str],
    parsed_lines: list[tuple[int, str, bool, bool] | None],
    snapshot_id: str,
    *,
    prefer: bool,
    verified_local: bool,
    prefer_persistent_allow: bool,
    approve_all_buttons: bool,
    skip_questions: bool,
    extra_always_allow: frozenset[str],
    extra_conversation_allow: frozenset[str],
    extra_allow: frozenset[str],
    extra_allow_once: frozenset[str],
    extra_deny: frozenset[str],
    ignore_labels: frozenset[str],
) -> tuple[str, str] | None:
    """Fallback matcher for flat native AX trees emitting an unlabeled SwiftUI card at the tail."""
    last_local_idx = -1
    for idx in range(len(lines) - 1, -1, -1):
        line = lines[idx]
        if (
            "AXStaticText" in line
            and not _is_resolved_historical_line(line)
            and LOCAL_MACHINE_CARD_RE.search(_strip_zero_width(line))
        ):
            last_local_idx = idx
            break
    if last_local_idx < 0:
        return None
    tail_lines = lines[last_local_idx:]
    if any("AXGroup" in line for line in tail_lines):
        return None
    tail_entries = [entry for entry in parsed_lines[last_local_idx:] if entry is not None]
    if not (2 <= len(tail_entries) <= 4):
        return None
    tail_chunk = "\n".join(tail_lines)
    if (
        NON_CARD_GROUP_RE.search(tail_chunk)
        or DESTRUCTIVE_CARD_CONTEXT_RE.search(tail_chunk)
        or (skip_questions and _is_question_group_entries(tail_chunk, tail_entries))
    ):
        return None
    return _select_button_entries(
        tail_entries,
        snapshot_id,
        prefer=prefer,
        verified_local=verified_local,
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
    if not tree_markdown or "AXButton" not in tree_markdown or "press" not in tree_markdown:
        return None
    lines = tree_markdown.splitlines()
    parsed_lines = [_parse_button_line(line) for line in lines]
    if not any(parsed_lines):
        return None
    if not allow_delete_group and "AXGroup" in tree_markdown and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    if DESTRUCTIVE_CARD_CONTEXT_RE.search(tree_markdown):
        return None
    if classify_terminal_non_approvable_card(tree_markdown) is not None:
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow
    current = current_conversation_id(tree_markdown) if prefer or target_chat_id is not None else None
    if target_chat_id is not None and current != target_chat_id:
        return None
    groups, leaf_groups = _collect_local_candidate_groups(lines, parsed_lines)
    candidate_groups: list[tuple[str, list[tuple[int, str, bool, bool]]]] = [
        (merged, [entry for _, ents in items for entry in ents])
        for items in groups.values()
        if (merged := "\n".join(chunk for chunk, _ in items))
    ] + leaf_groups
    found: tuple[str, str] | None = None
    for group, group_entries in candidate_groups:
        if not group_entries:
            continue
        if skip_questions and _is_question_group_entries(group, group_entries):
            continue
        has_shortcut_card = (
            approve_all_buttons
            and 2 <= len(group_entries) <= 4
            and any(esc for _, _, esc, _ in group_entries)
            and any(confirm for _, _, _, confirm in group_entries)
        )
        if has_shortcut_card or _group_has_local_text(group):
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
        found = _match_flat_tail_card(
            lines,
            parsed_lines,
            snapshot_id,
            prefer=prefer,
            verified_local=current is not None,
            prefer_persistent_allow=prefer_persistent_allow,
            approve_all_buttons=approve_all_buttons,
            skip_questions=skip_questions,
            extra_always_allow=extra_always_allow,
            extra_conversation_allow=extra_conversation_allow,
            extra_allow=extra_allow,
            extra_allow_once=extra_allow_once,
            extra_deny=extra_deny,
            ignore_labels=ignore_labels,
        )
    return found

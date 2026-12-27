"""Guard predicates and AXGroup card extraction helpers."""

from __future__ import annotations

from gemini_auto_approver.card_patterns import (
    ALLOW,
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    AX_GROUP_HEADER_RE,
    CHROME_OR_MODEL_LABELS,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    EXCLUDED_BUTTON_ID_RE,
    EXCLUDED_BUTTON_LABEL_RE,
    NON_CARD_GROUP_RE,
    QUESTION_WIDGET_RE,
    SKIP_LABELS,
    _parse_button_entries,
    parse_ax_buttons,
)


def is_excluded_approval_button(line: str, normalized_label: str) -> bool:
    """Return True for Gemini.app chrome or model-selector buttons that must never be clicked as approvals."""
    if EXCLUDED_BUTTON_ID_RE.search(line):
        return True
    if not normalized_label:
        return True
    if normalized_label in CHROME_OR_MODEL_LABELS:
        return True
    if EXCLUDED_BUTTON_LABEL_RE.search(normalized_label):
        return True
    return False


def is_question_group(group_text: str) -> bool:
    """Return True when an AXGroup looks like a user-question / clarification card."""
    if QUESTION_WIDGET_RE.search(group_text):
        return True
    buttons = parse_ax_buttons(group_text)
    if any(label in SKIP_LABELS for _, label in buttons) and not any(label in DENY_LABELS for _, label in buttons):
        core_allow = ALWAYS_ALLOW | CONVERSATION_ALLOW | ALLOW | ALLOW_ONCE
        if len(buttons) == 2 and any(label in core_allow for _, label in buttons):
            return False
        return True
    return False


def _extract_card_groups_with_buttons(tree_markdown: str) -> list[tuple[str, list[tuple[int, str, bool, bool]]]]:
    """Return (AXGroup subtree, parsed buttons) pairs excluding window/composer chrome."""
    lines = tree_markdown.splitlines()
    groups: list[tuple[str, list[tuple[int, str, bool, bool]]]] = []
    named_chunks: dict[str, list[str]] = {}
    for index, line in enumerate(lines):
        if "AXGroup" not in line:
            continue
        indent = len(line) - len(line.lstrip())
        end = index + 1
        while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
            end += 1
        chunk = "\n".join(lines[index:end])
        if NON_CARD_GROUP_RE.search(chunk):
            continue
        entries = _parse_button_entries(chunk)
        if not entries:
            continue
        groups.append((chunk, entries))
        match = AX_GROUP_HEADER_RE.search(line)
        if match is not None:
            label = match.group(1)[1:-1].strip()
            if label:
                named_chunks.setdefault(label, []).append(chunk)
    # Filtered AX trees can emit sibling buttons under repeated ancestor AXGroup lines;
    # include merged named groups so multi-button cards split across chunks still match.
    for chunks in named_chunks.values():
        if len(chunks) > 1:
            merged = "\n".join(chunks)
            if not NON_CARD_GROUP_RE.search(merged):
                merged_entries = _parse_button_entries(merged)
                if merged_entries:
                    groups.append((merged, merged_entries))
    return groups


def extract_card_groups(tree_markdown: str) -> list[str]:
    """Return AXGroup subtrees that contain pressable card buttons and exclude window/composer chrome."""
    return [chunk for chunk, _ in _extract_card_groups_with_buttons(tree_markdown)]

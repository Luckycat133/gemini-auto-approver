"""Guard predicates and AXGroup card extraction helpers."""

from __future__ import annotations

from typing import Any

from gemini_auto_approver.card_patterns import (
    ALLOW,
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    AX_GROUP_HEADER_RE,
    CLOSED_MANDATE_CARD_RE,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    ENTERPRISE_DENIED_EECC_RE,
    NON_CARD_GROUP_RE,
    QUESTION_WIDGET_RE,
    SKIP_LABELS,
    _parse_button_entries,
    is_excluded_approval_button,
    parse_ax_buttons,
)

TERMINAL_CARD_REASON_CLOSED_MANDATE = "closed_mandate_card"
TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC = "enterprise_denied_eecc"

__all__ = [
    "TERMINAL_CARD_REASON_CLOSED_MANDATE",
    "TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC",
    "_extract_card_groups_with_buttons",
    "classify_terminal_card_payload",
    "classify_terminal_non_approvable_card",
    "extract_card_groups",
    "is_excluded_approval_button",
    "is_question_group",
]


def classify_terminal_non_approvable_card(text: str) -> str | None:
    """Classify non-approvable terminal card markers (closed mandate or enterprise EECC denial)."""
    if not text:
        return None
    if ENTERPRISE_DENIED_EECC_RE.search(text):
        return TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC
    if CLOSED_MANDATE_CARD_RE.search(text):
        return TERMINAL_CARD_REASON_CLOSED_MANDATE
    return None


def classify_terminal_card_payload(payload: Any, *, _depth: int = 0) -> str | None:
    """Classify raw AX/web text or structured dict/list card payloads for terminal non-approvable states."""
    if payload is None or _depth > 16:
        return None
    if isinstance(payload, str):
        return classify_terminal_non_approvable_card(payload)
    if isinstance(payload, dict):
        for key, value in payload.items():
            key_str = str(key)
            if ENTERPRISE_DENIED_EECC_RE.search(key_str):
                if value is True or (isinstance(value, str) and value.strip().lower() not in {"", "false", "0", "no"}):
                    return TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC
                if isinstance(value, dict | list) and value:
                    return TERMINAL_CARD_REASON_ENTERPRISE_DENIED_EECC
                continue
            if CLOSED_MANDATE_CARD_RE.search(key_str):
                if value is not False and value is not None:
                    return TERMINAL_CARD_REASON_CLOSED_MANDATE
                continue
            nested = classify_terminal_card_payload(value, _depth=_depth + 1)
            if nested is not None:
                return nested
        return None
    if isinstance(payload, list | tuple):
        for item in payload:
            nested = classify_terminal_card_payload(item, _depth=_depth + 1)
            if nested is not None:
                return nested
    return None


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

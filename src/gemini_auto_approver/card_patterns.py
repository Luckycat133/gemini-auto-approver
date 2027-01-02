"""Compiled regexes, query templates, and AX tree parsing/normalization helpers."""

from __future__ import annotations

import os
import re
import unicodedata

from .card_labels import (
    _MODEL_TIER_MAP,
    AFFIRM_PRIORITY,
    ALLOW,
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    CHROME_OR_MODEL_LABELS,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    EXTENDED_ALLOW,
    SKIP_LABELS,
)
from .card_regexes import (
    _CONFIRM_SHORTCUT_RE,
    _CUSTOM_ACTIONS_RE,
    _ESCAPE_SHORTCUT_RE,
    _MODEL_SELECTOR_LINE_RE,
    _PARENS_LABEL_RE,
    _TRAILING_SHORTCUT_HINT_RE,
    _ZERO_WIDTH_CONTROL_RE,
    ALL_BUTTONS_CHAT_QUERY,
    ALL_BUTTONS_QUERY,
    APPROVAL_QUERY,
    AX_BUTTON_LINE_RE,
    AX_DELETE_GROUP_RE,
    AX_DISABLED_RE,
    AX_GROUP_HEADER_RE,
    AX_PRESS_ACTION_RE,
    AX_SHORTCUT_SUFFIX_RE,
    AX_SIDEBAR_CONV_RE,
    AX_WINDOW_TITLE_RE,
    CLOSED_MANDATE_CARD_RE,
    COMBINED_QUERY,
    DESTRUCTIVE_ACTION_RE,
    DESTRUCTIVE_CARD_CONTEXT_RE,
    ENTERPRISE_DENIED_EECC_RE,
    EXCLUDED_BUTTON_ID_RE,
    EXCLUDED_BUTTON_LABEL_RE,
    LOCAL_CARD_QUERY,
    LOCAL_GROUP_HEADER_RE,
    LOCAL_MACHINE_CARD_RE,
    LOCAL_QUERY_TERMS,
    NEEDS_ATTENTION_RE,
    NON_CARD_GROUP_RE,
    QUESTION_WIDGET_RE,
)


def _strip_shortcut_hints(text: str) -> str:
    cleaned = AX_SHORTCUT_SUFFIX_RE.sub("", text).strip()
    while True:
        updated = _TRAILING_SHORTCUT_HINT_RE.sub("", cleaned).strip()
        if updated == cleaned or not updated:
            break
        cleaned = updated
    return cleaned


def normalize_label(raw: str | None) -> str:
    if not raw:
        return ""
    normalized = unicodedata.normalize("NFKC", raw)
    stripped = _ZERO_WIDTH_CONTROL_RE.sub("", normalized)
    cleaned = _strip_shortcut_hints(stripped)
    return " ".join(cleaned.casefold().replace("’", "'").split())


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


def _parse_button_entries(tree_markdown: str) -> list[tuple[int, str, bool, bool]]:
    """Return (row_index, normalized_label, has_escape_shortcut, has_confirm_shortcut) tuples."""
    if not tree_markdown:
        return []
    entries: list[tuple[int, str, bool, bool]] = []
    for line in tree_markdown.splitlines():
        match = AX_BUTTON_LINE_RE.match(line)
        if not match or not AX_PRESS_ACTION_RE.search(line) or AX_DISABLED_RE.search(line):
            continue
        raw_label = match.group(2) or match.group(3) or ""
        normalized_raw = " ".join(_ZERO_WIDTH_CONTROL_RE.sub("", unicodedata.normalize("NFKC", raw_label)).split())
        label = normalize_label(raw_label)
        if is_excluded_approval_button(line, label):
            continue
        has_escape = bool(_ESCAPE_SHORTCUT_RE.search(normalized_raw))
        has_confirm = bool(_CONFIRM_SHORTCUT_RE.search(normalized_raw))
        entries.append((int(match.group(1)), label, has_escape, has_confirm))
    return entries


def normalize_label_set(labels: tuple[str, ...] | frozenset[str] | None) -> frozenset[str]:
    if not labels:
        return frozenset()
    return frozenset(norm for item in labels if (norm := normalize_label(item)))


def prefer_conversation_allow_enabled() -> bool:
    """Read the same opt-in switch as the Task watcher."""
    return os.getenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", "").strip().lower() in {"1", "true", "yes", "on"}


def parse_ax_buttons(tree_markdown: str) -> list[tuple[int, str]]:
    """Extract pressable (row_index, normalized_label) pairs from AX tree markdown."""
    return [(row, label) for row, label, _esc, _confirm in _parse_button_entries(tree_markdown)]


def extract_window_conversation_title(tree_markdown: str) -> str | None:
    """Extract the active conversation title from an AXWindow header line."""
    match = AX_WINDOW_TITLE_RE.search(tree_markdown)
    if not match:
        return None
    title = match.group(1).strip()
    if title.startswith("Gemini - "):
        title = title[len("Gemini - ") :].strip()
    return title or None


def parse_sidebar_conversations(tree_markdown: str) -> list[tuple[int, str, str]]:
    """Return (row_index, chat_id, label) entries for pressable sidebar conversation rows."""
    rows: list[tuple[int, str, str]] = []
    for line in tree_markdown.splitlines():
        if not AX_PRESS_ACTION_RE.search(line) or AX_DISABLED_RE.search(line):
            continue
        match = AX_SIDEBAR_CONV_RE.match(line)
        if match:
            rows.append((int(match.group(1)), match.group(3), match.group(2)))
    return rows


def sidebar_title_matches(label: str, title: str) -> bool:
    """Return True when a sidebar conversation label matches the window conversation title."""
    return label == title or any(label.startswith(f"{left}{title}{right}") for left, right in (("“", "”"), ('"', '"')))


def current_conversation_id(tree_markdown: str) -> str | None:
    """Only a unique, enabled sidebar entry can bind the window to a conversation."""
    title = extract_window_conversation_title(tree_markdown)
    if not title:
        return None
    rows = parse_sidebar_conversations(tree_markdown)
    matches = [cid for _, cid, label in rows if sidebar_title_matches(label, title)]
    if len(matches) != 1 or sum(cid == matches[0] for _, cid, _ in rows) != 1:
        return None
    return matches[0]


def _normalize_model_tier(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = unicodedata.normalize("NFKC", raw).strip().casefold()
    if cleaned in _MODEL_TIER_MAP:
        return _MODEL_TIER_MAP[cleaned]
    for token in re.split(r"[\s,，/]+", cleaned):
        if token in _MODEL_TIER_MAP:
            return _MODEL_TIER_MAP[token]
    return None


def extract_selected_model(tree_markdown: str) -> str | None:
    """Parse normalized selected model tier ('neon', 'carbon', 'helium', 'auto') from AX tree."""
    if not tree_markdown:
        return None
    for line in tree_markdown.splitlines():
        if not _MODEL_SELECTOR_LINE_RE.search(line):
            continue
        custom_match = _CUSTOM_ACTIONS_RE.search(line)
        if custom_match:
            for item in re.findall(r'"([^"]+)"|\x27([^\x27]+)\x27', custom_match.group(1)):
                tier = _normalize_model_tier(item[0] or item[1])
                if tier is not None:
                    return tier
        label_match = _PARENS_LABEL_RE.search(line)
        if label_match:
            raw_label = label_match.group(1) or label_match.group(2) or ""
            prefix = re.split(r"[，,]", raw_label, maxsplit=1)[0]
            tier = _normalize_model_tier(prefix)
            if tier is not None:
                return tier
    return None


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
    "_CONFIRM_SHORTCUT_RE",
    "_ESCAPE_SHORTCUT_RE",
    "_MODEL_TIER_MAP",
    "_TRAILING_SHORTCUT_HINT_RE",
    "_ZERO_WIDTH_CONTROL_RE",
    "_normalize_model_tier",
    "_parse_button_entries",
    "_strip_shortcut_hints",
    "current_conversation_id",
    "extract_selected_model",
    "extract_window_conversation_title",
    "is_excluded_approval_button",
    "normalize_label",
    "normalize_label_set",
    "parse_ax_buttons",
    "parse_sidebar_conversations",
    "prefer_conversation_allow_enabled",
    "sidebar_title_matches",
]

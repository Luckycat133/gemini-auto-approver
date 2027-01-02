"""Priority-ordered approval button selection from parsed AX button entries."""

from __future__ import annotations

from .card_patterns import (
    ALLOW,
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    DESTRUCTIVE_ACTION_RE,
    EXTENDED_ALLOW,
    SKIP_LABELS,
)

__all__ = [
    "_select_button_entries",
    "select_button",
]

_CORE_ALLOW_BASE = ALWAYS_ALLOW | CONVERSATION_ALLOW | ALLOW | ALLOW_ONCE
_ALLOW_EXTENDED_BASE = ALLOW | EXTENDED_ALLOW
_PRIORITIES_PERSISTENT_DEFAULT = (ALWAYS_ALLOW, CONVERSATION_ALLOW, ALLOW, ALLOW_ONCE)
_PRIORITIES_PERSISTENT_EXT = (ALWAYS_ALLOW, CONVERSATION_ALLOW, _ALLOW_EXTENDED_BASE, ALLOW_ONCE)
_PRIORITIES_STANDARD_DEFAULT = (ALWAYS_ALLOW, ALLOW, ALLOW_ONCE)
_PRIORITIES_STANDARD_EXT = (ALWAYS_ALLOW, _ALLOW_EXTENDED_BASE, ALLOW_ONCE)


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
    deny_set = DENY_LABELS | extra_deny if extra_deny else DENY_LABELS
    has_extras = bool(extra_always_allow or extra_conversation_allow or extra_allow or extra_allow_once)
    core_allow_set = (
        _CORE_ALLOW_BASE | extra_always_allow | extra_conversation_allow | extra_allow | extra_allow_once
        if has_extras
        else _CORE_ALLOW_BASE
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
    always_set = ALWAYS_ALLOW | extra_always_allow if extra_always_allow else ALWAYS_ALLOW
    always = [(row, label) for row, label, _esc, _confirm in entries if label in always_set]
    if always:
        row, label = always[-1]
        return f"{snapshot_id}:{row}", label
    conv_set = CONVERSATION_ALLOW | extra_conversation_allow if extra_conversation_allow else CONVERSATION_ALLOW
    if prefer_persistent:
        scoped = [(row, label) for row, label, _esc, _confirm in entries if label in conv_set]
        if scoped:
            row, label = scoped[-1]
            return f"{snapshot_id}:{row}", label
    allow_once_set = ALLOW_ONCE | extra_allow_once if extra_allow_once else ALLOW_ONCE
    if prefer and verified_local and len(entries) == 3:
        scoped = [(row, label) for row, label, _esc, _confirm in entries if label in conv_set]
        if len(scoped) == 1 and any(label in allow_once_set for _, label, _, _ in entries):
            row, label = scoped[0]
            return f"{snapshot_id}:{row}", label
    allow_base = _ALLOW_EXTENDED_BASE if approve_all_buttons else ALLOW
    allow_set = allow_base | extra_allow if extra_allow else allow_base
    if prefer and verified_local and len(entries) == 2:
        for row, label, _esc, _confirm in entries:
            if label in allow_set:
                return f"{snapshot_id}:{row}", label
    if prefer and not prefer_persistent and not approve_all_buttons:
        priorities: tuple[frozenset[str], ...] = (allow_once_set,)
    elif not has_extras:
        if prefer_persistent:
            priorities = _PRIORITIES_PERSISTENT_EXT if approve_all_buttons else _PRIORITIES_PERSISTENT_DEFAULT
        else:
            priorities = _PRIORITIES_STANDARD_EXT if approve_all_buttons else _PRIORITIES_STANDARD_DEFAULT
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

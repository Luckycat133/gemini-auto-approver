"""Query scoping heuristics, compiled query matching, and AX element helpers."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from .ax_ffi import _sanitize_single_line
from .card_patterns import NEEDS_ATTENTION_RE, sidebar_title_matches

_SIDEBAR_QUERY_MARKERS = (
    "sidebar.conversation.",
    "需要注意",
    "needs attention",
    "注意が必要",
    "주의 필요",
    "attention requise",
    "erfordert aufmerksamkeit",
    "requiere atención",
    "requer atenção",
    "richiede attenzione",
    "требует внимания",
    "axoutline",
)
_APPROVAL_QUERY_MARKERS = (
    "axbutton",
    "esc",
    "⎋",
    "⌘",
    "tab_stop_允许",
    "tab_stop_取消",
    "tab_stop_不允许",
    "tab_stop_拒绝",
    "tab_stop_allow",
    "tab_stop_cancel",
    "tab_stop_deny",
    "allow once",
    "always allow",
    "允许一次",
    "始终允许",
    "在此对话中允许",
    "allow in this conversation",
    "allow in this chat",
    "許可",
    "허용",
    "autoriser",
    "zulassen",
    "erlauben",
    "permitir",
)
_DELETE_GROUP_LABEL_RE = re.compile(
    r"(?:删除|刪除|delete|削除|삭제|supprimer|l[öo]schen|eliminar|borrar)",
    re.IGNORECASE,
)
_PRUNABLE_CHROME_BUTTON_ID_RE = re.compile(
    r"^(?:mic_button|remote_browser_button|more_button|sidebar_header_search|sidebar_toggle|"
    r"sidebar\.taskFilterMenu|chat\.scrollToBottomButton|chat\.turnNavigationScrubber|"
    r"newNotebookRow|notebooks/|thumb-up|thumb-down|copy-button)",
    re.IGNORECASE | re.ASCII,
)
_STRUCTURAL_ONLY_TERMS = frozenset(
    {
        "axwindow",
        "axbutton",
        "axradiobutton",
        "axcheckbox",
        "axtextfield",
        "axgroup",
        "axoutline",
        "sidebar.conversation.",
        "tab_stop_model_selector",
        "tab_stop_允许",
        "tab_stop_取消",
        "tab_stop_不允许",
        "tab_stop_拒绝",
        "tab_stop_allow",
        "tab_stop_cancel",
        "tab_stop_deny",
        "选择模型",
        "select model",
    }
)


@lru_cache(maxsize=64)
def _compile_query_pattern(query: str) -> tuple[tuple[str, ...], re.Pattern[str] | None]:
    terms = tuple(dict.fromkeys(term.strip().casefold() for term in query.split("|") if term.strip()))
    if not terms:
        return (), None
    pattern = re.compile("|".join(re.escape(term) for term in terms), re.IGNORECASE)
    return terms, pattern


def _should_skip_outline(query_terms: list[str] | tuple[str, ...]) -> bool:
    if not query_terms:
        return False
    if any(marker in term for term in query_terms for marker in _SIDEBAR_QUERY_MARKERS):
        return False
    return any(marker in term for term in query_terms for marker in _APPROVAL_QUERY_MARKERS)


def _can_skip_static_text_ipc(query_terms: list[str] | tuple[str, ...]) -> bool:
    if not query_terms:
        return False
    return all(term in _STRUCTURAL_ONLY_TERMS for term in query_terms)


def _is_delete_group_label(group_label: str) -> bool:
    return bool(group_label and _DELETE_GROUP_LABEL_RE.search(group_label))


def _is_prunable_chrome_button_id(ident: str) -> bool:
    return bool(ident and _PRUNABLE_CHROME_BUTTON_ID_RE.match(ident))


def _sidebar_row_needs_press_probe(
    *,
    ident: str,
    label: str,
    active_title: str,
    query_terms: list[str] | tuple[str, ...],
) -> bool:
    """Return True if a sidebar row needs AXEnabled / AXActions press probes."""
    if not query_terms:
        return True
    if "sidebar.conversation." not in query_terms:
        return True
    if NEEDS_ATTENTION_RE.search(label):
        return True
    if active_title and sidebar_title_matches(label, active_title):
        return True
    ident_cf = ident.casefold()
    for term in query_terms:
        if (term.startswith("c_") or term.startswith("sidebar.conversation.c_")) and term in ident_cf:
            return True
    return False


def _format_button_line(
    row_idx: int,
    *,
    title: str,
    desc: str,
    ident: str,
    pressable: bool,
    enabled: bool | None,
) -> str:
    if title and not ident.startswith("sidebar.conversation."):
        safe_title = title.replace('"', "'")
        label_part = f'"{safe_title}"'
    else:
        safe_desc = (desc or title).replace("(", "[").replace(")", "]")
        label_part = f"({safe_desc})"
    meta_parts: list[str] = []
    if ident:
        meta_parts.append(f"id={ident}")
    if pressable:
        meta_parts.append("actions=press")
    if enabled is False:
        meta_parts.append("disabled=true")
    meta = f" [{' '.join(meta_parts)}]" if meta_parts else ""
    return f"- [{row_idx}] AXButton {label_part}{meta}"


def _format_question_widget_line(row_idx: int, role: str, label: str) -> str:
    safe_label = label.replace("(", "[").replace(")", "]")
    return f"- [{row_idx}] {role} ({safe_label})"


def _format_static_text_line(text: str) -> str:
    safe_text = text.replace('"', "'")
    return f'- AXStaticText = "{safe_text}"'


def extract_child_static_text(ffi: Any, elem: int) -> str:
    """Concatenate text from direct AXStaticText children of an AX element."""
    children_ref = ffi._ax_attr(elem, "AXChildren")
    if not children_ref:
        return ""
    parts: list[str] = []
    try:
        if not ffi._is_cf_array(children_ref):
            return ""
        for cidx in range(ffi._array_count(children_ref)):
            child = ffi._array_item(children_ref, cidx)
            if child and ffi._ax_str(child, "AXRole") == "AXStaticText":
                text = (
                    ffi._ax_str(child, "AXValue")
                    or ffi._ax_str(child, "AXTitle")
                    or ffi._ax_str(child, "AXDescription")
                ).strip()
                if text:
                    parts.append(text)
    finally:
        ffi._release(children_ref)
    return " ".join(parts)


def _group_has_direct_button(ffi: Any, child: int, *, prunable_groups: set[int] | None = None) -> bool:
    sub_ref = ffi._ax_attr(child, "AXChildren")
    if not sub_ref:
        return False
    try:
        if not ffi._is_cf_array(sub_ref):
            return False
        sub_count = ffi._array_count(sub_ref)
        if not (1 <= sub_count <= 6):
            return False
        all_prunable_chrome = True
        for sidx in range(sub_count):
            sub = ffi._array_item(sub_ref, sidx)
            if not sub:
                all_prunable_chrome = False
                continue
            if ffi._ax_str(sub, "AXRole") == "AXButton":
                ident = ffi._ax_str(sub, "AXIdentifier")
                if not _is_prunable_chrome_button_id(ident):
                    return True
            else:
                all_prunable_chrome = False
        if all_prunable_chrome and prunable_groups is not None:
            prunable_groups.add(child)
        return False
    finally:
        ffi._release(sub_ref)


def derive_card_group_label(
    ffi: Any,
    elem: int,
    children_ref: int | None = None,
    *,
    child_cache: dict[int, tuple[str, str | None]] | None = None,
    prunable_groups: set[int] | None = None,
) -> str:
    """Derive a concise card header from direct children of an unlabeled SwiftUI AXGroup."""
    owned_ref = False
    if children_ref is None:
        children_ref = ffi._ax_attr(elem, "AXChildren")
        owned_ref = True
    if not children_ref:
        return ""
    first_text = ""
    has_button = False
    try:
        if not ffi._is_cf_array(children_ref):
            return ""
        count = ffi._array_count(children_ref)
        if count < 2 or count > 12:
            return ""
        for cidx in range(count):
            child = ffi._array_item(children_ref, cidx)
            if not child:
                continue
            crole = ffi._ax_str(child, "AXRole")
            cached_text: str | None = None
            if crole in {"AXTextArea", "AXOutline", "AXScrollArea", "AXSplitGroup"}:
                if child_cache is not None:
                    child_cache[cidx] = (crole, None)
                return ""
            if crole == "AXButton":
                has_button = True
            elif crole == "AXStaticText" and not first_text:
                text = _sanitize_single_line(
                    ffi._ax_str(child, "AXValue")
                    or ffi._ax_str(child, "AXTitle")
                    or ffi._ax_str(child, "AXDescription")
                )
                cached_text = text
                if text:
                    first_text = text[:120]
            elif crole == "AXGroup" and not has_button:
                if _group_has_direct_button(ffi, child, prunable_groups=prunable_groups):
                    has_button = True
            if child_cache is not None:
                child_cache[cidx] = (crole, cached_text)
    finally:
        if owned_ref:
            ffi._release(children_ref)
    return first_text if (first_text and has_button) else ""


__all__ = [
    "_APPROVAL_QUERY_MARKERS",
    "_DELETE_GROUP_LABEL_RE",
    "_SIDEBAR_QUERY_MARKERS",
    "_STRUCTURAL_ONLY_TERMS",
    "_can_skip_static_text_ipc",
    "_compile_query_pattern",
    "_format_button_line",
    "_format_question_widget_line",
    "_format_static_text_line",
    "_is_delete_group_label",
    "_is_prunable_chrome_button_id",
    "_should_skip_outline",
    "_sidebar_row_needs_press_probe",
    "derive_card_group_label",
    "extract_child_static_text",
]

"""Query scoping heuristics and markdown element formatters for AX tree traversal."""

from __future__ import annotations

_SIDEBAR_QUERY_MARKERS = (
    "sidebar.conversation.",
    "需要注意",
    "needs attention",
    "axoutline",
)
_APPROVAL_QUERY_MARKERS = (
    "axbutton",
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


def _should_skip_outline(query_terms: list[str]) -> bool:
    if not query_terms:
        return False
    if any(marker in term for term in query_terms for marker in _SIDEBAR_QUERY_MARKERS):
        return False
    return any(marker in term for term in query_terms for marker in _APPROVAL_QUERY_MARKERS)


def _can_skip_static_text_ipc(query_terms: list[str]) -> bool:
    if not query_terms:
        return False
    return all(term in _STRUCTURAL_ONLY_TERMS for term in query_terms)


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


__all__ = [
    "_APPROVAL_QUERY_MARKERS",
    "_SIDEBAR_QUERY_MARKERS",
    "_STRUCTURAL_ONLY_TERMS",
    "_can_skip_static_text_ipc",
    "_format_button_line",
    "_format_question_widget_line",
    "_format_static_text_line",
    "_should_skip_outline",
]

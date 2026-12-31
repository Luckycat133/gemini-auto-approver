"""AXUIElement tree traversal and snapshot builder for NativeAXRuntime."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .ax_ffi import (
    _DEFAULT_MAX_ELEMENTS,
    _DEFAULT_TIMEOUT_MS,
    _MAX_AX_DEPTH,
    _MAX_CONVERSATION_TAIL_CHILDREN,
    _MAX_OUTLINE_FALLBACK_ROWS,
    _QUESTION_WIDGET_ROLES,
    _SKIP_DESCEND_ROLES,
    AXFFIBindings,
    _sanitize_single_line,
)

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


class AXTreeTraverser:
    """Traverses an AXWindow subtree into compact markdown and retains pressable buttons."""

    def __init__(self, ffi: AXFFIBindings) -> None:
        self._ffi = ffi

    def child_static_text(self, elem: int) -> str:
        children_ref = self._ffi._ax_attr(elem, "AXChildren")
        if not children_ref:
            return ""
        parts: list[str] = []
        try:
            if not self._ffi._is_cf_array(children_ref):
                return ""
            count = self._ffi._array_count(children_ref)
            for cidx in range(count):
                child = self._ffi._array_item(children_ref, cidx)
                if not child:
                    continue
                if self._ffi._ax_str(child, "AXRole") == "AXStaticText":
                    text = (
                        self._ffi._ax_str(child, "AXValue")
                        or self._ffi._ax_str(child, "AXTitle")
                        or self._ffi._ax_str(child, "AXDescription")
                    ).strip()
                    if text:
                        parts.append(text)
        finally:
            self._ffi._release(children_ref)
        return " ".join(parts)

    def card_group_label(self, elem: int, children_ref: int | None = None) -> str:
        """Derive a concise card header from direct children of an unlabeled SwiftUI AXGroup."""
        owned_ref = False
        if children_ref is None:
            children_ref = self._ffi._ax_attr(elem, "AXChildren")
            owned_ref = True
        if not children_ref:
            return ""
        first_text = ""
        has_button = False
        try:
            if not self._ffi._is_cf_array(children_ref):
                return ""
            count = self._ffi._array_count(children_ref)
            if count < 2 or count > 12:
                return ""
            for cidx in range(count):
                child = self._ffi._array_item(children_ref, cidx)
                if not child:
                    continue
                crole = self._ffi._ax_str(child, "AXRole")
                if crole in {"AXTextArea", "AXOutline", "AXScrollArea", "AXSplitGroup"}:
                    return ""
                if crole == "AXButton":
                    has_button = True
                elif crole == "AXStaticText" and not first_text:
                    text = _sanitize_single_line(
                        self._ffi._ax_str(child, "AXValue")
                        or self._ffi._ax_str(child, "AXTitle")
                        or self._ffi._ax_str(child, "AXDescription")
                    )
                    if text:
                        first_text = text[:120]
                elif crole == "AXGroup" and not has_button:
                    sub_ref = self._ffi._ax_attr(child, "AXChildren")
                    if sub_ref:
                        try:
                            if self._ffi._is_cf_array(sub_ref):
                                sub_count = self._ffi._array_count(sub_ref)
                                if 1 <= sub_count <= 6:
                                    for sidx in range(sub_count):
                                        sub = self._ffi._array_item(sub_ref, sidx)
                                        if sub and self._ffi._ax_str(sub, "AXRole") == "AXButton":
                                            has_button = True
                                            break
                        finally:
                            self._ffi._release(sub_ref)
        finally:
            if owned_ref:
                self._ffi._release(children_ref)
        return first_text if (first_text and has_button) else ""

    def collect_window_state(
        self,
        root: int,
        *,
        query: str = "",
        max_elements: int = _DEFAULT_MAX_ELEMENTS,
        timeout_ms: int = _DEFAULT_TIMEOUT_MS,
        store_snapshot: Callable[[dict[int, int]], str],
    ) -> dict[str, Any]:
        query_terms = [term.strip().casefold() for term in query.split("|") if term.strip()]
        skip_outline = _should_skip_outline(query_terms)
        skip_static_text_ipc = _can_skip_static_text_ipc(query_terms)
        deadline = time.monotonic() + max(0.5, timeout_ms / 1000.0)

        retained_elements: dict[int, int] = {}
        stack: list[tuple[int, tuple[str, ...], str, int, bool]] = [(root, (), "", 0, False)]
        lines: list[str] = []
        visited = 0
        row_idx = 0
        depth_capped = False
        last_groups: tuple[str, ...] = ()
        element_cap = max(1, int(max_elements))

        def append_context(groups: tuple[str, ...], line: str) -> None:
            nonlocal last_groups
            common = 0
            while common < len(groups) and common < len(last_groups) and groups[common] == last_groups[common]:
                common += 1
            for depth in range(common, len(groups)):
                lines.append("  " * depth + f"- AXGroup ({groups[depth]})")
            lines.append("  " * len(groups) + line)
            last_groups = groups

        def enqueue_array(
            arr_ref: int,
            groups: tuple[str, ...],
            parent_role: str,
            depth: int,
            in_outline: bool,
            *,
            reverse: bool = False,
            tail_limit: int | None = None,
            head_limit: int | None = None,
        ) -> None:
            nonlocal depth_capped
            if depth >= _MAX_AX_DEPTH:
                depth_capped = True
                return
            if not self._ffi._is_cf_array(arr_ref):
                return
            child_count = self._ffi._array_count(arr_ref)
            if child_count <= 0:
                return
            start = 0
            stop = child_count
            if tail_limit is not None and child_count > tail_limit:
                start = child_count - tail_limit
            elif head_limit is not None and child_count > head_limit:
                stop = head_limit
            indices = range(stop - 1, start - 1, -1) if reverse else range(start, stop)
            for cidx in indices:
                child = self._ffi._array_item(arr_ref, cidx)
                if child:
                    self._ffi._retain(child)
                    stack.append((child, groups, parent_role, depth + 1, in_outline))

        try:
            win_title = _sanitize_single_line(self._ffi._ax_str(root, "AXTitle")).replace('"', "'")
            lines.append(f'- [0] AXWindow "{win_title}"')
            while stack and visited < element_cap and time.monotonic() < deadline:
                cur, groups, parent_role, depth, in_outline = stack.pop()
                visited += 1
                keep_cur = False
                children_ref: int | None = None
                fetched_children = False
                try:
                    role = self._ffi._ax_str(cur, "AXRole")
                    if role == "AXButton":
                        title = _sanitize_single_line(self._ffi._ax_str(cur, "AXTitle"))
                        desc = _sanitize_single_line(self._ffi._ax_str(cur, "AXDescription"))
                        ident = _sanitize_single_line(self._ffi._ax_str(cur, "AXIdentifier"))
                        if not title and not desc and not in_outline:
                            desc = _sanitize_single_line(self.child_static_text(cur))
                        label = title or desc
                        haystack = f"{role} {label} {ident}".casefold()
                        if not query_terms or any(term in haystack for term in query_terms):
                            enabled = self._ffi._ax_bool(cur, "AXEnabled")
                            pressable = self._ffi._ax_supports_press(cur)
                            row_idx += 1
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
                            append_context(groups, f"- [{row_idx}] AXButton {label_part}{meta}")
                            if pressable and enabled is not False:
                                retained_elements[row_idx] = cur
                                keep_cur = True
                    elif role in _QUESTION_WIDGET_ROLES:
                        label = _sanitize_single_line(
                            self._ffi._ax_str(cur, "AXTitle") or self._ffi._ax_str(cur, "AXDescription")
                        )
                        safe_label = label.replace("(", "[").replace(")", "]")
                        haystack = f"{role} {label}".casefold()
                        if not query_terms or any(term in haystack for term in query_terms):
                            row_idx += 1
                            append_context(groups, f"- [{row_idx}] {role} ({safe_label})")
                    elif role == "AXGroup":
                        group_label = _sanitize_single_line(
                            self._ffi._ax_str(cur, "AXDescription") or self._ffi._ax_str(cur, "AXTitle")
                        )
                        if not group_label and not in_outline and role not in _SKIP_DESCEND_ROLES:
                            fetched_children = True
                            children_ref = self._ffi._ax_attr(cur, "AXChildren")
                            if children_ref:
                                group_label = self.card_group_label(cur, children_ref=children_ref)
                        lowered = group_label.casefold()
                        safe_group = group_label.replace("(", "[").replace(")", "]")
                        if group_label and ("删除" in group_label or "刪除" in group_label or "delete" in lowered):
                            row_idx += 1
                            append_context(groups, f"- [{row_idx}] AXGroup ({safe_group})")
                        if group_label:
                            groups = (*groups, safe_group)
                    elif role == "AXStaticText" and not in_outline and not skip_static_text_ipc:
                        text = _sanitize_single_line(
                            self._ffi._ax_str(cur, "AXValue")
                            or self._ffi._ax_str(cur, "AXTitle")
                            or self._ffi._ax_str(cur, "AXDescription")
                        )
                        if text and (not query_terms or any(term in text.casefold() for term in query_terms)):
                            safe_text = text.replace('"', "'")
                            append_context(groups, f'- AXStaticText = "{safe_text}"')

                    if role in _SKIP_DESCEND_ROLES:
                        continue

                    if role == "AXOutline":
                        if skip_outline:
                            continue
                        vis_ref = self._ffi._ax_attr(cur, "AXVisibleRows")
                        if vis_ref:
                            try:
                                if self._ffi._is_cf_array(vis_ref) and self._ffi._array_count(vis_ref) > 0:
                                    enqueue_array(vis_ref, groups, role, depth, True)
                                    continue
                            finally:
                                self._ffi._release(vis_ref)
                        outline_children_ref = self._ffi._ax_attr(cur, "AXChildren")
                        if outline_children_ref:
                            try:
                                enqueue_array(
                                    outline_children_ref,
                                    groups,
                                    role,
                                    depth,
                                    True,
                                    head_limit=_MAX_OUTLINE_FALLBACK_ROWS,
                                )
                            finally:
                                self._ffi._release(outline_children_ref)
                        continue

                    if not fetched_children and children_ref is None:
                        children_ref = self._ffi._ax_attr(cur, "AXChildren")
                    if children_ref:
                        if role == "AXSplitGroup":
                            enqueue_array(children_ref, groups, role, depth, in_outline)
                        elif role == "AXGroup" and parent_role == "AXScrollArea":
                            enqueue_array(
                                children_ref,
                                groups,
                                role,
                                depth,
                                in_outline,
                                tail_limit=_MAX_CONVERSATION_TAIL_CHILDREN,
                            )
                        else:
                            enqueue_array(children_ref, groups, role, depth, in_outline, reverse=True)
                finally:
                    if children_ref:
                        self._ffi._release(children_ref)
                    if not keep_cur:
                        self._ffi._release(cur)
        except BaseException:
            for elem in retained_elements.values():
                self._ffi._release(elem)
            retained_elements.clear()
            while stack:
                self._ffi._release(stack.pop()[0])
            raise
        finally:
            truncated = bool(stack) or depth_capped
            while stack:
                self._ffi._release(stack.pop()[0])

        snap_id = store_snapshot(retained_elements)
        return {"snapshot_id": snap_id, "tree_markdown": "\n".join(lines), "truncated": truncated}

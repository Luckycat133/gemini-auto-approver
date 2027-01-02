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
    _LiveScanFFICache,
    _sanitize_single_line,
)
from .ax_query_filter import (
    _can_skip_static_text_ipc,
    _compile_query_pattern,
    _format_button_line,
    _format_question_widget_line,
    _format_static_text_line,
    _is_delete_group_label,
    _is_prunable_chrome_button_id,
    _should_skip_outline,
    _sidebar_row_needs_press_probe,
    derive_card_group_label,
    extract_child_static_text,
)

__all__ = [
    "AXTreeTraverser",
    "_can_skip_static_text_ipc",
    "_should_skip_outline",
]


class AXTreeTraverser:
    """Traverses an AXWindow subtree into compact markdown and retains pressable buttons."""

    def __init__(self, ffi: AXFFIBindings) -> None:
        self._ffi = ffi

    def child_static_text(self, elem: int) -> str:
        return extract_child_static_text(self._ffi, elem)

    def card_group_label(
        self,
        elem: int,
        children_ref: int | None = None,
        *,
        child_cache: dict[int, tuple[str, str | None]] | None = None,
    ) -> str:
        """Derive a concise card header from direct children of an unlabeled SwiftUI AXGroup."""
        return derive_card_group_label(self._ffi, elem, children_ref=children_ref, child_cache=child_cache)

    def collect_window_state(
        self,
        root: int,
        *,
        query: str = "",
        max_elements: int = _DEFAULT_MAX_ELEMENTS,
        timeout_ms: int = _DEFAULT_TIMEOUT_MS,
        store_snapshot: Callable[[dict[int, int]], str],
    ) -> dict[str, Any]:
        ffi = _LiveScanFFICache(self._ffi)
        query_terms, query_re = _compile_query_pattern(query)
        skip_outline = _should_skip_outline(query_terms)
        skip_static_text_ipc = _can_skip_static_text_ipc(query_terms)
        deadline = time.monotonic() + max(0.5, timeout_ms / 1000.0)

        retained_elements: dict[int, int] = {}
        prunable_chrome_groups: set[int] = set()
        stack: list[tuple[int, tuple[str, ...], str, int, bool, str | None, str | None]] = [
            (root, (), "", 0, False, None, None)
        ]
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
            prefetched: dict[int, tuple[str, str | None]] | None = None,
        ) -> None:
            nonlocal depth_capped
            if depth >= _MAX_AX_DEPTH:
                depth_capped = True
                return
            if not ffi._is_cf_array(arr_ref):
                return
            child_count = ffi._array_count(arr_ref)
            if child_count <= 0:
                return
            start, stop = 0, child_count
            if tail_limit is not None and child_count > tail_limit:
                start = child_count - tail_limit
            elif head_limit is not None and child_count > head_limit:
                stop = head_limit
            indices = range(stop - 1, start - 1, -1) if reverse else range(start, stop)
            for cidx in indices:
                child = ffi._array_item(arr_ref, cidx)
                if child:
                    ffi._retain(child)
                    cached = prefetched.get(cidx) if prefetched else None
                    c_role, c_text = cached if cached is not None else (None, None)
                    stack.append((child, groups, parent_role, depth + 1, in_outline, c_role, c_text))

        try:
            win_title = _sanitize_single_line(ffi._ax_str(root, "AXTitle")).replace('"', "'")
            active_title = win_title[len("Gemini - ") :].strip() if win_title.startswith("Gemini - ") else win_title
            lines.append(f'- [0] AXWindow "{win_title}"')
            while stack and visited < element_cap and time.monotonic() < deadline:
                cur, groups, parent_role, depth, in_outline, cached_role, cached_text = stack.pop()
                visited += 1
                keep_cur = False
                children_ref: int | None = None
                fetched_children = False
                prefetched_children: dict[int, tuple[str, str | None]] | None = None
                try:
                    role = cached_role if cached_role is not None else ffi._ax_str(cur, "AXRole")
                    if role == "AXButton":
                        ident = _sanitize_single_line(ffi._ax_str(cur, "AXIdentifier"))
                        if query_re is not None:
                            if in_outline and not ident.startswith("sidebar.conversation."):
                                continue
                            if not in_outline and _is_prunable_chrome_button_id(ident):
                                continue
                        if ident.startswith("sidebar.conversation."):
                            desc = _sanitize_single_line(ffi._ax_str(cur, "AXDescription"))
                            title = "" if desc else _sanitize_single_line(ffi._ax_str(cur, "AXTitle"))
                        else:
                            title = _sanitize_single_line(ffi._ax_str(cur, "AXTitle"))
                            desc = "" if title else _sanitize_single_line(ffi._ax_str(cur, "AXDescription"))
                            if not title and not desc and not in_outline:
                                desc = _sanitize_single_line(extract_child_static_text(ffi, cur))
                        label = title or desc
                        if query_re is None or query_re.search(f"{role} {label} {ident}") is not None:
                            skip_press_probe = (
                                in_outline
                                and ident.startswith("sidebar.conversation.")
                                and not _sidebar_row_needs_press_probe(
                                    ident=ident,
                                    label=desc or title,
                                    active_title=active_title,
                                    query_terms=query_terms,
                                )
                            )
                            enabled = None if skip_press_probe else ffi._ax_bool(cur, "AXEnabled")
                            pressable = False if skip_press_probe else ffi._ax_supports_press(cur)
                            row_idx += 1
                            append_context(
                                groups,
                                _format_button_line(
                                    row_idx, title=title, desc=desc, ident=ident, pressable=pressable, enabled=enabled
                                ),
                            )
                            if pressable and enabled is not False:
                                retained_elements[row_idx] = cur
                                keep_cur = True
                    elif role in _QUESTION_WIDGET_ROLES:
                        label = _sanitize_single_line(ffi._ax_str(cur, "AXTitle") or ffi._ax_str(cur, "AXDescription"))
                        if query_re is None or query_re.search(f"{role} {label}") is not None:
                            row_idx += 1
                            append_context(groups, _format_question_widget_line(row_idx, role, label))
                    elif role == "AXGroup":
                        if query_re is not None and cur in prunable_chrome_groups:
                            prunable_chrome_groups.discard(cur)
                            continue
                        group_label = _sanitize_single_line(
                            ffi._ax_str(cur, "AXDescription") or ffi._ax_str(cur, "AXTitle")
                        )
                        if not group_label and not in_outline:
                            fetched_children = True
                            children_ref = ffi._ax_attr(cur, "AXChildren")
                            if children_ref:
                                prefetched_children = {}
                                group_label = derive_card_group_label(
                                    ffi,
                                    cur,
                                    children_ref=children_ref,
                                    child_cache=prefetched_children,
                                    prunable_groups=prunable_chrome_groups if query_re is not None else None,
                                )
                        safe_group = group_label.replace("(", "[").replace(")", "]")
                        if _is_delete_group_label(group_label):
                            row_idx += 1
                            append_context(groups, f"- [{row_idx}] AXGroup ({safe_group})")
                        if group_label:
                            groups = (*groups, safe_group)
                    elif role == "AXStaticText" and not in_outline and not skip_static_text_ipc:
                        text = (
                            cached_text
                            if cached_text is not None
                            else _sanitize_single_line(
                                ffi._ax_str(cur, "AXValue")
                                or ffi._ax_str(cur, "AXTitle")
                                or ffi._ax_str(cur, "AXDescription")
                            )
                        )
                        if text and (query_re is None or query_re.search(text) is not None):
                            append_context(groups, _format_static_text_line(text))

                    if role in _SKIP_DESCEND_ROLES:
                        continue
                    if role == "AXOutline":
                        if skip_outline:
                            continue
                        vis_ref = ffi._ax_attr(cur, "AXVisibleRows")
                        if vis_ref:
                            try:
                                if ffi._is_cf_array(vis_ref) and ffi._array_count(vis_ref) > 0:
                                    enqueue_array(vis_ref, groups, role, depth, True)
                                    continue
                            finally:
                                ffi._release(vis_ref)
                        outline_children_ref = ffi._ax_attr(cur, "AXChildren")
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
                                ffi._release(outline_children_ref)
                        continue

                    if not fetched_children and children_ref is None:
                        children_ref = ffi._ax_attr(cur, "AXChildren")
                    if children_ref:
                        if role == "AXSplitGroup":
                            enqueue_array(children_ref, groups, role, depth, in_outline, prefetched=prefetched_children)
                        elif role == "AXGroup" and parent_role == "AXScrollArea":
                            enqueue_array(
                                children_ref,
                                groups,
                                role,
                                depth,
                                in_outline,
                                tail_limit=_MAX_CONVERSATION_TAIL_CHILDREN,
                                prefetched=prefetched_children,
                            )
                        else:
                            enqueue_array(
                                children_ref,
                                groups,
                                role,
                                depth,
                                in_outline,
                                reverse=True,
                                prefetched=prefetched_children,
                            )
                finally:
                    if children_ref:
                        ffi._release(children_ref)
                    if not keep_cur:
                        ffi._release(cur)
        except BaseException:
            for elem in retained_elements.values():
                ffi._release(elem)
            retained_elements.clear()
            while stack:
                ffi._release(stack.pop()[0])
            raise
        finally:
            truncated = bool(stack) or depth_capped
            while stack:
                ffi._release(stack.pop()[0])

        snap_id = store_snapshot(retained_elements)
        return {"snapshot_id": snap_id, "tree_markdown": "\n".join(lines), "truncated": truncated}

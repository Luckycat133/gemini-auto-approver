"""Standalone macOS Gemini.app confirmation card scanner and auto-approver."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from .approver_actions import (
    build_window_query,
    execute_approval,
    extra_label_kwargs,
    is_app_frontmost,
    match_approval_button,
    query_window_state,
    use_local_mode,
)
from .approver_sidebar import (
    ApprovalAction,
    AXBackend,
    NativeAXBackend,
    restore_sidebar_tab,
    select_sidebar_candidates,
    settle_sidebar_candidate,
)
from .approver_state import ApproverConfig, ScanResult, StallBackoffTracker
from .card_matcher import (
    _ZERO_WIDTH_CONTROL_RE,
    AFFIRM_PRIORITY,
    ALL_BUTTONS_QUERY,
    ALLOW,
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    APPROVAL_QUERY,
    AX_BUTTON_LINE_RE,
    AX_DELETE_GROUP_RE,
    AX_PRESS_ACTION_RE,
    AX_SHORTCUT_SUFFIX_RE,
    AX_SIDEBAR_CONV_RE,
    AX_WINDOW_TITLE_RE,
    CHROME_OR_MODEL_LABELS,
    COMBINED_QUERY,
    CONVERSATION_ALLOW,
    DENY_LABELS,
    EXCLUDED_BUTTON_ID_RE,
    EXCLUDED_BUTTON_LABEL_RE,
    EXTENDED_ALLOW,
    LOCAL_CARD_QUERY,
    LOCAL_GROUP_HEADER_RE,
    LOCAL_MACHINE_CARD_RE,
    NEEDS_ATTENTION_RE,
    NON_CARD_GROUP_RE,
    QUESTION_WIDGET_RE,
    SKIP_LABELS,
    current_conversation_id,
    extract_selected_model,
    extract_window_conversation_title,
    find_approval_button,
    find_local_approval_button,
    parse_ax_buttons,
    parse_sidebar_conversations,
    prefer_conversation_allow_enabled,
    sidebar_title_matches,
)
from .macos_ax import run_native_ax_tool

logger = logging.getLogger(__name__)

__all__ = [
    "AFFIRM_PRIORITY",
    "ALL_BUTTONS_QUERY",
    "ALLOW",
    "ALLOW_ONCE",
    "ALWAYS_ALLOW",
    "APPROVAL_QUERY",
    "AXBackend",
    "AX_BUTTON_LINE_RE",
    "AX_DELETE_GROUP_RE",
    "AX_PRESS_ACTION_RE",
    "AX_SHORTCUT_SUFFIX_RE",
    "AX_SIDEBAR_CONV_RE",
    "AX_WINDOW_TITLE_RE",
    "ApprovalAction",
    "ApproverConfig",
    "CHROME_OR_MODEL_LABELS",
    "COMBINED_QUERY",
    "CONVERSATION_ALLOW",
    "DENY_LABELS",
    "EXCLUDED_BUTTON_ID_RE",
    "EXCLUDED_BUTTON_LABEL_RE",
    "EXTENDED_ALLOW",
    "LOCAL_CARD_QUERY",
    "LOCAL_GROUP_HEADER_RE",
    "LOCAL_MACHINE_CARD_RE",
    "MacGeminiApprover",
    "NEEDS_ATTENTION_RE",
    "NON_CARD_GROUP_RE",
    "NativeAXBackend",
    "QUESTION_WIDGET_RE",
    "SKIP_LABELS",
    "ScanResult",
    "current_conversation_id",
    "extract_window_conversation_title",
    "find_approval_button",
    "find_local_approval_button",
    "parse_ax_buttons",
    "parse_sidebar_conversations",
    "prefer_conversation_allow_enabled",
    "run_native_ax_tool",
    "sidebar_title_matches",
]


class MacGeminiApprover:
    """Scans macOS Gemini.app windows via Accessibility and approves safe confirmation cards."""

    def __init__(
        self,
        config: ApproverConfig | None = None,
        *,
        backend: AXBackend | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or ApproverConfig()
        self.backend: AXBackend = backend or NativeAXBackend()
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._high_tier_models: OrderedDict[str, str] = OrderedDict()
        self._max_tracked_conversations: int = 256

    _GENERIC_WINDOW_TITLES = frozenset(
        {
            "new chat",
            "gemini",
            "google gemini",
            "untitled",
            "chat",
        }
    )

    def _conversation_keys(self, chat_id: str | None, window_title: str | None) -> list[str]:
        keys: list[str] = []
        if chat_id:
            keys.append(f"chat:{chat_id}")
        if window_title:
            normalized = " ".join(window_title.strip().casefold().split())
            stripped = normalized
            changed = True
            while changed:
                changed = False
                for prefix in (
                    "google gemini - ",
                    "google gemini: ",
                    "gemini - ",
                    "gemini: ",
                    "new chat - ",
                    "new chat: ",
                ):
                    if stripped.startswith(prefix):
                        stripped = stripped[len(prefix) :].strip()
                        changed = True
                        break
                if not changed:
                    for suffix in (" - google gemini", " - gemini"):
                        if stripped.endswith(suffix):
                            stripped = stripped[: -len(suffix)].strip()
                            changed = True
                            break
            if (
                normalized
                and stripped
                and normalized not in self._GENERIC_WINDOW_TITLES
                and stripped not in self._GENERIC_WINDOW_TITLES
            ):
                title_key = f"title:{stripped}"
                if title_key not in keys:
                    keys.append(title_key)
        return keys

    def _record_high_tier_model(self, keys: list[str], model: str) -> None:
        for key in keys:
            self._high_tier_models[key] = model
            self._high_tier_models.move_to_end(key)
        while len(self._high_tier_models) > self._max_tracked_conversations:
            self._high_tier_models.popitem(last=False)

    def _previous_high_tier_model(self, keys: list[str]) -> str | None:
        for key in keys:
            prev = self._high_tier_models.get(key)
            if prev in {"neon", "carbon"}:
                return prev
        return None

    def _check_model_downgrade(
        self,
        tree: str,
        *,
        chat_id: str | None,
        window_title: str | None,
        skipped_reasons: list[str],
        has_approval_card: bool = True,
        selected_model: str | None = None,
    ) -> bool:
        """Return True if approval must be refused due to a Neon/Carbon -> Helium downgrade."""
        resolved_model = extract_selected_model(tree) if selected_model is None else selected_model
        if resolved_model is None:
            return False
        keys = self._conversation_keys(chat_id, window_title)
        if not keys:
            return False
        if resolved_model in {"neon", "carbon"}:
            self._record_high_tier_model(keys, resolved_model)
            return False
        if resolved_model == "helium" and getattr(self.config, "guard_model_downgrade", True):
            prev_model = self._previous_high_tier_model(keys)
            if prev_model in {"neon", "carbon"}:
                if has_approval_card:
                    skipped_reasons.append("model_downgraded_to_helium")
                    logger.warning(
                        "Refusing auto-approval: conversation model unexpectedly "
                        "downgraded from %s to helium (chat=%s)",
                        prev_model,
                        keys[0],
                    )
                return True
        return False

    def _is_frontmost(self, pid: int) -> bool:
        """Return True when target app is frontmost or status cannot be determined."""
        return is_app_frontmost(self, pid)

    def _query_window(self, pid: int, wid: int, query: str) -> tuple[str | None, str | None, bool]:
        return query_window_state(self, pid, wid, query)

    def _extra_label_kwargs(self) -> dict[str, Any]:
        return extra_label_kwargs(self.config)

    def _build_window_query(self, *, include_local: bool, include_sidebar: bool = True) -> str:
        return build_window_query(self.config, include_local=include_local, include_sidebar=include_sidebar)

    def _use_local_mode(self, target_chat_id: str | None) -> bool:
        return use_local_mode(self.config, target_chat_id)

    def _match_button(
        self,
        tree: str,
        snap: str,
        *,
        target_chat_id: str | None,
        truncated: bool,
        skipped_reasons: list[str],
    ) -> tuple[str, str] | None:
        return match_approval_button(
            self,
            tree,
            snap,
            target_chat_id=target_chat_id,
            truncated=truncated,
            skipped_reasons=skipped_reasons,
        )

    def _execute_approval(
        self,
        *,
        pid: int,
        wid: int,
        token: str,
        label: str,
        chat_id: str | None,
        window_title: str | None,
        via_sidebar: bool,
        dry_run: bool,
        require_local: bool,
        before_click: Callable[[ApprovalAction], bool] | None,
    ) -> ApprovalAction:
        return execute_approval(
            self,
            pid=pid,
            wid=wid,
            token=token,
            label=label,
            chat_id=chat_id,
            window_title=window_title,
            via_sidebar=via_sidebar,
            dry_run=dry_run,
            require_local=require_local,
            before_click=before_click,
        )

    def _restore_sidebar_tab(self, pid: int, wid: int, orig_title: str) -> None:
        restore_sidebar_tab(self, pid, wid, orig_title)

    def scan_and_approve_once(
        self,
        *,
        target_chat_id: str | None = None,
        dry_run: bool | None = None,
        before_click: Callable[[ApprovalAction], bool] | None = None,
    ) -> ScanResult:
        """Run one scan pass across eligible Gemini.app windows."""
        effective_dry_run = self.config.dry_run if dry_run is None else dry_run
        result = ScanResult()
        with self._lock:
            listed = self.backend.list_windows(self.config.app_name, bundle_id=self.config.bundle_id)
            windows = listed.get("windows") if isinstance(listed, dict) else None
            if not isinstance(windows, list):
                result.skipped_reasons.append("ax_unavailable_or_no_windows")
                return result

            use_local = self._use_local_mode(target_chat_id)
            query = self._build_window_query(include_local=use_local)
            readable_windows = 0
            unavailable_windows = 0

            for win in windows:
                if not isinstance(win, dict) or win.get("layer") != 0:
                    continue
                bounds = win.get("bounds")
                if isinstance(bounds, dict):
                    raw_width = bounds.get("width")
                    try:
                        width = float(raw_width) if raw_width is not None else 0.0
                    except (TypeError, ValueError):
                        continue
                    if not math.isfinite(width) or width < 300:
                        continue
                pid, wid = win.get("pid"), win.get("window_id")
                if not isinstance(pid, int) or not isinstance(wid, int):
                    continue

                result.windows_scanned += 1
                switched_from: str | None = None
                try:
                    snap, tree, truncated = self._query_window(pid, wid, query)
                    if snap is None or tree is None:
                        unavailable_windows += 1
                        continue
                    readable_windows += 1
                    orig_title = extract_window_conversation_title(tree)
                    sidebar_rows = parse_sidebar_conversations(tree)
                    active_chat_id = target_chat_id or current_conversation_id(tree)
                    selected_model = extract_selected_model(tree)
                    active_keys = self._conversation_keys(active_chat_id, orig_title)
                    if selected_model in {"neon", "carbon"} and active_keys:
                        self._record_high_tier_model(active_keys, selected_model)

                    found: tuple[str, str] | None = None
                    if truncated:
                        result.skipped_reasons.append("tree_truncated")
                    else:
                        found = self._match_button(
                            tree,
                            snap,
                            target_chat_id=target_chat_id,
                            truncated=truncated,
                            skipped_reasons=result.skipped_reasons,
                        )
                    if found is not None:
                        if self._check_model_downgrade(
                            tree,
                            chat_id=active_chat_id,
                            window_title=orig_title,
                            skipped_reasons=result.skipped_reasons,
                            has_approval_card=True,
                            selected_model=selected_model,
                        ):
                            if target_chat_id is not None:
                                return result
                            found = None
                    if found is not None:
                        action = self._execute_approval(
                            pid=pid,
                            wid=wid,
                            token=found[0],
                            label=found[1],
                            chat_id=target_chat_id or (current_conversation_id(tree) if use_local else None),
                            window_title=orig_title,
                            via_sidebar=False,
                            dry_run=effective_dry_run,
                            require_local=use_local,
                            before_click=before_click,
                        )
                        result.actions.append(action)
                        if target_chat_id is not None:
                            return result
                        continue

                    candidates = select_sidebar_candidates(
                        sidebar_rows,
                        target_chat_id=target_chat_id,
                        orig_title=orig_title,
                        max_candidates=self.config.max_sidebar_candidates,
                    )
                    if not candidates:
                        continue
                    if effective_dry_run:
                        result.skipped_reasons.append("dry_run_skip_sidebar_switch")
                        continue
                    if self._is_frontmost(pid):
                        result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                        continue

                    prev_title: str | None = orig_title
                    for idx, (row, cid) in enumerate(candidates):
                        token = f"{snap}:{row}"
                        if idx > 0:
                            if self._is_frontmost(pid):
                                result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                                break
                            ref_snap, ref_tree, _partial = self._query_window(pid, wid, cid)
                            if not ref_snap or not ref_tree:
                                continue
                            ref_rows = [r for r, c, _ in parse_sidebar_conversations(ref_tree) if c == cid]
                            if len(ref_rows) != 1:
                                continue
                            token = f"{ref_snap}:{ref_rows[0]}"

                        nav = self.backend.click(token)
                        if not isinstance(nav, dict) or nav.get("error") or nav.get("refused"):
                            continue
                        if switched_from is None:
                            switched_from = orig_title
                        if self.config.switch_delay_seconds > 0:
                            self._sleep(self.config.switch_delay_seconds)

                        sub_snap, sub_tree, sub_title, found_sub, any_window_state, aborted_frontmost = (
                            settle_sidebar_candidate(
                                self,
                                pid=pid,
                                wid=wid,
                                cid=cid,
                                query=query,
                                target_chat_id=target_chat_id,
                                use_local=use_local,
                                prev_title=prev_title,
                                skipped_reasons=result.skipped_reasons,
                            )
                        )
                        if aborted_frontmost:
                            break
                        if sub_title is not None:
                            prev_title = sub_title
                        if found_sub is None or sub_snap is None or sub_tree is None:
                            if not any_window_state:
                                result.skipped_reasons.append("window_state_unavailable")
                            elif (
                                use_local
                                and sub_tree is not None
                                and not LOCAL_MACHINE_CARD_RE.search(_ZERO_WIDTH_CONTROL_RE.sub("", sub_tree))
                            ):
                                result.skipped_reasons.append("candidate_missing_local_machine_context")
                            continue
                        if self._is_frontmost(pid):
                            result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                            break
                        if self._check_model_downgrade(
                            sub_tree,
                            chat_id=cid,
                            window_title=sub_title,
                            skipped_reasons=result.skipped_reasons,
                            has_approval_card=True,
                        ):
                            if target_chat_id is not None:
                                return result
                            continue
                        action = self._execute_approval(
                            pid=pid,
                            wid=wid,
                            token=found_sub[0],
                            label=found_sub[1],
                            chat_id=cid,
                            window_title=sub_title,
                            via_sidebar=True,
                            dry_run=effective_dry_run,
                            require_local=use_local,
                            before_click=before_click,
                        )
                        result.actions.append(action)
                        if target_chat_id is not None:
                            return result
                finally:
                    if switched_from:
                        self._restore_sidebar_tab(pid, wid, switched_from)
            if unavailable_windows > 0:
                reason = "window_state_unavailable" if readable_windows == 0 else "secondary_window_unavailable"
                result.skipped_reasons.extend([reason] * unavailable_windows)
        return result

    def watch(
        self,
        *,
        interval: float = 3.0,
        dry_run: bool | None = None,
        target_chat_id: str | None = None,
        max_iterations: int | None = None,
        stop_event: threading.Event | None = None,
        on_scan: Callable[[ScanResult], None] | None = None,
        max_backoff_seconds: float = 15.0,
    ) -> int:
        """Continuously poll Gemini.app windows and approve matching cards."""
        poll_interval = max(0.2, float(interval))
        backoff = StallBackoffTracker(
            poll_interval=poll_interval,
            backoff_cap=max(poll_interval, float(max_backoff_seconds)),
        )
        total_approved = 0
        iterations = 0
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    result = self.scan_and_approve_once(target_chat_id=target_chat_id, dry_run=dry_run)
                    total_approved += result.approved_count
                    if on_scan is not None:
                        on_scan(result)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:
                    logger.exception("Transient error during watch scan iteration; backing off")
                    result = ScanResult(skipped_reasons=["window_state_unavailable"])
                iterations += 1
                if max_iterations is not None and iterations >= max_iterations:
                    break
                sleep_for = backoff.next_sleep(result)
                if stop_event is not None:
                    if stop_event.wait(sleep_for):
                        break
                else:
                    self._sleep(sleep_for)
        except KeyboardInterrupt:
            pass
        return total_approved

"""Standalone macOS Gemini.app confirmation card scanner and auto-approver."""

from __future__ import annotations

import logging
import threading
import time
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
from .approver_scanner import scan_windows_once
from .approver_sidebar import (
    ApprovalAction,
    AXBackend,
    NativeAXBackend,
    restore_sidebar_tab,
)
from .approver_state import ApprovalDedupCache, ApproverConfig, ScanResult, StallBackoffTracker
from .card_matcher import (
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
    extract_window_conversation_title,
    find_approval_button,
    find_local_approval_button,
    parse_ax_buttons,
    parse_sidebar_conversations,
    prefer_conversation_allow_enabled,
    sidebar_title_matches,
)
from .macos_ax import run_native_ax_tool
from .model_guard import GENERIC_WINDOW_TITLES, ModelDowngradeTracker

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

    _GENERIC_WINDOW_TITLES = GENERIC_WINDOW_TITLES

    def __init__(
        self,
        config: ApproverConfig | None = None,
        *,
        backend: AXBackend | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or ApproverConfig()
        self.backend: AXBackend = backend or NativeAXBackend()
        self._sleep = sleep_fn
        self._monotonic = clock_fn
        self._lock = threading.Lock()
        self._unverified_cooldown_cache = ApprovalDedupCache()
        self._model_guard = ModelDowngradeTracker(max_tracked=256)
        self._high_tier_models = self._model_guard._high_tier_models
        self._max_tracked_conversations = self._model_guard._max_tracked_conversations

    def _conversation_keys(self, chat_id: str | None, window_title: str | None) -> list[str]:
        return self._model_guard.conversation_keys(chat_id, window_title)

    def _record_high_tier_model(self, keys: list[str], model: str) -> None:
        self._model_guard.record_high_tier_model(keys, model)

    def _previous_high_tier_model(self, keys: list[str]) -> str | None:
        return self._model_guard.previous_high_tier_model(keys)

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
        return self._model_guard.check_downgrade(
            tree,
            chat_id=chat_id,
            window_title=window_title,
            skipped_reasons=skipped_reasons,
            guard_enabled=bool(getattr(self.config, "guard_model_downgrade", True)),
            has_approval_card=has_approval_card,
            selected_model=selected_model,
        )

    def _is_frontmost(self, pid: int) -> bool:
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
        with self._lock:
            return scan_windows_once(
                self,
                target_chat_id=target_chat_id,
                effective_dry_run=effective_dry_run,
                before_click=before_click,
            )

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
        before_click: Callable[[ApprovalAction], bool] | None = None,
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
                    result = self.scan_and_approve_once(
                        target_chat_id=target_chat_id,
                        dry_run=dry_run,
                        before_click=before_click,
                    )
                    total_approved += result.approved_count
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:
                    logger.exception("Transient error during watch scan iteration; backing off")
                    result = ScanResult(skipped_reasons=["window_state_unavailable"])
                if on_scan is not None:
                    try:
                        on_scan(result)
                    except (KeyboardInterrupt, SystemExit):
                        raise
                    except Exception:
                        logger.exception("Error in watch on_scan callback")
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

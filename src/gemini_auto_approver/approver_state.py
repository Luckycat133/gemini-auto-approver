"""Configuration, scan result models, and warning/stall state tracking."""

from __future__ import annotations

import json
import math
import os
import stat
import tempfile
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .card_matcher import prefer_conversation_allow_enabled

STALL_SKIP_REASONS = frozenset(
    {
        "tree_truncated",
        "window_state_unavailable",
        "ax_unavailable_or_no_windows",
    }
)
CARD_REJECTION_SKIP_REASONS = frozenset(
    {
        "local_group_or_safety_rejected",
        "delete_group_rejected",
        "candidate_missing_local_machine_context",
        "model_downgraded_to_helium",
    }
)
OPERATIONAL_WARNING_SKIP_REASONS = frozenset(
    {
        "secondary_window_unavailable",
    }
)
TERMINAL_NON_APPROVABLE_SKIP_REASONS = frozenset(
    {
        "closed_mandate_card",
        "enterprise_denied_eecc",
    }
)
WARNED_SKIP_REASONS = (
    STALL_SKIP_REASONS
    | CARD_REJECTION_SKIP_REASONS
    | OPERATIONAL_WARNING_SKIP_REASONS
    | TERMINAL_NON_APPROVABLE_SKIP_REASONS
)
DEFAULT_MAX_DEDUP_ENTRIES = 1024
DEFAULT_MAX_STATE_BYTES = 2_097_152
_SYSTEM_ROOTS = frozenset({"/", "/tmp", "/var", "/private", "/private/tmp", "/private/var"})


class SymlinkSecurityError(OSError):
    """Raised when a state or config path resolves to a symlink."""


def _reject_symlink(path: Path) -> None:
    if path.is_symlink():
        raise SymlinkSecurityError(f"Refusing to use symlinked path: {path}")


def _reject_ancestor_symlinks(path: Path) -> None:
    """Check existing ancestor path components for symlinks, stopping at system roots."""
    current = path
    visited: set[Path] = set()
    while True:
        if str(current) in _SYSTEM_ROOTS or current in visited:
            break
        visited.add(current)
        if current.is_symlink():
            raise SymlinkSecurityError(f"Refusing to use symlinked ancestor path: {current}")
        parent = current.parent
        if parent == current:
            break
        current = parent


def save_json_atomic(
    path: Path,
    payload: dict[str, Any],
    *,
    max_entries: int | None = None,
    max_bytes: int = DEFAULT_MAX_STATE_BYTES,
) -> Path:
    """Atomically write JSON state/config with 0o700 parent dir and 0o600 file mode."""
    target = Path(path)
    parent = target.parent
    _reject_ancestor_symlinks(parent)
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _reject_ancestor_symlinks(parent)
    _reject_symlink(target)
    try:
        dir_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.fchmod(dir_fd, 0o700)
        finally:
            os.close(dir_fd)
    except OSError:
        pass

    data_to_write = dict(payload)
    if max_entries is not None and max_entries >= 0:
        for key, value in list(data_to_write.items()):
            if isinstance(value, list) and len(value) > max_entries:
                data_to_write[key] = value[-max_entries:]
            elif isinstance(value, dict) and len(value) > max_entries:
                trimmed_keys = list(value.keys())[-max_entries:]
                data_to_write[key] = {k: value[k] for k in trimmed_keys}

    encoded = (json.dumps(data_to_write, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > max_bytes:
        raise ValueError(f"Serialized JSON payload ({len(encoded)} bytes) exceeds max_bytes ({max_bytes})")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(encoded)
        written = 0
        while written < len(encoded):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError("Short write while persisting state file")
            written += n
        os.fsync(fd)
        os.close(fd)
        fd = -1
        _reject_ancestor_symlinks(parent)
        _reject_symlink(target)
        os.replace(tmp_path, target)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def load_json_safe(
    path: Path,
    *,
    default: dict[str, Any] | None = None,
    max_bytes: int = DEFAULT_MAX_STATE_BYTES,
) -> dict[str, Any]:
    """Safely load JSON state/config, recovering to default on corruption or symlink."""
    fallback = dict(default) if default is not None else {}
    target = Path(path)
    try:
        _reject_ancestor_symlinks(target.parent)
    except SymlinkSecurityError:
        return fallback
    if target.is_symlink():
        return fallback
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError:
        return fallback
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return fallback
        if st.st_size > max_bytes:
            return fallback
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            parsed = json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError):
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        return fallback
    if not isinstance(parsed, dict):
        return fallback
    return parsed


@dataclass
class ApprovalDedupCache:
    """Bounded LRU deduplication cache for approval fingerprints over multi-day runs."""

    max_entries: int = DEFAULT_MAX_DEDUP_ENTRIES
    _entries: OrderedDict[str, float] = field(default_factory=OrderedDict)

    def __post_init__(self) -> None:
        if self.max_entries < 1:
            self.max_entries = 1

    def seen_recently(self, key: str, ttl_seconds: float, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        existing = self._entries.get(key)
        if existing is None:
            return False
        if ts - existing > ttl_seconds:
            del self._entries[key]
            return False
        self._entries.move_to_end(key)
        return True

    def record(self, key: str, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        if key in self._entries:
            self._entries.move_to_end(key)
            self._entries[key] = ts
        else:
            self._entries[key] = ts
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def __len__(self) -> int:
        return len(self._entries)


@dataclass(frozen=True)
class ApproverConfig:
    """Configuration options for MacGeminiApprover."""

    app_name: str = "Gemini"
    bundle_id: str | None = None
    dry_run: bool = False
    restore_tab: bool = False
    allow_delete_group: bool = False
    require_local_context: bool = False
    verify_dismissal: bool = True
    switch_delay_seconds: float = 0.8
    verify_delay_seconds: float = 0.8
    unverified_cooldown_seconds: float = 30.0
    timeout_ms: int = 20000
    max_elements: int = 2000
    max_sidebar_candidates: int = 3
    prefer_conversation_allow: bool = field(default_factory=prefer_conversation_allow_enabled)
    prefer_persistent_allow: bool = False
    approve_all_buttons: bool = False
    skip_questions: bool = True
    auto_heal_irpc: bool = True
    guard_model_downgrade: bool = True
    extra_always_allow: tuple[str, ...] = ()
    extra_conversation_allow: tuple[str, ...] = ()
    extra_allow: tuple[str, ...] = ()
    extra_allow_once: tuple[str, ...] = ()
    extra_deny: tuple[str, ...] = ()
    ignore_labels: tuple[str, ...] = ()


@dataclass
class ApprovalAction:
    """Outcome for a single matched confirmation card."""

    pid: int
    window_id: int
    element_token: str
    button_label: str
    chat_id: str | None = None
    window_title: str | None = None
    via_sidebar: bool = False
    dry_run: bool = False
    clicked: bool = False
    verified_dismissed: bool | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "window_id": self.window_id,
            "element_token": self.element_token,
            "button_label": self.button_label,
            "chat_id": self.chat_id,
            "window_title": self.window_title,
            "via_sidebar": self.via_sidebar,
            "dry_run": self.dry_run,
            "clicked": self.clicked,
            "verified_dismissed": self.verified_dismissed,
            "error": self.error,
        }


@dataclass
class ScanResult:
    """Aggregated result of one approval scan pass."""

    windows_scanned: int = 0
    actions: list[ApprovalAction] = field(default_factory=list)
    skipped_reasons: list[str] = field(default_factory=list)

    @property
    def matched_count(self) -> int:
        return len(self.actions)

    @property
    def approved_count(self) -> int:
        return sum(
            1
            for action in self.actions
            if action.clicked and action.error is None and action.verified_dismissed is not False
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "windows_scanned": self.windows_scanned,
            "matched_count": self.matched_count,
            "approved_count": self.approved_count,
            "actions": [action.to_dict() for action in self.actions],
            "skipped_reasons": list(self.skipped_reasons),
        }


@dataclass
class WatchWarningThrottler:
    """Deduplicates repeated skip warnings across watch polls."""

    cooldown_seconds: float = 300.0
    last_emitted_at: dict[str, float] = field(default_factory=dict)

    def due_reasons(self, skipped_reasons: list[str], now: float | None = None) -> tuple[str, ...]:
        reasons = tuple(dict.fromkeys(r for r in skipped_reasons if r in WARNED_SKIP_REASONS))
        if not reasons:
            return ()
        ts = time.monotonic() if now is None else now
        due = tuple(r for r in reasons if ts - self.last_emitted_at.get(r, -math.inf) >= self.cooldown_seconds)
        for reason in due:
            self.last_emitted_at[reason] = ts
        return due


@dataclass
class StallBackoffTracker:
    """Tracks consecutive watch stalls and computes exponential sleep intervals."""

    poll_interval: float
    backoff_cap: float
    consecutive_stalls: int = 0

    def next_sleep(self, result: ScanResult) -> float:
        is_stall = not result.actions and any(r in STALL_SKIP_REASONS for r in result.skipped_reasons)
        if not is_stall:
            self.consecutive_stalls = 0
            return self.poll_interval
        self.consecutive_stalls += 1
        return min(self.backoff_cap, self.poll_interval * (2 ** min(self.consecutive_stalls, 10)))

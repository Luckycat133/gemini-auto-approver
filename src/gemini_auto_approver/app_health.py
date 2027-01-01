"""Self-healing iRPC watchdog for macOS Gemini.app (com.google.GeminiMacOS)."""

from __future__ import annotations

import os
import re
import socket
import stat
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_GEMINI_LOG_DIR = Path.home() / "Library/Caches/com.google.GeminiMacOS/Logs"
DEFAULT_BUNDLE_ID = "com.google.GeminiMacOS"
DEFAULT_TAIL_BYTES = 256 * 1024

_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,127}$")
_LOG_TS_RE = re.compile(r"^(\d{8}-\d{6}\.\d{3})\s")
_IRPC_CODE14_RE = re.compile(r"domain=com\.google\.iRPC\.Error\s+code=14\b")
_REGISTER_FAIL_RE = re.compile(
    r"\[RemoteControl\]\s+RegisterDevice failed:\s+domain=com\.google\.iRPC\.Error\s+code=14\b"
)
_HEALTHY_MARKERS = (
    "[RemoteControl] Device registered successfully",
    "ChatStore: Punctual stream started successfully",
)


@dataclass(frozen=True)
class HealthCheckResult:
    """Outcome of one Gemini.app iRPC health evaluation."""

    # skipped | healthy | deferred_frontmost | deferred_offline | cooldown | restarted | restart_failed
    status: str
    reason: str = ""
    restarted: bool = False
    register_failures: int = 0
    total_failures: int = 0
    log_path: str | None = None


def _validate_bundle_id(bundle_id: str) -> str:
    if not isinstance(bundle_id, str) or not _BUNDLE_ID_RE.fullmatch(bundle_id):
        raise ValueError(f"Invalid macOS bundle identifier: {bundle_id!r}")
    return bundle_id


def _parse_log_timestamp(line: str) -> float | None:
    match = _LOG_TS_RE.match(line)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%d-%H%M%S.%f").timestamp()
    except ValueError:
        return None


def _read_tail_lines(path: Path, max_bytes: int = DEFAULT_TAIL_BYTES) -> list[str]:
    if path.is_symlink():
        return []
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - max_bytes)
            fh.seek(start)
            data = fh.read()
    except OSError:
        return []
    text = data.decode("utf-8", errors="ignore")
    lines = text.splitlines()
    # If we started mid-line, drop the truncated leading fragment.
    return lines[1:] if start > 0 and lines else lines


def _newest_diagnostic_log(log_dir: Path) -> Path | None:
    if log_dir.is_symlink():
        return None
    try:
        candidates = list(log_dir.glob("diagnostic*.log"))
    except OSError:
        return None
    newest_path: Path | None = None
    newest_mtime = -1.0
    for candidate in candidates:
        try:
            if candidate.is_symlink():
                continue
            st = candidate.stat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        mtime = st.st_mtime
        if newest_path is None or mtime > newest_mtime:
            newest_path = candidate
            newest_mtime = mtime
    return newest_path


def default_network_online(host: str = "gemini.google.com", port: int = 443, timeout: float = 3.0) -> bool:
    """Lightweight TCP reachability check so offline periods never trigger restarts."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _default_is_process_running(process_name: str = "Gemini", *, on_error_return: bool = False) -> bool:
    try:
        proc = subprocess.run(
            ["pgrep", "-x", process_name],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return on_error_return


def default_restart_gemini_app(
    bundle_id: str = DEFAULT_BUNDLE_ID,
    *,
    process_name: str = "Gemini",
    sleep_fn: Callable[[float], None] = time.sleep,
) -> bool:
    """Gracefully quit wedged Gemini.app and relaunch it in the background."""
    safe_bundle_id = _validate_bundle_id(bundle_id)
    try:
        subprocess.run(
            ["osascript", "-e", f'tell application id "{safe_bundle_id}" to quit'],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass

    for _ in range(10):
        if not _default_is_process_running(process_name, on_error_return=True):
            break
        sleep_fn(0.5)

    if _default_is_process_running(process_name, on_error_return=True):
        try:
            subprocess.run(
                ["pkill", "-TERM", "-x", process_name],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            sleep_fn(2.0)
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        relaunch = subprocess.run(
            ["open", "-g", "-b", safe_bundle_id],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        return relaunch.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class GeminiAppHealthMonitor:
    """Detects wedged Gemini.app iRPC code=14 transport and self-heals via background restart."""

    def __init__(
        self,
        *,
        log_dir: Path = DEFAULT_GEMINI_LOG_DIR,
        bundle_id: str = DEFAULT_BUNDLE_ID,
        check_interval_seconds: float = 60.0,
        cooldown_seconds: float = 1800.0,
        window_seconds: float = 1800.0,
        freshness_seconds: float = 720.0,
        min_register_failures: int = 2,
        min_total_failures: int = 6,
        min_failure_span_seconds: float = 120.0,
        is_frontmost_fn: Callable[[], bool] | None = None,
        is_online_fn: Callable[[], bool] = default_network_online,
        is_running_fn: Callable[[], bool] = _default_is_process_running,
        restart_fn: Callable[[], bool] | None = None,
        now_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.log_dir = log_dir
        self.bundle_id = _validate_bundle_id(bundle_id)
        self.check_interval_seconds = max(5.0, float(check_interval_seconds))
        self.cooldown_seconds = max(60.0, float(cooldown_seconds))
        self.window_seconds = max(60.0, float(window_seconds))
        self.freshness_seconds = max(60.0, float(freshness_seconds))
        self.min_register_failures = max(1, int(min_register_failures))
        self.min_total_failures = max(1, int(min_total_failures))
        self.min_failure_span_seconds = max(0.0, float(min_failure_span_seconds))
        self._is_frontmost = is_frontmost_fn or (lambda: False)
        self._is_online = is_online_fn
        self._is_running = is_running_fn
        self._restart = restart_fn or (lambda: default_restart_gemini_app(self.bundle_id))
        self._now = now_fn
        self._monotonic = monotonic_fn
        self._last_check_mono: float | None = None
        self._last_restart_mono: float | None = None

    def inspect_log(self, *, now: float | None = None) -> tuple[bool, int, int, str | None, str]:
        """Inspect newest diagnostic log without mutating state.

        Returns (wedged, register_failures, total_failures, log_path, reason).
        """
        log_path = _newest_diagnostic_log(self.log_dir)
        if log_path is None:
            return False, 0, 0, None, "no_diagnostic_log"

        lines = _read_tail_lines(log_path)
        if not lines:
            return False, 0, 0, str(log_path), "empty_log"

        ref_now = self._now() if now is None else now
        cutoff = ref_now - self.window_seconds

        # Ignore anything before the most recent confirmed healthy registration/stream.
        last_healthy_idx = -1
        for idx, line in enumerate(lines):
            if any(marker in line for marker in _HEALTHY_MARKERS):
                last_healthy_idx = idx
        relevant = lines[last_healthy_idx + 1 :] if last_healthy_idx >= 0 else lines

        reg_ts: list[float] = []
        all_ts: list[float] = []
        for line in relevant:
            if not _IRPC_CODE14_RE.search(line):
                continue
            ts = _parse_log_timestamp(line)
            if ts is None or ts < cutoff or ts > ref_now + 60.0:
                continue
            all_ts.append(ts)
            if _REGISTER_FAIL_RE.search(line):
                reg_ts.append(ts)

        if not all_ts:
            return False, 0, 0, str(log_path), "healthy"

        newest_ts = max(all_ts)
        if ref_now - newest_ts > self.freshness_seconds:
            return False, len(reg_ts), len(all_ts), str(log_path), "stale_errors_only"

        span = newest_ts - min(all_ts)
        if len(reg_ts) >= self.min_register_failures:
            return (
                True,
                len(reg_ts),
                len(all_ts),
                str(log_path),
                f"register_device_code14_x{len(reg_ts)}",
            )
        if len(all_ts) >= self.min_total_failures and span >= self.min_failure_span_seconds:
            return (
                True,
                len(reg_ts),
                len(all_ts),
                str(log_path),
                f"irpc_code14_x{len(all_ts)}_over_{int(span)}s",
            )
        return False, len(reg_ts), len(all_ts), str(log_path), "below_threshold"

    def maybe_heal(self, *, force: bool = False) -> HealthCheckResult:
        """Periodically evaluate Gemini.app health and restart it in background if wedged."""
        mono = self._monotonic()
        if not force and self._last_check_mono is not None:
            if mono - self._last_check_mono < self.check_interval_seconds:
                return HealthCheckResult(status="skipped", reason="interval")
        self._last_check_mono = mono

        if not self._is_running():
            return HealthCheckResult(status="skipped", reason="app_not_running")

        wedged, reg_count, total_count, log_path, reason = self.inspect_log()
        if not wedged:
            return HealthCheckResult(
                status="healthy",
                reason=reason,
                register_failures=reg_count,
                total_failures=total_count,
                log_path=log_path,
            )

        if self._last_restart_mono is not None and (mono - self._last_restart_mono) < self.cooldown_seconds:
            return HealthCheckResult(
                status="cooldown",
                reason=reason,
                register_failures=reg_count,
                total_failures=total_count,
                log_path=log_path,
            )

        if self._is_frontmost():
            return HealthCheckResult(
                status="deferred_frontmost",
                reason=reason,
                register_failures=reg_count,
                total_failures=total_count,
                log_path=log_path,
            )

        if not self._is_online():
            return HealthCheckResult(
                status="deferred_offline",
                reason=reason,
                register_failures=reg_count,
                total_failures=total_count,
                log_path=log_path,
            )

        self._last_restart_mono = mono
        ok = bool(self._restart())
        return HealthCheckResult(
            status="restarted" if ok else "restart_failed",
            reason=reason,
            restarted=ok,
            register_failures=reg_count,
            total_failures=total_count,
            log_path=log_path,
        )

"""Configuration loading and parsing for gemini-auto-approve CLI."""

from __future__ import annotations

import argparse
import json
import math
import os
import stat
from dataclasses import replace
from pathlib import Path
from typing import Any

from .approver_state import (
    APP_NAME,
    DEFAULT_MAX_STATE_BYTES,
    ApproverConfig,
    SymlinkSecurityError,
    _reject_ancestor_symlinks,
)

DEFAULT_CONFIG_PATH = Path.home() / ".config/gemini-auto-approver/config.json"


def _str_tuple(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(str(item).strip() for item in raw if isinstance(item, str) and item.strip())


def _parse_float(raw: Any, default: float, *, minimum: float | None = None) -> float:
    if raw is None or isinstance(raw, bool):
        val = default
    else:
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = default
        if not math.isfinite(val):
            val = default
    if minimum is not None:
        val = max(minimum, val)
    return val


def _validate_strict_positive_finite(value: float, name: str) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite number greater than 0, got {value!r}")
    return value


def _parse_int(raw: Any, default: int, *, minimum: int | None = None) -> int:
    if raw is None or isinstance(raw, bool):
        val = default
    else:
        try:
            if isinstance(raw, float) and not math.isfinite(raw):
                val = default
            else:
                val = int(raw)
        except (TypeError, ValueError):
            val = default
    if minimum is not None:
        val = max(minimum, val)
    return val


def _resolve_backend(args: argparse.Namespace, file_cfg: dict[str, Any] | None = None) -> str:
    cfg = file_cfg or {}
    if args.backend is not None:
        return "native" if str(args.backend) in {"native", "auto"} else str(args.backend)
    cfg_backend = cfg.get("backend")
    if cfg_backend in {"native", "auto"}:
        return "native"
    return "native"


def _resolve_target(args: argparse.Namespace, file_cfg: dict[str, Any] | None = None) -> tuple[str, str | None]:
    cfg = file_cfg or {}
    if args.app is not None:
        app_name = str(args.app)
    else:
        raw_app = cfg.get("app_name")
        app_name = str(raw_app).strip() if isinstance(raw_app, str) and raw_app.strip() else APP_NAME
    if args.bundle_id is not None:
        bundle_id: str | None = args.bundle_id
    else:
        raw_bundle = cfg.get("bundle_id")
        bundle_id = str(raw_bundle).strip() if isinstance(raw_bundle, str) and raw_bundle.strip() else None
    return app_name, bundle_id


def load_config_file(path: Path | None, *, max_bytes: int = DEFAULT_MAX_STATE_BYTES) -> dict[str, Any]:
    """Load optional JSON configuration file with strict error reporting and symlink checks."""
    if path is None:
        return {}
    target = Path(path)
    _reject_ancestor_symlinks(target.parent)
    if target.is_symlink():
        raise SymlinkSecurityError(f"Refusing to load symlinked config file: {target}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Config path is not a regular file: {target}")
        if st.st_size > max_bytes:
            raise ValueError(f"Config file exceeds max size ({max_bytes} bytes): {target}")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            data = json.load(handle)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        raise
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in config file: {target}")
    return data


def _resolve_config_path(args: argparse.Namespace) -> Path | None:
    if getattr(args, "no_config", False):
        return None
    explicit = getattr(args, "config", None)
    if explicit:
        return Path(explicit).expanduser()
    env_path = os.getenv("GEMINI_AUTO_APPROVER_CONFIG", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    return None


def _config_from_args(args: argparse.Namespace, file_cfg: dict[str, Any] | None = None) -> ApproverConfig:
    cfg = file_cfg or {}

    def _bool(cli_val: bool | None, key: str, default: bool) -> bool:
        if cli_val is not None:
            return bool(cli_val)
        if key in cfg:
            return bool(cfg[key])
        return default

    app_name, bundle_id = _resolve_target(args, cfg)
    config = ApproverConfig(
        app_name=app_name,
        bundle_id=bundle_id,
        dry_run=bool(args.dry_run or cfg.get("dry_run", False)),
        restore_tab=_bool(getattr(args, "restore_tab", None), "restore_tab", False),
        allow_delete_group=_bool(getattr(args, "allow_delete_group", None), "allow_delete_group", False),
        require_local_context=bool(args.require_local_context or cfg.get("require_local_context", False)),
        verify_dismissal=(
            False if args.no_verify else _bool(getattr(args, "verify_dismissal", None), "verify_dismissal", True)
        ),
        switch_delay_seconds=_parse_float(cfg.get("switch_delay_seconds"), 0.8, minimum=0.0),
        verify_delay_seconds=_parse_float(cfg.get("verify_delay_seconds"), 0.8, minimum=0.0),
        timeout_ms=_parse_int(cfg.get("timeout_ms"), 20000, minimum=1),
        max_elements=_parse_int(cfg.get("max_elements"), 2000, minimum=1),
        max_sidebar_candidates=_parse_int(cfg.get("max_sidebar_candidates"), 3, minimum=0),
        prefer_persistent_allow=_bool(getattr(args, "prefer_persistent_allow", None), "prefer_persistent_allow", False),
        approve_all_buttons=_bool(getattr(args, "approve_all_buttons", None), "approve_all_buttons", False),
        skip_questions=_bool(getattr(args, "skip_questions", None), "skip_questions", True),
        auto_heal_irpc=_bool(getattr(args, "auto_heal_irpc", None), "auto_heal_irpc", True),
        guard_model_downgrade=_bool(getattr(args, "guard_model_downgrade", None), "guard_model_downgrade", True),
        extra_always_allow=_str_tuple(cfg.get("extra_always_allow")),
        extra_conversation_allow=_str_tuple(cfg.get("extra_conversation_allow")),
        extra_allow=_str_tuple(cfg.get("extra_allow")),
        extra_allow_once=_str_tuple(cfg.get("extra_allow_once")),
        extra_deny=_str_tuple(cfg.get("extra_deny")),
        ignore_labels=_str_tuple(cfg.get("ignore_labels")),
    )
    if args.prefer_conversation_allow is not None:
        config = replace(config, prefer_conversation_allow=args.prefer_conversation_allow)
    elif "prefer_conversation_allow" in cfg:
        config = replace(config, prefer_conversation_allow=bool(cfg["prefer_conversation_allow"]))
    return config

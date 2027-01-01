"""Model-tier downgrade tracking for MacGeminiApprover (Neon/Carbon -> Helium guard)."""

from __future__ import annotations

import logging
from collections import OrderedDict

from .card_matcher import extract_selected_model

logger = logging.getLogger(__name__)

GENERIC_WINDOW_TITLES = frozenset(
    {
        "new chat",
        "gemini",
        "google gemini",
        "untitled",
        "chat",
    }
)

_WINDOW_TITLE_PREFIXES = (
    "google gemini - ",
    "google gemini: ",
    "gemini - ",
    "gemini: ",
    "new chat - ",
    "new chat: ",
)
_WINDOW_TITLE_SUFFIXES = (
    " - google gemini",
    " - gemini",
)


class ModelDowngradeTracker:
    """Tracks high-tier models per conversation and flags unexpected downgrades to Helium."""

    def __init__(self, *, max_tracked: int = 256) -> None:
        self._high_tier_models: OrderedDict[str, str] = OrderedDict()
        self._max_tracked_conversations: int = max_tracked

    @staticmethod
    def conversation_keys(chat_id: str | None, window_title: str | None) -> list[str]:
        keys: list[str] = []
        if chat_id:
            keys.append(f"chat:{chat_id}")
        if window_title:
            normalized = " ".join(window_title.strip().casefold().split())
            stripped = normalized
            changed = True
            while changed:
                changed = False
                for prefix in _WINDOW_TITLE_PREFIXES:
                    if stripped.startswith(prefix):
                        stripped = stripped[len(prefix) :].strip()
                        changed = True
                        break
                if not changed:
                    for suffix in _WINDOW_TITLE_SUFFIXES:
                        if stripped.endswith(suffix):
                            stripped = stripped[: -len(suffix)].strip()
                            changed = True
                            break
            if (
                normalized
                and stripped
                and normalized not in GENERIC_WINDOW_TITLES
                and stripped not in GENERIC_WINDOW_TITLES
            ):
                title_key = f"title:{stripped}"
                if title_key not in keys:
                    keys.append(title_key)
        return keys

    def record_high_tier_model(self, keys: list[str], model: str) -> None:
        for key in keys:
            self._high_tier_models[key] = model
            self._high_tier_models.move_to_end(key)
        while len(self._high_tier_models) > self._max_tracked_conversations:
            self._high_tier_models.popitem(last=False)

    def previous_high_tier_model(self, keys: list[str]) -> str | None:
        for key in keys:
            prev = self._high_tier_models.get(key)
            if prev in {"neon", "carbon"}:
                return prev
        return None

    def check_downgrade(
        self,
        tree: str,
        *,
        chat_id: str | None,
        window_title: str | None,
        skipped_reasons: list[str],
        guard_enabled: bool = True,
        has_approval_card: bool = True,
        selected_model: str | None = None,
    ) -> bool:
        """Return True if approval must be refused due to a Neon/Carbon -> Helium downgrade."""
        resolved_model = extract_selected_model(tree) if selected_model is None else selected_model
        if resolved_model is None:
            return False
        keys = self.conversation_keys(chat_id, window_title)
        if not keys:
            return False
        if resolved_model in {"neon", "carbon"}:
            self.record_high_tier_model(keys, resolved_model)
            return False
        if resolved_model == "helium" and guard_enabled:
            prev_model = self.previous_high_tier_model(keys)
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


__all__ = [
    "GENERIC_WINDOW_TITLES",
    "ModelDowngradeTracker",
]

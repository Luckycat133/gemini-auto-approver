"""Regression tests for NativeAXBackend runner resolution and monkeypatching."""

from __future__ import annotations

from gemini_auto_approver import approver as approver_mod
from gemini_auto_approver.approver_sidebar import NativeAXBackend
from gemini_auto_approver.macos_ax import run_native_ax_tool


def test_native_ax_backend_runner_returns_native_ax_tool() -> None:
    backend = NativeAXBackend()
    runner = backend._runner()
    assert callable(runner)
    assert runner is run_native_ax_tool


def test_native_ax_backend_honors_approver_monkeypatch(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def fake_runner(tool: str, payload: dict[str, object]) -> dict[str, object]:
        calls.append((tool, payload))
        return {"windows": [{"id": 1}]}

    monkeypatch.setattr(approver_mod, "run_native_ax_tool", fake_runner)
    backend = NativeAXBackend()
    assert backend._runner() is fake_runner
    result = backend.list_windows("Gemini", bundle_id="com.google.Gemini")
    assert result == {"windows": [{"id": 1}]}
    assert calls == [("list_windows", {"app": "Gemini", "bundle_id": "com.google.Gemini"})]

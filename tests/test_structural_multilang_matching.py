"""Tests for structural, shortcut-aware, and multilingual approval card matching."""

from __future__ import annotations

from types import SimpleNamespace

from gemini_auto_approver.card_matcher import (
    find_approval_button,
    find_local_approval_button,
    normalize_label,
    parse_ax_buttons,
)
from gemini_auto_approver.macos_ax import NativeAXRuntime


def test_shortcut_suffixed_labels_normalized_and_matched():
    tree_zh = (
        '- [0] AXWindow "Gemini - Test"\n'
        "- AXGroup (要授予对“train_a_model, gemini-web-mcp, gemini-web-gateway”的访问权限吗？)\n"
        '  - [1] AXButton "取消 Esc" [actions=press]\n'
        '  - [2] AXButton "允许 ⌘↩" [actions=press]\n'
    )
    buttons_zh = parse_ax_buttons(tree_zh)
    assert buttons_zh == [(1, "取消"), (2, "允许")]
    found_zh = find_local_approval_button(tree_zh, "snap-1", approve_all_buttons=True)
    assert found_zh == ("snap-1:2", "允许")

    tree_en = (
        '- [0] AXWindow "Gemini - Test"\n'
        "- AXGroup (Allow Gemini to access folder on your machine?)\n"
        '  - [1] AXButton "Cancel Esc" [actions=press]\n'
        '  - [2] AXButton "Allow ⌘↩" [actions=press]\n'
    )
    assert parse_ax_buttons(tree_en) == [(1, "cancel"), (2, "allow")]
    assert normalize_label("Allow (⌘↩)") == "allow"
    assert normalize_label("Cancel ⎋") == "cancel"
    found_en = find_local_approval_button(tree_en, "snap-2", approve_all_buttons=True)
    assert found_en == ("snap-2:2", "allow")


def test_unlisted_language_structural_shortcut_matching():
    cases = [
        ("fi", "Peruuta Esc", "Salli ⌘↩", "salli"),
        ("hu", "Mégse Esc", "Engedélyezés ⌘↩", "engedélyezés"),
        ("hi", "रद्द करें Esc", "अनुमति दें ⌘↩", "अनुमति दें"),
    ]
    for _lang, deny_raw, allow_raw, expected_label in cases:
        tree = (
            '- [0] AXWindow "Gemini - Test"\n'
            "- AXGroup (Allow access to folder on your machine?)\n"
            f'  - [1] AXButton "{deny_raw}" [actions=press]\n'
            f'  - [2] AXButton "{allow_raw}" [actions=press]\n'
        )
        found = find_local_approval_button(tree, "snap-lang", approve_all_buttons=True)
        assert found is not None
        assert found[0] == "snap-lang:2"
        assert found[1] == expected_label


def test_safety_invariants_preserved():
    # 1. Destructive command context is never approved
    destructive_tree = (
        '- [0] AXWindow "Gemini - Test"\n'
        "- AXGroup (Run rm -rf /tmp/demo on your machine?)\n"
        '  - [1] AXButton "Cancel Esc" [actions=press]\n'
        '  - [2] AXButton "Allow ⌘↩" [actions=press]\n'
    )
    assert find_local_approval_button(destructive_tree, "snap-d", approve_all_buttons=True) is None
    assert find_approval_button(destructive_tree, "snap-d", approve_all_buttons=True) is None

    # 2. Question / clarification cards with AXRadioButton or AXTextField are skipped
    radio_tree = (
        '- [0] AXWindow "Gemini - Test"\n'
        "- AXGroup (Choose an option on your machine)\n"
        "  - [1] AXRadioButton (Option A)\n"
        '  - [2] AXButton "Cancel Esc" [actions=press]\n'
        '  - [3] AXButton "Allow ⌘↩" [actions=press]\n'
    )
    assert find_local_approval_button(radio_tree, "snap-q1", approve_all_buttons=True) is None

    field_tree = (
        '- [0] AXWindow "Gemini - Test"\n'
        "- AXGroup (Enter details on your machine)\n"
        "  - [1] AXTextField (Input)\n"
        '  - [2] AXButton "Cancel Esc" [actions=press]\n'
        '  - [3] AXButton "Allow ⌘↩" [actions=press]\n'
    )
    assert find_local_approval_button(field_tree, "snap-q2", approve_all_buttons=True) is None

    # 3. extra_deny blocks matching label
    allow_tree = (
        '- [0] AXWindow "Gemini - Test"\n'
        "- AXGroup (Allow access to folder on your machine?)\n"
        '  - [1] AXButton "Cancel" [actions=press]\n'
        '  - [2] AXButton "Allow" [actions=press]\n'
    )
    assert (
        find_local_approval_button(
            allow_tree,
            "snap-ed",
            approve_all_buttons=True,
            extra_deny=frozenset({"allow"}),
        )
        is None
    )

    # 4. ignore_labels blocks matching label
    assert (
        find_local_approval_button(
            allow_tree,
            "snap-il",
            approve_all_buttons=True,
            ignore_labels=frozenset({"allow"}),
        )
        is None
    )


def test_macos_ax_tail_first_traversal_with_50_plus_turns():
    nodes: dict[int, dict[str, str]] = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Long Chat"},
        2: {"AXRole": "AXScrollArea"},
        3: {"AXRole": "AXGroup"},
    }
    arrays: dict[int, list[int]] = {200: [1], 1001: [2], 1002: [3]}

    conv_children: list[int] = []
    for idx in range(55):
        nid = 3000 + idx
        nodes[nid] = {"AXRole": "AXStaticText", "AXValue": f"turn {idx}"}
        conv_children.append(nid)

    card_group = 4000
    nodes[card_group] = {"AXRole": "AXGroup", "AXDescription": "Allow access to folder on your machine?"}
    nodes[4001] = {"AXRole": "AXButton", "AXTitle": "Peruuta Esc"}
    nodes[4002] = {"AXRole": "AXButton", "AXTitle": "Salli ⌘↩"}
    arrays[1000 + card_group] = [4001, 4002]
    conv_children.append(card_group)
    arrays[1003] = conv_children

    ffi = SimpleNamespace(
        _create_application=lambda _pid: 100,
        _is_cf_array=lambda ref: bool(ref),
        _array_count=lambda ref: len(arrays[ref]),
        _array_item=lambda ref, index: arrays[ref][index],
        _ax_attr=lambda elem, attr: (
            (200 if elem == 100 else None)
            if attr == "AXWindows"
            else (1000 + elem if attr == "AXChildren" and 1000 + elem in arrays else None)
        ),
        _ax_str=lambda elem, attr: nodes.get(elem, {}).get(attr, ""),
        _ax_bool=lambda *_: True,
        _ax_size=lambda _elem: (0.0, 0.0),
        _ax_supports_press=lambda *_: True,
        _perform_press=lambda _elem: 0,
        _retain=lambda elem: elem,
        _release=lambda _elem: None,
    )
    runtime = NativeAXRuntime(ffi=ffi)  # type: ignore[arg-type]

    result = runtime.get_window_state(pid=1, window_id=0, query="", max_elements=200, timeout_ms=5000)
    assert result is not None
    assert "Salli ⌘↩" in result["tree_markdown"]
    found = find_local_approval_button(result["tree_markdown"], result["snapshot_id"], approve_all_buttons=True)
    assert found is not None
    assert found[1] == "salli"

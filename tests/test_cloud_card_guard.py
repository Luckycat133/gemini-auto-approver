"""Regression tests for cloud MCP vs local-machine card classification and destructive guards."""

from __future__ import annotations

from gemini_auto_approver.card_matcher import (
    LOCAL_MACHINE_CARD_RE,
    find_local_approval_button,
)


def test_cloud_mcp_cards_are_not_misclassified_as_local_machine_cards() -> None:
    assert LOCAL_MACHINE_CARD_RE.search('要允许 Gemini 使用"**Create branch**"吗？') is None
    assert LOCAL_MACHINE_CARD_RE.search("Allow Gemini to use GitHub MCP Server?") is None

    cloud_tree = (
        '- [0] AXWindow "Gemini - Repo Refactor"\n'
        "  - AXGroup (要允许 Gemini 使用 Create branch 吗？)\n"
        '    - AXStaticText = "要允许 Gemini 使用\\"**Create branch**\\"吗？"\n'
        '    - [20] AXButton "始终允许" [actions=press]\n'
        '    - [21] AXButton "允许一次" [actions=press]\n'
        '    - [22] AXButton "不允许" [actions=press]\n'
    )
    assert (
        find_local_approval_button(cloud_tree, "s_cloud", prefer_persistent_allow=True, approve_all_buttons=True)
        is None
    )


def test_local_app_folder_sandbox_and_flat_tail_cards_match_while_destructive_tail_is_blocked() -> None:
    blender_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        "  - AXGroup (Blender)\n"
        '    - AXStaticText = "要允许 Gemini 使用“blender setup lighting”吗？"\n'
        '    - AXStaticText = "选择允许 Gemini 在此应用上执行操作，无需再询问。"\n'
        '    - [20] AXButton "始终允许" [actions=press]\n'
        '    - [21] AXButton "允许一次" [actions=press]\n'
        '    - [22] AXButton "不允许" [actions=press]\n'
    )
    assert find_local_approval_button(blender_tree, "s1", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s1:20",
        "始终允许",
    )

    folder_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        "  - AXGroup (关联文件夹)\n"
        '    - AXStaticText = "允许访问以下文件夹： /Users/demo/Documents/DevProjects"\n'
        '    - [30] AXButton "允许" [actions=press]\n'
        '    - [31] AXButton "跳过" [actions=press]\n'
    )
    assert find_local_approval_button(folder_tree, "s2", prefer_persistent_allow=True, approve_all_buttons=True) == (
        "s2:30",
        "允许",
    )

    sandbox_cmd_tree = (
        '- [0] AXWindow "Gemini - 洪荒项目策划案评估"\n'
        "  - AXGroup (正在等待输入)\n"
        "    - AXGroup (运行命令)\n"
        '      - AXStaticText = "This action has been flagged as potentially unsafe."\n'
        '      - AXStaticText = "请审核你认为可能敏感的操作和信息。了解相关风险"\n'
        "      - [70] AXButton (不允许) [id=tab_stop_不允许 actions=press]\n"
        "      - [71] AXButton (允许) [id=tab_stop_允许 actions=press]\n"
    )
    assert find_local_approval_button(
        sandbox_cmd_tree, "s3", prefer_persistent_allow=True, approve_all_buttons=True
    ) == ("s3:71", "允许")

    destructive_flat_tree = (
        '- [0] AXWindow "Gemini - Ops"\n'
        '  - AXStaticText = "Run rm -rf /Users/demo/work on your machine?"\n'
        '  - [40] AXButton "Allow" [actions=press]\n'
        '  - [41] AXButton "Cancel" [actions=press]\n'
    )
    assert (
        find_local_approval_button(destructive_flat_tree, "s4", prefer_persistent_allow=True, approve_all_buttons=True)
        is None
    )

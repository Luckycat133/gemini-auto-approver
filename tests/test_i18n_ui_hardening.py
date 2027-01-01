"""Multilingual UI adaptation tests for Gemini.app in EN, JA, KO, DE, ES, FR, ZH-Hant."""

from __future__ import annotations

import collections
import threading
from types import SimpleNamespace

import pytest

from gemini_auto_approver.card_matcher import (
    APPROVAL_QUERY,
    COMBINED_QUERY,
    LOCAL_CARD_QUERY,
    find_approval_button,
    find_local_approval_button,
    is_excluded_approval_button,
    normalize_label,
    parse_ax_buttons,
)
from gemini_auto_approver.macos_ax import NativeAXRuntime


def _build_mock_runtime(nodes: dict[int, dict[str, str]], arrays: dict[int, list[int]]) -> NativeAXRuntime:
    runtime = NativeAXRuntime.__new__(NativeAXRuntime)
    runtime._cf_arr_tid = 1
    runtime._lock = threading.Lock()
    runtime._snapshots = collections.OrderedDict()
    runtime._asvc = SimpleNamespace(
        AXUIElementCreateApplication=lambda _pid: 100,
        AXUIElementPerformAction=lambda _elem, _action: 0,
    )
    runtime._cf = SimpleNamespace(
        CFGetTypeID=lambda _ref: 1,
        CFArrayGetCount=lambda ref: len(arrays[ref.value]),
        CFArrayGetValueAtIndex=lambda ref, index: arrays[ref.value][index],
    )
    runtime._ax_attr = lambda elem, attr: (
        (200 if elem == 100 else None)
        if attr == "AXWindows"
        else (1000 + elem if attr == "AXChildren" and 1000 + elem in arrays else None)
    )
    runtime._ax_str = lambda elem, attr: nodes.get(elem, {}).get(attr, "")
    runtime._ax_bool = lambda *_: True
    runtime._ax_supports_press = lambda *_: True
    runtime._cfstr = lambda _text: 999
    runtime._retain = lambda elem: elem
    runtime._release = lambda _elem: None
    return runtime


@pytest.mark.parametrize(
    ("raw_label", "expected"),
    [
        ("Allow, keyboard shortcut Command Return", "allow"),
        ("Cancel, keyboard shortcut Escape", "cancel"),
        ("允許，鍵盤快捷鍵為 Command Return", "允許"),
        ("取消，鍵盤快捷鍵為 Escape", "取消"),
        ("許可、キーボードショートカット ⌘↩", "許可"),
        ("キャンセル、キーボードショートカット Esc", "キャンセル"),
        ("허용, 키보드 단축키 Command Return", "허용"),
        ("취소, 키보드 단축키 Escape", "취소"),
        ("Autoriser, raccourci clavier ⌘↩", "autoriser"),
        ("Annuler, raccourci clavier Esc", "annuler"),
        ("Zulassen, Tastaturkurzbefehl ⌘↩", "zulassen"),
        ("Abbrechen, Tastenkombination Esc", "abbrechen"),
        ("Permitir, atajo de teclado ⌘↩", "permitir"),
        ("Cancelar, combinación de teclas Esc", "cancelar"),
    ],
)
def test_localized_shortcut_suffixes_stripped(raw_label: str, expected: str) -> None:
    assert normalize_label(raw_label) == expected


_LOCALE_CARD_CASES = [
    (
        "en",
        "Allow access to folder",
        "Allow access to the following folder on your machine?",
        "Cancel",
        "Allow",
        "allow",
        "Cancel, keyboard shortcut Escape",
        "Allow, keyboard shortcut Command Return",
        "needs attention",
    ),
    (
        "zh-hant",
        "要授予對「Demo」的存取權限嗎？",
        "要授予對「Demo」的存取權限嗎？在您的電腦上執行操作",
        "取消",
        "允許",
        "允許",
        "取消，鍵盤快捷鍵為 Escape",
        "允許，鍵盤快捷鍵為 Command Return",
        "需要注意",
    ),
    (
        "ja",
        "コマンドを実行しますか？",
        "お使いのデバイスでフォルダへのアクセスを許可しますか？",
        "キャンセル",
        "許可",
        "許可",
        "キャンセル、キーボードショートカット Esc",
        "許可、キーボードショートカット ⌘↩",
        "注意が必要",
    ),
    (
        "ko",
        "명령 실행",
        "사용자 기기에서 폴더에 대한 액세스를 허용하시겠습니까?",
        "취소",
        "허용",
        "허용",
        "취소, 키보드 단축키 Esc",
        "허용, 키보드 단축키 ⌘↩",
        "주의 필요",
    ),
    (
        "de",
        "Zugriff erlauben",
        "Zugriff auf den folgenden Ordner auf Ihrem Gerät erlauben?",
        "Abbrechen",
        "Zulassen",
        "zulassen",
        "Abbrechen, Tastaturkurzbefehl Esc",
        "Zulassen, Tastaturkurzbefehl ⌘↩",
        "erfordert Aufmerksamkeit",
    ),
    (
        "es",
        "Permitir acceso",
        "¿Permitir el acceso a la siguiente carpeta en tu dispositivo?",
        "Cancelar",
        "Permitir",
        "permitir",
        "Cancelar, atajo de teclado Esc",
        "Permitir, atajo de teclado ⌘↩",
        "requiere atención",
    ),
    (
        "fr",
        "Autoriser l'accès",
        "Autoriser l'accès au dossier sur votre appareil ?",
        "Annuler",
        "Autoriser",
        "autoriser",
        "Annuler, raccourci clavier Esc",
        "Autoriser, raccourci clavier ⌘↩",
        "attention requise",
    ),
]


@pytest.mark.parametrize(
    (
        "locale",
        "group_header",
        "local_text",
        "deny_plain",
        "allow_plain",
        "expected_label",
        "deny_shortcut",
        "allow_shortcut",
        "attention_tag",
    ),
    _LOCALE_CARD_CASES,
)
def test_multilingual_label_only_and_shortcut_cards_through_filtered_ax_queries(
    locale: str,
    group_header: str,
    local_text: str,
    deny_plain: str,
    allow_plain: str,
    expected_label: str,
    deny_shortcut: str,
    allow_shortcut: str,
    attention_tag: str,
) -> None:
    # 1. Label-only card via NativeAXRuntime with LOCAL_CARD_QUERY and APPROVAL_QUERY
    nodes_plain = {
        1: {"AXRole": "AXWindow", "AXTitle": f"Gemini - Task {locale}"},
        2: {
            "AXRole": "AXButton",
            "AXDescription": f"Task {locale}, {attention_tag}",
            "AXIdentifier": f"sidebar.conversation.c_{locale}",
        },
        3: {"AXRole": "AXGroup", "AXDescription": group_header},
        4: {"AXRole": "AXStaticText", "AXValue": local_text},
        5: {"AXRole": "AXButton", "AXTitle": deny_plain},
        6: {"AXRole": "AXButton", "AXTitle": allow_plain},
    }
    arrays = {200: [1], 1001: [2, 3], 1003: [4, 5, 6]}
    rt_plain = _build_mock_runtime(nodes_plain, arrays)

    local_state = rt_plain.get_window_state(pid=1, window_id=0, query=LOCAL_CARD_QUERY)
    assert local_state is not None
    assert attention_tag.casefold() in local_state["tree_markdown"].casefold()
    found_local = find_local_approval_button(local_state["tree_markdown"], local_state["snapshot_id"])
    assert found_local is not None and found_local[1] == expected_label

    approval_state = rt_plain.get_window_state(pid=1, window_id=0, query=APPROVAL_QUERY)
    assert approval_state is not None
    found_general = find_approval_button(approval_state["tree_markdown"], approval_state["snapshot_id"])
    assert found_general is not None and found_general[1] == expected_label

    # 2. Structural shortcut-suffixed card via COMBINED_QUERY
    nodes_shortcut = {
        **nodes_plain,
        5: {"AXRole": "AXButton", "AXDescription": deny_shortcut},
        6: {"AXRole": "AXButton", "AXDescription": allow_shortcut},
    }
    rt_shortcut = _build_mock_runtime(nodes_shortcut, arrays)
    combined_state = rt_shortcut.get_window_state(pid=1, window_id=0, query=COMBINED_QUERY)
    assert combined_state is not None
    found_shortcut = find_approval_button(combined_state["tree_markdown"], combined_state["snapshot_id"])
    assert found_shortcut is not None and found_shortcut[1] == expected_label


@pytest.mark.parametrize(
    ("locale", "chrome_buttons", "model_selector_label"),
    [
        (
            "en",
            [
                "New chat",
                "Search",
                "Share screen",
                "Use microphone",
                "Attach",
                "Folders",
                "Remote browser",
                "Scroll to bottom",
                "Completed",
            ],
            "Select model",
        ),
        (
            "zh-hant",
            ["發起新對話", "搜尋", "分享螢幕", "使用麥克風", "附加", "資料夾", "遠端瀏覽器", "捲動至底部", "已完成"],
            "選擇模型",
        ),
        (
            "ja",
            [
                "新しいチャット",
                "検索",
                "画面を共有",
                "マイクを使用",
                "添付",
                "フォルダ",
                "リモートブラウザ",
                "一番下にスクロール",
                "完了",
            ],
            "モデルを選択",
        ),
        (
            "ko",
            [
                "새 채팅",
                "검색",
                "화면 공유",
                "마이크 사용",
                "첨부",
                "폴더",
                "원격 브라우저",
                "맨 아래로 스크롤",
                "완료됨",
            ],
            "모델 선택",
        ),
        (
            "fr",
            [
                "Nouvelle discussion",
                "Rechercher",
                "Partager l'écran",
                "Utiliser le microphone",
                "Joindre",
                "Dossiers",
                "Navigateur distant",
                "Faire défiler vers le bas",
                "Terminé",
            ],
            "Sélectionner un modèle",
        ),
        (
            "de",
            [
                "Neuer Chat",
                "Suchen",
                "Bildschirm teilen",
                "Mikrofon verwenden",
                "Anhängen",
                "Ordner",
                "Remote-Browser",
                "Nach unten scrollen",
                "Abgeschlossen",
            ],
            "Modell auswählen",
        ),
        (
            "es",
            [
                "Nuevo chat",
                "Buscar",
                "Compartir pantalla",
                "Usar micrófono",
                "Adjuntar",
                "Carpetas",
                "Navegador remoto",
                "Desplazar hacia abajo",
                "Completado",
            ],
            "Seleccionar modelo",
        ),
    ],
)
def test_localized_chrome_and_model_selectors_are_excluded(
    locale: str,
    chrome_buttons: list[str],
    model_selector_label: str,
) -> None:
    lines = [f'- [0] AXWindow "Gemini - {locale}"', "  - AXGroup (Toolbar)"]
    row = 1
    for label in [*chrome_buttons, model_selector_label]:
        line = f'    - [{row}] AXButton "{label}" [actions=press]'
        assert is_excluded_approval_button(line, normalize_label(label)) is True
        lines.append(line)
        row += 1
    # Even paired with a Cancel button, no chrome or model-selector button may be selected
    lines.append(f'    - [{row}] AXButton "Cancel" [actions=press]')
    tree = "\n".join(lines)
    assert parse_ax_buttons(tree) == [(row, "cancel")]
    assert find_approval_button(tree, "snap-chrome", approve_all_buttons=True) is None


@pytest.mark.parametrize(
    ("locale", "delete_header", "deny_label", "allow_label", "expected_allow"),
    [
        ("en", "Delete this task?", "Cancel", "Allow", "allow"),
        ("zh-hant", "確認刪除此任務嗎？", "取消", "允許", "允許"),
        ("ja", "このタスクを削除しますか？", "キャンセル", "許可", "許可"),
        ("ko", "이 작업을 삭제하시겠습니까?", "취소", "허용", "허용"),
        ("de", "Diese Aufgabe löschen?", "Abbrechen", "Zulassen", "zulassen"),
        ("es", "¿Eliminar esta tarea?", "Cancelar", "Permitir", "permitir"),
        ("fr", "Supprimer cette tâche ?", "Annuler", "Autoriser", "autoriser"),
    ],
)
def test_localized_delete_group_guard_triggers_in_ax_traversal_and_matcher(
    locale: str,
    delete_header: str,
    deny_label: str,
    allow_label: str,
    expected_allow: str,
) -> None:
    nodes = {
        1: {"AXRole": "AXWindow", "AXTitle": f"Gemini - {locale}"},
        2: {"AXRole": "AXGroup", "AXDescription": delete_header},
        3: {"AXRole": "AXButton", "AXTitle": deny_label},
        4: {"AXRole": "AXButton", "AXTitle": allow_label},
    }
    arrays = {200: [1], 1001: [2], 1002: [3, 4]}
    rt = _build_mock_runtime(nodes, arrays)

    state = rt.get_window_state(pid=1, window_id=0, query=APPROVAL_QUERY)
    assert state is not None
    tree = state["tree_markdown"]
    assert delete_header in tree

    assert find_approval_button(tree, state["snapshot_id"], allow_delete_group=False) is None
    assert find_local_approval_button(tree, state["snapshot_id"], allow_delete_group=False) is None

    allowed = find_approval_button(tree, state["snapshot_id"], allow_delete_group=True)
    assert allowed is not None and allowed[1] == expected_allow


@pytest.mark.parametrize(
    ("resolved_line", "deny_label", "allow_label"),
    [
        ('- AXStaticText = "お使いのデバイスでアクセスを許可 · 許可"', "キャンセル", "許可"),
        ('- AXStaticText = "사용자 기기에서 액세스를 허용 · 허용"', "취소", "허용"),
        ('- AXStaticText = "Autoriser l\'accès sur votre appareil · Autoriser"', "Annuler", "Autoriser"),
        ('- AXStaticText = "Zugriff auf Ihrem Gerät erlauben · Zulassen"', "Abbrechen", "Zulassen"),
        ('- AXStaticText = "Permitir el acceso en tu dispositivo · Permitir"', "Cancelar", "Permitir"),
        ('- AXStaticText = "在您的電腦上授予存取權限 · 允許"', "取消", "允許"),
    ],
)
def test_localized_resolved_historical_lines_do_not_spoof_local_context(
    resolved_line: str,
    deny_label: str,
    allow_label: str,
) -> None:
    tree = (
        '- [0] AXWindow "Gemini - History"\n'
        "  - AXGroup (Card)\n"
        f"    {resolved_line}\n"
        f'    - [1] AXButton "{deny_label}" [actions=press]\n'
        f'    - [2] AXButton "{allow_label}" [actions=press]\n'
    )
    assert find_local_approval_button(tree, "snap-hist") is None


def test_structural_shortcut_markers_pass_filtered_approval_query_for_any_language() -> None:
    nodes = {
        1: {"AXRole": "AXWindow", "AXTitle": "Gemini - Unlisted Locale"},
        2: {"AXRole": "AXGroup", "AXDescription": "Unlisted card"},
        3: {"AXRole": "AXButton", "AXTitle": "Peruuta Esc"},
        4: {"AXRole": "AXButton", "AXTitle": "Salli ⌘↩"},
    }
    arrays = {200: [1], 1001: [2], 1002: [3, 4]}
    rt = _build_mock_runtime(nodes, arrays)

    state = rt.get_window_state(pid=1, window_id=0, query=APPROVAL_QUERY)
    assert state is not None
    assert "Peruuta Esc" in state["tree_markdown"]
    assert "Salli ⌘↩" in state["tree_markdown"]
    found = find_approval_button(state["tree_markdown"], state["snapshot_id"], approve_all_buttons=True)
    assert found is not None and found[1] == "salli"


def test_chrome_labels_do_not_overlap_approval_or_deny_vocabularies() -> None:
    from gemini_auto_approver import card_labels

    action_labels = (
        card_labels.ALLOW
        | card_labels.ALLOW_ONCE
        | card_labels.ALWAYS_ALLOW
        | card_labels.CONVERSATION_ALLOW
        | card_labels.EXTENDED_ALLOW
        | card_labels.DENY_LABELS
        | card_labels.SKIP_LABELS
    )
    assert (card_labels.CHROME_OR_MODEL_LABELS & action_labels) == frozenset()

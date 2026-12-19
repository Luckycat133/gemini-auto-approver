"""Standalone macOS Gemini.app confirmation card scanner and auto-approver."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .macos_ax import run_native_ax_tool

logger = logging.getLogger(__name__)

LOCAL_MACHINE_CARD_RE = re.compile(
    r"on your (?:machine|computer|device|mac)\b|在(?:你|您)的(?:设备|电脑|计算机|Mac)上|在本机上",
    re.IGNORECASE,
)
AX_BUTTON_LINE_RE = re.compile(
    r'^\s*-\s*\[(\d+)\]\s+AXButton\s+(?:"([^"]+)"|\(([^)]+)\))',
)
AX_PRESS_ACTION_RE = re.compile(
    r"(?:\bactions=(?:\[[^\]]*\bpress\b|press\b)|\[(?:[^\[\]]*[\s,])?press(?:[\s,][^\[\]]*)?\]\s*$)"
)
AX_SHORTCUT_SUFFIX_RE = re.compile(
    r"[，,]\s*(?:键盘快捷键为|keyboard shortcut).*$",
    re.IGNORECASE,
)
AX_DELETE_GROUP_RE = re.compile(r'AXGroup\s+[("][^\n]*(?:删除|刪除|delete)', re.IGNORECASE)
AX_WINDOW_TITLE_RE = re.compile(r'^\s*-\s*\[\d+\]\s+AXWindow\s+"([^"\r\n]+)"', re.MULTILINE)
AX_SIDEBAR_CONV_RE = re.compile(
    r"^\s*-\s*\[(\d+)\]\s+AXButton\s+\((.+)\)\s+\[[^\]]*id=sidebar\.conversation\.(c_[A-Za-z0-9_-]+)\b",
)
NEEDS_ATTENTION_RE = re.compile(
    r"(?:需要注意|needs attention|注意が必要|주의 필요|attention requise|erfordert aufmerksamkeit|"
    r"requiere atención|requer atenção|richiede attenzione|требует внимания)",
    re.IGNORECASE,
)
LOCAL_GROUP_HEADER_RE = re.compile(
    r"^(?:要运行|要允许|运行命令|执行|确认|run\b|allow gemini to\b|execute\b|confirm\b)", re.IGNORECASE
)
QUESTION_WIDGET_RE = re.compile(r"\b(?:AXRadioButton|AXCheckBox|AXTextField)\b")
EXCLUDED_BUTTON_ID_RE = re.compile(
    r"\bid=(?:tab_stop_model_selector|model_selector|model_picker|mic_button|"
    r"remote_browser_button|more_button|sidebar_header_search|sidebar_toggle|"
    r"sidebar\.taskFilterMenu|sidebar\.conversation\.|chat\.scrollToBottomButton|"
    r"chat\.turnNavigationScrubber|newNotebookRow|notebooks/|thumb-up|thumb-down|copy-button)",
    re.IGNORECASE,
)
EXCLUDED_BUTTON_LABEL_RE = re.compile(
    r"(?:选择模型|選擇模型|切换模型|切換模型|select model|choose model|model selector|switch model|change model)",
    re.IGNORECASE,
)
CHROME_OR_MODEL_LABELS = frozenset(
    {
        "auto",
        "自动",
        "自動",
        "hydrogen",
        "helium",
        "neon",
        "carbon",
        "argon",
        "flash",
        "pro",
        "fast",
        "thinking",
        "lite",
        "flash-lite",
        "flash lite",
        "gemini",
        "gemini 4",
        "4 hydrogen",
        "4 helium",
        "4 neon",
        "4 carbon",
        "4 argon",
        "日常帮助",
        "日常幫助",
        "氦",
        "更深入的分析",
        "代码和复杂工作",
        "代碼和複雜工作",
        "快速",
        "思考",
        "使用麦克风",
        "共享屏幕",
        "文件夹",
        "附加",
        "发起新对话",
        "搜索",
        "更多操作",
        "远程浏览器",
        "滚动至底部",
        "已完成",
        "good response",
        "bad response",
        "copy response",
        "more actions",
    }
)
NON_CARD_GROUP_RE = re.compile(
    r"(?:id=sidebar\.conversation\.|id=tab_stop_model_selector\b|id=mic_button\b|\bAXTextArea\b|\bAXOutline\b)",
    re.IGNORECASE,
)

APPROVAL_QUERY = (
    "在此对话中允许|在此對話中允許|Allow in this conversation|Allow in this chat|允許一次|不允許|拒绝|拒絕|"
    "tab_stop_允许|tab_stop_取消|tab_stop_不允许|tab_stop_拒绝|"
    "tab_stop_Allow|tab_stop_Cancel|tab_stop_Deny|"
    "允许一次|始终允许|Allow once|Always allow|允许|取消|不允许|Allow|Cancel|Deny"
)
COMBINED_QUERY = f"AXWindow|{APPROVAL_QUERY}|sidebar.conversation.|需要注意|needs attention"
LOCAL_CARD_QUERY = f"{COMBINED_QUERY}|on your|在你|在您|在本机上"
ALL_BUTTONS_QUERY = "AXWindow|AXButton|AXRadioButton|AXCheckBox|AXTextField|sidebar.conversation."

DENY_LABELS = frozenset(
    {
        "取消",
        "不允许",
        "拒绝",
        "不允許",
        "拒絕",
        "cancel",
        "deny",
        "don't allow",
        "do not allow",
        "decline",
        "reject",
        "キャンセル",
        "許可しない",
        "拒否",
        "취소",
        "허용 안 함",
        "거부",
        "annuler",
        "refuser",
        "ne pas autoriser",
        "abbrechen",
        "ablehnen",
        "nicht zulassen",
        "cancelar",
        "rechazar",
        "no permitir",
        "recusar",
        "não permitir",
        "annulla",
        "rifiuta",
        "non consentire",
        "отмена",
        "отклонить",
        "запретить",
        "batal",
        "tolak",
        "hủy",
        "từ chối",
        "ยกเลิก",
        "ปฏิเสธ",
        "إلغاء",
        "رفض",
        "iptal",
        "reddet",
        "annuleren",
        "weigeren",
        "anuluj",
        "odrzuć",
        "avbryt",
        "neka",
    }
)
SKIP_LABELS = frozenset(
    {
        "跳过",
        "略過",
        "skip",
        "スキップ",
        "건너뛰기",
        "ignorer",
        "überspringen",
        "omitir",
        "pular",
        "salta",
        "пропустить",
    }
)
CONVERSATION_ALLOW = frozenset(
    {
        "在此对话中允许",
        "在此對話中允許",
        "在此聊天中允许",
        "在此聊天中允許",
        "allow in this conversation",
        "allow in this chat",
        "この会話で許可",
        "このチャットで許可",
        "이 대화에서 허용",
        "이 채팅에서 허용",
        "autoriser dans cette conversation",
        "autoriser dans ce chat",
        "in dieser unterhaltung zulassen",
        "in diesem chat zulassen",
        "permitir en esta conversación",
        "permitir en este chat",
        "permitir nesta conversa",
        "consenti in questa conversazione",
        "разрешить в этом чате",
        "разрешить в этом разговоре",
    }
)
ALLOW_ONCE = frozenset(
    {
        "允许一次",
        "允許一次",
        "仅此一次",
        "僅此一次",
        "allow once",
        "just once",
        "1回のみ許可",
        "今回のみ許可",
        "한 번만 허용",
        "이번만 허용",
        "autoriser une fois",
        "einmal zulassen",
        "einmal erlauben",
        "permitir una vez",
        "consenti una volta",
        "разрешить один раз",
    }
)
ALLOW = frozenset(
    {
        "允许",
        "允許",
        "allow",
        "許可",
        "허용",
        "autoriser",
        "zulassen",
        "erlauben",
        "permitir",
        "consenti",
        "разрешить",
    }
)
EXTENDED_ALLOW = frozenset(
    {
        "批准",
        "核准",
        "确认",
        "確認",
        "确定",
        "確定",
        "继续",
        "繼續",
        "运行",
        "運行",
        "执行",
        "執行",
        "发送",
        "發送",
        "同意",
        "接受",
        "approve",
        "confirm",
        "continue",
        "run",
        "execute",
        "send",
        "accept",
        "ok",
        "proceed",
        "grant",
        "承認",
        "続行",
        "実行",
        "送信",
        "承諾",
        "승인",
        "확인",
        "계속",
        "실행",
        "보내기",
        "동의",
        "수락",
        "approuver",
        "confirmer",
        "continuer",
        "exécuter",
        "envoyer",
        "accepter",
        "genehmigen",
        "bestätigen",
        "fortfahren",
        "ausführen",
        "senden",
        "akzeptieren",
        "aprobar",
        "confirmar",
        "continuar",
        "ejecutar",
        "enviar",
        "aceptar",
        "aprovar",
        "executar",
        "aceitar",
        "approva",
        "conferma",
        "continua",
        "esegui",
        "invia",
        "accetta",
        "одобрить",
        "подтвердить",
        "продолжить",
        "выполнить",
        "отправить",
        "принять",
    }
)
ALWAYS_ALLOW = frozenset(
    {
        "始终允许",
        "一律允許",
        "總是允許",
        "always allow",
        "常に許可",
        "항상 허용",
        "toujours autoriser",
        "immer zulassen",
        "immer erlauben",
        "permitir siempre",
        "permitir sempre",
        "consenti sempre",
        "всегда разрешать",
    }
)
AFFIRM_PRIORITY = (ALWAYS_ALLOW, ALLOW, ALLOW_ONCE)


def _normalize_label(raw: str) -> str:
    cleaned = AX_SHORTCUT_SUFFIX_RE.sub("", raw).strip()
    return " ".join(cleaned.casefold().replace("’", "'").split())


def _normalize_label_set(labels: tuple[str, ...] | frozenset[str]) -> frozenset[str]:
    return frozenset(norm for item in labels if (norm := _normalize_label(item)))


def prefer_conversation_allow_enabled() -> bool:
    """Read the same opt-in switch as the Task watcher."""
    return os.getenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", "").strip().lower() in {"1", "true", "yes", "on"}


class AXBackend(Protocol):
    """Minimal Accessibility backend interface used by MacGeminiApprover."""

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None: ...

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None: ...

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str,
        max_elements: int,
        timeout_ms: int,
    ) -> dict[str, Any] | None: ...

    def click(self, element_token: str) -> dict[str, Any] | None: ...


class NativeAXBackend:
    """Default AXBackend backed by native macOS ctypes AXUIElement calls."""

    def list_windows(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"app": app_name}
        if bundle_id:
            payload["bundle_id"] = bundle_id
        return run_native_ax_tool("list_windows", payload)

    def list_apps(self, app_name: str, bundle_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"app": app_name}
        if bundle_id:
            payload["bundle_id"] = bundle_id
        return run_native_ax_tool("list_apps", payload)

    def get_window_state(
        self,
        *,
        pid: int,
        window_id: int,
        query: str,
        max_elements: int,
        timeout_ms: int,
    ) -> dict[str, Any] | None:
        return run_native_ax_tool(
            "get_window_state",
            {
                "pid": pid,
                "window_id": window_id,
                "query": query,
                "max_elements": max_elements,
                "timeout_ms": timeout_ms,
            },
        )

    def click(self, element_token: str) -> dict[str, Any] | None:
        return run_native_ax_tool("click", {"element_token": element_token})


def is_excluded_approval_button(line: str, normalized_label: str) -> bool:
    """Return True for Gemini.app chrome or model-selector buttons that must never be clicked as approvals."""
    if EXCLUDED_BUTTON_ID_RE.search(line):
        return True
    if not normalized_label:
        return True
    if normalized_label in CHROME_OR_MODEL_LABELS:
        return True
    if EXCLUDED_BUTTON_LABEL_RE.search(normalized_label):
        return True
    return False


def parse_ax_buttons(tree_markdown: str) -> list[tuple[int, str]]:
    """Extract pressable (row_index, normalized_label) pairs from AX tree markdown."""
    buttons: list[tuple[int, str]] = []
    for line in tree_markdown.splitlines():
        match = AX_BUTTON_LINE_RE.match(line)
        if not match or not AX_PRESS_ACTION_RE.search(line) or "disabled=true" in line:
            continue
        raw_label = match.group(2) or match.group(3) or ""
        label = _normalize_label(raw_label)
        if is_excluded_approval_button(line, label):
            continue
        buttons.append((int(match.group(1)), label))
    return buttons


def _select_button(
    buttons: list[tuple[int, str]],
    snapshot_id: str,
    *,
    prefer: bool,
    verified_local: bool,
    prefer_persistent: bool = False,
    approve_all_buttons: bool = False,
    allow_positional_fallback: bool | None = None,
    extra_always_allow: frozenset[str] = frozenset(),
    extra_conversation_allow: frozenset[str] = frozenset(),
    extra_allow: frozenset[str] = frozenset(),
    extra_allow_once: frozenset[str] = frozenset(),
    extra_deny: frozenset[str] = frozenset(),
    ignore_labels: frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    if ignore_labels:
        buttons = [(row, label) for row, label in buttons if label not in ignore_labels]
    deny_set = DENY_LABELS | extra_deny
    if not any(label in deny_set for _, label in buttons):
        return None
    always_set = ALWAYS_ALLOW | extra_always_allow
    always = [(row, label) for row, label in buttons if label in always_set]
    if always:
        row, label = always[-1]
        return f"{snapshot_id}:{row}", label
    conv_set = CONVERSATION_ALLOW | extra_conversation_allow
    if prefer_persistent:
        scoped = [(row, label) for row, label in buttons if label in conv_set]
        if scoped:
            row, label = scoped[-1]
            return f"{snapshot_id}:{row}", label
    if prefer and verified_local and len(buttons) == 3:
        scoped = [(row, label) for row, label in buttons if label in conv_set]
        if len(scoped) == 1 and any(label in (ALLOW_ONCE | extra_allow_once) for _, label in buttons):
            row, label = scoped[0]
            return f"{snapshot_id}:{row}", label
    # Legacy local tools present only Allow and Cancel. That pair does
    # not offer a persistent grant. Keep it bound to the current chat.
    allow_set = ALLOW | extra_allow | (EXTENDED_ALLOW if approve_all_buttons else frozenset())
    if prefer and verified_local and len(buttons) == 2:
        for row, label in buttons:
            if label in allow_set:
                return f"{snapshot_id}:{row}", label
    allow_once_set = ALLOW_ONCE | extra_allow_once
    if prefer and not prefer_persistent and not approve_all_buttons:
        priorities: tuple[frozenset[str], ...] = (allow_once_set,)
    else:
        priorities = (
            (always_set, conv_set, allow_set, allow_once_set)
            if prefer_persistent
            else (always_set, allow_set, allow_once_set)
        )
    for priority_group in priorities:
        matches = [(row, lbl) for row, lbl in buttons if lbl in priority_group]
        if matches:
            row, label = matches[-1]
            return f"{snapshot_id}:{row}", label
    use_positional = approve_all_buttons if allow_positional_fallback is None else allow_positional_fallback
    if use_positional:
        # Language-agnostic fallback inside a verified confirmation group: pick the last non-deny button
        # (in 3-button cards this is the persistent option; in 2-button cards this is the affirm button).
        non_deny = [(row, lbl) for row, lbl in buttons if lbl not in deny_set and lbl not in SKIP_LABELS]
        if 1 <= len(non_deny) <= 2:
            row, label = non_deny[-1]
            return f"{snapshot_id}:{row}", label
    return None


def _is_question_group(group_text: str) -> bool:
    """Return True when an AXGroup looks like a user-question / clarification card."""
    if QUESTION_WIDGET_RE.search(group_text):
        return True
    buttons = parse_ax_buttons(group_text)
    if any(label in SKIP_LABELS for _, label in buttons) and not any(label in DENY_LABELS for _, label in buttons):
        return True
    return False


def _extract_card_groups(tree_markdown: str) -> list[str]:
    """Return AXGroup subtrees that contain pressable card buttons and exclude window/composer chrome."""
    lines = tree_markdown.splitlines()
    groups: list[str] = []
    named_chunks: dict[str, list[str]] = {}
    for index, line in enumerate(lines):
        if "AXGroup" not in line:
            continue
        indent = len(line) - len(line.lstrip())
        end = index + 1
        while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
            end += 1
        chunk = "\n".join(lines[index:end])
        if NON_CARD_GROUP_RE.search(chunk):
            continue
        if not parse_ax_buttons(chunk):
            continue
        groups.append(chunk)
        match = re.search(r'\bAXGroup\s+(\([^\n]+\)|"[^"\n]+")', line)
        if match is not None:
            label = match.group(1)[1:-1].strip()
            if label:
                named_chunks.setdefault(label, []).append(chunk)
    # Filtered AX trees can emit sibling buttons under repeated ancestor AXGroup lines;
    # include merged named groups so multi-button cards split across chunks still match.
    for chunks in named_chunks.values():
        if len(chunks) > 1:
            merged = "\n".join(chunks)
            if not NON_CARD_GROUP_RE.search(merged):
                groups.append(merged)
    return groups


def find_approval_button(
    tree_markdown: str,
    snapshot_id: str,
    *,
    allow_delete_group: bool = False,
    prefer_conversation_allow: bool | None = None,
    prefer_persistent_allow: bool = False,
    approve_all_buttons: bool = False,
    skip_questions: bool = True,
    extra_always_allow: frozenset[str] = frozenset(),
    extra_conversation_allow: frozenset[str] = frozenset(),
    extra_allow: frozenset[str] = frozenset(),
    extra_allow_once: frozenset[str] = frozenset(),
    extra_deny: frozenset[str] = frozenset(),
    ignore_labels: frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    """Match a confirmation card button while skipping question/clarification cards."""
    if not allow_delete_group and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow
    kwargs = dict(
        prefer=prefer,
        verified_local=False,
        prefer_persistent=prefer_persistent_allow,
        approve_all_buttons=approve_all_buttons,
        extra_always_allow=extra_always_allow,
        extra_conversation_allow=extra_conversation_allow,
        extra_allow=extra_allow,
        extra_allow_once=extra_allow_once,
        extra_deny=extra_deny,
        ignore_labels=ignore_labels,
    )
    if approve_all_buttons or prefer_persistent_allow:
        # Scope button matching per AXGroup so unrelated window chrome/buttons never trigger fallback
        # and question cards (radio/checkbox/textfield) are cleanly skipped.
        card_groups = _extract_card_groups(tree_markdown)
        for group in reversed(card_groups):
            if skip_questions and _is_question_group(group):
                continue
            group_buttons = parse_ax_buttons(group)
            if not (2 <= len(group_buttons) <= 4):
                continue
            choice = _select_button(group_buttons, snapshot_id, **kwargs)
            if choice is not None:
                return choice
        if skip_questions and QUESTION_WIDGET_RE.search(tree_markdown):
            return None
        # Fallback for flat trees without AXGroup wrappers: match known approval labels (never blind positional).
        return _select_button(
            parse_ax_buttons(tree_markdown),
            snapshot_id,
            **{**kwargs, "allow_positional_fallback": False},
        )
    return _select_button(parse_ax_buttons(tree_markdown), snapshot_id, **kwargs)


def find_local_approval_button(
    tree_markdown: str,
    snapshot_id: str,
    *,
    allow_delete_group: bool = False,
    prefer_conversation_allow: bool | None = None,
    prefer_persistent_allow: bool = False,
    approve_all_buttons: bool = False,
    skip_questions: bool = True,
    target_chat_id: str | None = None,
    extra_always_allow: frozenset[str] = frozenset(),
    extra_conversation_allow: frozenset[str] = frozenset(),
    extra_allow: frozenset[str] = frozenset(),
    extra_allow_once: frozenset[str] = frozenset(),
    extra_deny: frozenset[str] = frozenset(),
    ignore_labels: frozenset[str] = frozenset(),
) -> tuple[str, str] | None:
    """Bind local-machine text and approval buttons to the same named AXGroup.

    Filtered AX trees repeat ancestor paths, so the header and buttons may be
    rendered in separate chunks of the same group. Historical local-tool text
    must not authorize buttons in an unrelated login/connection group.
    """
    if not allow_delete_group and AX_DELETE_GROUP_RE.search(tree_markdown):
        return None
    prefer = prefer_conversation_allow_enabled() if prefer_conversation_allow is None else prefer_conversation_allow
    current = current_conversation_id(tree_markdown) if prefer or target_chat_id is not None else None
    if target_chat_id is not None and current != target_chat_id:
        return None
    lines = tree_markdown.splitlines()
    groups: dict[str, list[str]] = {}
    for index, line in enumerate(lines):
        match = re.search(r'\bAXGroup\s+(\([^\n]+\)|"[^"\n]+")', line)
        if match is None:
            continue
        label = match[1][1:-1].strip()
        if not LOCAL_GROUP_HEADER_RE.search(label):
            continue
        indent = len(line) - len(line.lstrip())
        end = index + 1
        while end < len(lines) and len(lines[end]) - len(lines[end].lstrip()) > indent:
            end += 1
        groups.setdefault(label, []).append("\n".join(lines[index:end]))
    found: tuple[str, str] | None = None
    for chunks in groups.values():
        group = "\n".join(chunks)
        if skip_questions and _is_question_group(group):
            continue
        if LOCAL_MACHINE_CARD_RE.search(group):
            group_buttons = parse_ax_buttons(group)
            choice = _select_button(
                group_buttons,
                snapshot_id,
                prefer=prefer,
                verified_local=current is not None,
                prefer_persistent=prefer_persistent_allow,
                approve_all_buttons=approve_all_buttons,
                allow_positional_fallback=approve_all_buttons and (2 <= len(group_buttons) <= 4),
                extra_always_allow=extra_always_allow,
                extra_conversation_allow=extra_conversation_allow,
                extra_allow=extra_allow,
                extra_allow_once=extra_allow_once,
                extra_deny=extra_deny,
                ignore_labels=ignore_labels,
            )
            if choice is not None:
                if found is not None and choice != found:
                    return None
                found = choice
    return found


def extract_window_conversation_title(tree_markdown: str) -> str | None:
    """Extract the active conversation title from an AXWindow header line."""
    match = AX_WINDOW_TITLE_RE.search(tree_markdown)
    if not match:
        return None
    title = match.group(1).strip()
    if title.startswith("Gemini - "):
        title = title[len("Gemini - ") :].strip()
    return title or None


def parse_sidebar_conversations(tree_markdown: str) -> list[tuple[int, str, str]]:
    """Return (row_index, chat_id, label) entries for pressable sidebar conversation rows."""
    rows: list[tuple[int, str, str]] = []
    for line in tree_markdown.splitlines():
        if not AX_PRESS_ACTION_RE.search(line) or "disabled=true" in line:
            continue
        match = AX_SIDEBAR_CONV_RE.match(line)
        if match:
            rows.append((int(match.group(1)), match.group(3), match.group(2)))
    return rows


def sidebar_title_matches(label: str, title: str) -> bool:
    """Return True when a sidebar conversation label matches the window conversation title."""
    return label == title or any(label.startswith(f"{left}{title}{right}") for left, right in (("“", "”"), ('"', '"')))


def current_conversation_id(tree_markdown: str) -> str | None:
    """Only a unique, enabled sidebar entry can bind the window to a conversation."""
    title = extract_window_conversation_title(tree_markdown)
    if not title:
        return None
    rows = parse_sidebar_conversations(tree_markdown)
    matches = [cid for _, cid, label in rows if sidebar_title_matches(label, title)]
    if len(matches) != 1 or sum(cid == matches[0] for _, cid, _ in rows) != 1:
        return None
    return matches[0]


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
    timeout_ms: int = 20000
    max_elements: int = 2000
    max_sidebar_candidates: int = 3
    prefer_conversation_allow: bool = field(default_factory=prefer_conversation_allow_enabled)
    prefer_persistent_allow: bool = False
    approve_all_buttons: bool = False
    skip_questions: bool = True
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

    def _is_frontmost(self, pid: int) -> bool:
        """Return True when target app is frontmost or status cannot be determined."""
        listed = self.backend.list_apps(self.config.app_name, bundle_id=self.config.bundle_id)
        apps = listed.get("apps") if isinstance(listed, dict) else None
        if not isinstance(apps, list):
            return True
        for app in apps:
            if isinstance(app, dict) and app.get("pid") == pid:
                active = app.get("active")
                return active if isinstance(active, bool) else True
        return True

    def _query_window(self, pid: int, wid: int, query: str) -> tuple[str | None, str | None, bool]:
        state = self.backend.get_window_state(
            pid=pid,
            window_id=wid,
            query=query,
            max_elements=self.config.max_elements,
            timeout_ms=self.config.timeout_ms,
        )
        if not isinstance(state, dict):
            return None, None, False
        snap = state.get("snapshot_id")
        tree = state.get("tree_markdown")
        truncated = bool(state.get("truncated"))
        if not isinstance(snap, str) or not isinstance(tree, str):
            return None, None, truncated
        return snap, tree, truncated

    def _extra_label_kwargs(self) -> dict[str, Any]:
        return {
            "prefer_persistent_allow": self.config.prefer_persistent_allow,
            "approve_all_buttons": self.config.approve_all_buttons,
            "skip_questions": self.config.skip_questions,
            "extra_always_allow": _normalize_label_set(self.config.extra_always_allow),
            "extra_conversation_allow": _normalize_label_set(self.config.extra_conversation_allow),
            "extra_allow": _normalize_label_set(self.config.extra_allow),
            "extra_allow_once": _normalize_label_set(self.config.extra_allow_once),
            "extra_deny": _normalize_label_set(self.config.extra_deny),
            "ignore_labels": _normalize_label_set(self.config.ignore_labels),
        }

    def _local_label_kwargs(self) -> dict[str, Any]:
        return self._extra_label_kwargs()

    def _build_window_query(self, *, include_local: bool, include_sidebar: bool = True) -> str:
        if self.config.approve_all_buttons or self.config.prefer_persistent_allow:
            base = f"{ALL_BUTTONS_QUERY}|on your|在你|在您|在本机上" if include_local else ALL_BUTTONS_QUERY
        elif include_local:
            base = LOCAL_CARD_QUERY
        elif include_sidebar:
            base = COMBINED_QUERY
        else:
            base = APPROVAL_QUERY
        extras = (
            *self.config.extra_always_allow,
            *self.config.extra_conversation_allow,
            *self.config.extra_allow,
            *self.config.extra_allow_once,
            *self.config.extra_deny,
        )
        extra_terms = list(
            dict.fromkeys(cleaned for raw in extras if (cleaned := raw.replace("|", " ").strip()))
        )
        return f"{base}|{'|'.join(extra_terms)}" if extra_terms else base

    def _use_local_mode(self, target_chat_id: str | None) -> bool:
        return (
            target_chat_id is not None
            or self.config.require_local_context
            or (
                self.config.prefer_conversation_allow
                and not self.config.prefer_persistent_allow
                and not self.config.approve_all_buttons
            )
        )

    def _match_button(
        self,
        tree: str,
        snap: str,
        *,
        target_chat_id: str | None,
        truncated: bool,
        skipped_reasons: list[str],
    ) -> tuple[str, str] | None:
        if truncated:
            skipped_reasons.append("tree_truncated")
            return None
        prefer = self.config.prefer_conversation_allow
        if self._use_local_mode(target_chat_id):
            if target_chat_id is not None and current_conversation_id(tree) != target_chat_id:
                return None
            if not LOCAL_MACHINE_CARD_RE.search(tree):
                skipped_reasons.append("missing_local_machine_context")
                return None
            found = find_local_approval_button(
                tree,
                snap,
                allow_delete_group=self.config.allow_delete_group,
                prefer_conversation_allow=prefer,
                target_chat_id=target_chat_id,
                **self._local_label_kwargs(),
            )
            if (
                found is None
                and find_approval_button(
                    tree,
                    snap,
                    allow_delete_group=True,
                    prefer_conversation_allow=prefer,
                    **self._extra_label_kwargs(),
                )
                is not None
            ):
                skipped_reasons.append("local_group_or_safety_rejected")
            return found

        found = find_approval_button(
            tree,
            snap,
            allow_delete_group=self.config.allow_delete_group,
            prefer_conversation_allow=prefer,
            **self._extra_label_kwargs(),
        )
        if found is None and not self.config.allow_delete_group and AX_DELETE_GROUP_RE.search(tree):
            skipped_reasons.append("delete_group_rejected")
        return found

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
        action = ApprovalAction(
            pid=pid,
            window_id=wid,
            element_token=token,
            button_label=label,
            chat_id=chat_id,
            window_title=window_title,
            via_sidebar=via_sidebar,
            dry_run=dry_run,
        )
        if dry_run:
            return action
        if before_click is not None and not before_click(action):
            action.error = "vetoed_by_before_click"
            return action
        clicked = self.backend.click(token)
        if not isinstance(clicked, dict) or clicked.get("error") or clicked.get("refused"):
            action.error = str(clicked.get("error") if isinstance(clicked, dict) else "click_failed")
            return action
        action.clicked = True
        if self.config.verify_dismissal:
            if self.config.verify_delay_seconds > 0:
                self._sleep(self.config.verify_delay_seconds)
            verify_query = self._build_window_query(
                include_local=require_local,
                include_sidebar=chat_id is not None,
            )
            v_snap, v_tree, v_truncated = self._query_window(pid, wid, verify_query)
            if v_snap is None or v_tree is None or v_truncated:
                action.verified_dismissed = False
            elif chat_id is not None and current_conversation_id(v_tree) != chat_id:
                action.verified_dismissed = False
            else:
                if require_local:
                    still_present = find_local_approval_button(
                        v_tree,
                        v_snap,
                        allow_delete_group=self.config.allow_delete_group,
                        prefer_conversation_allow=self.config.prefer_conversation_allow,
                        **self._local_label_kwargs(),
                    )
                else:
                    still_present = find_approval_button(
                        v_tree,
                        v_snap,
                        allow_delete_group=self.config.allow_delete_group,
                        prefer_conversation_allow=self.config.prefer_conversation_allow,
                        **self._extra_label_kwargs(),
                    )
                action.verified_dismissed = still_present is None and not any(
                    current_label == label for _, current_label in parse_ax_buttons(v_tree)
                )
        return action

    def _restore_sidebar_tab(self, pid: int, wid: int, orig_title: str) -> None:
        if not self.config.restore_tab or self._is_frontmost(pid):
            return
        res_snap, res_tree, _truncated = self._query_window(pid, wid, orig_title)
        if not res_snap or not res_tree:
            return
        orig_rows = [
            row for row, _cid, lbl in parse_sidebar_conversations(res_tree) if sidebar_title_matches(lbl, orig_title)
        ]
        if len(orig_rows) == 1:
            self.backend.click(f"{res_snap}:{orig_rows[0]}")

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

            for win in windows:
                if not isinstance(win, dict) or win.get("layer") != 0:
                    continue
                bounds = win.get("bounds")
                if isinstance(bounds, dict) and float(bounds.get("width") or 0) < 300:
                    continue
                pid, wid = win.get("pid"), win.get("window_id")
                if not isinstance(pid, int) or not isinstance(wid, int):
                    continue

                result.windows_scanned += 1
                switched_from: str | None = None
                try:
                    snap, tree, truncated = self._query_window(pid, wid, query)
                    if snap is None or tree is None:
                        result.skipped_reasons.append("window_state_unavailable")
                        continue
                    orig_title = extract_window_conversation_title(tree)
                    sidebar_rows = parse_sidebar_conversations(tree)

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
                        # Clicking invalidates the snapshot, including any sidebar tokens.
                        continue

                    candidates = [
                        (row, cid)
                        for row, cid, lbl in sidebar_rows
                        if (
                            (cid == target_chat_id)
                            if target_chat_id is not None
                            else bool(NEEDS_ATTENTION_RE.search(lbl))
                        )
                        and not (orig_title and sidebar_title_matches(lbl, orig_title))
                    ][: self.config.max_sidebar_candidates]

                    if not candidates:
                        continue

                    if effective_dry_run:
                        result.skipped_reasons.append("dry_run_skip_sidebar_switch")
                        continue

                    if self._is_frontmost(pid):
                        result.skipped_reasons.append("app_frontmost_skip_sidebar_switch")
                        continue

                    for idx, (row, cid) in enumerate(candidates):
                        token = f"{snap}:{row}"
                        if idx > 0:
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

                        sub_snap, sub_tree, sub_truncated = self._query_window(pid, wid, query)
                        if sub_snap is None or sub_tree is None:
                            continue
                        sub_title = extract_window_conversation_title(sub_tree)
                        found_sub = self._match_button(
                            sub_tree,
                            sub_snap,
                            target_chat_id=cid if use_local else target_chat_id,
                            truncated=sub_truncated,
                            skipped_reasons=result.skipped_reasons,
                        )
                        if found_sub is None:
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
        max_backoff_seconds: float = 90.0,
    ) -> int:
        """Continuously poll Gemini.app windows and approve matching cards.

        When scans repeatedly fail with ``tree_truncated``, ``window_state_unavailable``,
        or ``ax_unavailable_or_no_windows``, adaptively backs off the sleep interval
        (up to ``max_backoff_seconds``) so a busy ``Gemini.app`` is not pegged at 100% CPU,
        resetting immediately on any clean scan.
        """
        poll_interval = max(0.2, float(interval))
        backoff_cap = max(poll_interval, float(max_backoff_seconds))
        total_approved = 0
        iterations = 0
        consecutive_stalls = 0
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                result = self.scan_and_approve_once(target_chat_id=target_chat_id, dry_run=dry_run)
                total_approved += result.approved_count
                if on_scan is not None:
                    on_scan(result)
                iterations += 1
                if max_iterations is not None and iterations >= max_iterations:
                    break
                is_stall = not result.actions and any(
                    r in {"tree_truncated", "window_state_unavailable", "ax_unavailable_or_no_windows"}
                    for r in result.skipped_reasons
                )
                if is_stall:
                    consecutive_stalls += 1
                    sleep_for = min(backoff_cap, poll_interval * (2 ** min(consecutive_stalls, 10)))
                else:
                    consecutive_stalls = 0
                    sleep_for = poll_interval
                if stop_event is not None:
                    if stop_event.wait(sleep_for):
                        break
                else:
                    self._sleep(sleep_for)
        except KeyboardInterrupt:
            pass
        return total_approved

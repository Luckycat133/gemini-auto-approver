"""Compiled regexes, label sets, and AX tree parsing/normalization helpers."""

from __future__ import annotations

import os
import re
import unicodedata

LOCAL_MACHINE_CARD_RE = re.compile(
    r"on your (?:machine|computer|device|mac)\b|"
    r"on this (?:machine|computer|device|mac)\b|"
    r"(?:take actions )?in this app\b|"
    r"allow access to (?:the following )?(?:folder|directory|files?)\b|"
    r"grant access to\b|"
    r"flagged as potentially unsafe|"
    r"review actions and information|"
    r"在(?:你|您)的(?:设备|电脑|计算机|Mac)上|在本机上|在本地|"
    r"在此应用上(?:执行操作)?|允许访问以下文件夹|"
    r"(?:要)?授予(?:[对對][^\n]{0,120}?)?的(?:访问|存取)(?:权限|權限)|"
    r"请审核(?:你|您)认为可能敏感的操作|标记为可能不安全",
    re.IGNORECASE,
)
AX_BUTTON_LINE_RE = re.compile(
    r'^\s*-\s*\[(\d+)\]\s+AXButton\s+(?:"([^"]+)"|\(([^)]+)\))',
)
AX_PRESS_ACTION_RE = re.compile(
    r"(?:\bactions=(?:\[[^\]]*\bpress\b|press\b)|\[(?:[^\[\]]*[\s,])?press(?:[\s,][^\[\]]*)?\]\s*$)",
)
AX_SHORTCUT_SUFFIX_RE = re.compile(
    r"[，,]\s*(?:键盘快捷键为|keyboard shortcut).*$",
    re.IGNORECASE,
)
_TRAILING_SHORTCUT_HINT_RE = re.compile(
    r"(?:\s*\(\s*(?:esc|⎋|escape|⌘\s*[↩↵⏎⌅]|cmd\s*\+\s*(?:return|enter)|command\s*\+\s*(?:return|enter)|ctrl\s*\+\s*(?:return|enter)|return|enter)\s*\)"
    r"|\s+(?:esc|⎋|escape|⌘\s*[↩↵⏎⌅]|cmd\s*\+\s*(?:return|enter)|command\s*\+\s*(?:return|enter)|ctrl\s*\+\s*(?:return|enter)|return|enter))\s*$",
    re.IGNORECASE,
)
_ESCAPE_SHORTCUT_RE = re.compile(r"(?:^|[\s(])(?:esc|⎋|escape)(?:$|[\s)\]])", re.IGNORECASE)
_CONFIRM_SHORTCUT_RE = re.compile(
    r"(?:⌘\s*[↩↵⏎⌅]|(?:cmd|command|ctrl)\s*\+\s*(?:return|enter))",
    re.IGNORECASE,
)
AX_DELETE_GROUP_RE = re.compile(r'AXGroup\s+[("][^\n]*(?:删除|刪除|delete)', re.IGNORECASE)
AX_GROUP_HEADER_RE = re.compile(r'\bAXGroup\s+(\([^\n]+\)|"[^"\n]+")')
AX_DISABLED_RE = re.compile(r"\bdisabled=true\b", re.IGNORECASE)
DESTRUCTIVE_ACTION_RE = re.compile(
    r"\b(?:delete|destroy|wipe|erase|purge|revoke|uninstall|format)\b|永久删除|彻底删除|清空|销毁|删库|强制推送",
    re.IGNORECASE,
)
DESTRUCTIVE_CARD_CONTEXT_RE = re.compile(
    r"(?:\brm\s+-[a-z]*r[a-z]*f|\bgit\s+push\s+[^\n]*--force(?:-with-lease)?\b|\bgit\s+push\s+-f\b"
    r"|\bgit\s+reset\s+--hard\b|\bsudo\s+|\bmkfs(?:\.[a-z0-9]+)?\b|\bdd\s+if="
    r"|\bchmod\s+-R\s+777\b|\|\s*(?:sh|bash|zsh)\b|删库|强制推送)",
    re.IGNORECASE,
)
_ZERO_WIDTH_CONTROL_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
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
    r"^(?:要运行|要允许|要授予|授予对|授予访问|要授予對|授予對|授予存取|运行命令|执行|确认|允许访问|关联文件夹|搜索文件夹|"
    r"run\b|allow gemini to\b|allow access\b|grant access\b|link folder\b|search folder\b|execute\b|confirm\b)",
    re.IGNORECASE,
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
LOCAL_QUERY_TERMS = (
    "on your|on this|in this app|Allow Gemini|Allow access|grant access|Grant access|"
    "flagged as potentially unsafe|review actions and information|"
    "在你|在您|在本机上|在本地|在此应用上|要允许|允许访问|授予对|授予访问|授予對|授予存取|关联文件夹|搜索文件夹|"
    "请审核|可能敏感的操作|可能不安全|跳过|Skip"
)
LOCAL_CARD_QUERY = f"{COMBINED_QUERY}|{LOCAL_QUERY_TERMS}"
ALL_BUTTONS_QUERY = "AXWindow|AXButton|AXRadioButton|AXCheckBox|AXTextField|sidebar.conversation."
ALL_BUTTONS_CHAT_QUERY = "AXWindow|AXButton|AXRadioButton|AXCheckBox|AXTextField"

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
        "consenti sempre",
        "всегда разрешать",
    }
)
AFFIRM_PRIORITY = (ALWAYS_ALLOW, ALLOW, ALLOW_ONCE)


def _strip_shortcut_hints(text: str) -> str:
    cleaned = AX_SHORTCUT_SUFFIX_RE.sub("", text).strip()
    while True:
        updated = _TRAILING_SHORTCUT_HINT_RE.sub("", cleaned).strip()
        if updated == cleaned or not updated:
            break
        cleaned = updated
    return cleaned


def normalize_label(raw: str | None) -> str:
    if not raw:
        return ""
    normalized = unicodedata.normalize("NFKC", raw)
    stripped = _ZERO_WIDTH_CONTROL_RE.sub("", normalized)
    cleaned = _strip_shortcut_hints(stripped)
    return " ".join(cleaned.casefold().replace("’", "'").split())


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


def _parse_button_entries(tree_markdown: str) -> list[tuple[int, str, bool, bool]]:
    """Return (row_index, normalized_label, has_escape_shortcut, has_confirm_shortcut) tuples."""
    if not tree_markdown:
        return []
    entries: list[tuple[int, str, bool, bool]] = []
    for line in tree_markdown.splitlines():
        match = AX_BUTTON_LINE_RE.match(line)
        if not match or not AX_PRESS_ACTION_RE.search(line) or AX_DISABLED_RE.search(line):
            continue
        raw_label = match.group(2) or match.group(3) or ""
        normalized_raw = " ".join(_ZERO_WIDTH_CONTROL_RE.sub("", unicodedata.normalize("NFKC", raw_label)).split())
        label = normalize_label(raw_label)
        if is_excluded_approval_button(line, label):
            continue
        has_escape = bool(_ESCAPE_SHORTCUT_RE.search(normalized_raw))
        has_confirm = bool(_CONFIRM_SHORTCUT_RE.search(normalized_raw))
        entries.append((int(match.group(1)), label, has_escape, has_confirm))
    return entries


def normalize_label_set(labels: tuple[str, ...] | frozenset[str] | None) -> frozenset[str]:
    if not labels:
        return frozenset()
    return frozenset(norm for item in labels if (norm := normalize_label(item)))


def prefer_conversation_allow_enabled() -> bool:
    """Read the same opt-in switch as the Task watcher."""
    return os.getenv("GEMINI_TASK_PREFER_CONVERSATION_ALLOW", "").strip().lower() in {"1", "true", "yes", "on"}


def parse_ax_buttons(tree_markdown: str) -> list[tuple[int, str]]:
    """Extract pressable (row_index, normalized_label) pairs from AX tree markdown."""
    return [(row, label) for row, label, _esc, _confirm in _parse_button_entries(tree_markdown)]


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
        if not AX_PRESS_ACTION_RE.search(line) or AX_DISABLED_RE.search(line):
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


_MODEL_TIER_MAP: dict[str, str] = {
    "neon": "neon",
    "carbon": "carbon",
    "helium": "helium",
    "auto": "auto",
    "自动": "auto",
    "自動": "auto",
    "氦": "helium",
}

_MODEL_SELECTOR_LINE_RE = re.compile(r"\btab_stop_model_selector\b", re.IGNORECASE)
_CUSTOM_ACTIONS_RE = re.compile(r'\bcustom_actions=\[([^\]]+)\]', re.IGNORECASE)
_PARENS_LABEL_RE = re.compile(r'\bAXButton\s+(?:"([^"]+)"|\(([^)]+)\))')


def _normalize_model_tier(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = unicodedata.normalize("NFKC", raw).strip().casefold()
    if cleaned in _MODEL_TIER_MAP:
        return _MODEL_TIER_MAP[cleaned]
    for token in re.split(r"[\s,，/]+", cleaned):
        if token in _MODEL_TIER_MAP:
            return _MODEL_TIER_MAP[token]
    return None


def extract_selected_model(tree_markdown: str) -> str | None:
    """Parse normalized selected model tier ('neon', 'carbon', 'helium', 'auto') from AX tree."""
    if not tree_markdown:
        return None
    for line in tree_markdown.splitlines():
        if not _MODEL_SELECTOR_LINE_RE.search(line):
            continue
        custom_match = _CUSTOM_ACTIONS_RE.search(line)
        if custom_match:
            for item in re.findall(r'"([^"]+)"|\x27([^\x27]+)\x27', custom_match.group(1)):
                tier = _normalize_model_tier(item[0] or item[1])
                if tier is not None:
                    return tier
        label_match = _PARENS_LABEL_RE.search(line)
        if label_match:
            raw_label = label_match.group(1) or label_match.group(2) or ""
            prefix = re.split(r"[，,]", raw_label, maxsplit=1)[0]
            tier = _normalize_model_tier(prefix)
            if tier is not None:
                return tier
    return None

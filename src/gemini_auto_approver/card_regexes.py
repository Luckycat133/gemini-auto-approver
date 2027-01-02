"""Compiled multilingual regexes and AX query templates for card detection."""

from __future__ import annotations

import re

LOCAL_MACHINE_CARD_RE = re.compile(
    r"on your (?:machine|computer|device|mac)\b|"
    r"on this (?:machine|computer|device|mac)\b|"
    r"(?:take actions )?in this app\b|"
    r"allow access to (?:the following )?(?:folder|directory|files?)\b|"
    r"grant access to\b|"
    r"flagged as potentially unsafe|"
    r"review actions and information|"
    # ZH-Hans & ZH-Hant
    r"在(?:你|您)的(?:设备|設備|电脑|電腦|计算机|計算機|Mac)上|在本机上|在本機上|在本地|"
    r"在此(?:应用|應用)(?:程式)?上(?:执行操作|執行操作)?|"
    r"(?:允许|允許)(?:访问|存取)以下(?:文件夹|資料夾)|"
    r"(?:要)?授予(?:[对對][^\n]{0,120}?)?的(?:访问|存取)(?:权限|權限)|"
    r"(?:请审核|請審核)(?:你|您)(?:认为|認為)可能敏感的操作|(?:标记为|標記為)可能不安全|"
    # JA
    r"(?:お使いの|この)(?:デバイス|コンピュータ|コンピューター|パソコン|Mac)で|"
    r"このアプリ(?:で|内)(?:操作|アクション)?|"
    r"(?:フォルダ|ディレクトリ|ファイル)へのアクセスを許可|"
    r"アクセス(?:権限)?を(?:許可|付与)|安全でない可能性|機密性の高い操作|"
    # KO
    r"(?:사용자|이|내)\s*(?:기기|컴퓨터|Mac)에서|"
    r"이 앱에서(?:\s*작업을\s*수행)?|"
    r"(?:폴더|디렉터리|파일)에 대한 액세스(?:를)? 허용|"
    r"액세스 권한(?:을)? 부여|안전하지 않을 수|민감할 수 있는 작업|"
    # FR
    r"sur (?:votre|cet) (?:appareil|ordinateur|mac)\b|"
    r"dans cette application\b|"
    r"autoriser l['’]acc[eè]s (?:au dossier|aux fichiers|[àa])\b|"
    r"accorder l['’]acc[eè]s [àa]\b|"
    r"potentiellement dangereux|v[eé]rifier les actions|"
    # DE
    r"auf (?:ihrem|diesem) (?:ger[äa]t|computer|mac)\b|"
    r"in dieser app\b|"
    r"zugriff auf (?:den folgenden )?(?:ordner|verzeichnis|dateien?) (?:erlauben|zulassen|gew[äa]hren)\b|"
    r"zugriff gew[äa]hren\b|"
    r"m[öo]glicherweise unsicher|aktionen und informationen [üu]berpr[üu]fen|"
    # ES
    r"en (?:tu|su|este) (?:dispositivo|ordenador|computadora|equipo|mac)\b|"
    r"en esta aplicaci[oó]n\b|"
    r"permitir (?:el )?acceso a (?:la siguiente )?(?:carpeta|directorio|archivos?)\b|"
    r"conceder acceso a\b|"
    r"potencialmente insegur[oa]|revis[ae] las acciones",
    re.IGNORECASE,
)
AX_BUTTON_LINE_RE = re.compile(
    r'^\s*-\s*\[(\d+)\]\s+AXButton\s+(?:"([^"]+)"|\(([^)]+)\))',
)
AX_PRESS_ACTION_RE = re.compile(
    r"(?:\bactions=(?:\[[^\]]*\bpress\b|press\b)|\[(?:[^\[\]]*[\s,])?press(?:[\s,][^\[\]]*)?\]\s*$)",
    re.ASCII,
)
AX_SHORTCUT_SUFFIX_RE = re.compile(
    r"[，,、;；]\s*(?:"
    r"键盘快捷键为|键盘快捷键|鍵盤快捷鍵為|鍵盤快捷鍵|"
    r"keyboard shortcut|"
    r"キーボードショートカット|"
    r"키보드 단축키|"
    r"raccourci clavier|"
    r"tastaturkurzbefehl|tastenkombination|"
    r"atajo de teclado|combinaci[oó]n de teclas"
    r").*$",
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
AX_DELETE_GROUP_RE = re.compile(
    r'AXGroup\s+[("][^\n]*(?:删除|刪除|delete|削除|삭제|supprimer|l[öo]schen|eliminar|borrar)',
    re.IGNORECASE,
)
AX_GROUP_HEADER_RE = re.compile(r'\bAXGroup\s+(\([^\n]+\)|"[^"\n]+")')
AX_DISABLED_RE = re.compile(r"\bdisabled=true\b", re.IGNORECASE | re.ASCII)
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
    re.ASCII,
)
NEEDS_ATTENTION_RE = re.compile(
    r"(?:需要注意|needs attention|注意が必要|주의 필요|attention requise|erfordert aufmerksamkeit|"
    r"requiere atención|requer atenção|richiede attenzione|требует внимания)",
    re.IGNORECASE,
)
LOCAL_GROUP_HEADER_RE = re.compile(
    r"^(?:"
    r"要运行|要運行|要允许|要允許|要授予|授予对|授予访问|要授予對|授予對|授予存取|"
    r"运行命令|執行命令|执行|執行|确认|確認|允许访问|允許存取|关联文件夹|關聯資料夾|搜索文件夹|搜尋資料夾|"
    r"run\b|allow gemini to\b|allow access\b|grant access\b|link folder\b|search folder\b|execute\b|confirm\b|"
    r"コマンドを実行|実行|アクセスを許可|アクセス権を付与|フォルダを(?:リンク|検索)|gemini\s*に|確認|"
    r"명령 실행|실행|액세스 허용|액세스 권한 부여|폴더 (?:연결|검색)|gemini가|확인|"
    r"ex[eé]cuter\b|autoriser gemini [àa]\b|autoriser l['’]acc[eè]s\b|"
    r"accorder l['’]acc[eè]s\b|lier (?:le )?dossier\b|confirmer\b|"
    r"ausf[üu]hren\b|gemini erlauben\b|zugriff (?:erlauben|zulassen|gew[äa]hren)\b|"
    r"ordner (?:verkn[üu]pfen|durchsuchen)\b|best[äa]tigen\b|"
    r"ejecutar\b|permitir (?:que )?gemini\b|permitir (?:el )?acceso\b|conceder acceso\b|vincular carpeta\b|confirmar\b"
    r")",
    re.IGNORECASE,
)
QUESTION_WIDGET_RE = re.compile(r"\b(?:AXRadioButton|AXCheckBox|AXTextField)\b", re.ASCII)
EXCLUDED_BUTTON_ID_RE = re.compile(
    r"\bid=(?:tab_stop_model_selector|model_selector|model_picker|mic_button|"
    r"remote_browser_button|more_button|sidebar_header_search|sidebar_toggle|"
    r"sidebar\.taskFilterMenu|sidebar\.conversation\.|chat\.scrollToBottomButton|"
    r"chat\.turnNavigationScrubber|newNotebookRow|notebooks/|thumb-up|thumb-down|copy-button)",
    re.IGNORECASE | re.ASCII,
)
EXCLUDED_BUTTON_LABEL_RE = re.compile(
    r"(?:选择模型|選擇模型|切换模型|切換模型|"
    r"select model|choose model|model selector|switch model|change model|"
    r"モデルを選択|モデルを切り替え|モデル選択|"
    r"모델 선택|모델 전환|모델 변경|"
    r"s[eé]lectionner un mod[eè]le|choisir un mod[eè]le|changer de mod[eè]le|"
    r"modell ausw[äa]hlen|modell w[äa]hlen|modell wechseln|"
    r"seleccionar modelo|elegir modelo|cambiar modelo)",
    re.IGNORECASE,
)
NON_CARD_GROUP_RE = re.compile(
    r"(?:id=sidebar\.conversation\.|id=tab_stop_model_selector\b|id=mic_button\b|\bAXTextArea\b|\bAXOutline\b)",
    re.IGNORECASE | re.ASCII,
)
CLOSED_MANDATE_CARD_RE = re.compile(
    r"\b(?:RemyClosedMandateCard|remy_closed_mandate_card|closed_mandate_card)\b",
    re.IGNORECASE | re.ASCII,
)
ENTERPRISE_DENIED_EECC_RE = re.compile(
    r"\b(?:workspaceDeniedByEecc|workspace_denied_by_eecc|denied_by_eecc)\b",
    re.IGNORECASE | re.ASCII,
)

APPROVAL_QUERY = (
    "Esc|⎋|⌘|"
    "在此对话中允许|在此對話中允許|Allow in this conversation|Allow in this chat|允許一次|不允許|拒绝|拒絕|"
    "tab_stop_允许|tab_stop_取消|tab_stop_不允许|tab_stop_拒绝|"
    "tab_stop_Allow|tab_stop_Cancel|tab_stop_Deny|"
    "允许一次|始终允许|Allow once|Always allow|允许|允許|取消|不允许|Allow|Cancel|Deny|"
    "許可|キャンセル|拒否|허용|취소|거부|"
    "Autoriser|Annuler|Refuser|"
    "Zulassen|Erlauben|Abbrechen|Ablehnen|"
    "Permitir|Cancelar|Rechazar"
)
COMBINED_QUERY = (
    f"AXWindow|{APPROVAL_QUERY}|sidebar.conversation.|"
    "需要注意|needs attention|注意が必要|주의 필요|attention requise|"
    "erfordert aufmerksamkeit|requiere atención|requer atenção|"
    "richiede attenzione|требует внимания"
)
LOCAL_QUERY_TERMS = (
    "on your|on this|in this app|Allow Gemini|Allow access|grant access|Grant access|"
    "flagged as potentially unsafe|review actions and information|"
    "在你|在您|在本机上|在本機上|在本地|在此应用上|在此應用|要允许|要允許|允许访问|允許存取|"
    "授予对|授予访问|授予對|授予存取|关联文件夹|關聯資料夾|搜索文件夹|搜尋資料夾|"
    "请审核|請審核|可能敏感的操作|可能不安全|跳过|略過|Skip|"
    "お使いの|このアプリ|アクセスを許可|アクセス権|スキップ|"
    "기기에서|컴퓨터에서|이 앱에서|액세스|건너뛰기|"
    "sur votre|cet appareil|dans cette application|accès|Ignorer|"
    "auf Ihrem|auf diesem|in dieser App|Zugriff|Überspringen|"
    "en tu|en su|en esta aplicación|acceso|Omitir"
)
LOCAL_CARD_QUERY = f"{COMBINED_QUERY}|{LOCAL_QUERY_TERMS}"
ALL_BUTTONS_QUERY = "AXWindow|AXButton|AXRadioButton|AXCheckBox|AXTextField|sidebar.conversation."
ALL_BUTTONS_CHAT_QUERY = "AXWindow|AXButton|AXRadioButton|AXCheckBox|AXTextField"

_MODEL_SELECTOR_LINE_RE = re.compile(r"\btab_stop_model_selector\b", re.IGNORECASE)
_CUSTOM_ACTIONS_RE = re.compile(r"\bcustom_actions=\[([^\]]+)\]", re.IGNORECASE)
_PARENS_LABEL_RE = re.compile(r'\bAXButton\s+(?:"([^"]+)"|\(([^)]+)\))')

__all__ = [
    "ALL_BUTTONS_CHAT_QUERY",
    "ALL_BUTTONS_QUERY",
    "APPROVAL_QUERY",
    "AX_BUTTON_LINE_RE",
    "AX_DELETE_GROUP_RE",
    "AX_DISABLED_RE",
    "AX_GROUP_HEADER_RE",
    "AX_PRESS_ACTION_RE",
    "AX_SHORTCUT_SUFFIX_RE",
    "AX_SIDEBAR_CONV_RE",
    "AX_WINDOW_TITLE_RE",
    "CLOSED_MANDATE_CARD_RE",
    "COMBINED_QUERY",
    "DESTRUCTIVE_ACTION_RE",
    "DESTRUCTIVE_CARD_CONTEXT_RE",
    "ENTERPRISE_DENIED_EECC_RE",
    "EXCLUDED_BUTTON_ID_RE",
    "EXCLUDED_BUTTON_LABEL_RE",
    "LOCAL_CARD_QUERY",
    "LOCAL_GROUP_HEADER_RE",
    "LOCAL_MACHINE_CARD_RE",
    "LOCAL_QUERY_TERMS",
    "NEEDS_ATTENTION_RE",
    "NON_CARD_GROUP_RE",
    "QUESTION_WIDGET_RE",
    "_CONFIRM_SHORTCUT_RE",
    "_CUSTOM_ACTIONS_RE",
    "_ESCAPE_SHORTCUT_RE",
    "_MODEL_SELECTOR_LINE_RE",
    "_PARENS_LABEL_RE",
    "_TRAILING_SHORTCUT_HINT_RE",
    "_ZERO_WIDTH_CONTROL_RE",
]

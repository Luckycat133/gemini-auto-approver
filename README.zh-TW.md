# gemini-auto-approver

[English](README.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md)

> [!NOTE]
> **非官方純本地 macOS 工具：** 與 Google 無關，透過 macOS 輔助功能（`AXUIElement`）在本機自動處理 `Gemini.app` 本地確認卡片，100% 本地運行、零遙測；請在了解風險並遵守相關服務條款的前提下按需使用。

零第三方執行階段相依性的 `Gemini.app` 本地確認卡片自動核准器。預設僅使用 Python 標準函式庫 `ctypes` 呼叫 macOS `CoreFoundation` 與 `ApplicationServices` 框架，無需額外二進位檔、無需 PyObjC。

## 核心特性

- **原生 macOS `AXUIElement` 後端（預設）**：走訪 `Gemini.app` 視窗並在背景觸發 `AXPress`，不搶占前景焦點。
- **選用 `cua-driver` 後端**：傳入 `--backend cua-driver` 可將輔助功能查詢與點擊委派給已安裝的 `cua-driver` CLI（僅限 `Gemini.app` / `com.google.GeminiMacOS`）。
- **安全優先匹配規則**：
  - 必須同時存在配對的拒絕/取消按鈕與允許按鈕（預設優先順序：`Allow once` > `Allow` > `Always allow`）。
  - 支援透過 `GEMINI_TASK_PREFER_CONVERSATION_ALLOW=true` 或 `--prefer-conversation-allow`（`--no-prefer-conversation-allow` 可覆寫環境變數）啟用對話級授權。
  - 預設拒絕包含破壞性刪除群組（`刪除` / `delete`）的卡片。
  - 針對排程或未解析的 Mac 工作卡片（`--chat-id` 或 `--require-local-context`），強制要求同一 `AXGroup` 中具備本機執行語境。
  - 拒絕截斷的 AX 快照；`Gemini.app` 位於前景時略過側邊欄切換；點擊後重新讀取 AX 樹核驗卡片已消失。
- **CLI 與 Python API**：支援單次掃描（`once`）、持續監聽（`watch`）、演練預覽（`--dry-run`）、JSON 輸出（`--json`）與環境診斷（`doctor`）。

## 系統需求

- 即時輔助功能操作需要 macOS（離線單元測試可在任意系統執行）
- Python 3.11+
- 在 **系統設定 -> 隱私權與安全性 -> 輔助功能** 中為所選後端授予權限

## 安裝

```bash
uv venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

## CLI 用法

```bash
gemini-auto-approve doctor
gemini-auto-approve once --dry-run --json
gemini-auto-approve once --prefer-conversation-allow --dry-run
gemini-auto-approve once --chat-id c_scheduled --restore-tab
gemini-auto-approve watch --interval 3.0 --restore-tab
```

## 開發與測試

```bash
.venv/bin/python -m ruff check src tests
.venv/bin/python -m pytest -q
```

## 授權條款

AGPL-3.0-only，詳見 [LICENSE](LICENSE)。

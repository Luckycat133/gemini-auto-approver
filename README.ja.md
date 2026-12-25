# gemini-auto-approver

[English](README.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md)

> [!NOTE]
> **非公式ローカル専用 macOS ツール：** Google とは無関係です。macOS アクセシビリティ（`AXUIElement`）を使い、`Gemini.app` のローカル確認カードをバックグラウンドで自動承認します。テレメトリは一切ありません。

外部ランタイム依存ゼロの `Gemini.app` 向け自動承認ツールです。既定では Python 標準ライブラリの `ctypes` のみで `CoreFoundation` と `ApplicationServices` を呼び出します。

## 主な機能

- **ネイティブ macOS `AXUIElement` バックエンド（既定）**：フォーカスを奪わずに `AXPress` を送信。
- **オプションの `cua-driver` バックエンド**：`--backend cua-driver` で `Gemini.app` / `com.google.GeminiMacOS` 向けに委譲可能。
- **安全性重視のマッチング**：拒否/キャンセルボタンとのペアを必須とし、破壊的削除グループや不完全な AX スナップショットを拒否。`--chat-id` または `--require-local-context` ではローカル実行コンテキストを要求。
- **CLI / Python API**：`doctor`、`once`、`watch`、`--dry-run`、`--json` に対応。

## 必要要件

- macOS（オフライン単体テストは他 OS でも実行可能）、Python 3.11+、システム設定のアクセシビリティ許可。

## インストールと使い方

```bash
uv venv
uv pip install --python .venv/bin/python -e ".[dev]"
gemini-auto-approve doctor
gemini-auto-approve once --dry-run --json
gemini-auto-approve watch --interval 3.0 --restore-tab
```

## 開発とテスト

```bash
.venv/bin/ruff check src tests
.venv/bin/python -m pytest -q
```

## ライセンス

AGPL-3.0-only（[LICENSE](LICENSE) 参照）。

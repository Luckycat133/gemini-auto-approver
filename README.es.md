# gemini-auto-approver

[English](README.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md)

> [!NOTE]
> **Utilidad local no oficial para macOS:** Sin afiliación con Google. Automatiza las tarjetas de confirmación locales de `Gemini.app` mediante Accesibilidad de macOS (`AXUIElement`), 100% en local y sin telemetría.

Autoaprobador sin dependencias externas en tiempo de ejecución para tarjetas de confirmación de `Gemini.app`. Usa solo `ctypes` de la biblioteca estándar de Python sobre `CoreFoundation` y `ApplicationServices`.

## Características principales

- **Backend nativo `AXUIElement` (predeterminado)**: Envía `AXPress` en segundo plano sin robar el foco.
- **Backend opcional `cua-driver`**: Use `--backend cua-driver` para delegar en `cua-driver` (`Gemini.app` / `com.google.GeminiMacOS`).
- **Coincidencia segura**: Exige un botón paired de Denegar/Cancelar, rechaza grupos destructivos o instantáneas AX truncadas y exige contexto local con `--chat-id` o `--require-local-context`.
- **CLI y API de Python**: Admite `doctor`, `once`, `watch`, `--dry-run` y `--json`.

## Requisitos y uso

- macOS (las pruebas unitarias sin conexión funcionan en cualquier SO), Python 3.11+ y permiso de Accesibilidad.

```bash
uv venv
uv pip install --python .venv/bin/python -e ".[dev]"
gemini-auto-approve doctor
gemini-auto-approve once --dry-run --json
gemini-auto-approve watch --interval 3.0 --restore-tab
```

## Desarrollo y pruebas

```bash
.venv/bin/python -m ruff check src tests
.venv/bin/python -m pytest -q
```

## Licencia

AGPL-3.0-only. Consulte [LICENSE](LICENSE).

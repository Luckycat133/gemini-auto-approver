# gemini-auto-approver

[English](README.md) | [简体中文](README.zh-CN.md) | [繁體中文](README.zh-TW.md) | [日本語](README.ja.md) | [한국어](README.ko.md) | [Español](README.es.md)

> [!NOTE]
> **비공식 로컬 전용 macOS 도구:** Google과 무관하며, macOS 접근성(`AXUIElement`)을 통해 `Gemini.app` 로컬 확인 카드를 자동으로 승인합니다. 원격 측정(telemetry)은 없습니다.

외부 런타임 의존성이 없는 `Gemini.app` 자동 승인기입니다. 기본적으로 Python 표준 라이브러리 `ctypes`만 사용해 `CoreFoundation` 및 `ApplicationServices`를 호출합니다.

## 주요 기능

- **네이티브 macOS `AXUIElement` 백엔드(기본값)**: 포커스를 빼앗지 않고 백그라운드 `AXPress` 수행.
- **선택적 `cua-driver` 백엔드**: `--backend cua-driver`로 `Gemini.app` / `com.google.GeminiMacOS` 대상 위임 지원.
- **안전 우선 매칭**: 거부/취소 버튼 쌍을 요구하고, 파괴적 삭제 그룹이나 잘린 AX 스냅샷을 거부하며, `--chat-id` 또는 `--require-local-context`에서 로컬 컨텍스트를 검증.
- **CLI 및 Python API**: `doctor`, `once`, `watch`, `--dry-run`, `--json` 지원.

## 요구 사항

- macOS(오프라인 단위 테스트는 다른 OS에서도 가능), Python 3.11+, 시스템 설정의 손쉬운 사용(접근성) 권한.

## 설치 및 사용법

```bash
uv venv
uv pip install --python .venv/bin/python -e ".[dev]"
gemini-auto-approve doctor
gemini-auto-approve once --dry-run --json
gemini-auto-approve watch --interval 3.0 --restore-tab
```

## 개발 및 테스트

```bash
.venv/bin/python -m ruff check src tests
.venv/bin/python -m pytest -q
```

## 라이선스

AGPL-3.0-only. [LICENSE](LICENSE)를 참고하세요.

"""CI secret and private-path hygiene tests (O_NOFOLLOW, bounded reads, placeholder allowlist)."""

from __future__ import annotations

import errno
import os
import re
import stat
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = (REPO_ROOT / "src", REPO_ROOT / "tests")
MAX_SCAN_BYTES = 1_048_576
SKIP_DIR_NAMES = frozenset({"__pycache__", ".git", ".venv", ".mypy_cache", ".pytest_cache", ".ruff_cache"})

PLACEHOLDER_USERS = frozenset(
    {
        "alice",
        "bob",
        "demo",
        "example",
        "placeholder",
        "runner",
        "test",
        "testuser",
        "user",
        "username",
        "yourname",
        "youruser",
    }
)

PRIVATE_HOME_PATH_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])/(?:Users|home)/([A-Za-z0-9._-]+)/|"
    r"(?<![A-Za-z0-9_])[A-Za-z]:\\Users\\([A-Za-z0-9._-]+)\\)"
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("openai_or_anthropic_key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{24,}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{12,}\b")),
    ("google_psid_cookie", re.compile(r"__Secure-1PSID(?:TS|CC)?\s*=\s*[A-Za-z0-9._-]{16,}")),
    ("google_snlm0e_token", re.compile(r"""SNlM0e["']?\s*[:=]\s*["']?[A-Za-z0-9_-]{20,}""")),
    ("bearer_token", re.compile(r"Authorization\s*:\s*Bearer\s+[A-Za-z0-9._-]{20,}", re.IGNORECASE)),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
)

PLACEHOLDER_TOKEN_MARKERS = ("example", "dummy", "fake", "placeholder", "redacted", "test", "xxxx")


def read_regular_text_bounded(path: Path, *, max_bytes: int = MAX_SCAN_BYTES) -> str | None:
    """Safely read up to max_bytes from a regular non-symlink file using O_NOFOLLOW."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOENT, errno.EACCES, errno.EISDIR}:
            return None
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        remaining = max_bytes
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    if b"\x00" in raw:
        return None
    return raw.decode("utf-8", errors="replace")


def scan_text_for_hygiene_violations(text: str, rel_path: str) -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in PRIVATE_HOME_PATH_RE.finditer(line):
            user = (match.group(1) or match.group(2) or "").casefold()
            if user and user not in PLACEHOLDER_USERS:
                findings.append(f"{rel_path}:{lineno}: private home path for user {user!r}")
        for name, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(line):
                snippet = match.group(0).casefold()
                if any(marker in snippet for marker in PLACEHOLDER_TOKEN_MARKERS):
                    continue
                findings.append(f"{rel_path}:{lineno}: potential secret ({name})")
    return findings


def scan_directory_tree(roots: tuple[Path, ...], *, max_bytes: int = MAX_SCAN_BYTES) -> list[str]:
    findings: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES)
            base = Path(dirpath)
            for fname in sorted(filenames):
                if fname.endswith((".pyc", ".pyo")):
                    continue
                fpath = base / fname
                text = read_regular_text_bounded(fpath, max_bytes=max_bytes)
                if text is None:
                    continue
                try:
                    rel = str(fpath.relative_to(REPO_ROOT))
                except ValueError:
                    rel = str(fpath)
                findings.extend(scan_text_for_hygiene_violations(text, rel))
    return findings


def test_repo_src_and_tests_contain_no_secrets_or_private_home_paths() -> None:
    findings = scan_directory_tree(SCAN_DIRS)
    assert findings == [], "Secret/private-path hygiene violations found:\n" + "\n".join(findings)


def test_hygiene_scanner_detects_synthetic_violations_and_enforces_nofollow_and_bounds(tmp_path: Path) -> None:
    # 1. Synthetic secret + private path detection (constructed dynamically so this test file stays clean)
    leaked = tmp_path / "leaked.py"
    synthetic_path = "/" + "Users" + "/" + "realperson99" + "/workspace/app.py"
    synthetic_key = "AIza" + "AbCdEfGhIjKlMnOpQrStUvWxYz012345678"
    synthetic_cookie = "__Secure-1PSID=" + "g.a000ABCDEFGHIJKLMN123456"
    leaked.write_text(
        f'PATH = "{synthetic_path}"\nKEY = "{synthetic_key}"\nCOOKIE = "{synthetic_cookie}"\n',
        encoding="utf-8",
    )
    findings = scan_directory_tree((tmp_path,))
    assert any("private home path" in f for f in findings)
    assert any("google_api_key" in f for f in findings)
    assert any("google_psid_cookie" in f for f in findings)

    # 2. Placeholder users & placeholder tokens are allowlisted
    safe = tmp_path / "safe.py"
    safe.write_text(
        'SAMPLE = "/Users/example/project"\nFAKE = "AIza' + 'placeholder000000000000000000000000"\n',
        encoding="utf-8",
    )
    assert scan_text_for_hygiene_violations(safe.read_text(encoding="utf-8"), "safe.py") == []

    # 3. Symlinks are skipped safely via O_NOFOLLOW
    sym = tmp_path / "symlink_to_leaked.py"
    sym.symlink_to(leaked)
    assert read_regular_text_bounded(sym) is None

    # 4. Bounded read stops at max_bytes
    big = tmp_path / "big.txt"
    big.write_text("a" * 2048, encoding="utf-8")
    bounded = read_regular_text_bounded(big, max_bytes=128)
    assert bounded is not None and len(bounded) == 128

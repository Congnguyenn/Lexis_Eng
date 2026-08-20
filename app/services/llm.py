"""Text generation through the local `claude` CLI.

Writing exercises need a real language model: no dictionary API can compose a
Vietnamese paragraph around a given word list. The CLI already installed on
this machine runs headless with the user's existing login, so the app needs no
extra API key.
"""
import json
import logging
import re
import shutil
import subprocess

log = logging.getLogger("vocab")

TIMEOUT_SECONDS = 240


class LLMUnavailable(RuntimeError):
    """Raised when no local model backend can be reached."""


def available() -> bool:
    return shutil.which("claude") is not None


def ask_json(prompt: str) -> dict:
    """Run one prompt and parse the JSON object out of the reply."""
    if not available():
        raise LLMUnavailable(
            "Không tìm thấy lệnh `claude`. Phần luyện viết cần Claude CLI đã đăng nhập."
        )

    try:
        # argv form, never a shell string: the prompt embeds database content.
        result = subprocess.run(
            ["claude", "-p", prompt],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise LLMUnavailable("Claude CLI phản hồi quá lâu, hãy thử lại.") from exc

    if result.returncode != 0:
        log.warning("claude CLI exited %s: %s", result.returncode, result.stderr[:400])
        raise LLMUnavailable("Claude CLI báo lỗi — kiểm tra `claude` đã đăng nhập chưa.")

    match = re.search(r"\{.*\}", result.stdout, re.S)
    if not match:
        raise LLMUnavailable("Không đọc được kết quả JSON từ Claude CLI.")

    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise LLMUnavailable("Kết quả trả về không phải JSON hợp lệ.") from exc

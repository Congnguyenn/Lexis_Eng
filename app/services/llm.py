"""Text generation: the local `claude` CLI, or Gemini where there is no CLI.

Writing exercises need a real language model: no dictionary API can compose a
Vietnamese paragraph around a given word list. On the learner's own machine the
installed CLI runs headless with their existing login, so no key is needed.
A hosted copy has no such login; there GEMINI_API_KEY (free tier, Google AI
Studio) stands in. The CLI wins whenever both are present.
"""
import json
import logging
import os
import random
import re
import shutil
import subprocess
import time

import requests

log = logging.getLogger("vocab")

TIMEOUT_SECONDS = 240
RETRY_PAUSES = (1, 2)  # seconds before the 2nd and 3rd attempt

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
# The "-latest" alias follows Google's current Flash model, so a retired
# version never breaks the app. Pin one with VOCAB_GEMINI_MODEL if needed.
GEMINI_MODEL = os.environ.get("VOCAB_GEMINI_MODEL", "gemini-flash-latest")
# Lookups and translations need seconds, not a minute: current Flash models
# think at "medium" by default, Flash-Lite at "minimal" (Google's thinking docs).
# If Google retires this name, the call falls back to GEMINI_MODEL.
GEMINI_FAST_MODEL = os.environ.get("VOCAB_GEMINI_FAST_MODEL", "gemini-3.5-flash-lite")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LLMUnavailable(RuntimeError):
    """Raised when no model backend can be reached."""


def _ask_claude(prompt: str) -> str:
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
    return result.stdout


def _ask_gemini(prompt: str, timeout: int = TIMEOUT_SECONDS, model: str = GEMINI_MODEL) -> str:
    started = time.monotonic()
    # Google's advice for 429 and 5xx: retry with growing, jittered pauses.
    for pause in (*RETRY_PAUSES, None):
        try:
            response = requests.post(
                GEMINI_URL.format(model=model),
                # Key in a header, not the URL, so it never lands in a log line.
                headers={"x-goog-api-key": GEMINI_KEY},
                # No JSON mode: ask_json extracts the object from plain text, as for claude.
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=timeout,
            )
        except requests.Timeout as exc:
            log.warning("Gemini %s gave no answer within %ss", model, timeout)
            raise LLMUnavailable("Gemini trả lời quá chậm, hãy thử lại.") from exc
        except requests.RequestException as exc:
            raise LLMUnavailable("Không kết nối được Gemini, hãy thử lại.") from exc
        if pause is None or not (response.status_code == 429 or response.status_code >= 500):
            break
        log.info("Gemini returned %s, retrying in about %ss", response.status_code, pause)
        time.sleep(pause + random.uniform(0, 0.5))

    log.info("Gemini %s answered %s in %.1fs", model, response.status_code, time.monotonic() - started)
    if response.status_code == 404 and model != GEMINI_MODEL:
        log.warning("Gemini model %s not found; using %s", model, GEMINI_MODEL)
        return _ask_gemini(prompt, timeout, GEMINI_MODEL)
    if response.status_code == 429:
        raise LLMUnavailable("Đã hết lượt Gemini miễn phí hôm nay — thử lại sau.")
    if not response.ok:
        log.warning("Gemini returned %s: %s", response.status_code, response.text[:400])
        raise LLMUnavailable(f"Gemini báo lỗi ({response.status_code}).")

    try:
        parts = response.json()["candidates"][0]["content"]["parts"]
        return "".join(part.get("text", "") for part in parts)
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMUnavailable("Gemini không trả về nội dung.") from exc


def ask_json(prompt: str) -> dict:
    """Run one prompt and parse the JSON object out of the reply."""
    if shutil.which("claude"):
        reply = _ask_claude(prompt)
    elif GEMINI_KEY:
        reply = _ask_gemini(prompt)
    else:
        raise LLMUnavailable(
            "Không tìm thấy lệnh `claude` hay GEMINI_API_KEY. Phần luyện viết cần một trong hai."
        )
    return _parse(reply)


_fast_down_until = 0.0  # after a failure, quick calls skip Gemini for a while


def gemini_json(prompt: str, timeout: int = 20) -> dict:
    """Gemini's fast model only, for quick calls: the CLI takes a minute or more.

    One failure pauses quick calls for 60 s, so a Gemini outage costs one wait,
    not one wait per definition, example and synonym of every word looked up.
    """
    global _fast_down_until
    if not GEMINI_KEY:
        raise LLMUnavailable("Chưa có GEMINI_API_KEY.")
    if time.monotonic() < _fast_down_until:
        raise LLMUnavailable("Gemini vừa lỗi, tạm bỏ qua trong một phút.")
    try:
        reply = _ask_gemini(prompt, timeout, GEMINI_FAST_MODEL)
    except LLMUnavailable:  # an outage; a malformed reply below is not one
        _fast_down_until = time.monotonic() + 60
        raise
    return _parse(reply)


def _parse(reply: str) -> dict:
    match = re.search(r"\{.*\}", reply, re.S)
    if not match:
        raise LLMUnavailable("Không đọc được kết quả JSON từ mô hình.")

    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise LLMUnavailable("Kết quả trả về không phải JSON hợp lệ.") from exc

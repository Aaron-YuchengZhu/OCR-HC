"""Minimal stdlib-only GLM (智谱 bigmodel) VLM client for OCR-HC.

Shared by Phase 1 (``vlm_eval.py``) and Phase 2 (``feedback_engine.vlm``).
Only reads the key from ``ZP_KEY`` or ``<project_root>/.env``; never hardcodes it.
Serial calls only, with exponential backoff on 429 / code 1302 / code 1305.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ENDPOINT = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
DEFAULT_MODEL = "glm-4.1v-thinking-flash"
MODEL_CHOICES = ("glm-4.1v-thinking-flash", "glm-4v-flash", "glm-4.6v-flash")
RETRY_DELAYS = (2, 4, 8, 16)
RETRYABLE_HTTP = {429, 500, 502, 503, 504}
RETRYABLE_CODES = {1302, 1305}


class VlmCallError(RuntimeError):
    """Raised when a VLM request fails after all retries (or fails permanently)."""

    def __init__(self, message: str, detail: dict | None = None):
        super().__init__(message)
        self.detail = detail or {}


def load_dotenv(project_root: Path) -> None:
    """Load simple KEY=VALUE lines from ``<root>/.env`` without overriding env vars."""
    env_path = Path(project_root) / ".env"
    if not env_path.is_file():
        return
    try:
        text = env_path.read_text(encoding="utf-8-sig")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def get_api_key(project_root: Path) -> str:
    """Return ZP_KEY from environment or ``<root>/.env``; raise if absent."""
    load_dotenv(project_root)
    key = (os.environ.get("ZP_KEY") or "").strip()
    if not key:
        raise VlmCallError(
            "缺少 ZP_KEY：请设置环境变量 ZP_KEY，或在项目根 .env 写入 ZP_KEY=...（.env 已 gitignore）",
            {"env": "ZP_KEY", "env_file": str(Path(project_root) / ".env")},
        )
    return key


def encode_image_bytes(data: bytes, mime: str = "image/jpeg") -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _clean_content(content) -> str:
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text", "")))
            else:
                parts.append(str(item))
        content = "".join(parts)
    text = str(content or "")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    m = re.search(r"<answer>(.*?)</answer>", text, flags=re.S | re.I)
    if m:
        text = m.group(1).strip()
    return text


def _retryable_payload(payload: str) -> bool:
    try:
        obj = json.loads(payload)
    except ValueError:
        return False
    if not isinstance(obj, dict):
        return False
    err = obj.get("error") if isinstance(obj.get("error"), dict) else obj
    code = err.get("code")
    try:
        code = int(code)
    except (TypeError, ValueError):
        pass
    return code in RETRYABLE_CODES


def chat(
    model: str,
    messages: list[dict],
    api_key: str,
    *,
    endpoint: str = DEFAULT_ENDPOINT,
    timeout: float = 180.0,
    max_retries: int = len(RETRY_DELAYS),
    thinking_disabled: bool = True,
    temperature: float = 0.01,
    max_tokens: int = 1024,
    sleep_fn=time.sleep,
) -> dict:
    """POST one chat completion request; retry rate-limit errors with backoff.

    Returns ``{"content": cleaned, "raw_content": str, "elapsed_seconds": float,
    "attempts": int, "usage": dict, "model": str}``.
    """
    body: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if thinking_disabled and "thinking" in model:
        body["thinking"] = {"type": "disabled"}
    payload_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Authorization": "Bearer " + api_key,
        "Content-Type": "application/json",
    }
    started = time.time()
    last_error = ""
    last_detail: dict = {}
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        req = urllib.request.Request(endpoint, data=payload_bytes, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise VlmCallError(f"VLM 返回非 JSON 对象：{raw[:200]}", {"model": model})
            if "choices" not in data:
                err_text = raw[:500]
                if _retryable_payload(raw) and attempt < max_retries:
                    last_error = err_text
                    last_detail = {"code": "RETRYABLE_BODY", "attempt": attempts}
                    sleep_fn(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
                    continue
                raise VlmCallError(f"VLM 响应缺少 choices：{err_text}", {"model": model, "body": err_text})
            choices = data.get("choices") or []
            message = (choices[0] or {}).get("message") or {} if choices else {}
            raw_content = message.get("content") or ""
            content = _clean_content(raw_content)
            return {
                "content": content,
                "raw_content": raw_content,
                "elapsed_seconds": round(time.time() - started, 3),
                "attempts": attempts,
                "usage": data.get("usage") or {},
                "model": data.get("model") or model,
                "request_id": data.get("request_id"),
            }
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                err_body = ""
            retryable = exc.code in RETRYABLE_HTTP or _retryable_payload(err_body)
            last_error = f"HTTP {exc.code}: {err_body[:300]}"
            last_detail = {"code": "HTTP_ERROR", "status": exc.code, "body": err_body[:1000], "attempt": attempts}
            if retryable and attempt < max_retries:
                sleep_fn(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
                continue
            raise VlmCallError(f"VLM 请求失败（已尝试 {attempts} 次）：{last_error}", last_detail) from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            last_detail = {"code": "NETWORK_ERROR", "error": str(exc), "attempt": attempts}
            if attempt < max_retries:
                sleep_fn(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
                continue
            raise VlmCallError(f"VLM 请求网络失败（已尝试 {attempts} 次）：{last_error}", last_detail) from exc
        except VlmCallError:
            raise
        except ValueError as exc:
            last_error = f"响应解析失败：{exc}"
            last_detail = {"code": "BAD_JSON", "attempt": attempts}
            if attempt < max_retries:
                sleep_fn(RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)])
                continue
            raise VlmCallError(f"VLM 响应解析失败（已尝试 {attempts} 次）：{exc}", last_detail) from exc
    raise VlmCallError(f"VLM 请求失败：{last_error}", last_detail)


def extract_json_object(text: str) -> dict:
    """Extract the first JSON object from model text (tolerates ``` fences / prose)."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("空响应")
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    decoder = json.JSONDecoder()
    # Try whole text first, then scan for the first brace that decodes as an object.
    # raw_decode stops at the end of the object, so trailing prose or a later brace
    # cannot poison an otherwise valid leading JSON object.
    candidates = [s]
    start = s.find("{")
    while start != -1:
        candidates.append(s[start:])
        start = s.find("{", start + 1)
    for cand in candidates:
        try:
            obj, _end = decoder.raw_decode(cand)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    # tolerate trailing commas before } or ]
    if "{" in s and "}" in s:
        cand = s[s.find("{") : s.rfind("}") + 1]
        fixed = re.sub(r",\s*([}\]])", r"\1", cand)
        try:
            obj = json.loads(fixed)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
    raise ValueError(f"响应中未找到 JSON 对象：{s[:200]}")

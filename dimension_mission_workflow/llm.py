"""OpenAI-compatible JSON client with a validated cache, and a batch runner."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import random
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


RETRYABLE_HTTP_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class LlmError(RuntimeError):
    """A request that retrying the same call will not fix."""


def _extract_json(text):
    text = (text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("model response must be a JSON object")
    return parsed


class QwenClient:
    def __init__(self, settings, cache_dir):
        self.endpoint = str(settings.get("endpoint") or "").strip()
        self.model = str(settings.get("model") or "").strip()
        if not self.endpoint or not self.model:
            raise LlmError("set qwen.endpoint (a chat/completions URL) and qwen.model in the config file")
        self.temperature = float(settings.get("temperature", 0))
        self.max_output_tokens = int(settings.get("max_output_tokens", 4096))
        self.max_input_chars = int(settings.get("max_input_chars", 0))
        self.timeout_seconds = int(settings.get("timeout_seconds", 300))
        self.max_attempts = max(1, int(settings.get("max_attempts", 3)))
        self.use_response_format = bool(settings.get("use_response_format", True))
        self.extra_body = settings.get("extra_body") or {}
        self.headers = {str(k): str(v) for k, v in (settings.get("headers") or {}).items()}
        api_key_env = str(settings.get("api_key_env") or "").strip()
        if api_key_env:
            api_key = os.environ.get(api_key_env)
            if not api_key:
                raise LlmError(f"environment variable {api_key_env!r} is not set")
            self.headers.setdefault("Authorization", f"Bearer {api_key}")
        self.cache_dir = Path(cache_dir)

    def chat_json(self, stage, system_prompt, user_payload, validate=None):
        """Return `validate(response)` for one call.

        A response is cached only after `validate` accepts it. A cached response
        that is unreadable or no longer validates is discarded and requested
        again, so rerunning a stage always retries what failed.
        """
        validate = validate or (lambda response: response)
        user_content = json.dumps(user_payload, ensure_ascii=False, sort_keys=True)
        prompt_chars = len(system_prompt) + len(user_content)
        if self.max_input_chars and prompt_chars > self.max_input_chars:
            raise LlmError(
                f"{stage}: prompt has {prompt_chars} characters, "
                f"above qwen.max_input_chars={self.max_input_chars}"
            )
        cache_path = self._cache_path(stage, system_prompt, user_content)
        cached = self._read_cache(cache_path)
        if cached is not None:
            try:
                return validate(cached)
            except Exception:  # noqa: BLE001 - stale or invalid entry, refetch
                cache_path.unlink(missing_ok=True)
        response = self._request(system_prompt, user_content)
        result = validate(response)
        self._write_cache(cache_path, response)
        return result

    def _cache_path(self, stage, system_prompt, user_content):
        semantic = json.dumps(
            {
                "endpoint": self.endpoint,
                "model": self.model,
                "temperature": self.temperature,
                "max_output_tokens": self.max_output_tokens,
                "use_response_format": self.use_response_format,
                "extra_body": self.extra_body,
                "system": system_prompt,
                "user": user_content,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        digest = hashlib.sha256(semantic.encode("utf-8")).hexdigest()
        return self.cache_dir / stage / f"{digest}.json"

    @staticmethod
    def _read_cache(path):
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            path.unlink(missing_ok=True)
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _write_cache(path, payload):
        """Write atomically so an interrupted run never leaves a half file."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        ) as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        os.replace(handle.name, path)

    def _request(self, system_prompt, user_content):
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_output_tokens,
            **self.extra_body,
        }
        if self.use_response_format:
            body["response_format"] = {"type": "json_object"}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", **self.headers}
        last_error = None
        for attempt in range(1, self.max_attempts + 1):
            request = urllib.request.Request(self.endpoint, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                return _extract_json(payload["choices"][0]["message"]["content"])
            except urllib.error.HTTPError as error:
                if error.code not in RETRYABLE_HTTP_STATUS:
                    detail = error.read(500).decode("utf-8", "replace")
                    raise LlmError(f"HTTP {error.code}: {detail}") from error
                last_error = error
            except (OSError, http.client.HTTPException, LookupError, TypeError, ValueError) as error:
                last_error = error
            if attempt < self.max_attempts:
                time.sleep(min(2 ** (attempt - 1), 8) + random.random())
        raise LlmError(f"request failed after {self.max_attempts} attempts: {last_error}")


def run_batches(batches, run_one, item_id, max_concurrent=6):
    """Run `run_one(batch)` concurrently for every batch.

    `run_one` returns a list of results. A batch whose answer fails validation
    is split in half and retried until single items remain, so one bad item
    cannot sink its neighbours. A request that fails (`LlmError`: endpoint
    down, prompt too large) is not split, because smaller batches would fail
    the same way. Returns `(results, failures)`; each failure is
    `{**item_id(item), "error": ...}`.
    """

    def attempt(batch):
        try:
            return True, run_one(batch), False
        except LlmError as error:
            return False, f"{type(error).__name__}: {error}", False
        except Exception as error:  # noqa: BLE001 - recorded per item
            return False, f"{type(error).__name__}: {error}", True

    results, failures = [], []
    pending = [list(batch) for batch in batches if batch]
    with ThreadPoolExecutor(max_workers=max(1, max_concurrent)) as executor:
        while pending:
            retry = []
            for batch, (ok, value, splittable) in zip(pending, executor.map(attempt, pending)):
                if ok:
                    results.extend(value)
                elif splittable and len(batch) > 1:
                    middle = len(batch) // 2
                    retry.extend([batch[:middle], batch[middle:]])
                else:
                    failures.extend({**item_id(item), "error": value} for item in batch)
            pending = retry
    return results, failures

"""Direct client for the Qwen chat-completions endpoint.

One POST to ``{base_url}/chat/completions`` for each call, with the guide's
JSON schema as ``response_format``. The client checks the response, validates
the JSON with the guide, and asks once more with the validation error when the
JSON is invalid. Transient HTTP errors are retried with backoff.
"""

import asyncio
import json
import random
from typing import Any

import httpx
from pydantic import ValidationError

QWEN_URL = "http://models.dev.internal/qwen/v1"
QWEN_MODEL = "Qwen3.6-35B-A3B"
# Batch priority lane of the Minivet Qwen gateway, as in the catalog builds.
PRIORITY_HEADERS = {"X-Drivetrain-Priority": "optimal"}
RETRY_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})


class LLMError(RuntimeError):
    """The request failed before a usable response arrived (HTTP or transport)."""


class LLMResponseError(ValueError):
    """The response was incomplete, malformed, or failed the guide.
    ``validation_error`` holds the pydantic error of invalid JSON."""

    def __init__(self, kind: str, validation_error: Exception | None = None) -> None:
        super().__init__(f"LLM response failed: {kind}" + (f": {validation_error}" if validation_error else ""))
        self.kind = kind
        self.validation_error = validation_error


def render(data: Any) -> str:
    """Inputs: a request payload. Outputs: the user message text. A dict becomes
    labelled sections; any other value is sent as its string."""
    if isinstance(data, dict):
        return "".join(f"**{key}**\n{value}\n\n" for key, value in data.items())
    return str(data)


class QwenClient:
    """Shared HTTP client. ``max_concurrent`` limits the open requests."""

    def __init__(self, base_url: str = QWEN_URL, model: str = QWEN_MODEL, *, max_concurrent: int = 64,
                 timeout: float = 300, retries: int = 3, backoff: float = 0.5,
                 headers: dict[str, str] | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.retries = retries
        self.backoff = backoff
        self.headers = dict(PRIORITY_HEADERS if headers is None else headers)
        self.limit = asyncio.Semaphore(max_concurrent)
        self.client = httpx.AsyncClient(timeout=timeout, transport=transport, trust_env=False,
                                        limits=httpx.Limits(max_connections=max_concurrent))

    async def close(self) -> None:
        await self.client.aclose()

    async def post(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Inputs: a chat-completions body. Outputs: the response JSON."""
        error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                async with self.limit:
                    response = await self.client.post(self.url, json=payload, headers=self.headers)
                if 200 <= response.status_code < 300:
                    try:
                        return response.json()
                    except ValueError:
                        raise LLMResponseError("malformed_response") from None
                retry = response.status_code in RETRY_STATUS
                error = LLMError(f"LLM request failed: HTTP {response.status_code}")
            except httpx.TimeoutException:
                retry, error = True, LLMError("LLM request failed: timeout")
            except httpx.TransportError as exc:
                retry, error = True, LLMError(f"LLM request failed: transport ({type(exc).__name__})")
            if attempt < self.retries and retry:
                await asyncio.sleep(self.backoff * 2 ** attempt + random.random() * 0.1)
                continue
            raise error
        raise AssertionError("unreachable")

    async def complete(self, instruction: str, guide: Any, data: Any, *, max_tokens: int, repair: int = 1) -> Any:
        """Inputs: system instruction, guide (a pydantic model class), payload, and
        token limit. Outputs: the validated guide instance."""
        messages = [{"role": "system", "content": instruction}, {"role": "user", "content": render(data)}]
        for attempt in range(repair + 1):
            body = await self.post({
                "model": self.model,
                "messages": messages,
                "temperature": 0.0,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": guide.__name__, "schema": guide.model_json_schema()}},
                "chat_template_kwargs": {"enable_thinking": False},
            })
            choices = body.get("choices") if isinstance(body, dict) else None
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict) \
                    or not isinstance(choices[0].get("message"), dict):
                raise LLMResponseError("malformed_response")
            if choices[0].get("finish_reason") != "stop":
                raise LLMResponseError("incomplete")
            raw = choices[0]["message"].get("content")
            if not isinstance(raw, str) or not raw.strip():
                raise LLMResponseError("malformed_response")
            try:
                return guide.model_validate_json(raw)
            except (json.JSONDecodeError, ValidationError) as exc:
                if attempt >= repair:
                    raise LLMResponseError("invalid_output", exc) from None
                messages = messages + [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"That response was invalid: {exc}. Reply with only JSON "
                                                f"matching the required schema."},
                ]
        raise AssertionError("unreachable")

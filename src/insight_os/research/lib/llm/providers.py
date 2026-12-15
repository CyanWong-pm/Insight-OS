"""LLM reasoning client abstractions and 4 concrete provider implementations.

All four providers speak raw `urllib` against their public HTTPS endpoints.
No SDK dependencies; the Insight OS pyproject keeps only `certifi` for SSL.

This module is the framework only — it is NOT called by the default research
flow. The planner and signals code paths have deterministic fallbacks.
When a user sets `LAST30DAYS_REASONING_PROVIDER=openai` (etc.) AND the
matching API key, future code paths can opt in via `resolve_runtime()`.
"""

from __future__ import annotations

import json
import base64
import re
import socket
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

import certifi

# --- Model pins (verified values from vendor/last30days-skill/.../providers.py:7-19) ---
GEMINI_FLASH_LITE = "gemini-3.1-flash-lite"
OPENAI_DEFAULT = "gpt-5.4-nano"
XAI_DEFAULT = "grok-4-1-fast"
# OpenRouter routes Gemini Flash Lite as the -preview slug (vendor line 18 comment).
OPENROUTER_DEFAULT = "google/gemini-3.1-flash-lite-preview"
MINIMAX_DEFAULT = "MiniMax-M3"
# Official DeepSeek API model name, verified 2026-11-13.
DEEPSEEK_DEFAULT = "deepseek-flash"

# --- API endpoint templates ---
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
XAI_URL = "https://api.x.ai/v1/chat/completions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# MiniMax exposes an Anthropic-compatible Messages endpoint.
MINIMAX_URL = "https://api.minimaxi.com/anthropic"

# Map provider names to default model + env-var key.
PROVIDER_REGISTRY: dict[str, dict[str, str]] = {
    "gemini":     {"default_model": GEMINI_FLASH_LITE, "api_key_env": "GOOGLE_API_KEY"},
    "openai":     {"default_model": OPENAI_DEFAULT,    "api_key_env": "OPENAI_API_KEY"},
    "xai":        {"default_model": XAI_DEFAULT,       "api_key_env": "XAI_API_KEY"},
    "openrouter": {"default_model": OPENROUTER_DEFAULT, "api_key_env": "OPENROUTER_API_KEY"},
    "minimax":    {"default_model": MINIMAX_DEFAULT,   "api_key_env": "MINIMAX_API_KEY"},
    "deepseek":   {"default_model": DEEPSEEK_DEFAULT,  "api_key_env": "DEEPSEEK_API_KEY"},
}


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int = 60) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {raw[:300]}") from exc
    except urllib.error.URLError as exc:
        # urllib records followed redirects on the original Request. A lookup
        # failure on a later hop must not trigger a replay of the original POST.
        if isinstance(exc.reason, socket.gaierror) and getattr(request, "redirect_dict", None):
            raise RuntimeError("模型服务已返回重定向，但跳转地址解析失败。请检查模型服务地址。") from exc
        raise
    return json.loads(raw) if raw.strip() else {}


def _extract_json_text(text: str) -> dict[str, Any]:
    """Best-effort JSON extraction from LLM text output.

    Strips ```json ... ``` fences, then tries the whole string, then falls
    back to the first {...} block. Vendor uses the same pattern (providers.py:359-371).
    """
    # Strip ```json ... ``` fences
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    candidate = fence.group(1).strip() if fence else text.strip()
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass
    # First {...} block (greedy across newlines)
    match = re.search(r"\{.*\}", candidate, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    raise ValueError(f"could not extract JSON from LLM response: {text[:200]}")


# ---------------------------------------------------------------------------
# Public Protocol + concrete clients
# ---------------------------------------------------------------------------


class ReasoningClient(Protocol):
    """Shared interface for planner and rerank providers."""

    name: str

    def generate_text(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> str: ...

    def generate_json(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...


def _make_generate_json(generate_text):
    """Bind generate_text to a generate_json that extracts JSON from the text."""

    def generate_json(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        text = generate_text(self, model, prompt, tools=tools, response_mime_type="application/json")
        return _extract_json_text(text)

    return generate_json


class GeminiClient:
    name = "gemini"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def generate_text(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        del tools
        url = GEMINI_URL.format(model=model, api_key=self.api_key)
        payload: dict[str, Any] = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        if response_mime_type:
            payload["generationConfig"] = {"response_mime_type": response_mime_type}
        response = _post_json(url, payload, headers={"Content-Type": "application/json"})
        candidates = response.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Gemini returned no candidates: {response}")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts)
        if not text:
            raise RuntimeError(f"Gemini returned empty text: {response}")
        return text

    generate_json = _make_generate_json(generate_text)


class OpenAIClient:
    name = "openai"
    endpoint = OPENAI_URL

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def _request_options(self) -> dict[str, Any]:
        return {}

    def generate_text(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        del tools
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            **self._request_options(),
        }
        if response_mime_type:
            payload["response_format"] = {"type": "json_object"}
            # JSON-mode endpoints require the word JSON in the messages even
            # when the caller's localized instruction only describes a schema.
            payload["messages"][0]["content"] = prompt + "\n\n请只返回合法 JSON 对象。"
        response = _post_json(
            self.endpoint,
            payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        choices = response.get("choices") or []
        if not choices:
            raise RuntimeError(f"{self.name} returned no choices")
        return (choices[0].get("message") or {}).get("content") or ""

    generate_json = _make_generate_json(generate_text)


class DeepSeekClient(OpenAIClient):
    """Official Chat Completions endpoint; bounded non-thinking JSON writing.

    See https://api-docs.deepseek.com/api/create-chat-completion/ . Thinking
    defaults on at the upstream API, so explicitly disable it for this bounded
    writing adapter rather than consuming an unbounded reasoning budget.
    """

    name = "deepseek"
    endpoint = DEEPSEEK_URL

    def _request_options(self) -> dict[str, Any]:
        return {"thinking": {"type": "disabled"}, "max_tokens": 8192}

    def generate_image_json(self, model: str, prompt: str, image_bytes: bytes) -> dict[str, Any]:
        """Send actual local PNG pixels through the official vision endpoint.

        https://api-docs.deepseek.com/guides/vision/ (verified 2026-11-16).
        Text-only calls remain unchanged; the caller budgets this request.
        """
        if not image_bytes or len(image_bytes) > 8_000_000:
            raise ValueError("Image payload is empty or exceeds the app image limit")
        encoded = base64.b64encode(image_bytes).decode("ascii")
        payload = {"model": model, "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt + "\n\n请只返回合法 JSON 对象。"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded, "detail": "original"}},
        ]}], "temperature": 0, "thinking": {"type": "disabled"}, "max_tokens": 2048,
            "response_format": {"type": "json_object"}}
        response = _post_json(self.endpoint, payload,
                              headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        choices = response.get("choices") or []
        if not choices:
            raise RuntimeError("DeepSeek vision returned no choices")
        value = _extract_json_text((choices[0].get("message") or {}).get("content") or "")
        if not isinstance(value, dict):
            raise ValueError("DeepSeek vision returned a non-object JSON result")
        return value


class XAIClient:
    name = "xai"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def generate_text(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        del tools
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
        }
        if response_mime_type:
            payload["response_format"] = {"type": "json_object"}
        response = _post_json(
            XAI_URL,
            payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        choices = response.get("choices") or []
        if not choices:
            raise RuntimeError(f"xAI returned no choices: {response}")
        return (choices[0].get("message") or {}).get("content") or ""

    generate_json = _make_generate_json(generate_text)


class OpenRouterClient:
    name = "openrouter"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def generate_text(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        del tools
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
        }
        if response_mime_type:
            payload["response_format"] = {"type": "json_object"}
        response = _post_json(
            OPENROUTER_URL,
            payload,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                # OpenRouter requires these for identification
                "HTTP-Referer": "https://github.com/insight-os",
                "X-Title": "Insight OS Research",
            },
        )
        choices = response.get("choices") or []
        if not choices:
            raise RuntimeError(f"OpenRouter returned no choices: {response}")
        return (choices[0].get("message") or {}).get("content") or ""

    generate_json = _make_generate_json(generate_text)


class MiniMaxClient:
    """MiniMax via its Anthropic-compatible Messages endpoint."""

    name = "minimax"

    def __init__(self, api_key: str, base_url: str = MINIMAX_URL) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    def generate_messages(
        self,
        model: str,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 8192,
        temperature: float = 0,
    ) -> dict[str, Any]:
        """Raw Messages call returning the full response (incl. tool_use blocks).

        The RoleRunner tool-loop uses this lower-level surface; the model may
        answer with ``stop_reason == "tool_use"`` and ``tool_use`` blocks.
        """
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools
        return _post_json(
            f"{self.base_url}/v1/messages",
            payload,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )

    def generate_text(
        self,
        model: str,
        prompt: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        del tools
        content: str = prompt
        if response_mime_type == "application/json":
            content = prompt + "\n\n请只输出合法 JSON，不要任何解释或 Markdown 代码块。"
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 8192,
            "temperature": 0,
            "messages": [{"role": "user", "content": content}],
        }
        response = _post_json(
            f"{self.base_url}/v1/messages",
            payload,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        blocks = response.get("content") or []
        text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
        if not text:
            raise RuntimeError(f"MiniMax returned empty text: {response}")
        return text

    generate_json = _make_generate_json(generate_text)


# Concrete factory; lookup by `name` (lowercase).
CLIENT_CLASSES: dict[str, type] = {
    "gemini": GeminiClient,
    "openai": OpenAIClient,
    "xai": XAIClient,
    "openrouter": OpenRouterClient,
    "minimax": MiniMaxClient,
    "deepseek": DeepSeekClient,
}


# ---------------------------------------------------------------------------
# Runtime resolver
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderRuntime:
    """Resolved provider choice and model pin."""

    provider: str           # "gemini" | "openai" | "xai" | "openrouter" | "local"
    model: str              # model pin (e.g. "gpt-5.4-nano")
    reasoning_provider: str # canonical provider name (matches `provider`)


def resolve_runtime(config: dict[str, str] | None = None) -> tuple[ProviderRuntime, ReasoningClient | None]:
    """Resolve the LLM provider from config.

    Resolution order:
    1. ``LAST30DAYS_REASONING_PROVIDER`` (or passed ``provider``) — explicit choice.
    2. Only if unset or auto, scan the known API-key env vars and pick the first one
       that has a non-empty value. This is the common "user just set a key"
       path: the env alone picks the provider.
    3. If still nothing matches, default to ``local`` with no client.

    Returns ``(ProviderRuntime, ReasoningClient | None)``. When the provider
    is "local" or no API key is set, the client is ``None`` — callers MUST
    treat that as "fall back to deterministic" rather than raising.
    """
    config = config or {}
    explicit = (config.get("LAST30DAYS_REASONING_PROVIDER") or config.get("provider") or "").strip().lower()
    if explicit in ("local", "none", "off"):
        return ProviderRuntime(provider="local", model="", reasoning_provider="local"), None
    if explicit in ("", "auto"):
        # Try to infer from API-key env presence.
        for name, entry in PROVIDER_REGISTRY.items():
            if (config.get(entry["api_key_env"]) or "").strip():
                explicit = name
                break
        else:
            return ProviderRuntime(provider="local", model="", reasoning_provider="local"), None

    if explicit not in PROVIDER_REGISTRY:
        # Unknown provider name → behave like local (no client), don't crash.
        return ProviderRuntime(provider=explicit, model="", reasoning_provider=explicit), None

    entry = PROVIDER_REGISTRY[explicit]
    api_key = (config.get(entry["api_key_env"]) or "").strip()
    if not api_key:
        # Provider requested but no key configured — return runtime only,
        # no client. Callers must treat None as "deterministic fallback".
        return ProviderRuntime(
            provider=explicit,
            model=entry["default_model"],
            reasoning_provider=explicit,
        ), None

    # Honor per-role model pins if the user set them.
    model = entry["default_model"]
    if (override := config.get("model")):
        model = override
    elif (override := config.get("LAST30DAYS_PLANNER_MODEL")):
        model = override

    client_cls = CLIENT_CLASSES[explicit]
    if explicit == "minimax":
        base_url = (config.get("MINIMAX_API_BASE") or MINIMAX_URL).rstrip("/")
        client: ReasoningClient = MiniMaxClient(api_key, base_url=base_url)
    else:
        client = client_cls(api_key)  # type: ignore[abstract]
    return (
        ProviderRuntime(
            provider=explicit,
            model=model,
            reasoning_provider=explicit,
        ),
        client,
    )

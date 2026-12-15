"""Tests for the A1 LLM Provider framework port.

The framework is intentionally NOT called by the default research flow.
These tests verify that resolve_runtime() returns (runtime, None) for all
unconfigured scenarios (deterministic fallback path) and that the 4 client
classes can be instantiated with an API key.
"""

import json
from unittest.mock import patch

from insight_os.research.lib.llm.providers import (
    GEMINI_FLASH_LITE,
    MINIMAX_DEFAULT,
    OPENAI_DEFAULT,
    OPENROUTER_DEFAULT,
    PROVIDER_REGISTRY,
    XAI_DEFAULT,
    GeminiClient,
    MiniMaxClient,
    OpenAIClient,
    OpenRouterClient,
    ReasoningClient,
    XAIClient,
    _extract_json_text,
    resolve_runtime,
)


# ---------------------------------------------------------------------------
# Model pin constants (verified against vendor)
# ---------------------------------------------------------------------------


def test_model_pins_match_vendor():
    """vendor/last30days-skill/.../providers.py:7-19 — these are the exact
    model pin strings the vendor uses."""
    assert GEMINI_FLASH_LITE == "gemini-3.1-flash-lite"
    assert OPENAI_DEFAULT == "gpt-5.4-nano"
    assert XAI_DEFAULT == "grok-4-1-fast"
    assert OPENROUTER_DEFAULT == "google/gemini-3.1-flash-lite-preview"


def test_provider_registry_has_expected_providers():
    assert set(PROVIDER_REGISTRY.keys()) == {"gemini", "openai", "xai", "openrouter", "minimax", "deepseek"}


# ---------------------------------------------------------------------------
# resolve_runtime — no key / unknown / explicit / local
# ---------------------------------------------------------------------------


def test_resolve_runtime_local_default_returns_none_client():
    runtime, client = resolve_runtime({})
    assert runtime.provider == "local"
    assert client is None


def test_resolve_runtime_explicit_local_returns_none_client():
    runtime, client = resolve_runtime({"LAST30DAYS_REASONING_PROVIDER": "local"})
    assert client is None
    assert runtime.provider == "local"


def test_explicit_disable_wins_over_saved_keys():
    for field in ("provider", "LAST30DAYS_REASONING_PROVIDER"):
        for disabled in ("local", "OFF", " none "):
            runtime, client = resolve_runtime({field: disabled, "OPENAI_API_KEY": "test-key"})
            assert runtime.provider == "local" and not runtime.model
            assert client is None
    runtime, client = resolve_runtime({"provider": "auto", "OPENAI_API_KEY": "test-key"})
    assert runtime.provider == "openai" and isinstance(client, OpenAIClient)


def test_resolve_runtime_provider_without_key_returns_none_client():
    """Provider requested but no key set → no client, must not raise.
    Callers fall back to deterministic."""
    runtime, client = resolve_runtime({"LAST30DAYS_REASONING_PROVIDER": "openai"})
    assert runtime.provider == "openai"
    assert runtime.model == OPENAI_DEFAULT
    assert client is None


def test_resolve_runtime_unknown_provider_returns_none_client():
    runtime, client = resolve_runtime({"LAST30DAYS_REASONING_PROVIDER": "fake_provider"})
    assert client is None


def test_resolve_runtime_with_key_returns_client():
    runtime, client = resolve_runtime({"OPENAI_API_KEY": "sk-fake"})
    assert runtime.provider == "openai"
    assert runtime.model == OPENAI_DEFAULT
    assert isinstance(client, OpenAIClient)


def test_resolve_runtime_honors_planner_model_pin():
    runtime, client = resolve_runtime(
        {"OPENAI_API_KEY": "sk-fake", "LAST30DAYS_PLANNER_MODEL": "gpt-5.4-pro"}
    )
    assert runtime.model == "gpt-5.4-pro"
    assert isinstance(client, OpenAIClient)


def test_resolve_runtime_honors_passed_provider():
    """If a caller passes provider=... in the dict, it takes precedence."""
    runtime, client = resolve_runtime({"provider": "xai", "XAI_API_KEY": "xai-fake"})
    assert runtime.provider == "xai"
    assert isinstance(client, XAIClient)


def test_resolve_runtime_all_providers():
    for name, env_key in [
        ("gemini", "GOOGLE_API_KEY"),
        ("openai", "OPENAI_API_KEY"),
        ("xai", "XAI_API_KEY"),
        ("openrouter", "OPENROUTER_API_KEY"),
        ("minimax", "MINIMAX_API_KEY"),
        ("deepseek", "DEEPSEEK_API_KEY"),
    ]:
        runtime, client = resolve_runtime({env_key: "fake"})
        assert runtime.provider == name
        assert client is not None
        assert client.name == name


def test_resolve_runtime_minimax_default_model():
    runtime, client = resolve_runtime({"MINIMAX_API_KEY": "sk-fake"})
    assert runtime.provider == "minimax"
    assert runtime.model == MINIMAX_DEFAULT
    assert isinstance(client, MiniMaxClient)


# ---------------------------------------------------------------------------
# 4 concrete client classes
# ---------------------------------------------------------------------------


def test_clients_satisfy_protocol():
    for cls in (GeminiClient, OpenAIClient, XAIClient, OpenRouterClient, MiniMaxClient):
        instance = cls("test-key")
        assert hasattr(instance, "generate_text")
        assert hasattr(instance, "generate_json")
        assert isinstance(instance, object)  # protocol shape satisfied


def test_clients_have_expected_name():
    assert GeminiClient("k").name == "gemini"
    assert OpenAIClient("k").name == "openai"
    assert XAIClient("k").name == "xai"
    assert OpenRouterClient("k").name == "openrouter"
    assert MiniMaxClient("k").name == "minimax"


# ---------------------------------------------------------------------------
# JSON extraction
# ---------------------------------------------------------------------------


def test_extract_json_text_pure_json():
    assert _extract_json_text('{"a": 1, "b": [2, 3]}') == {"a": 1, "b": [2, 3]}


def test_extract_json_text_with_markdown_fence():
    text = "```json\n{\"x\": 42}\n```"
    assert _extract_json_text(text) == {"x": 42}


def test_extract_json_text_with_surrounding_prose():
    text = "Here is the plan: {\"subqueries\": [\"a\", \"b\"]} — done"
    assert _extract_json_text(text) == {"subqueries": ["a", "b"]}


def test_extract_json_text_raises_on_garbage():
    import pytest
    with pytest.raises(ValueError):
        _extract_json_text("nothing parseable here")


# ---------------------------------------------------------------------------
# Mock urllib: verify each client serializes the right HTTP shape
# ---------------------------------------------------------------------------


def _patch_post_json(payload_to_return: dict):
    return patch(
        "insight_os.research.lib.llm.providers._post_json",
        return_value=payload_to_return,
    )


def test_gemini_client_uses_correct_url_and_payload():
    """The Gemini endpoint URL embeds the model and api_key."""
    client = GeminiClient("gem-key")
    fake_response = {
        "candidates": [
            {"content": {"parts": [{"text": "hello from gemini"}]}}
        ]
    }
    with _patch_post_json(fake_response) as mock:
        text = client.generate_text("gemini-3.1-pro", "test prompt")
    assert text == "hello from gemini"
    # Verify URL was built correctly
    call_args = mock.call_args
    url = call_args.args[0]
    assert "gemini-3.1-pro" in url
    assert "gem-key" in url
    assert url.startswith("https://generativelanguage.googleapis.com/")


def test_openai_client_sends_bearer_token():
    client = OpenAIClient("sk-fake")
    fake_response = {"choices": [{"message": {"content": "openai reply"}}]}
    with _patch_post_json(fake_response) as mock:
        text = client.generate_text("gpt-5.4", "prompt")
    assert text == "openai reply"
    headers = mock.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer sk-fake"


def test_xai_client_sends_bearer_token():
    client = XAIClient("xai-fake")
    fake_response = {"choices": [{"message": {"content": "xai reply"}}]}
    with _patch_post_json(fake_response) as mock:
        text = client.generate_text("grok-4-1-fast", "prompt")
    assert text == "xai reply"
    headers = mock.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer xai-fake"
    assert "api.x.ai" in mock.call_args.args[0]


def test_openrouter_client_includes_identification_headers():
    client = OpenRouterClient("or-fake")
    fake_response = {"choices": [{"message": {"content": "or reply"}}]}
    with _patch_post_json(fake_response) as mock:
        text = client.generate_text("google/gemini-3.1-flash-lite-preview", "prompt")
    assert text == "or reply"
    headers = mock.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer or-fake"
    # OpenRouter requires HTTP-Referer and X-Title
    assert "HTTP-Referer" in headers
    assert "X-Title" in headers
    assert "openrouter.ai" in mock.call_args.args[0]


def test_minimax_client_uses_anthropic_endpoint_and_headers():
    client = MiniMaxClient("sk-fake")
    fake_response = {"content": [{"type": "text", "text": "minimax reply"}]}
    with _patch_post_json(fake_response) as mock:
        text = client.generate_text("MiniMax-M3", "prompt")
    assert text == "minimax reply"
    url = mock.call_args.args[0]
    headers = mock.call_args.kwargs["headers"]
    payload = mock.call_args.args[1]
    assert url == "https://api.minimaxi.com/anthropic/v1/messages"
    assert headers["x-api-key"] == "sk-fake"
    assert headers["anthropic-version"] == "2023-06-01"
    assert payload["model"] == "MiniMax-M3"
    assert payload["messages"][0]["role"] == "user"


def test_generate_json_calls_generate_text_and_extracts():
    client = OpenAIClient("sk-fake")
    fake_response = {"choices": [{"message": {"content": '{"answer": 42}'}}]}
    with _patch_post_json(fake_response):
        result = client.generate_json("gpt-5.4", "give me json")
    assert result == {"answer": 42}


def test_generate_json_with_markdown_fence():
    client = GeminiClient("k")
    fake_response = {"candidates": [{"content": {"parts": [{"text": "```json\n{\"k\": 1}\n```"}]}}]}
    with _patch_post_json(fake_response):
        result = client.generate_json("m", "p")
    assert result == {"k": 1}


def test_default_research_does_not_invoke_llm():
    """Default research stays deterministic even when providers are importable."""
    from insight_os.research.lib.pipeline import ResearchPipeline
    from insight_os.research.lib.schema import ResearchQuery
    from insight_os.research.lib.source import ResearchSource
    from insight_os.research.lib.schema import SourceResult

    class Stub(ResearchSource):
        name = "stub"
        def search(self, q):
            return SourceResult(source=self.name, items=[])

    pipeline = ResearchPipeline({"stub": Stub()})
    assert pipeline._llm_client is None
    with patch("insight_os.research.lib.llm.providers._post_json", side_effect=AssertionError("Default research must not call a model")) as post:
        pipeline.run(ResearchQuery(topic="Claude vs GPT", days=7, limit=5, sources=["stub"]))
    post.assert_not_called()

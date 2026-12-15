"""Re-export of resolve_runtime + provider metadata for ergonomic import.

Use:
    from insight_os.research.lib.llm import resolve_runtime
    runtime, client = resolve_runtime({"OPENAI_API_KEY": "sk-..."})
"""

from insight_os.research.lib.llm.providers import (  # noqa: F401
    PROVIDER_REGISTRY,
    DeepSeekClient,
    GeminiClient,
    MiniMaxClient,
    OpenAIClient,
    OpenRouterClient,
    ProviderRuntime,
    ReasoningClient,
    XAIClient,
    resolve_runtime,
)

"""LLM provider framework for planner and rerank.

Ported from vendor/last30days-skill/skills/last30days/scripts/lib/providers.py
(468 lines, verified) and reduced to the core surface:
- `ReasoningClient` Protocol with `generate_text` and `generate_json`
- 4 concrete clients (Gemini / OpenAI / xAI / OpenRouter), all raw urllib
- `resolve_runtime(config)` factory returning (ProviderRuntime, client or None)

Intentionally NOT ported: Codex routing, SSE streaming, and the depth-keyed
model pin resolver (we use a single static pin per provider — depth handling
lives in the planner).
"""

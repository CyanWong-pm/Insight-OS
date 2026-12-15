"""Host capability contracts.

The Product Insight core describes what it needs; Codex, OpenClaw, Hermes, or
another runtime decides how the capability is supplied.  This module contains
no browser, search, scheduler, or message implementation on purpose.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from insight_os.product_insight.models import AssetRef


ARTIFACT_KINDS = {
    "source_screenshot",
    "experience_screenshot",
    "comparison_table",
    "chart",
    "generated_diagram",
    "pptx",
    "docx",
    "pdf",
    "markdown",
    "spreadsheet",
    "social_post",
}


class SearchCapability(Protocol):
    def search(self, query: str, *, limit: int = 10) -> list[dict[str, Any]]:
        ...


class BrowserCapability(Protocol):
    def navigate(self, url: str) -> dict[str, Any]:
        ...

    def snapshot(self) -> dict[str, Any]:
        ...

    def act(self, action: dict[str, Any]) -> dict[str, Any]:
        ...

    def screenshot(self, label: str = "") -> AssetRef:
        ...

    def extract(self, schema: dict[str, Any]) -> Any:
        ...

    def get_session(self) -> dict[str, Any]:
        ...

    def request_human_takeover(self, reason: str) -> dict[str, Any]:
        ...


class ArtifactCapability(Protocol):
    def available(self) -> list[str]:
        ...

    def create(self, spec: dict[str, Any]) -> AssetRef:
        ...

    def revise(self, asset: AssetRef, feedback: str) -> AssetRef:
        ...


class DeliveryCapability(Protocol):
    def deliver(self, channel: str, payload: dict[str, Any]) -> dict[str, Any]:
        ...


class SchedulerCapability(Protocol):
    def schedule(self, expression: str, task: dict[str, Any]) -> dict[str, Any]:
        ...


@dataclass
class CapabilityBinding:
    name: str
    provider: str
    implementation: Any | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.provider not in {"", "none", "disabled"}


class CapabilityRegistry:
    """Small runtime registry used by planners, not a second agent runtime."""

    def __init__(self, bindings: dict[str, CapabilityBinding] | None = None) -> None:
        self._bindings = dict(bindings or {})

    @classmethod
    def from_mapping(cls, value: dict[str, str]) -> "CapabilityRegistry":
        return cls({name: CapabilityBinding(name=name, provider=provider) for name, provider in value.items()})

    def register(
        self,
        name: str,
        implementation: Any | None = None,
        *,
        provider: str = "host",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._bindings[name] = CapabilityBinding(
            name=name,
            provider=provider,
            implementation=implementation,
            metadata=dict(metadata or {}),
        )

    def get(self, name: str) -> Any | None:
        binding = self._bindings.get(name)
        return binding.implementation if binding and binding.available else None

    def provider_for(self, name: str) -> str:
        binding = self._bindings.get(name)
        return binding.provider if binding else "none"

    def available(self, name: str) -> bool:
        binding = self._bindings.get(name)
        return bool(binding and binding.available)

    def names(self) -> set[str]:
        return {name for name, binding in self._bindings.items() if binding.available}

    def artifact_kinds(self) -> set[str]:
        binding = self._bindings.get("artifact")
        configured = set(binding.metadata.get("kinds") or []) if binding else set()
        implementation = binding.implementation if binding else None
        if implementation is not None and hasattr(implementation, "available"):
            try:
                configured.update(implementation.available())
            except Exception:
                pass
        configured.update(name for name in self.names() if name in ARTIFACT_KINDS)
        return configured & ARTIFACT_KINDS

    def to_dict(self) -> dict[str, Any]:
        return {
            name: {
                "provider": binding.provider,
                "available": binding.available,
                "metadata": dict(binding.metadata),
            }
            for name, binding in sorted(self._bindings.items())
        }


DEFAULT_CAPABILITIES = CapabilityRegistry.from_mapping(
    {
        "search": "host",
        "browser": "host",
        "scheduler": "host",
        "delivery": "host",
        "markdown": "local",
    }
)

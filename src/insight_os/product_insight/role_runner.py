"""RoleRunner: execute one role under its contract, with a tool-use loop.

Isolation layers (enforced here):
1. Context  — a fresh role is a single logical call assembled from its persona
   plus ONLY the store layers its contract lists as readable; it never sees
   another role's chat history. An inherit role additionally receives the
   previous role's structured artifact (compact handoff), never raw logs.
2. Data     — readable layers are materialized from the store by this module.
3. Tools    — a role may call exactly the tools in ``Role.tools``; the runner
   executes a ReAct loop against the tool registry and appends results to the
   message history until the model emits a final (non-tool_use) answer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from insight_os.product_insight.roles import ROLE_VERSION, Role
from insight_os.product_insight.store import ProductInsightStore
from insight_os.product_insight.tool_registry import call_tool, tool_schemas

MAX_TOOL_ROUNDS = 8


@dataclass
class RoleRun:
    """One completed role invocation."""

    role: str
    output: dict[str, Any]
    prompt_chars: int = 0
    raw_text: str = ""
    tool_calls: int = 0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "output": self.output,
            "prompt_chars": self.prompt_chars,
            "tool_calls": self.tool_calls,
            "error": self.error,
        }


class RoleRunner:
    def __init__(self, client: Any, model: str, store: ProductInsightStore) -> None:
        self.client = client
        self.model = model
        self.store = store

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(
        self,
        role: Role,
        *,
        case_id: str | None = None,
        handoff: dict[str, Any] | None = None,
        extra_context: str = "",
    ) -> RoleRun:
        payload = self._materialize(role, case_id=case_id, handoff=handoff, extra_context=extra_context)
        prompt = self._prompt(role, payload)
        schemas = tool_schemas(set(role.tools))
        try:
            raw, tool_calls = self._run_tool_loop(prompt, schemas)
            if role.name == "reporter":
                output = {"markdown": _strip_code_fence(raw)}
            else:
                output = _extract_json(raw)
        except Exception as exc:  # noqa: BLE001 - role failures must not kill the loop
            return RoleRun(role=role.name, output={}, prompt_chars=len(prompt), error=str(exc))
        run = RoleRun(
            role=role.name,
            output=output,
            prompt_chars=len(prompt),
            raw_text=raw[:2000],
            tool_calls=tool_calls,
        )
        if case_id:
            self.store.append_trajectory(
                case_id,
                "role.executed",
                {"role": role.name, "template_version": ROLE_VERSION, "output": output,
                 "tool_calls": tool_calls, "error": run.error or None},
            )
        return run

    # ------------------------------------------------------------------
    # Tool-use loop
    # ------------------------------------------------------------------

    def _run_tool_loop(self, system_prompt: str, schemas: list[dict[str, Any]]) -> tuple[str, int]:
        """Run the ReAct loop; return (final_text, tool_call_count)."""
        messages: list[dict[str, Any]] = [{"role": "user", "content": system_prompt}]
        allowed = {schema["name"] for schema in schemas}
        tool_calls = 0
        for _ in range(MAX_TOOL_ROUNDS):
            response = self._messages_call(messages, schemas)
            stop = response.get("stop_reason")
            content = response.get("content") or []
            tool_uses = [b for b in content if b.get("type") == "tool_use"]
            if stop != "tool_use" or not tool_uses:
                return _text_of(content), tool_calls
            # Schemas guide the model but do not enforce permission. Reject the
            # entire turn before even the first action in a mixed batch runs.
            if any(block.get("name") not in allowed for block in tool_uses):
                raise ValueError("当前角色请求了未授权的工具")
            messages.append({"role": "assistant", "content": content})
            tool_results: list[dict[str, Any]] = []
            for block in tool_uses:
                name = block.get("name") or ""
                arguments = block.get("input") or {}
                try:
                    value = call_tool(name, arguments)
                except Exception as exc:  # noqa: BLE001
                    value = {"error": str(exc)}
                tool_calls += 1
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.get("id"),
                        "content": json.dumps(value, ensure_ascii=False, default=str),
                    }
                )
            messages.append({"role": "user", "content": tool_results})
        raise RuntimeError("tool loop exceeded max rounds without a final answer")

    def _messages_call(self, messages: list[dict[str, Any]], schemas: list[dict[str, Any]]) -> dict[str, Any]:
        if hasattr(self.client, "generate_messages"):
            return self.client.generate_messages(self.model, messages, tools=schemas or None)
        # Fallback: single-shot clients (no tool support) — wrap as a plain
        # text call so non-MiniMax providers still work, without tools.
        text = self.client.generate_text(self.model, messages[-1]["content"] if messages else "")
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}

    # ------------------------------------------------------------------
    # Isolation internals
    # ------------------------------------------------------------------

    def _materialize(
        self,
        role: Role,
        *,
        case_id: str | None,
        handoff: dict[str, Any] | None,
        extra_context: str,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if extra_context:
            payload["context"] = extra_context
        if case_id:
            payload.update(self._readable_layers(role, case_id))
        if handoff is not None and role.context_boundary == "inherit":
            payload["upstream"] = handoff
        return payload

    def _readable_layers(self, role: Role, case_id: str) -> dict[str, Any]:
        layers: dict[str, Any] = {}
        if "raw" in role.read:
            layers["raw"] = [
                {
                    "url": item.source.url,
                    "title": item.source.title,
                    "text": (item.observation or item.excerpt)[:600],
                }
                for item in self.store.list_evidence(case_id, kind="fact")
                if item.metadata.get("layer") == "raw"
            ] or None
        if "plan" in role.read:
            plan = self.store.load_plan(case_id)
            layers["plan"] = plan.to_dict() if plan else None
        if "evidence" in role.read:
            layers["evidence"] = [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "url": item.source.url,
                    "title": item.source.title,
                    "captured_at": item.source.captured_at,
                    "text": (item.observation or item.excerpt)[:800],
                    "supports": item.supports,
                    "contradicts": item.contradicts,
                    "reliability": item.reliability,
                    "assets": [
                        {"id": asset.id, "kind": asset.kind} for asset in item.assets if asset.path
                    ],
                }
                for item in self.store.list_evidence(case_id)
            ]
            layers["experiments"] = [
                {
                    "task": exp.task,
                    "expected": exp.expected,
                    "observed": exp.observed,
                    "result": exp.result,
                    "status": exp.status,
                    "steps": exp.steps,
                    "screenshot_count": len(exp.screenshot_refs),
                }
                for exp in self.store.list_experiments(case_id)
            ]
        return {key: value for key, value in layers.items() if value is not None}

    @staticmethod
    def _prompt(role: Role, payload: dict[str, Any]) -> str:
        return (
            f"{role.persona}\n\n"
            f"## 输出要求\n{role.output}\n\n"
            f"## 你能看到的数据（仅此而已）\n"
            f"{json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
            "基于以上数据完成你的角色任务。"
        )


def _text_of(content: list[dict[str, Any]]) -> str:
    return "".join(b.get("text", "") for b in content if b.get("type") == "text")


def _extract_json(text: str) -> dict[str, Any]:
    """Parse JSON from an LLM reply, tolerating fences and prose wrappers."""
    import re

    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    candidate = fence.group(1).strip() if fence else text.strip()
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", candidate, re.S)
        if not match:
            raise
        value = json.loads(match.group(0))
    if not isinstance(value, dict):
        raise ValueError("role output must be a JSON object")
    return value


def _strip_code_fence(text: str) -> str:
    """Unwrap a ```markdown fence if the model wrapped its article."""
    import re

    fence = re.search(r"```(?:markdown|md)?\s*\n(.*?)```", text, re.S | re.I)
    if fence:
        return fence.group(1).strip()
    return text.strip()

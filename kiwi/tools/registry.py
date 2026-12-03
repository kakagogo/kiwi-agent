"""Tool registry — the 'Agentic Tools' box.

A tool is three things: a name+description the model reads, a JSON schema for
its arguments, and a Python function that runs. That's it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    fn: Callable[..., str]  # tools return a string the model observes
    # A long-running tool can opt in to STREAM progress while it works: set
    # wants_notify=True and accept a `_notify(kind, event)` keyword. The loop's
    # observer is passed through, so gateways/traces see inside the tool. The
    # underscore keeps it out of the model-facing schema — the model never
    # supplies it.
    wants_notify: bool = False

    def to_api(self) -> dict[str, Any]:
        """The shape the Messages API expects in its `tools=` parameter."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


class ToolRegistry:
    def __init__(self, gate: Callable[[str, dict], bool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        # The confirmation gate (HANDBOOK.md 确认门): called with (name, args)
        # before every execution; False denies. It lives HERE — the one narrow
        # waist every call passes through, before fn, with the string-return
        # contract already in place — and is INJECTED: the gateway owns HOW
        # humans are asked, the registry never touches a terminal.
        self.gate = gate

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def schemas(self) -> list[dict[str, Any]]:
        return [t.to_api() for t in self._tools.values()]

    def execute(self, name: str, args: dict[str, Any], notify=None) -> str:
        """Run one tool call safely: the model observes errors as text instead
        of crashing the loop (execute_tool_safely pattern). A gate denial is
        just another string result — the model adjusts instead of the loop
        burning iterations."""
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'"
        if self.gate is not None:
            allowed = self.gate(name, args)
            if notify is not None:
                notify("gate", {"tool": name, "decision": "approved" if allowed else "denied"})
            if not allowed:
                return (f"user declined to run '{name}' — do not retry the same call; "
                        "adjust the approach or ask the user.")
        try:
            if tool.wants_notify:
                return tool.fn(**args, _notify=notify or (lambda kind, ev: None))
            return tool.fn(**args)
        except Exception as exc:  # surface, don't crash — the model can retry
            return f"Error running {name}: {exc}"

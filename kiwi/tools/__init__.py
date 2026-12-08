"""The agent's tools. Flagship-task tools (calendar/notes/messages/search),
memory self-management (manage_memory/update_soul/create_skill), and the
workspace five (read/write/edit/list/run — kiwi's hands on files & code).

build_registry is also where the confirmation gate's POLICY half lives: which
tool names are gated (workspace.approval_set) + the approver injected from the
gateway. The registry runs the gate; the gateway answers it. See HANDBOOK.md
确认门 for why this split.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

from kiwi.config import Settings
from kiwi.tools import calendar, memory_admin, messages, notes, search, workspace
from kiwi.tools.registry import ToolRegistry

# 该函数作为装配厂，生成询问策略gated，组合approver，造出gate函数，在该函数中写入外部触发判断条件
def build_registry(conn: sqlite3.Connection, settings: Settings, memory=None,
                   approver: Callable[[str, dict], bool] | None = None) -> ToolRegistry:
    """`approver` — the gateway's half of the confirmation gate: (name, args)
    -> bool, asking the human. None (tests, headless gateways) means gated
    tools are denied — fail-safe, loud the first time it matters."""
    gated = workspace.approval_set(settings)

    def gate(name: str, args: dict) -> bool:
        if name not in gated:
            return True
        return bool(approver(name, args)) if approver else False

    registry = ToolRegistry(gate=gate)

    # The workspace five register ONLY when the jail root is a sane place —
    # a too-broad or home-containing workspace leaves the model without file
    # tools entirely (the startup banner explains why to the human).
    if workspace.workspace_usable(settings.workspace, settings.home)[0]:
        registry.register(workspace.make_read_tool(settings))
        registry.register(workspace.make_list_tool(settings))
        registry.register(workspace.make_write_tool(settings))
        registry.register(workspace.make_edit_tool(settings))
        registry.register(workspace.make_run_tool(settings))

    registry.register(calendar.make_tool(conn, settings.home))
    registry.register(calendar.make_list_tool(conn))
    registry.register(notes.make_tool(conn))
    registry.register(messages.make_tool(settings.home))
    # Web search — pairs with create_event for the multi-tool loop demo
    # ("find the World Cup games left and add them to my calendar").
    registry.register(search.make_tool())

    # Memory self-management — the agent can correct/forget memory, learn rules,
    # and author its own skills (feels like a personal agent, not a black box).
    if memory is not None:
        registry.register(memory_admin.make_manage_memory_tool(memory))
        registry.register(memory_admin.make_update_soul_tool(settings))
        registry.register(memory_admin.make_create_skill_tool(settings, memory))

    return registry

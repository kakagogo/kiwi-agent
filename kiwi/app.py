"""Wiring — builds one Kiwi from its parts. Gateways call `respond()`.

This file is the assembly diagram in code: config → db → tools → memory →
session → loop. If you want to understand the repo in one place, start here.

One full turn, top to bottom:

    build working memory (SOUL + gated memory + skills + history window)
      → run THE loop (kiwi/loop/agent.py)
      → fold tool activity into the chat log
      → consolidate every N exchanges into durable memory
      → mirror memory to MEMORY.md
    everything that happened is both shown (observer) and traced (JSONL).
"""

from __future__ import annotations

import logging
import time

from kiwi.config import Settings, load_settings
from kiwi.db import connect
from kiwi.loop import trim
from kiwi.loop.agent import LoopResult, Observer, run_loop
from kiwi.loop.models import get_client
from kiwi.memory import Memory
from kiwi.ops.tracing import Tracer, compose, metered
from kiwi.runtime.session import Session
from kiwi.tools import build_registry

log = logging.getLogger(__name__)


class Kiwi:
    def __init__(self, settings: Settings | None = None, client=None, conn=None,
                 approver=None):
        # `client` and `conn` are injectable: tests swap in a scripted model.
        # Same seam either way. `approver` is the gateway's confirmation-gate
        # callback (HANDBOOK.md 确认门): (tool_name, args) -> bool, asked
        # before gated tools run. None denies gated tools — fail-safe.
        self.settings = settings or load_settings()
        self.settings.ensure_home()
        self.conn = conn or connect(self.settings.home)
        self.client = client or get_client(self.settings)

        self.memory = Memory(self.conn, self.settings, self.client)
        self.tools = build_registry(self.conn, self.settings, self.memory,
                                    approver=approver)
        self.session = Session(self.settings, memory=self.memory)
        self.tracer = Tracer(self.settings)

    def respond(self, user_message: str, observer: Observer | None = None,
                source: str = "cli", stream: bool = False) -> LoopResult:
        """One full turn: assemble working memory → run the loop → persist.
        `source` tags which gateway the message arrived through (cli / future
        gateways), so the chat log can show its origin. `stream=True` streams
        the reply text token by token to the observer. Everything that happens
        is both shown (observer) and recorded (tracer)."""
        notify = compose(observer, self.tracer.event)
        t0 = time.perf_counter()

        with self.tracer.turn(user_message):
            system = self.session.build_system(user_message, notify=notify)
            # Working memory is a bounded window: only the last N turns (2 rows
            # each) enter the prompt, so context/cost/latency stay flat no matter
            # how long the conversation runs. Older turns live in state.db and
            # come back via the retrieval gate when relevant.
            window = self.settings.history_turns * 2
            messages = self.session.history[-window:] + [{"role": "user", "content": user_message}]

            result = run_loop(
                client=self.client,
                model=self.settings.model,
                system=system,
                messages=messages,
                tools=self.tools,
                max_iterations=self.settings.max_iterations,
                max_tokens=self.settings.max_tokens,
                observer=notify,
                stream=stream,
                # before each later call, any long result the model already
                # read is cut to its opening (kiwi/loop/trim.py)
                trim=trim.shrink_seen,
            )
            # what the turn read from memory before the loop — consolidation
            # must not keep a fact that only repeats it
            result.recalled = self.session.retrieved

            quick_meta = {
                "iterations": result.iterations,
                "limit_reached": result.limit_reached,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
                "tools": [{"tool": c["tool"], "duration_ms": c["duration_ms"]}
                          for c in result.tool_calls],
            }
            row_id = self.session.add_exchange(user_message, result.reply,
                                               tool_calls=result.tool_calls,
                                               source=source, meta=quick_meta)
            if self.memory is not None:
                self.memory.maybe_consolidate(
                    notify=metered(self.client, "consolidation", notify)
                           if notify else None,
                    recalled=self._recalled(result))
                self.memory.export_markdown()   # keep MEMORY.md in sync

            # the per-turn telemetry lands after consolidation counted what it
            # kept, so the stored row shows the turn whole
            if row_id is not None:
                try:
                    self.memory.update_meta(row_id, quick_meta)
                except Exception:
                    log.exception("the turn's meta could not be updated")

        self.tracer.end_turn(result.reply, result.iterations)
        return result

    def _recalled(self, result: LoopResult) -> str:
        """Everything this turn read from memory or saved to it, as text: what
        the retrieval gate found before the loop, what the model's own memory
        reads returned, and what save_note saved."""
        outputs = [c["output"] for c in result.tool_calls
                   if c.get("tool") in ("manage_memory",) and isinstance(c.get("output"), str)]
        saved = [f"{c['args'].get('subject', '')}: {c['args'].get('content', '')}"
                 for c in result.tool_calls
                 if c.get("tool") == "save_note" and isinstance(c.get("args"), dict)]
        return "\n".join(p for p in (result.recalled, *outputs, *saved) if p)

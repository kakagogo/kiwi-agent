"""Trace — one trace per turn (the LLM-Ops box, first step).

JSONL, always on: every turn appends readable lines to
<home>/traces/<date>.jsonl. A trace is just "what happened, in order" — open
the file and read your agent's mind. Zero dependencies.

A second file, usage.jsonl, is the PERMANENT ledger of every model call's
token usage (traces can be reset for a clean demo; this is never wiped).
Tokens are the ground truth; dollar cost is derived from them and can be
joined later, since pricing changes.

What a line holds: a `turn_start` / `turn_end` pair around every event the
turn produced — each `llm` call with its usage, each `tool` call with its
args, output and duration_ms, each `gate` / `consolidation` decision. The
trace keeps tool outputs whole even after trim.shrink_seen cut them out of
the prompt: nothing is lost to the person.

TWO SINKS, TWO POLICIES (HANDBOOK.md ops/redact). This file is the local
audit ledger: RAW, never masked — chat_log is clipped, the prompt is
trimmed, so this file is the only lossless record, and its reader is the
person next to the machine. Everything that LEAVES the machine goes
through ops/otel.py, which redacts (ops/redact.py) before any byte is
encoded; it is wired here only when KIWI_OTEL_ENDPOINT is set.
"""

from __future__ import annotations

import json
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime

from kiwi.config import Settings
from kiwi.ops.otel import OtelExporter


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Tracer:
    """Doubles as a loop Observer: pass `tracer.event` anywhere an observer
    goes and every loop step lands in the trace."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.home / "traces" / f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"
        self.turn_id = ""
        # the external sink: masked export, only when an endpoint is set
        self._otel = (OtelExporter(settings.otel_endpoint,
                                   bearer=settings.otel_bearer,
                                   headers=dict(settings.otel_headers))
                      if settings.otel_endpoint else None)

    def _write(self, record: dict) -> None:
        record["ts"] = _now()
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def _record_usage(self, event: dict) -> None:
        """Append one LLM call's token usage to the PERMANENT ledger.
        Every model call a turn makes lands here, bucketed by the event's
        `caller`: the loop's own ("loop"), its tools-off final call
        ("final"), and the side calls `metered()` reports ("gate",
        "consolidation"). Each row carries the turn id. Rows written before
        2026-12-08 carry the column under its old name `kind` — the file is
        append-only and was not rewritten, so readers fall back:
        row.get("caller") or row.get("kind")."""
        usage = event.get("usage", {})
        record = {"ts": _now(), "provider": self.settings.provider,
                  "model": event.get("model") or self.settings.model or "",
                  "caller": event.get("caller", "loop"), "turn_id": self.turn_id,
                  "in": usage.get("in", 0), "out": usage.get("out", 0)}
        with (self.settings.home / "usage.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    # ---- the Observer: called by the loop for every llm/tool/gate/... event
    def event(self, kind: str, event: dict) -> None:
        if kind == "text":
            return  # streaming token deltas are for the live UI, not the trace
        if kind == "llm":
            self._record_usage(event)
            # stamp WHICH brain answered — a trace without the model is half a trace
            event = {"provider": self.settings.provider,
                     "model": self.settings.model or "", **event}
            event["turn_id"] = self.turn_id
        record = {"type": kind, **event}
        self._write(record)  # local ledger: raw, on purpose (audit contract)
        if self._otel is not None:
            self._otel.span(kind, record)  # external sink: redacted inside

    # ---- one turn = one turn_start marker, events, one turn_end marker
    @contextmanager
    def turn(self, user_message: str):
        self.turn_id = "t_" + secrets.token_hex(8)
        self._write({"type": "turn_start", "turn_id": self.turn_id,
                     "user_message": user_message})
        if self._otel is not None:
            self._otel.start_turn(user_message, self.turn_id)
        try:
            yield self
        finally:
            pass

    def end_turn(self, reply: str, iterations: int) -> None:
        self._write({"type": "turn_end", "turn_id": self.turn_id, "reply": reply,
                     "iterations": iterations})
        if self._otel is not None:
            self._otel.end_turn(reply, iterations)
        self.turn_id = ""


def compose(*observers) -> callable:
    """Fan one loop event out to several observers (gateway display + tracer)."""
    active = [o for o in observers if o]

    def fanout(kind: str, event: dict) -> None:
        for obs in active:
            obs(kind, event)
    return fanout


class _MeteredMessages:
    def __init__(self, client, caller: str, notify) -> None:
        self._client, self._caller, self._notify = client, caller, notify

    def create(self, **kwargs):
        response = self._client.messages.create(**kwargs)
        usage = getattr(response, "usage", None)
        self._notify("llm", {"caller": self._caller, "model": kwargs.get("model", ""),
                             "usage": {"in": getattr(usage, "input_tokens", 0) or 0,
                                       "out": getattr(usage, "output_tokens", 0) or 0}})
        return response


class metered:  # noqa: N801 -- used like a function: metered(client, "gate", notify)
    """A model client whose `messages.create` also reports the call as an
    `llm` event with its `caller` and model.

    The loop reports its own calls. The small-model calls around it (the
    retrieval gate, consolidation) reached no ledger before, while the
    provider still charged for them. A call that raises reports nothing and
    raises as before."""

    def __init__(self, client, caller: str, notify) -> None:
        self.messages = _MeteredMessages(client, caller, notify)

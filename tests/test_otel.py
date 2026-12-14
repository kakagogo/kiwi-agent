# -*- coding: utf-8 -*-
"""Otel export tests - the boundary where events leave the machine.

Pins the export contract end to end through Tracer with an in-memory span
processor injected via OtelExporter's provider seam: every span's attributes
are redacted (no secret anywhere in attributes), the local JSONL ledger
stays raw, and the span tree is root + children under both type-label
conventions.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from opentelemetry.sdk.trace import SpanProcessor, TracerProvider  # noqa: E402

import kiwi.ops.otel as otel_module  # noqa: E402
from kiwi.config import Settings  # noqa: E402
from kiwi.ops.otel import OtelExporter, _span_attributes  # noqa: E402
from kiwi.ops.redact import MASK  # noqa: E402
from kiwi.ops.tracing import Tracer  # noqa: E402

KEY = "sk-ant-api03-Abc123Def456Ghi789Jkl"


class _Memory(SpanProcessor):
    """A SpanProcessor that records every finished span (test seam)."""

    def __init__(self):
        self.spans = []

    def on_start(self, span, parent_context=None):
        pass

    def on_end(self, span):
        self.spans.append(span)

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=None):
        return True


def _provider():
    provider = TracerProvider()
    memory = _Memory()
    provider.add_span_processor(memory)
    return provider, memory


def _tracer(tmp_path, provider, monkeypatch):
    settings = Settings()
    settings.home = tmp_path / "home"
    settings.ensure_home()
    settings.otel_endpoint = "http://test.endpoint/v1/traces"  # enables export
    settings.otel_bearer = "sk-lf-test-key"
    settings.otel_headers = {"langfuse-project-id": "proj_1"}
    original = otel_module.OtelExporter
    monkeypatch.setattr(
        otel_module, "OtelExporter",
        lambda *a, **kw: original(*a, provider=provider, background=False))
    monkeypatch.setattr(sys.modules["kiwi.ops.tracing"], "OtelExporter",
                        otel_module.OtelExporter)
    return Tracer(settings)


def _by_name(spans):
    return {s.name: s for s in spans}


def _attr_map(span):
    return {k: v for k, v in span.attributes.items()}


def _all_text(spans):
    return json.dumps({s.name: dict(s.attributes) for s in spans},
                      ensure_ascii=False, default=str)


def test_span_attributes_mapping():
    llm = _span_attributes("llm", {"model": "m1", "caller": "loop",
                                   "usage": {"in": 10, "out": 5}})
    assert llm["gen_ai.request.model"] == "m1"
    assert llm["gen_ai.usage.input_tokens"] == 10
    assert llm["langfuse.observation.type"] == "generation"
    assert llm["openinference.span.kind"] == "LLM"
    assert "kiwi.usage" not in llm  # mapped, not duplicated
    tool = _span_attributes("tool", {"tool": "read_file", "args": {"a": 1}})
    assert tool["gen_ai.tool.name"] == "read_file"
    assert tool["langfuse.observation.type"] == "tool"
    assert tool["kiwi.args"] == '{"a": 1}'  # non-scalar -> JSON string


def test_full_turn_masks_and_ships(tmp_path, monkeypatch):
    provider, memory = _provider()
    tracer = _tracer(tmp_path, provider, monkeypatch)

    with tracer.turn(f"check why this key fails: {KEY}"):
        tracer.event("tool", {"tool": "read_file", "args": {"path": ".env"},
                              "output": f"KIWI_API_KEY={KEY}", "duration_ms": 12})
        tracer.event("llm", {"caller": "loop", "model": "test-model",
                             "stop_reason": "end_turn", "usage": {"in": 10, "out": 5}})
    tracer.end_turn("the staging key failed", 3)

    names = {s.name for s in memory.spans}
    assert names == {"kiwi.turn", "tool.read_file", "llm"}
    assert KEY not in _all_text(memory.spans)  # nothing unmasked anywhere

    spans = _by_name(memory.spans)
    root = spans["kiwi.turn"]
    assert root.parent is None  # the trace's root

    tool = spans["tool.read_file"]
    tool_attrs = _attr_map(tool)
    assert tool_attrs["gen_ai.tool.name"] == "read_file"
    assert tool_attrs["kiwi.output"] == "KIWI_" + MASK
    assert tool_attrs["openinference.span.kind"] == "TOOL"
    assert tool_attrs["langfuse.observation.type"] == "tool"
    assert tool.parent.span_id == root.get_span_context().span_id  # child of root

    llm = _attr_map(spans["llm"])
    assert llm["gen_ai.request.model"] == "test-model"
    assert llm["gen_ai.usage.input_tokens"] == 10
    assert llm["langfuse.observation.type"] == "generation"

    root_attrs = _attr_map(root)
    assert root_attrs["kiwi.user_message"] == f"check why this key fails: {MASK}"
    assert root_attrs["kiwi.reply"] == "the staging key failed"
    assert root_attrs["kiwi.iterations"] == 3
    assert root_attrs["openinference.span.kind"] == "AGENT"
    assert root_attrs["langfuse.observation.type"] == "agent"

    # the local ledger stays raw - same turn, same bytes, by contract
    lines = list((tracer.settings.home / "traces").glob("*.jsonl"))
    text = "".join(p.read_text(encoding="utf-8") for p in lines)
    assert KEY in text


def test_child_spans_outside_turn_still_export():
    provider, memory = _provider()
    exporter = OtelExporter(endpoint="unused", provider=provider, background=False)
    exporter.span("gate", {"decision": "retrieve", "reason": "user asked"})
    assert [s.name for s in memory.spans] == ["gate.retrieve"]
    span = memory.spans[0]
    assert span.parent is None  # standalone trace


def test_disabled_without_endpoint(tmp_path):
    settings = Settings()
    settings.home = tmp_path / "home"
    settings.ensure_home()
    settings.otel_endpoint = ""
    tracer = Tracer(settings)
    assert tracer._otel is None


def test_missing_sdk_degrades_to_noop(monkeypatch):
    """No SDK installed + endpoint set = export off with a warning, kiwi keeps running."""
    import sys as _sys
    monkeypatch.setitem(_sys.modules, "opentelemetry.sdk.trace", None)
    monkeypatch.setitem(_sys.modules, "opentelemetry.sdk.resources", None)
    monkeypatch.setitem(_sys.modules, "opentelemetry.sdk.trace.export", None)
    monkeypatch.setitem(_sys.modules,
                        "opentelemetry.exporter.otlp.proto.http.trace_exporter", None)
    exporter = OtelExporter(endpoint="http://x/v1/traces", background=False)
    assert exporter._provider is None
    exporter.start_turn("secret sk-ant-api03-Abc123Def456Ghi789Jkl", "t_x")  # no-op
    exporter.span("tool", {"tool": "t", "output": "KEY=sk-ant-api03-Abc123Def456Ghi789Jkl"})
    exporter.end_turn("done", 1)  # all no-ops, nothing raises


def test_attr_value_coercion():
    from kiwi.ops.otel import _attr_value
    assert _attr_value(True) is True
    assert _attr_value(7) == 7
    assert _attr_value("x") == "x"
    assert _attr_value({"a": 1}) == '{"a": 1}'

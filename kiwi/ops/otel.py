"""OTel export — the boundary where events leave the machine.

kiwi's two-sink contract (HANDBOOK.md ops/redact): the local JSONL ledger
is raw, on purpose; everything sent here is masked FIRST. Every record
entering this module goes through redact() before it becomes span
attributes — conversation included. There is no unmasked path through
this file.

Transport: the opentelemetry SDK, as an OPTIONAL extra
(`uv sync --extra otel` / `pip install 'kiwi-agent[otel]'`). The SDK owns
OTLP encoding, batching, retries and the wire format; kiwi owns the
event→span mapping (_span_attributes) and the redact gate. The HTTP
exporter covers langfuse and Phoenix (OTLP/HTTP, no grpcio). If the
packages are missing, the exporter degrades to a no-op with a warning —
the local JSONL ledger works regardless. This replaces a hand-rolled
OTLP/JSON encoder: same interface, protocol compliance outsourced
(HANDBOOK.md, 2026-12-14 second entry).

Config (设计语言 6, generic — any OTLP backend):
    KIWI_OTEL_ENDPOINT  full traces URL; empty = export off
                        (langfuse: https://cloud.langfuse.com/api/public/otel/v1/traces)
                        (phoenix:  http://localhost:4318/v1/traces)
    KIWI_OTEL_BEARER    Authorization: Bearer value (langfuse: sk-lf-...)
    KIWI_OTEL_HEADERS   extra headers "k=v,k=v" (langfuse wants
                        langfuse-project-id=..., x-langfuse-ingestion-version=4)

Data model: one turn = one OTel trace. A root span (AGENT kind) spans
turn_start→turn_end; each llm/tool/gate/consolidation event becomes a
child span (LLM / TOOL / CHAIN) via an explicit parent context — kiwi's
events are after-the-fact reports, so spans carry their data in
attributes and close immediately. GenAI semconv names where they exist,
BOTH backend type labels (openinference.span.kind and
langfuse.observation.type — the latter verified rendering GENERATION /
TOOL / AGENT in langfuse, see the backend_agnostic study project),
everything else as kiwi.<field>, non-scalars JSON-stringified.

Failure semantics: best-effort. The SDK's BatchSpanProcessor handles
export failures; a missing SDK degrades to no-op. The local JSONL ledger
is the ground truth, this is only the view.
"""

from __future__ import annotations

import atexit
import json
import logging

from kiwi.ops.redact import redact

log = logging.getLogger(__name__)

_INSTALL_HINT = ("pip install 'kiwi-agent[otel]'"
                 " (opentelemetry-sdk + opentelemetry-exporter-otlp-proto-http)")

# role of each span, by kiwi event kind: OpenInference convention...
_OPENINF = {"turn": "AGENT", "llm": "LLM", "tool": "TOOL"}  # others → CHAIN
# ...and langfuse's own first-class label (both are sent; backends pick)
_LANGFUSE_TYPE = {"turn": "agent", "llm": "generation", "tool": "tool"}  # others → "span"


def _attr_value(value) -> str | int | float | bool:
    """OTel attributes hold primitives or sequences of primitives; kiwi's
    nested dicts and lists go out as JSON strings."""
    if isinstance(value, (bool, int, float, str)):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _span_attributes(kind: str, clean: dict) -> dict:
    """Attribute dict for one span, built from the ALREADY redacted record.
    GenAI semconv names where they exist, both type-label conventions,
    kiwi.* for the rest; usage is mapped, never duplicated."""
    attrs: dict = {
        "openinference.span.kind": _OPENINF.get(kind, "CHAIN"),
        "langfuse.observation.type": _LANGFUSE_TYPE.get(kind, "span"),
    }
    for k, v in clean.items():
        if k == "usage":
            continue
        attrs[f"kiwi.{k}"] = _attr_value(v)
    if kind == "llm":
        usage = clean.get("usage") or {}
        attrs["gen_ai.operation.name"] = "chat"
        attrs["gen_ai.request.model"] = clean.get("model", "")
        attrs["gen_ai.usage.input_tokens"] = usage.get("in", 0) or 0
        attrs["gen_ai.usage.output_tokens"] = usage.get("out", 0) or 0
        if clean.get("stop_reason"):
            attrs["gen_ai.response.finish_reasons"] = clean["stop_reason"]
    elif kind == "tool":
        attrs["gen_ai.tool.name"] = clean.get("tool", "")
        if clean.get("call_id"):
            attrs["gen_ai.tool.call.id"] = clean["call_id"]
    return attrs


class OtelExporter:
    """Masks records, shapes them into SDK spans, hands them to the SDK's
    pipeline. Constructed by Tracer only when KIWI_OTEL_ENDPOINT is set;
    degrades to a no-op when the optional SDK is not installed."""

    def __init__(self, endpoint: str, bearer: str = "",
                 headers: dict[str, str] | None = None,
                 provider=None, background: bool = True):
        # `provider` is a test seam: inject a TracerProvider wired to an
        # in-memory processor instead of a real OTLP exporter.
        self._provider = provider or self._build_provider(endpoint, bearer, headers or {})
        self._tracer = (self._provider.get_tracer("kiwi.ops.tracing")
                        if self._provider is not None else None)
        self._turn_span = None   # the open root span, if a turn is running
        self._dead = self._provider is None
        if background:
            atexit.register(self.close)

    # ---- the SDK pipeline (built once, lazily) ----------------------------
    @staticmethod
    def _build_provider(endpoint: str, bearer: str, headers: dict[str, str]):
        """TracerProvider → BatchSpanProcessor → OTLP/HTTP exporter. The
        HTTP exporter posts straight to <endpoint>, which must be the full
        /v1/traces URL. A missing SDK is a DEGRADED mode, not an error:
        kiwi keeps running, the JSONL ledger is unaffected."""
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
        except ImportError:
            log.warning("OTEL endpoint set but opentelemetry not installed — "
                        "%s. JSONL tracing still on, export disabled.", _INSTALL_HINT)
            return None
        export_headers = {k: v for k, v in headers.items() if v}
        if bearer:
            export_headers["Authorization"] = f"Bearer {bearer}"
        exporter = OTLPSpanExporter(endpoint=endpoint, headers=export_headers)
        provider = TracerProvider(
            resource=Resource.create({"service.name": "kiwi"}))
        provider.add_span_processor(BatchSpanProcessor(exporter))
        return provider

    # ---- called by Tracer -------------------------------------------------
    def start_turn(self, user_message: str, turn_id: str) -> None:
        """Open the turn's root span. user_message is redacted NOW, so no
        unmasked string ever waits in memory for the export."""
        if self._provider is None:
            return
        self._turn_span = self._tracer.start_span(
            "kiwi.turn", attributes={
                "openinference.span.kind": "AGENT",
                "langfuse.observation.type": "agent",
                "kiwi.turn_id": turn_id,
                "kiwi.user_message": redact(user_message),
            })

    def span(self, kind: str, record: dict) -> None:
        """One event → one child span of the open turn (or a standalone
        trace when outside turn()). Data rides in attributes; the span
        closes immediately — these are after-the-fact reports."""
        if self._provider is None:
            return
        now_attrs = _span_attributes(kind, redact(record))
        parent = None
        if self._turn_span is not None:
            from opentelemetry.trace import NonRecordingSpan, set_span_in_context
            parent = set_span_in_context(
                NonRecordingSpan(self._turn_span.get_span_context()))
        suffix = record.get("tool") or record.get("decision") or ""
        name = f"{kind}.{suffix}".rstrip(".")
        with self._tracer.start_as_current_span(name, context=parent,
                                                attributes=now_attrs):
            pass  # attributes carry everything; nothing happens "inside"

    def end_turn(self, reply: str, iterations: int = 0) -> None:
        """Close the root span. reply is redacted here, at the boundary —
        never stored unmasked on this side."""
        span, self._turn_span = self._turn_span, None
        if span is None:
            return
        span.set_attributes({
            "kiwi.reply": redact(reply),
            "kiwi.iterations": int(iterations),
        })
        span.end()

    def close(self) -> None:
        """Flush and shut the pipeline down. Registered atexit; safe twice."""
        if self._provider is not None:
            try:
                self._provider.force_flush(timeout_millis=2000)
            except Exception as exc:  # shutdown best-effort, always
                log.debug("otel flush on close failed: %s", exc)
            self._provider.shutdown()
            self._provider = None

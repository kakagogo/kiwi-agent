"""Redact tests — the detector, and the two-sink contract it serves.

The contract (HANDBOOK.md ops/redact): local JSONL stays RAW (it is the
full audit ledger); masking happens only at the external export boundary.
These tests pin both halves.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kiwi.config import Settings  # noqa: E402
from kiwi.ops.redact import MASK, redact  # noqa: E402
from kiwi.ops.tracing import Tracer  # noqa: E402

KEY = "sk-ant-api03-Abc123Def456Ghi789Jkl"


# ---- shape masking --------------------------------------------------------

def test_provider_key_shapes():
    for text in (KEY,
                 "sk-proj-" + "a" * 20,
                 "ghp_" + "A" * 20,
                 "github_pat_" + "aB" * 12,
                 "AKIA" + "B2C3D4E5F6G7H8I9",
                 "xoxb-123456-abcdef",
                 "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.Qw3cDEfg_ilmnop"):
        assert redact(text) == MASK, text


def test_bearer_header():
    assert redact("Authorization: Bearer " + "xY9" * 8) == "Authorization: " + MASK


def test_kv_line_rules():
    assert redact(f"KIWI_API_KEY={KEY}") == "KIWI_" + MASK
    assert redact("api_key: abcdef123456") == MASK
    assert redact("token: budget_exceeded") == MASK  # accepted misfire
    assert redact("password = hunter2hunter2") == MASK
    assert redact("tokens_used=4096") == "tokens_used=4096"  # 's' breaks KV
    assert redact("export PATH=/usr/local/bin:/usr/bin") != MASK  # not secret-named


def test_ordinary_prose_untouched():
    text = "用户想把会议改到下周二下午三点，并提醒带充电器。"
    assert redact(text) == text


def test_protocol_ids_untouched():
    """hex ids must not trip any credential shape (HANDBOOK: ids stay
    intact so the trace keeps its linkage)."""
    for value in ("t_0a1b2c3d4e5f6a7b", "toolu_01Ardq9KkQ8XyZ", "msg_01XyZ9KkQ"):
        assert redact(value) == value


# ---- key-name masking ------------------------------------------------------

def test_secret_named_keys_masked_whole():
    for key in ("api_key", "API-Key", "apiKey", "Authorization", "my_token"):
        assert redact({key: "short-but-secret"}) == {key: MASK}


def test_empty_values_kept():
    assert redact({"api_key": "", "token": None}) == {"api_key": "", "token": None}


def test_non_secret_keys_kept():
    event = {"tool": "read_file", "args": {"path": ".env"}, "duration_ms": 12,
             "turn_id": "t_0a1b2c3d4e5f6a7b", "usage": {"in": 10, "out": 5}}
    assert redact(event) == event


# ---- walking & cloning ------------------------------------------------------

def test_walks_nested_structures():
    event = {"args": {"headers": [{"authorization": "Bearer " + "xY9" * 8}],
                      "note": "write to user@example.com"},
             "tags": ("a", "b")}
    out = redact(event)
    # key-name masking wins: a secret-named key masks its WHOLE value,
    # even if a shape rule would only have masked part of it
    assert out["args"]["headers"][0]["authorization"] == MASK
    assert out["args"]["note"] == "write to user@example.com"  # email: out of scope by design
    assert out["tags"] == ["a", "b"]  # tuples become lists, as JSON would


def test_returns_a_copy_never_mutates():
    event = {"args": {"api_key": KEY}, "output": f"KEY={KEY}"}
    frozen = json.dumps(event, sort_keys=True)
    out = redact(event)
    assert out["args"]["api_key"] == MASK
    assert out["output"] == "KEY=" + MASK
    assert json.dumps(event, sort_keys=True) == frozen  # input untouched
    assert MASK == "***"


# ---- the two-sink contract (local ledger raw) ------------------------------

def _tracer(tmp_path, **otel):
    settings = Settings()
    settings.home = tmp_path / "home"
    settings.ensure_home()
    settings.otel_endpoint = otel.get("endpoint", "")
    settings.otel_bearer = otel.get("bearer", "")
    settings.otel_headers = otel.get("headers", {})
    return Tracer(settings)


def test_local_ledger_stays_raw(tmp_path):
    """The audit contract: what lands in traces/<date>.jsonl is the truth,
    unmasked — masking lives only at the export boundary."""
    tracer = _tracer(tmp_path)
    with tracer.turn(f"check why this key fails: {KEY}"):
        tracer.event("tool", {"tool": "read_file", "args": {"path": ".env"},
                              "output": f"KIWI_API_KEY={KEY}", "duration_ms": 1})
    tracer.end_turn("it is the staging key", 2)
    lines = list((tracer.settings.home / "traces").glob("*.jsonl"))
    text = "".join(p.read_text(encoding="utf-8") for p in lines)
    assert KEY in text                              # raw, on purpose
    assert "it is the staging key" in text          # conversation raw too


def test_text_events_never_reach_any_sink(tmp_path):
    tracer = _tracer(tmp_path)
    tracer.event("text", {"delta": "streaming chunk"})
    lines = list((tracer.settings.home / "traces").glob("*.jsonl"))
    assert not lines or all("streaming chunk" not in p.read_text(encoding="utf-8")
                            for p in lines)

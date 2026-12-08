"""Smoke tests — run the whole machine with a scripted model, no API key.

The `client` seam Kiwi exposes (injectable in __init__) is the same seam
waku's evals use: swap in a fake that returns canned content blocks, and the
entire turn — system build, loop, tools, memory, tracing — runs for real.

The fake routes by prompt: the retrieval gate and the consolidation
summarizer are REAL model calls through the same client, so they get canned
answers of their own instead of eating the main script.

Run:  uv run pytest tests/ -q   (or just `uv run python tests/test_smoke.py`)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kiwi.app import Kiwi  # noqa: E402
from kiwi.config import Settings  # noqa: E402
from kiwi.loop.trim import shrink_seen  # noqa: E402
from kiwi.memory.semantic.store import _fts_query  # CJK segmentation  # noqa: E402

GATE_HINT = "retrieval gate for a personal assistant"


class FakeClient:
    """Returns scripted responses, one per loop call. The gate is answered
    separately (skipped retrieval by default), so the main script only holds
    the loop's own calls, in order."""

    def __init__(self, script: list, gate_answer: str = '{"retrieve": false, "query": "", "reason": "not needed"}'):
        self.script = list(script)
        self.gate_answer = gate_answer
        self.calls: list[dict] = []
        self.messages = NS(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        prompt = kwargs["messages"][0]["content"]
        if GATE_HINT in prompt:
            usage = NS(input_tokens=10, output_tokens=5)
            return NS(stop_reason="end_turn", usage=usage,
                      content=[NS(type="text", text=self.gate_answer)])
        if not self.script:
            raise AssertionError("FakeClient ran out of scripted responses; "
                                 f"prompt began: {prompt[:80]!r}")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def text_reply(text):
    return NS(stop_reason="end_turn",
              usage=NS(input_tokens=10, output_tokens=5),
              content=[NS(type="text", text=text)])


def tool_call(name, _input, call_id):
    return NS(stop_reason="tool_use",
              usage=NS(input_tokens=20, output_tokens=10),
              content=[NS(type="tool_use", id=call_id, name=name, input=_input)])


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


def make_kiwi(home, script, **kw):
    os.environ["KIWI_HOME"] = str(home)
    settings = Settings()
    settings.home = home
    client = FakeClient(script, **kw)
    kiwi = Kiwi(settings=settings, client=client)
    return kiwi, client


def test_full_turn_with_tool(home):
    """A turn that saves a note: loop → tool → memory → trace, end to end."""
    kiwi, client = make_kiwi(home, script=[
        tool_call("save_note", {"subject": "Alex", "content": "Alex prefers morning meetings"}, "call1"),
        text_reply("Noted — Alex prefers mornings."),
    ])
    result = kiwi.respond("remember that Alex prefers morning meetings")

    assert result.reply == "Noted — Alex prefers mornings."
    assert result.iterations == 2
    assert [c["tool"] for c in result.tool_calls] == ["save_note"]
    # the fact is durably in state.db and searchable
    hits = kiwi.memory.facts.search("Alex meetings", top_k=4)
    assert any("morning" in h for h in hits)
    # MEMORY.md mirror exists
    assert (home / "MEMORY.md").exists()
    # the chat log holds the exchange with a compact tool note
    rows = kiwi.conn.execute(
        "SELECT role, content FROM chat_log WHERE session_id='default' ORDER BY id").fetchall()
    assert rows[1]["role"] == "assistant"
    assert "[tools used: save_note(" in rows[1]["content"]
    # the trace recorded the turn: start, gate, llm x2, tool, end
    lines = [line for f in (home / "traces").glob("*.jsonl")
             for line in f.read_text(encoding="utf-8").splitlines()]
    kinds = [json.loads(line)["type"] for line in lines]
    assert kinds[0] == "turn_start" and kinds[-1] == "turn_end"
    assert kinds.count("tool") == 1
    # the usage ledger recorded the gate call + both loop calls
    ledger = (home / "usage.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert [json.loads(line)["caller"] for line in ledger] == ["gate", "loop", "loop"]
    # the gate decided skip and the model never saw a memory block
    system = client.calls[1]["system"]
    assert "Relevant memory" not in system


def test_guardrail1_no_tools(home):
    kiwi, _ = make_kiwi(home, script=[text_reply("2+2 is 4.")])
    result = kiwi.respond("what is 2 plus 2")
    assert result.reply == "2+2 is 4."
    assert result.iterations == 1 and result.tool_calls == []


def test_gate_retrieve_injects_memory(home):
    """When the gate says retrieve, found facts join the system prompt."""
    kiwi, client = make_kiwi(home, script=[text_reply("It's Monday, 09:00.")],
                             gate_answer='{"retrieve": true, "query": "alex meeting", "reason": "asks about plans"}')
    kiwi.conn.execute("INSERT INTO facts (subject, content) VALUES ('alex', 'Alex meets kiwi every Monday')")
    kiwi.conn.commit()
    result = kiwi.respond("when am I meeting Alex?")
    assert result.tool_calls == []
    # call[0] was the gate, call[1] is the loop call — and the fact it found
    # reached the model in that call's system prompt
    assert "every Monday" in client.calls[1]["system"]


def test_calendar_roundtrip(home):
    kiwi, _ = make_kiwi(home, script=[
        tool_call("create_event", {"title": "Sync with Alex", "start": "2026-12-01T09:00:00+08:00"}, "c1"),
        text_reply("Booked."),
        tool_call("list_events", {"day": "2026-12-01"}, "c2"),
        text_reply("It's on the calendar at 09:00."),
    ])
    kiwi.respond("book a sync with Alex on Dec 1 2026 9am")
    result = kiwi.respond("what's on my calendar on 2026-12-01?")
    assert result.tool_calls[0]["tool"] == "list_events"
    assert "Sync with Alex" in result.tool_calls[0]["output"]
    row = kiwi.conn.execute("SELECT title, start FROM calendar_events").fetchone()
    assert row["title"] == "Sync with Alex"
    assert row["start"].startswith("2026-12-01T09:00")


def test_end_before_start_rejected(home):
    kiwi, _ = make_kiwi(home, script=[
        tool_call("create_event", {"title": "bad", "start": "2026-12-02T10:00:00+08:00",
                                   "end": "2026-12-02T09:00:00+08:00"}, "c1"),
        text_reply("done"),
    ])
    result = kiwi.respond("create an event")
    assert "Error" in result.tool_calls[0]["output"]


def test_missing_timezone_rejected_with_hint(home):
    kiwi, _ = make_kiwi(home, script=[
        tool_call("create_event", {"title": "no tz", "start": "2026-12-02T10:00:00"}, "c1"),
        text_reply("done"),
    ])
    result = kiwi.respond("create an event")
    out = result.tool_calls[0]["output"]
    assert "timezone" in out  # the model is told exactly what to fix


def test_trim_shrinks_only_seen_results():
    """A result the model has already read (not the newest) is cut; the
    newest results are never touched."""
    big1, big2 = "x" * 6000, "y" * 6000
    messages = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": [NS(type="tool_use", id="1", name="search_web", input={})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": big1}]},
        {"role": "assistant", "content": [NS(type="tool_use", id="2", name="search_web", input={})]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "2", "content": big2}]},
    ]
    shrink_seen(messages)
    first = messages[2]["content"][0]["content"]
    assert first.startswith("x") and "Cut from 6,000 characters" in first
    # the newest result (iteration 2's) stays whole — the model hasn't read it yet
    assert messages[4]["content"][0]["content"] == big2


def test_fts_query():
    # a CJK run is ONE unsegmented token, searched as a prefix so a name
    # inside the run can still hit
    assert _fts_query("阿历克斯喜欢游泳") == "阿历克斯喜欢游泳*"
    # diacritic Latin segments normally (unicode61 folds ü→u in the INDEX);
    # lowercasing stops "and" parsing as the boolean operator
    q = _fts_query("Müller and Alex")
    assert "müller" in q and "*" not in q and " OR " in q
    assert _fts_query("!!!") == ""


def test_consolidation_runs_and_filters(home):
    """After consolidate_every*2 rows, the summarizer distills facts; an
    ops-state fact is dropped deterministically."""
    kiwi, _ = make_kiwi(home, script=[])  # no loop calls needed
    kiwi.settings.consolidate_every = 1
    kiwi.memory.log_chat("hi", "hello there", session_id="t")
    kiwi.memory.log_chat("my name is Wang and my cat is Mochi", "Nice to meet you!", session_id="t")

    kiwi.client.messages = NS(create=lambda **kw: NS(
        stop_reason="end_turn", usage=NS(input_tokens=50, output_tokens=30),
        content=[NS(type="text", text=(
            '{"facts": ['
            '{"subject": "user", "content": "The user is named Wang."},'
            '{"subject": "kiwi", "content": "kiwi hit a 429 rate limit error."}'
            '], "episode": "The user introduced themselves."}'))]))

    kept = kiwi.memory.maybe_consolidate()
    assert len(kept) == 1  # the rate-limit "fact" was dropped by is_ops_state
    facts = kiwi.conn.execute("SELECT subject, content FROM facts").fetchall()
    assert any("Wang" in f["content"] for f in facts)
    assert not any("429" in f["content"] for f in facts)
    # one episode was distilled
    assert kiwi.conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 1
    # the log is marked consolidated
    n = kiwi.conn.execute("SELECT COUNT(*) FROM chat_log WHERE consolidated = 0").fetchone()[0]
    assert n == 0


def test_memory_state_fact_dropped(home):
    """'no address is stored in memory' is the assistant's knowledge state,
    not a fact about the person."""
    from kiwi.memory.consolidation import is_memory_state

    assert is_memory_state({"subject": "user", "content": "No address is stored in memory."})
    assert not is_memory_state({"subject": "user", "content": "Sean keeps passwords in a notes app."})


def test_retrieval_gate_fail_open(home):
    """A broken gate retrieves anyway — a stale memory beats a lost one."""
    from kiwi.memory.retrieval_gate import should_retrieve

    class Broken:
        class messages:  # noqa: N801
            @staticmethod
            def create(**kw):
                raise RuntimeError("boom")

    retrieve, query, reason = should_retrieve(Broken(), "small", "when do I meet Alex?")
    assert retrieve is True and "Alex" in query


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))

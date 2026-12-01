"""Consolidation — distilling chats into durable memory, but only sometimes.

The diamond on the whiteboard: "only consolidate after N new chats". Running
a summarizer after every message is wasteful and noisy; batching N exchanges
gives the summarizer enough context to extract facts worth keeping.

A cheap model reads the unconsolidated chat log and produces:
  - facts   → semantic memory ("Alex prefers morning meetings")
  - episode → episodic memory ("2026-11-30: planned the demo with Alex")

Two deterministic guards run on every proposed fact BEFORE it is written:

  is_ops_state     a fact about the assistant's own operating state (balances,
                   rate limits, tool errors, token counts) is stale within the
                   hour and says nothing about the user — never kept.
  is_memory_state  "no address is stored in memory" describes what memory
                   lacks; the assistant said it, not the person — never kept.

A turn that answered from memory it read passes that memory as `recalled`.
The answer repeats it, so the summarizer would extract it again and memory
would grow a second copy of every finding. A proposed fact whose every name,
number and date already appears in what the turn read is dropped (`restates`).
Something new the user says has a name or a number the memory does not, so it
is kept.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date

from kiwi.memory import tool_note
from kiwi.memory.episodic.store import SqliteEpisodeStore
from kiwi.memory.semantic.store import SqliteFactStore

SUMMARIZER_PROMPT = """\
You distill a personal assistant's recent conversation into long-term memory.

From the exchanges below, extract:
1. durable facts about the user, their people, projects, or preferences —
   only things worth remembering in a month; skip chit-chat and one-offs.
2. one single-sentence episode summarizing what happened in this conversation.

Never extract the assistant's own operating state: balances, credits, rate
limits, tool errors, token counts, or how the assistant or its tools work.
Extract only what the person said. Never extract from the assistant's replies,
and never extract what the assistant's memory holds or lacks, such as "no
address is stored" or "it could not find X".

Write each fact's content as one sentence that names its subject, so it reads
on its own.

Reply with ONLY this JSON:
{{"facts": [{{"subject": "<who/what>", "content": "<one sentence>"}}], "episode": "<one sentence>"}}

Exchanges:
{log}"""

# Added to the prompt when the turn answered from memory it read. The
# deterministic `restates` check below is what guarantees the drop; this only
# saves the summariser proposing what would be dropped.
RECALL_RULE = """
These exchanges answered from memory that is already kept, quoted below. Do NOT
extract a fact it already holds, even reworded. Keep only what is new: what
the user said, decided or asked to note.
Memory read this turn:
{recalled}"""

# How much of the recalled memory goes into the prompt. The `restates` check
# reads all of it.
RECALL_PROMPT_CHARS = 6000

log = logging.getLogger(__name__)


def consolidate_if_due(
    conn,
    client,
    small_model: str,
    every_n: int,
    facts: SqliteFactStore,
    episodes: SqliteEpisodeStore,
    notify=None,
    recalled: str = "",
) -> list[dict]:
    """Run the summarizer when the unconsolidated log holds at least N
    exchanges. Returns the facts it kept ([] = not due, or nothing worth
    keeping). A failed summarizer call returns [] and never loses the log —
    it stays unconsolidated for next time."""
    rows = conn.execute(
        "SELECT id, role, content FROM chat_log WHERE consolidated = 0 ORDER BY id"
    ).fetchall()
    if len(rows) < every_n * 2:  # each exchange = 2 rows (user + assistant)
        return []

    # tool_note.clip: a row can carry a whole tool output, which the
    # summarizer has no use for
    chat = "\n".join(f"{r['role']}: {tool_note.clip(r['content'])}" for r in rows)
    prompt = SUMMARIZER_PROMPT.format(log=chat)
    if recalled:
        prompt += RECALL_RULE.format(recalled=recalled[:RECALL_PROMPT_CHARS])
    try:
        response = client.messages.create(
            model=small_model,
            # generous budget: reasoning models spend a thinking block BEFORE
            # the JSON, and this prompt carries the whole unconsolidated log —
            # 600 tokens was measured truncating a reply to thinking-only
            max_tokens=4096,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(b.text for b in response.content if b.type == "text")
        if "{" not in text:  # a reasoning-only / truncated reply, not a parse error
            return []
        distilled = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except Exception:
        return []  # never lose the log — it stays unconsolidated for next time

    proposed = [f for f in distilled.get("facts", [])
                if isinstance(f, dict) and f.get("subject") and f.get("content")]
    proposed = [f for f in proposed if not is_ops_state(f) and not is_memory_state(f)]
    if recalled:
        proposed = [f for f in proposed if not restates(f, recalled)]

    for fact in proposed:
        facts.add(fact["subject"], fact["content"], source="consolidation")
    if distilled.get("episode"):
        episodes.add(distilled["episode"], happened_at=date.today().isoformat())

    conn.execute(
        f"UPDATE chat_log SET consolidated = 1 WHERE id IN ({','.join('?' * len(rows))})",
        [r["id"] for r in rows],
    )
    conn.commit()
    if proposed and notify:
        notify("consolidation", {"new_facts": len(proposed), "kept": proposed})
    return proposed


def _words(text: str) -> set[str]:
    """The words of a text, lowercased, as `restates` compares them: "$10M,"
    is "10m", "Mem0's" is "mem0", and a date like 2026-11-30 stays one word,
    so it never matches a bare 2026. A tool's answer is often JSON, so its
    escaped line breaks and apostrophes are read as the characters they are."""
    text = re.sub(r"\\[nrt]", " ", text).replace("\\u2019", "'").replace("’", "'")
    found = set()
    for word in re.findall(r"[\w$'.,%-]+", text):
        word = word.strip("'.,-").lstrip("$").lower()
        word = word.removesuffix("'s")
        if word:
            found.add(word)
    return found


def restates(fact: dict, recalled: str) -> bool:
    """True when the fact only repeats memory the turn read: it has a number
    or a date, and every name, number and date in it (each word with a
    capital letter or a digit) is already in `recalled`.

    "Acme raised a $2.3M round on 2023-12-27." restates a memory that has
    Acme, $2.3M and 2023-12-27. "Acme raised again in 2026" does not: 2026 is
    new. A fact with no number is never dropped here, however familiar its
    names, so something new the user says is never lost; RECALL_RULE asks the
    summariser to leave those out instead."""
    content = str(fact.get("content", "")).replace("’", "'")
    key = _words(" ".join(w for w in content.split()
                          if any(c.isupper() or c.isdigit() for c in w)))
    has_number = any(w[0].isdigit() for w in key)   # "10m", "2023-12-27"; not "acme"
    return has_number and key <= _words(recalled)


# The assistant's own operating state, in a proposed fact. Each pattern is
# narrow on purpose: "work-life balance" and "pays by credit card" are about
# the person and are kept; "balance" counts only beside money or an account.
_MONEYISH = re.compile(r"\$|\busd\b|\bcredits?\b|\baccount\b|\bwallet\b|"
                       r"\btop(?:ped)?[- ]?up\b|\binsufficient\b|\bapi\b", re.IGNORECASE)
_OPS_STATE = re.compile(
    r"\binsufficient\b|"
    r"\b(?:out of|no|remaining|left in)\s+(?:\w+\s+)?credits?\b|"
    r"\b(?:http|status(?: code)?|error(?: code)?)\s*[45]\d\d\b|"
    r"\brate[- ]limit|\btoo many requests\b|\bquota (?:exceeded|hit|reached|used)\b|"
    r"\b\d[\d,.]*\s*k?\s*(?:input |output |prompt |completion )?tokens\b|"
    r"\b(?:timed out|returned an error|failed with|tool error)\b|"
    r"\b(?:system prompt|context window|tool calls?)\b",
    re.IGNORECASE)


def is_ops_state(fact: dict) -> bool:
    """True when a proposed fact is about the assistant's own operating state
    (a balance, credits, a 4xx or 429, a rate limit, a tool error, a token
    count, how the harness works) rather than about the user."""
    text = f"{fact.get('subject', '')} {fact.get('content', '')}"
    if re.search(r"\bbalance\b", text, re.IGNORECASE) and _MONEYISH.search(text):
        return True
    return _OPS_STATE.search(text) is not None


# What memory holds or lacks is the assistant's own knowledge state, the same
# kind of sentence as a balance or an error. Each pattern needs the word
# memory beside the storing verb, so "Sean has no passport" and "Sean keeps
# passwords in a notes app" are about the person and stay.
_MEMORY_STATE = re.compile(
    r"\b(?:stored|saved|recorded|kept|held|found|listed)\s+in\s+(?:the\s+)?(?:kiwi\s+)?memory\b|"
    r"\b(?:find|locate|located)\b.*\bin\s+(?:the\s+)?(?:kiwi\s+)?memory\b|"
    r"\bno\s+(?:record|trace|mention)\s+of\b.*\bmemory\b|"
    r"\bmemory\b.*\bno\s+(?:record|trace|mention)\s+of\b|"
    r"\b(?:kiwi\s+)?memory\s+(?:has|holds|contains|lacks)\s+(?:no|nothing)\b",
    re.IGNORECASE)


def is_memory_state(fact: dict) -> bool:
    """True when a proposed fact only describes what memory holds or lacks,
    such as "no address is stored in memory". The assistant said it, not the
    person, and it is stale as soon as the thing is saved."""
    text = f"{fact.get('subject', '')} {fact.get('content', '')}"
    return _MEMORY_STATE.search(text) is not None

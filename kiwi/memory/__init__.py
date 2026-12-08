"""Memory facade — the three pillars behind one small interface.

    procedural  SKILL.md files      how to act
    semantic    facts table (FTS5)  what is durably true
    episodic    episodes table      what happened, when

Plus the two agents that manage them:
    retrieval_gate   decides IF a turn needs memory   (hero moment #1)
    consolidation    distills chats into facts, every N exchanges
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kiwi.config import Settings
from kiwi.memory import consolidation, retrieval_gate
from kiwi.memory.episodic.store import SqliteEpisodeStore
from kiwi.memory.procedural.loader import SkillLoader
from kiwi.memory.semantic.store import SqliteFactStore
from kiwi.ops.tracing import metered


def bundled_skill_dirs() -> list[Path]:
    """Where skills ship with the repo (skills/ at the root) — and <home>/skills
    is where the agent installs or authors its own. Exactly one of the repo
    copies exists at a time, so returning both is not a double-load."""
    here = Path(__file__).resolve() # checkout or devmode-->here.parents[2] / "skills";pip mode-->here.parents[1]/"skills"
    return [p for p in (here.parents[1] / "skills", here.parents[2] / "skills") if p.is_dir()]


class Memory:
    def __init__(self, conn: sqlite3.Connection, settings: Settings, client):
        self.conn = conn
        self.settings = settings
        self.client = client
        self.facts = SqliteFactStore(conn)
        self.episodes = SqliteEpisodeStore(conn)
        self.skills = SkillLoader([*bundled_skill_dirs(), settings.home / "skills"])

    # ---- retrieval (gated — see retrieval_gate.py for why)
    def gated_retrieve(self, message: str, notify=None) -> str:
        # the gate's own model call is counted too: with an observer, wrap the
        # client so the call lands in the trace and the usage ledger
        client = metered(self.client, "gate", notify) if notify else self.client
        retrieve, query, reason = retrieval_gate.should_retrieve(
            client, self.settings.small_model, message
        )
        if notify:
            notify("gate", {"decision": "retrieve" if retrieve else "skip", "reason": reason})
        if not retrieve:
            return ""
        facts = self.facts.search(query, self.settings.retrieval_top_k)
        found = facts + self.episodes.search(query, top_k=3)
        return "\n".join(found)

    # ---- procedural
    def matching_skills(self, message: str) -> str:
        matched = self.skills.match(message)
        return "\n\n".join(f"### {s.name}\n{s.body}" for s in matched)

    # ---- write paths
    def log_chat(self, user_message: str, reply: str, session_id: str = "default",
                 source: str = "cli", meta: dict | None = None) -> int:
        """Store one exchange and return the assistant row's id, which
        `update_meta` takes once the turn's telemetry is built."""
        self.conn.execute(
            "INSERT INTO chat_log (role, content, session_id, source) VALUES ('user', ?, ?, ?)",
            (user_message, session_id, source),
        )
        # meta (latency/iterations/tools) rides on the assistant row so a
        # reopened thread can show how each answer was produced, not just text.
        row = self.conn.execute(
            "INSERT INTO chat_log (role, content, session_id, source, meta) VALUES ('assistant', ?, ?, ?, ?)",
            (reply, session_id, source, json.dumps(meta) if meta else None),
        )
        self.conn.commit()
        return row.lastrowid

    def update_meta(self, row_id: int, meta: dict) -> None:
        self.conn.execute("UPDATE chat_log SET meta = ? WHERE id = ?",
                          (json.dumps(meta), row_id))
        self.conn.commit()

    # ---- sessions (for "New chat" / reload a past conversation)
    def session_history(self, session_id: str) -> list[tuple[str, str]]:
        """The (user, assistant) exchanges of one past session, in order."""
        rows = self.conn.execute(
            "SELECT role, content FROM chat_log WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
        pairs, pending = [], None
        for r in rows:
            if r["role"] == "user":
                pending = r["content"]
            elif pending is not None:
                pairs.append((pending, r["content"]))
                pending = None
        return pairs

    def list_sessions(self) -> list[dict]:
        """One row per conversation: id, first user message (the title),
        message count, and when it started — newest first."""
        rows = self.conn.execute(
            """SELECT session_id,
                      COUNT(*) AS messages,
                      MIN(created_at) AS started_at,
                      MAX(created_at) AS last_at
               FROM chat_log GROUP BY session_id ORDER BY last_at DESC"""
        ).fetchall()
        out = []
        for r in rows:
            first = self.conn.execute(
                "SELECT content FROM chat_log WHERE session_id = ? AND role = 'user' ORDER BY id LIMIT 1",
                (r["session_id"],),
            ).fetchone()
            out.append({
                "id": r["session_id"],
                "title": (first["content"][:60] if first else "(empty)"),
                "messages": r["messages"],
                "started_at": r["started_at"],
                "last_at": r["last_at"],
            })
        return out

    def export_markdown(self) -> None:
        """Mirror memory to a human-readable MEMORY.md next to state.db — so
        "your memory is a file you can open" is literally true. state.db stays
        the queryable source of truth; this file is a generated view, refreshed
        after each turn."""
        facts = self.conn.execute(
            "SELECT subject, content FROM facts ORDER BY subject, id"
        ).fetchall()
        eps = self.conn.execute(
            "SELECT happened_at, summary FROM episodes ORDER BY happened_at DESC, id DESC"
        ).fetchall()
        lines = [
            "# Kiwi memory",
            "",
            ("_A human-readable mirror of what kiwi remembers. The source of truth is "
             "`state.db` (the `facts` and `episodes` tables, keyword-searchable via FTS5); "
             "this file is regenerated after every turn._"),
            "",
            f"## Facts — semantic memory ({len(facts)})",
            "",
        ]
        lines += [f"- **{f['subject']}** — {f['content']}" for f in facts] or ["_none yet_"]
        lines += ["", f"## Episodes — episodic memory ({len(eps)})", ""]
        lines += [f"- **{e['happened_at']}** — {e['summary']}" for e in eps] or ["_none yet_"]
        (self.settings.home / "MEMORY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def maybe_consolidate(self, notify=None, recalled: str = "") -> list[dict]:
        """`recalled` is the memory this turn read: a fact that only repeats
        it is not kept again. Returns the facts it kept."""
        return consolidation.consolidate_if_due(
            self.conn,
            self.client,
            self.settings.small_model,
            self.settings.consolidate_every,
            self.facts,
            self.episodes,
            notify=notify,
            recalled=recalled,
        )

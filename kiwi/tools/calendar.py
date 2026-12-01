"""create_event / list_events — the flagship-task tools, local-first.

Events land in one SQLite table (<home>/state.db) that you can open and read
anytime. The model resolves relative dates ("next Tuesday", "in 30 minutes")
itself — the system prompt gives it the current local time and tells it to
trust that, never to ask the user what time it is.

One write tool and one read tool, because "what's on my calendar?" is half
the value: a calendar the agent can only write to is a demo, not a helper.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from kiwi.tools.registry import Tool


def _iso(value: str) -> datetime:
    """Parse what the model sent, loudly. A wrong format is retried by the
    model only if the error tells it exactly what is wanted."""
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        raise ValueError("timestamp must include a timezone offset, e.g. 2026-12-01T09:00:00+08:00")
    return dt


def make_tool(conn: sqlite3.Connection, home: Path) -> Tool:
    def create_event(title: str, start: str, end: str = "", attendees: str = "",
                     notes: str = "") -> str:
        start_dt = _iso(start)
        end_dt = _iso(end) if end else None
        if end_dt and end_dt < start_dt:
            return "Error: end is before start — nothing was created."
        conn.execute(
            "INSERT INTO calendar_events (title, start, \"end\", attendees, notes) VALUES (?,?,?,?,?)",
            (title, start_dt.isoformat(), end_dt.isoformat() if end_dt else "",
             attendees.strip(), notes.strip()),
        )
        conn.commit()
        when = start_dt.strftime("%a %Y-%m-%d %H:%M")
        return (f'Created "{title}" on {when} ({start_dt.isoformat()}). '
                f"Stored in {home / 'state.db'} (calendar_events table).")

    return Tool(
        name="create_event",
        description=(
            "Create a calendar event. Resolve relative dates and times yourself from "
            "the current time given in the system prompt. The start (and optional end) "
            "must be ISO 8601 WITH a timezone offset."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "event title"},
                "start": {"type": "string", "description": "ISO 8601 with timezone, e.g. 2026-12-01T09:00:00+08:00"},
                "end": {"type": "string", "description": "optional ISO 8601 end time"},
                "attendees": {"type": "string", "description": "comma-separated names or emails"},
                "notes": {"type": "string", "description": "free-text notes"},
            },
            "required": ["title", "start"],
        },
        fn=create_event,
    )


def make_list_tool(conn: sqlite3.Connection) -> Tool:
    def list_events(day: str) -> str:
        """Everything on `day` (YYYY-MM-DD), local time, in order."""
        day_dt = datetime.fromisoformat(day.strip()).date()
        lo = day_dt.isoformat()
        hi = (day_dt + timedelta(days=1)).isoformat()
        # ISO strings sort lexicographically, so a text BETWEEN scan works —
        # no date functions, no ambiguity about which timezone meant what.
        rows = conn.execute(
            'SELECT title, start, "end", attendees, notes FROM calendar_events '
            "WHERE substr(start, 1, 10) >= ? AND substr(start, 1, 10) < ? "
            "ORDER BY start",
            (lo, hi),
        ).fetchall()
        if not rows:
            return f"Nothing on {lo}."
        lines = [f"{len(rows)} event(s) on {lo}:"]
        for r in rows:
            end = f" – {r['end'][11:16]}" if r["end"] else ""
            people = f" (with {r['attendees']})" if r["attendees"] else ""
            lines.append(f"- {r['start'][11:16]}{end} {r['title']}{people}")
        return "\n".join(lines)

    return Tool(
        name="list_events",
        description=(
            "List the calendar events for one day. Use for any 'what's on my "
            "calendar' question about a day, a week (call per day), or 'yesterday'."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "day": {"type": "string", "description": "the day to list, YYYY-MM-DD"},
            },
            "required": ["day"],
        },
        fn=list_events,
    )

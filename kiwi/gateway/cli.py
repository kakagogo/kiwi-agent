"""CLI gateway - the zero-setup way to talk to your Kiwi.

The Gateway Interface box: a gateway only moves text in and out; everything
interesting happens in the loop. A Telegram/Discord gateway would be the same
~60 lines with polling instead of input().
"""

from __future__ import annotations

from datetime import datetime

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from kiwi.app import Kiwi
from kiwi.tools.workspace import workspace_usable

console = Console()


def make_approver():
    """The gateway's half of the confirmation gate (HANDBOOK.md 确认门): show
    the pending call — in full, no truncation; this is the last human look —
    and read y/n/a. 'a' stores a session-wide yes in this closure: gateway
    state, not gate policy."""
    approved: set[str] = set()

    def approve(name: str, args: dict) -> bool:
        if name in approved:
            return True
        lines = []
        for k, v in args.items():
            if k in ("content", "new_string") and isinstance(v, str) and len(v) > 1000:
                lines.append(f"{k}: ({len(v)} chars — full text lands in the file; "
                             "review via git diff)")
            else:
                lines.append(f"{k}: {v}")
        # Text wrapper: the model's args may contain [brackets] that rich
        # would otherwise swallow as style tags — the panel must show exact
        # text, it is the last human look
        console.print(Panel(Text("\n".join(lines)), title=f"kiwi wants to run {name}",
                            border_style="yellow"))
        try:
            # (y/n/a) not [y/n/a]: rich would eat the brackets as a style tag
            ans = console.input("[bold yellow]approve? (y/n/a): [/bold yellow]").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False   # Ctrl+C at the prompt is a decline — the safe default
        if ans == "a":
            approved.add(name)
            return True
        return ans == "y"

    return approve


def _memory_snapshot(conn):
    """Render a bounded, read-only view of kiwi's local memory."""
    fact_count = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    facts = conn.execute(
        "SELECT subject, content FROM facts ORDER BY id DESC LIMIT 8"
    ).fetchall()
    episode_count = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
    episodes = conn.execute(
        "SELECT happened_at, summary FROM episodes ORDER BY happened_at DESC, id DESC LIMIT 5"
    ).fetchall()
    pending = conn.execute(
        "SELECT COUNT(*) FROM chat_log WHERE consolidated = 0"
    ).fetchone()[0]

    lines = [f"Semantic facts ({fact_count})"]
    lines.extend(f"- [{row['subject']}] {row['content']}" for row in facts)
    if not facts:
        lines.append("- none yet")

    lines.extend(["", f"Recent episodes ({episode_count})"])
    lines.extend(f"- {row['happened_at']} - {row['summary']}" for row in episodes)
    if not episodes:
        lines.append("- none yet")

    lines.extend(["", f"Unconsolidated chat messages: {pending}"])
    return "\n".join(lines)


def _observer(kind, event):
    """Show the loop's internals live - the 'transparent harness' beat."""
    if kind == "tool":
        console.print(f"  [dim]tool - {event['tool']}({event['args']}) -> {event['output'][:80]}[/dim]")
    elif kind == "gate":
        # two event shapes share this kind: the retrieval gate
        # (decision + reason, no tool) and the approval gate (tool + decision)
        tool = event.get("tool", "")
        reason = event.get("reason", "")
        parts = ["gate", *(t for t in (tool,) if t), event["decision"]]
        if reason:
            parts.append(reason)
        console.print("  [dim]" + " - ".join(parts) + "[/dim]")
    elif kind == "consolidation":
        console.print(f"  [dim]memory - consolidated {event['new_facts']} fact(s) from recent chats[/dim]")


_LOGO_LINES = (
    "██╗  ██╗  ██╗ ██╗    ██╗  ██╗",
    "██║ ██╔╝  ██║ ██║    ██║  ██║",
    "█████╔╝   ██║ ██║ █╗ ██║  ██║",
    "██╔═██╗   ██║ ██║███╗██║  ██║",
    "██║  ██╗  ██║ ╚███╔███╔╝  ██║",
    "╚═╝  ╚═╝  ╚═╝  ╚══╝ ╚══╝  ╚═╝",
)
_LOGO_FADE = ("#9bff65", "#7bf055", "#5ce046", "#3fce39", "#29b92f", "#1aa027")


def _print_banner(kiwi):
    """Startup card: green-fade logo on top, the useful facts below."""
    body = Text(justify="center")
    for line, color in zip(_LOGO_LINES, _LOGO_FADE):
        body.append(line + "\n", style=f"bold {color}")
    body.append("\n")
    body.append("local, yours, transparent.\n", style="italic bright_green")
    body.append(
        f"home: {kiwi.settings.home.resolve()}\n", style="bold white"
    )
    ok, reason = workspace_usable(kiwi.settings.workspace, kiwi.settings.home)
    if ok:
        body.append(
            f"workspace: {kiwi.settings.workspace}\n", style="bold white"
        )
        if not (kiwi.settings.workspace / ".git").exists():
            body.append("  (not a git repo — edits here are hard to undo)\n", style="dim")
    else:
        body.append(f"⚠ file tools off: {reason}\n", style="bold yellow")
        body.append("  cd into a project, or set KIWI_WORKSPACE\n", style="dim")
    body.append(
        f"model: {kiwi.settings.model}\n"
        "Commands: /memory - /new - /quit",
        style="dim",
    )
    console.print(Panel.fit(body, border_style="green", padding=(1, 4)))


def main():
    kiwi = Kiwi(approver=make_approver())
    kiwi.session.session_id = "terminal"   # its own conversation thread
    _print_banner(kiwi)
    while True:
        try:
            user_message = console.input("[bold green]you > [/bold green] ")
        except (EOFError, KeyboardInterrupt):
            break
        user_message = user_message.strip()
        if not user_message:
            continue
        if user_message in ("/quit", "/exit"):
            break
        if user_message == "/memory":
            console.print(
                Panel(
                    Text(_memory_snapshot(kiwi.conn)),
                    title="Memory snapshot",
                    border_style="green",
                )
            )
            continue
        if user_message == "/new":
            kiwi.session.start_new(f"terminal-{datetime.now():%Y%m%d-%H%M%S}")
            console.print("[dim]new conversation started (working memory cleared)[/dim]")
            continue
        result = kiwi.respond(user_message, observer=_observer, source="cli")
        console.print(f"[bold green]kiwi > [/bold green] {result.reply}\n")
    console.print("[dim]bye - your memory stays in state.db[/dim]")


if __name__ == "__main__":
    main()

"""Workspace tools — kiwi's hands: read, write, edit, list, run.

Five tools, all anchored to ONE jail root (settings.workspace, decided at
startup — config.resolve_workspace). The model only ever supplies paths
relative to that root; _safe_path resolves and checks containment, so
absolute paths outside, `..` walks and symlinks pointing out all bounce
with an error the model can read and fix.

The jail is only half of it (HANDBOOK.md "tools/workspace"): when the
workspace is too broad (a drive root, the home dir) or CONTAINS kiwi's
home, workspace_usable() says no and build_registry doesn't register any
of this — the model never sees these tools at all.

run_command is the one tool whose effects escape the jail (it spawns a
real process that can reach the network), so it is the default member of
the approval-gate set (registry gate + gateway approver) and runs under
bounded conditions instead of trusted ones (护栏二): cwd = workspace,
stdin = DEVNULL, a timeout kill, env scrubbing (KIWI_* plus host-named
secrets stripped), full output archived to run.log and only the TAIL
returned to the model — tracebacks live at the end. Network is
deliberately NOT restricted; that is tier-3 (container) territory.
"""

from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

from kiwi.tools.registry import Tool

# read_file truncation: a very large file would eat the context window; the
# head is returned with a pointer to target sections instead
READ_CHAR_LIMIT = 20_000
# how much of a command's combined output the model reads back (tracebacks
# land at the END — the human gets the full run.log)
TAIL_CHARS = 400
RUN_TIMEOUT_ENV = "KIWI_RUN_TIMEOUT"
RUN_TIMEOUT_DEFAULT = 30
DENY_ENV = "KIWI_RUN_ENV_DENY"


def _safe_path(workspace: Path, raw: str) -> Path:
    """The jail (护栏一): resolve the model's path against the workspace root
    and refuse anything that escapes it. resolve() collapses `..`, follows
    symlinks and normalizes separators — string tricks don't survive it. The
    JOIN is not the defense (an absolute raw replaces the base outright);
    the containment check after resolve() is."""
    candidate = (workspace / raw).resolve()
    if not candidate.is_relative_to(workspace):
        raise PermissionError(f"path escapes the workspace: {raw}")
    return candidate


def workspace_usable(workspace: Path, home: Path) -> tuple[bool, str]:
    """(ok, reason) for registering the file tools at all. Two families turn
    them OFF entirely — the model never sees the tools, the banner tells the
    human why (HANDBOOK.md 来源与有效性):

      - too broad: a drive/UNC root (`parent == self`) or the home dir —
        nothing is isolated, every project's .env is in reach
      - contains home: kiwi's global state (state.db, SOUL.md) must not be
        reachable through raw file tools — memory tools are the sanctioned door

    A missing directory (a KIWI_WORKSPACE typo) also fails — never silently
    create it and quietly divert every write."""
    home = home.resolve()
    if not workspace.exists():
        return False, f"workspace does not exist ({workspace})"
    if workspace.parent == workspace:
        return False, "workspace is a drive root — too broad to sandbox"
    if home.is_relative_to(workspace):
        return False, "workspace is or contains kiwi's home — memory lives in tools, not files"
    return True, ""


def approval_set(settings) -> set[str]:
    """Tools the confirmation gate asks about BEFORE running (HANDBOOK.md
    确认门). Exact tool names, not categories. Default: run_command — the
    only tool whose effects escape the jail. In a workspace without git,
    write_file/edit_file join it: no undo means ask first. KIWI_APPROVE
    overrides the base list (comma-separated names)."""
    raw = os.getenv("KIWI_APPROVE", "run_command")
    gated = {n.strip() for n in raw.split(",") if n.strip()}
    if not (settings.workspace / ".git").exists():
        gated |= {"write_file", "edit_file"}
    return gated


def _run_timeout() -> int:
    raw = os.getenv(RUN_TIMEOUT_ENV, str(RUN_TIMEOUT_DEFAULT))
    try:
        return int(raw)
    except ValueError:
        return RUN_TIMEOUT_DEFAULT


def _as_text(chunk) -> str:
    if chunk is None:
        return ""
    if isinstance(chunk, bytes):
        return chunk.decode("utf-8", errors="replace")
    return chunk


def _run_env() -> dict[str, str]:
    """Parent env minus secrets (HANDBOOK.md 环境清洗).

    Layer 1: everything KIWI_* — our own namespace holds our own keys, so
    this needs nobody's cooperation. The denylist var itself survives, so a
    nested kiwi inside the subprocess inherits the same policy.
    Layer 2: KIWI_RUN_ENV_DENY names (comma-separated) the host's secrets
    that carry no KIWI_ prefix. Read at CALL time: a long-running process
    picks up policy changes instead of a stale import-time snapshot.
    Windows trap (waku's docstring, ours too): env is a plain dict copy —
    pop() matches case-SENSITIVELY, so denylist names must match the casing
    in os.environ even though the OS itself folds case.
    """
    env = os.environ.copy()
    for key in [k for k in env if k.startswith("KIWI_") and k != DENY_ENV]:
        env.pop(key)
    for name in os.getenv(DENY_ENV, "").split(","):
        if name.strip():
            env.pop(name.strip(), None)
    return env


def make_read_tool(settings) -> Tool:
    def read_file(path: str) -> str:
        p = _safe_path(settings.workspace, path)
        if not p.is_file():
            return f"Error: no such file in workspace: {path}"
        text = p.read_text(encoding="utf-8", errors="replace")
        if len(text) > READ_CHAR_LIMIT:
            text = (text[:READ_CHAR_LIMIT]
                    + f"\n(... truncated at {READ_CHAR_LIMIT} chars — "
                      "use list_dir and edit_file to target sections)")
        return text

    return Tool(
        name="read_file",
        description=(
            "Read a text file from the workspace. path is relative to the workspace root; "
            "paths outside it are rejected. Read a file before editing it — edit_file "
            "requires exact text from the real file. Returns the full content."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to the workspace root"},
            },
            "required": ["path"],
        },
        fn=read_file,
    )


def make_list_tool(settings) -> Tool:
    def list_dir(path: str = "") -> str:
        base = _safe_path(settings.workspace, path or ".")
        if not base.is_dir():
            return f"Error: no such directory in workspace: {path or '.'}"
        entries = sorted(base.iterdir(), key=lambda e: (e.is_file(), e.name.lower()))
        lines = []
        for e in entries:
            if e.is_dir():
                lines.append(f"{e.name}/")
            else:
                try:
                    lines.append(f"{e.name} ({e.stat().st_size}B)")
                except OSError:
                    lines.append(e.name)
        return "\n".join(lines) if lines else "(empty directory)"

    return Tool(
        name="list_dir",
        description=(
            "List files and subdirectories under a workspace path, with sizes. Use to "
            "discover structure before reading. Returned paths are relative to the "
            "workspace root — pass them back to the other tools unchanged."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "Directory relative to the workspace root; empty for the root"},
            },
        },
        fn=list_dir,
    )


def make_write_tool(settings) -> Tool:
    def write_file(path: str, content: str) -> str:
        p = _safe_path(settings.workspace, path)
        existed = p.exists()
        p.parent.mkdir(parents=True, exist_ok=True)
        # newline="": write exactly what the model gave (edit_file normalizes
        # line endings on its side, so either ending is safe)
        p.write_text(content, encoding="utf-8", newline="")
        verb = "overwrote" if existed else "created"
        return f"{verb} {path} ({len(content)} chars) — real path: {p}"

    return Tool(
        name="write_file",
        description=(
            "Create a new file or completely replace an existing one. content must be "
            "the complete final file. To change part of an existing file, prefer "
            "edit_file — a full rewrite can silently alter untouched lines."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to the workspace root"},
                "content": {"type": "string", "description": "The complete final file content"},
            },
            "required": ["path", "content"],
        },
        fn=write_file,
    )


def make_edit_tool(settings) -> Tool:
    def edit_file(path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
        if not old_string:
            return "Error: old_string must not be empty — create new files with write_file."
        p = _safe_path(settings.workspace, path)
        if not p.is_file():
            return f"Error: no such file in workspace: {path} — create it with write_file."
        raw = p.read_text(encoding="utf-8", errors="replace")
        # line-ending normalization on BOTH sides: the file is \r\n on Windows
        # and the model sends \n — without this, nothing ever matches
        norm = raw.replace("\r\n", "\n")
        old = old_string.replace("\r\n", "\n")
        new = new_string.replace("\r\n", "\n")
        count = norm.count(old)
        if count == 0:
            return ("Error: old_string not found (0 occurrences) — read_file first and "
                    "copy the text verbatim, whitespace included.")
        if count > 1 and not replace_all:
            return (f"Error: old_string occurs {count} times — include more surrounding "
                    f"lines to make it unique, or pass replace_all=true.")
        updated = norm.replace(old, new) if replace_all else norm.replace(old, new, 1)
        p.write_text(updated, encoding="utf-8", newline="")
        n = count if replace_all else 1
        return f"edited {path} ({n} replacement{'s' if n != 1 else ''}) — real path: {p}"

    return Tool(
        name="edit_file",
        description=(
            "Replace exact text in an existing file. old_string must match the file "
            "verbatim (including whitespace) and appear exactly once, unless replace_all "
            "is true. On mismatch the error says the occurrence count — read the file "
            "and adjust. Prefer over write_file for partial changes."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to the workspace root"},
                "old_string": {"type": "string",
                               "description": "Exact text to replace, verbatim as it appears in the file"},
                "new_string": {"type": "string", "description": "Replacement text"},
                "replace_all": {"type": "boolean",
                                "description": "Replace every occurrence (default false: must be unique)"},
            },
            "required": ["path", "old_string", "new_string"],
        },
        fn=edit_file,
    )


def make_run_tool(settings) -> Tool:
    def run_command(command: str) -> str:
        ws = settings.workspace
        t0 = time.perf_counter()
        try:
            result = subprocess.run(
                command, shell=True, cwd=ws, capture_output=True, text=True,
                stdin=subprocess.DEVNULL, timeout=_run_timeout(),
                env=_run_env(), check=False,
            )
        except subprocess.TimeoutExpired as exc:
            limit = _run_timeout()
            partial = (_as_text(exc.stdout) + _as_text(exc.stderr)).strip()
            tail = partial[-TAIL_CHARS:]
            more = f" last output: {tail}" if tail else ""
            return (f"(still running after {limit}s — likely interactive; stopped).{more} "
                    f"Rewrite it non-interactively, or ask the user to raise KIWI_RUN_TIMEOUT.")
        except OSError as exc:
            return f"couldn't launch: {exc}"
        seconds = round(time.perf_counter() - t0, 1)
        out = (result.stdout + result.stderr).strip()
        # the human reads the whole story in run.log (appended, with headers);
        # the model reads the tail — tracebacks live at the end
        with (ws / "run.log").open("a", encoding="utf-8") as f:
            f.write(f"\n$ {command}  ({datetime.now():%Y-%m-%d %H:%M:%S})\n"
                    f"exit: {result.returncode}\n\n{out}\n")
        tail = out[-TAIL_CHARS:] if len(out) > TAIL_CHARS else out
        return (f"exit {result.returncode} in {seconds}s (full log: run.log)\n"
                f"{tail if tail else '(no output)'}")

    return Tool(
        name="run_command",
        description=(
            "Run a shell command with cwd = workspace root. Requires user approval — a "
            "y/n prompt appears before it runs. Returns the tail of stdout+stderr (full "
            "output in run.log); times out after KIWI_RUN_TIMEOUT (default 30s). For "
            "tests, builds and running programs — use read_file/list_dir for exploration."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to run, in the workspace"},
            },
            "required": ["command"],
        },
        fn=run_command,
    )

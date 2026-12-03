"""Workspace tools — the jail, edit semantics, subprocess bounds, the gate.

No API key needed: tools run directly. Run: uv run pytest tests/test_workspace.py -q
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kiwi.tools import workspace as wsmod  # noqa: E402
from kiwi.tools.registry import Tool, ToolRegistry  # noqa: E402


def make_settings(tmp_path):
    """A settings stub: real (existing) workspace, home OUTSIDE it."""
    ws = tmp_path / "ws"
    ws.mkdir()
    return NS(workspace=ws.resolve(), home=(tmp_path / "home").resolve())


def test_jail_allows_inside(tmp_path):
    root = tmp_path.resolve()
    assert wsmod._safe_path(root, "a.txt") == root / "a.txt"
    assert wsmod._safe_path(root, "sub/../a.txt") == root / "a.txt"
    assert wsmod._safe_path(root, str(root / "sub" / "a.txt")) == root / "sub" / "a.txt"


def test_jail_blocks_escapes(tmp_path):
    root = tmp_path.resolve()
    with pytest.raises(PermissionError):
        wsmod._safe_path(root, "../outside.txt")
    with pytest.raises(PermissionError):
        wsmod._safe_path(root, str(tmp_path.parent / "outside.txt"))
    with pytest.raises(PermissionError):
        wsmod._safe_path(root, str(root / ".." / "up.txt"))


# ---------------------------------------------------------------- file ops

def test_write_read_roundtrip(tmp_path):
    settings = make_settings(tmp_path)
    w = wsmod.make_write_tool(settings).fn
    r = wsmod.make_read_tool(settings).fn
    out = w(path="notes/a.txt", content="hello world")
    assert "created" in out
    assert r(path="notes/a.txt") == "hello world"
    assert "overwrote" in w(path="notes/a.txt", content="hello again")
    assert r(path="notes/a.txt") == "hello again"


def test_jail_through_tools(tmp_path):
    settings = make_settings(tmp_path)
    reg = ToolRegistry()
    reg.register(wsmod.make_write_tool(settings))
    out = reg.execute("write_file", {"path": "../escape.txt", "content": "no"})
    assert "escapes the workspace" in out


def test_edit_roundtrip(tmp_path):
    settings = make_settings(tmp_path)
    w = wsmod.make_write_tool(settings).fn
    e = wsmod.make_edit_tool(settings).fn
    r = wsmod.make_read_tool(settings).fn
    w(path="f.txt", content="alpha beta\ngamma\n")
    out = e(path="f.txt", old_string="beta", new_string="BETA")
    assert "edited" in out
    assert r(path="f.txt") == "alpha BETA\ngamma\n"


def test_edit_errors(tmp_path):
    settings = make_settings(tmp_path)
    w = wsmod.make_write_tool(settings).fn
    e = wsmod.make_edit_tool(settings).fn
    w(path="f.txt", content="dup\ndup\n")
    out_empty = e(path="f.txt", old_string="", new_string="x")
    assert "must not be empty" in out_empty
    out_dup = e(path="f.txt", old_string="dup", new_string="x")
    assert "occurs 2 times" in out_dup
    assert "not found" in e(path="f.txt", old_string="zzz", new_string="x")
    w(path="d.txt", content="dup\ndup\n")
    out_all = e(path="d.txt", old_string="dup", new_string="x", replace_all=True)
    assert "2 replacements" in out_all and "Error" not in out_all
    assert wsmod.make_read_tool(settings).fn(path="d.txt") == "x\nx\n"


def test_edit_crlf(tmp_path):
    settings = make_settings(tmp_path)
    p = settings.workspace / "w.txt"
    p.write_text("line1\r\nline2\r\n", encoding="utf-8", newline="")
    e = wsmod.make_edit_tool(settings).fn
    out = e(path="w.txt", old_string="line2", new_string="LINE2")
    assert "edited" in out
    assert p.read_text(encoding="utf-8") == "line1\nLINE2\n"


# ------------------------------------------------------------- run_command

def test_run_echo_and_cwd(tmp_path):
    settings = make_settings(tmp_path)
    run = wsmod.make_run_tool(settings).fn
    out = run(command="echo hello-ws")
    assert "hello-ws" in out and "exit 0" in out
    cwd_out = run(command=f'"{sys.executable}" -c "import os; print(os.getcwd())"')
    assert str(settings.workspace) in cwd_out


def test_run_env_scrub_and_denylist(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    run = wsmod.make_run_tool(settings).fn
    monkeypatch.setenv("KIWI_SECRET", "s3cret")
    monkeypatch.setenv("KIWI_RUN_ENV_DENY", "OTHER_SECRET")
    monkeypatch.setenv("OTHER_SECRET", "o")
    cmd = ("import os; print('KIWI_SECRET' in os.environ); "
           "print('OTHER_SECRET' in os.environ); "
           "print('KIWI_RUN_ENV_DENY' in os.environ)")
    out = run(command=f'"{sys.executable}" -c "{cmd}"')
    assert "False" in out   # KIWI_* stripped
    assert "False" in out   # denylist name stripped
    assert "True" in out    # the denylist var itself survives (policy propagates)


def test_run_timeout(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    run = wsmod.make_run_tool(settings).fn
    monkeypatch.setenv("KIWI_RUN_TIMEOUT", "1")
    out = run(command=f'"{sys.executable}" -c "import time; time.sleep(5)"')
    assert "still running" in out


# --------------------------------------------- workspace_usable / approval_set

def test_workspace_usable(tmp_path):
    home = tmp_path / "h"; home.mkdir()
    proj = tmp_path / "proj"; proj.mkdir()
    assert wsmod.workspace_usable(proj, home) == (True, "")
    ok, reason = wsmod.workspace_usable(home, home)
    assert not ok and "home" in reason
    repo = tmp_path / "repo"; repo.mkdir()
    nested = repo / "h2"; nested.mkdir()
    ok, reason = wsmod.workspace_usable(repo, nested)
    assert not ok and "home" in reason
    ok, reason = wsmod.workspace_usable(tmp_path / "nope", home)
    assert not ok and "exist" in reason


def test_approval_set(tmp_path, monkeypatch):
    settings = NS(workspace=tmp_path)
    monkeypatch.setenv("KIWI_APPROVE", "run_command")
    s1 = wsmod.approval_set(settings)
    assert s1 == {"run_command", "write_file", "edit_file"}   # no .git here
    (tmp_path / ".git").mkdir()
    s2 = wsmod.approval_set(settings)
    assert s2 == {"run_command"}
    monkeypatch.setenv("KIWI_APPROVE", "run_command,write_file")
    assert wsmod.approval_set(settings) == {"run_command", "write_file"}


# ------------------------------------------------------------- the gate

def test_registry_gate_denial():
    reg = ToolRegistry(gate=lambda name, args: False)
    reg.register(Tool(name="risky", description="", input_schema={}, fn=lambda: "ran"))
    out = reg.execute("risky", {})
    assert "declined" in out and out != "ran"


def test_registry_gate_events():
    events = []
    reg = ToolRegistry(gate=lambda name, args: True)
    reg.register(Tool(name="risky", description="", input_schema={}, fn=lambda: "ran"))
    out = reg.execute("risky", {}, notify=lambda k, e: events.append(e))
    assert out == "ran" and events[-1]["decision"] == "approved"

    events = []
    reg = ToolRegistry(gate=lambda name, args: False)
    reg.register(Tool(name="risky", description="", input_schema={}, fn=lambda: "ran"))
    out = reg.execute("risky", {}, notify=lambda k, e: events.append(e))
    assert "declined" in out and events[-1]["decision"] == "denied"


def test_build_registry_denies_without_approver(tmp_path):
    from kiwi.tools import build_registry
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    home = tmp_path / "home"; home.mkdir()
    wst = tmp_path / "ws"; wst.mkdir()
    settings = NS(workspace=wst.resolve(), home=home)
    reg = build_registry(conn, settings)
    assert reg.get("run_command") is not None
    out = reg.execute("run_command", {"command": "echo hi"})
    assert "declined" in out


def test_build_registry_runs_with_approver(tmp_path):
    from kiwi.tools import build_registry
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    home = tmp_path / "home"; home.mkdir()
    wst = tmp_path / "ws"; wst.mkdir()
    settings = NS(workspace=wst.resolve(), home=home)
    reg = build_registry(conn, settings, approver=lambda n, a: True)
    out = reg.execute("run_command", {"command": "echo hi"})
    assert "exit 0" in out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))

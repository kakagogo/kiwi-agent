"""Configuration — every knob is an env var, documented in .env.example.

No settings framework: a dataclass read once at startup. If you can read this
file, you know everything kiwi can be configured to do. The env prefix is
KIWI_ so a kiwi and a waku can share one .env without stepping on each other.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import find_dotenv, load_dotenv


def _load_env() -> str:
    """Find the user's .env from where they ARE, not from where this file sits.
    去启动目录以及所有祖先目录下找.env，合并到os.environ. 
    Bare `load_dotenv()` searches upward from the calling file, which inside a
    git checkout is invisible (config.py lives in the project) but from an
    installed package walks up from site-packages and finds nothing. usecwd=True
    is the whole fix; the upward walk is kept so running from a subdirectory
    still finds the project root's .env — the rule git, npm and pytest taught.
    """
    path = find_dotenv(usecwd=True)
    if path:
        load_dotenv(path)
    return path


DOTENV_PATH = _load_env()


def resolve_home(env: dict[str, str] | None = None, user_home: Path | None = None) -> Path:
    """Where kiwi keeps its state: KIWI_HOME if set, else ~/.kiwi.

    One folder, decided by one rule — the same assistant answers from every
    folder, and every file kiwi writes lives in it, so you can look.
    """
    env = os.environ if env is None else env
    if env.get("KIWI_HOME"):
        return Path(env["KIWI_HOME"]).expanduser()
    return (Path(user_home) if user_home else Path.home()) / ".kiwi"


def resolve_workspace(env: dict[str, str] | None = None, cwd: Path | None = None) -> Path:
    """Where kiwi's file tools may act: KIWI_WORKSPACE if set, else the
    directory kiwi was started in.

    Unlike home this is decided PER LAUNCH — one kiwi, many workspaces; home
    is state, workspace is scope (HANDBOOK.md tools/workspace). Resolved once
    here, never recomputed, so no later chdir can move the boundary.
    KIWI_WORKSPACE pointing at a missing directory is NOT auto-created (a
    typo would silently divert every write) — workspace_usable() in
    kiwi/tools/workspace.py flags it instead.
    """
    env = os.environ if env is None else env
    if env.get("KIWI_WORKSPACE"):
        return Path(env["KIWI_WORKSPACE"]).expanduser().resolve()
    return (Path.cwd() if cwd is None else Path(cwd)).resolve()


@dataclass
class Settings:
    # --- LLM: pick a provider, set its key. See kiwi/loop/models.py PROVIDERS.
    provider: str = field(default_factory=lambda: os.getenv("KIWI_PROVIDER", "anthropic"))
    # Explicit overrides (optional): key, endpoint, and model ids. Left empty,
    # the provider's own key env var and default models are used.
    api_key: str = field(default_factory=lambda: os.getenv("KIWI_API_KEY", ""))
    base_url: str | None = field(default_factory=lambda: os.getenv("KIWI_BASE_URL") or None)
    model: str = field(default_factory=lambda: os.getenv("KIWI_MODEL", ""))
    # Cheap model used by the retrieval gate and the consolidation summarizer.
    small_model: str = field(default_factory=lambda: os.getenv("KIWI_SMALL_MODEL", ""))

    # --- Home: where kiwi keeps its state (memory DB, outbox, traces, SOUL.md).
    home: Path = field(default_factory=resolve_home)

    # --- Workspace: where kiwi's file tools may act (per-launch, not state).
    workspace: Path = field(default_factory=resolve_workspace)

    # --- Loop guardrails
    # A research turn that fails a lookup or two and then fetches per item
    # needs more than ten steps; 15 leaves room. Hitting the limit no longer
    # loses the turn: the loop makes one tools-off call for an answer from
    # what it gathered (kiwi/loop/agent.py).
    max_iterations: int = field(default_factory=lambda: int(os.getenv("KIWI_MAX_ITERATIONS", "15")))
    # Headroom matters for REASONING models: they spend output tokens thinking
    # before the answer, so a low cap makes them hit max_tokens mid-thought and
    # return an EMPTY reply. 8192 is a ceiling, not a target.
    max_tokens: int = field(default_factory=lambda: int(os.getenv("KIWI_MAX_TOKENS", "8192")))
    # Working memory is a SLIDING WINDOW: only the last N turns go into the
    # prompt. Older turns aren't lost — they're in state.db, distilled into
    # facts by consolidation, and pulled back by the retrieval gate when
    # relevant. Without this cap a long thread resends its whole history
    # every turn until it explodes.
    history_turns: int = field(default_factory=lambda: int(os.getenv("KIWI_HISTORY_TURNS", "12")))

    # --- Memory
    # Consolidate (distill chats into durable facts) only after N new exchanges.
    consolidate_every: int = field(default_factory=lambda: int(os.getenv("KIWI_CONSOLIDATE_EVERY", "6")))
    retrieval_top_k: int = field(default_factory=lambda: int(os.getenv("KIWI_RETRIEVAL_TOP_K", "4")))

    # --- External trace export (kiwi/ops/otel.py): OTLP/JSON over stdlib
    # urllib, generic for any OTLP backend. Empty endpoint = export off.
    # The local JSONL ledger stays RAW either way (audit contract); redact()
    # runs only here, at the boundary where data leaves the machine.
    otel_endpoint: str = field(default_factory=lambda: os.getenv("KIWI_OTEL_ENDPOINT", ""))
    otel_bearer: str = field(default_factory=lambda: os.getenv("KIWI_OTEL_BEARER", ""))
    otel_headers: dict[str, str] = field(default_factory=lambda: dict(
        part.split("=", 1) for part in os.getenv("KIWI_OTEL_HEADERS", "").split(",")
        if "=" in part))

    def ensure_home(self) -> Path:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "traces").mkdir(exist_ok=True)
        (self.home / "outbox").mkdir(exist_ok=True)
        (self.home / "skills").mkdir(exist_ok=True)
        return self.home


def load_settings() -> Settings:
    return Settings()

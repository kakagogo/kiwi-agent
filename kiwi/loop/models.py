"""Model access — several providers, one loop, zero framework.

The loop speaks one dialect: Anthropic's Messages shape (system/messages/tools
in, content blocks out). Providers plug in two ways:

  anthropic wire format (native)     → Anthropic, Kimi/Moonshot, GLM/Z.ai, MiniMax
  openai wire format (thin adapter)  → OpenAI, Google Gemini, DeepSeek, OpenRouter

Pick with KIWI_PROVIDER=anthropic|openai|gemini|deepseek|minimax|kimi|glm|openrouter
and set that provider's API key in .env. Override the model ids with
KIWI_MODEL / KIWI_SMALL_MODEL if the defaults below age out — they're just
strings. The whole provider list is the PROVIDERS table below, as data: adding
one is one row, nothing else.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from types import SimpleNamespace

from kiwi import config
from kiwi.config import Settings


@dataclass(frozen=True)
class Provider:
    """One provider: its wire format, its key env var, its defaults."""

    kind: str          # 'anthropic' or 'openai' — the wire format
    key_env: str       # which env var holds the key
    base_url: str | None
    model: str         # default main model (the loop)
    small_model: str   # default cheap model (retrieval gate + consolidation)
    key_url: str = ""  # where a human gets a key; printed when the key is missing


PROVIDERS: dict[str, Provider] = {
    name: Provider(**row) for name, row in {
        "anthropic": dict(
            kind="anthropic", key_env="ANTHROPIC_API_KEY", base_url=None,
            model="claude-sonnet-5", small_model="claude-haiku-4-5",
            key_url="https://console.anthropic.com/settings/keys"),
        "openai": dict(
            kind="openai", key_env="OPENAI_API_KEY", base_url=None,
            model="gpt-5.5", small_model="gpt-4.1-mini",
            key_url="https://platform.openai.com/api-keys"),
        "gemini": dict(
            kind="openai", key_env="GEMINI_API_KEY",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            model="gemini-3.5-flash", small_model="gemini-3.1-flash-lite",
            key_url="https://aistudio.google.com/apikey"),
        "deepseek": dict(
            kind="openai", key_env="DEEPSEEK_API_KEY", base_url="https://api.deepseek.com",
            model="deepseek-v4-pro", small_model="deepseek-v4-pro",
            key_url="https://platform.deepseek.com/api_keys"),
        "kimi": dict(
            kind="anthropic", key_env="MOONSHOT_API_KEY",
            base_url="https://api.moonshot.ai/anthropic",
            model="kimi-k3", small_model="kimi-k2.6",
            key_url="https://platform.moonshot.ai/console/api-keys"),
        "glm": dict(
            kind="anthropic", key_env="ZHIPU_API_KEY",
            base_url="https://api.z.ai/api/anthropic",
            model="glm-5.2", small_model="glm-5-turbo",
            key_url="https://z.ai/manage-apikey/apikey-list"),
        "minimax": dict(
            kind="anthropic", key_env="MINIMAX_API_KEY",
            base_url="https://api.minimaxi.com/anthropic",
            model="MiniMax-M3", small_model="MiniMax-M2",
            key_url="https://platform.minimaxi.com/user-center/basic-information"),
        "openrouter": dict(
            kind="openai", key_env="OPENROUTER_API_KEY",
            base_url="https://openrouter.ai/api/v1",
            model="nvidia/nemotron-3-super-120b-a12b:free",
            small_model="google/gemma-4-26b-a4b-it:free",
            key_url="https://openrouter.ai/keys"),
    }.items()
}


def _no_key_message(name: str, provider: Provider) -> str:
    """Say what to set, where to get it, and WHICH file we read."""
    where = (f"Add it to {config.DOTENV_PATH}:\n    {provider.key_env}=your-key-here"
             if config.DOTENV_PATH
             else f"Create a .env next to where you run kiwi from:\n    {provider.key_env}=your-key-here")
    return (f"No API key for provider '{name}'.\n\n"
            f"  1. Get a key: {provider.key_url or '(the provider console)'}\n"
            f"  2. {where}\n\n"
            f"Other providers: {', '.join(sorted(PROVIDERS))}\n"
            f"Switch with KIWI_PROVIDER=<name> and that provider's key.")


def get_client(settings: Settings):
    """Build the client for settings.provider and fill in default model ids.
    Returns anything with .messages.create(...) in the Anthropic shape."""
    provider = PROVIDERS.get(settings.provider)
    if provider is None:
        raise SystemExit(f"Unknown KIWI_PROVIDER '{settings.provider}'. "
                         f"Pick one of: {', '.join(sorted(PROVIDERS))}")

    # .strip() so a trailing newline/space from a copy-paste doesn't corrupt the
    # auth header (headers are latin-1; a stray non-ASCII char errors cryptically).
    api_key = (settings.api_key or os.getenv(provider.key_env, "")).strip()
    if not api_key:
        raise SystemExit(_no_key_message(settings.provider, provider))
    try:
        api_key.encode("latin-1")
    except UnicodeEncodeError:
        raise SystemExit(
            f"{provider.key_env} contains a non-ASCII character (e.g. a smart quote "
            f"from a bad paste). Re-paste the key with no spaces or line breaks.")

    # The ids the turn will actually run — a KIWI_MODEL meant for another
    # provider 404s at call time, so an empty override falls back to the row.
    settings.model = settings.model or provider.model
    settings.small_model = settings.small_model or provider.small_model

    # a hung network call must never freeze a turn silently
    timeout = float(os.getenv("KIWI_LLM_TIMEOUT", "120"))
    base_url = settings.base_url or provider.base_url

    if provider.kind == "anthropic":
        import anthropic

        kwargs: dict = {"api_key": api_key, "timeout": timeout}
        if base_url:
            kwargs["base_url"] = base_url
        return anthropic.Anthropic(**kwargs)
    return OpenAICompatClient(api_key=api_key, base_url=base_url, timeout=timeout)


class OpenAICompatClient:
    """Speaks the Anthropic Messages shape the loop expects, backed by an
    OpenAI-style chat.completions API. ~90 lines is the entire difference
    between the two wire formats — worth reading once.
    """

    def __init__(self, api_key: str, base_url: str | None = None, timeout: float = 120.0):
        import openai

        self._client = openai.OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)
        self.messages = SimpleNamespace(create=self._create, stream=self._stream)

    def _to_openai(self, *, model, messages, max_tokens, system=None, tools=None,
                   tool_choice=None) -> dict:
        oai_messages = []
        if system:
            oai_messages.append({"role": "system", "content": system})
        for message in messages:
            content = message["content"]
            if isinstance(content, str):
                oai_messages.append({"role": message["role"], "content": content})
            elif message["role"] == "assistant":
                # anthropic content blocks → assistant text + tool_calls
                text = "".join(b.text for b in content if getattr(b, "type", "") == "text")
                calls = []
                for b in content:
                    if getattr(b, "type", "") != "tool_use":
                        continue
                    calls.append({"id": b.id, "type": "function",
                                  "function": {"name": b.name, "arguments": json.dumps(b.input)}})
                entry: dict = {"role": "assistant", "content": text or None}
                if calls:
                    entry["tool_calls"] = calls
                oai_messages.append(entry)
            else:
                # anthropic tool_result blocks → one 'tool' message each
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        oai_messages.append({
                            "role": "tool",
                            "tool_call_id": block["tool_use_id"],
                            "content": block["content"],
                        })

        kwargs: dict = {"model": model, "messages": oai_messages,
                        "max_completion_tokens": max_tokens}
        if tools:
            kwargs["tools"] = [
                {"type": "function",
                 "function": {"name": t["name"], "description": t["description"],
                              "parameters": t["input_schema"]}}
                for t in tools
            ]
            # Anthropic's {"type": "none"} is OpenAI's "none": the tools are
            # described but may not be called (the loop's final answer).
            if tool_choice and tool_choice.get("type") == "none":
                kwargs["tool_choice"] = "none"
        return kwargs

    def _call(self, kwargs: dict, **extra):
        """Run chat.completions.create with the max_tokens key-name fallback
        (older OpenAI-compatible endpoints only know max_tokens, not the newer
        max_completion_tokens). Only retry when the error is ABOUT that param —
        retrying on any error masked the real failure."""
        try:
            return self._client.chat.completions.create(**kwargs, **extra)
        except Exception as exc:
            m = str(exc).lower()
            if "max_completion_tokens" not in m and "max_tokens" not in m:
                raise
            k = dict(kwargs)
            k["max_tokens"] = k.pop("max_completion_tokens", None)
            return self._client.chat.completions.create(**k, **extra)

    def _create(self, *, model, messages, max_tokens, system=None, tools=None, tool_choice=None):
        response = self._call(self._to_openai(
            model=model, messages=messages, max_tokens=max_tokens, system=system,
            tools=tools, tool_choice=tool_choice))
        if not getattr(response, "choices", None):
            # some OpenAI-compatible endpoints (e.g. OpenRouter on a rate
            # limit) return 200 with an error body and no choices: surface
            # that message instead of dying on a TypeError below
            err = getattr(response, "error", None) or "endpoint returned no choices"
            raise RuntimeError(f"{model}: {err}")
        choice = response.choices[0].message
        blocks = []
        if choice.content:
            blocks.append(SimpleNamespace(type="text", text=choice.content))
        for call in choice.tool_calls or []:
            blocks.append(SimpleNamespace(
                type="tool_use", id=call.id, name=call.function.name,
                input=json.loads(call.function.arguments or "{}")))
        usage = getattr(response, "usage", None)
        return SimpleNamespace(
            stop_reason="tool_use" if choice.tool_calls else "end_turn",
            usage=SimpleNamespace(
                input_tokens=getattr(usage, "prompt_tokens", 0),
                output_tokens=getattr(usage, "completion_tokens", 0),
            ),
            content=blocks,
        )

    def _stream(self, *, model, messages, max_tokens, system=None, tools=None):
        """Anthropic-shaped streaming over an OpenAI chat.completions stream —
        same two-format bridge as _create, but yielding text as it arrives."""
        kwargs = self._to_openai(
            model=model, messages=messages, max_tokens=max_tokens, system=system, tools=tools)
        return _OpenAIStream(self, kwargs)


class _OpenAIStream:
    """A context manager mirroring anthropic's messages.stream(): iterate
    .text_stream for text deltas, then .get_final_message() for the assembled
    Anthropic-shaped response (text + reassembled tool calls + usage)."""

    def __init__(self, client: OpenAICompatClient, kwargs: dict):
        self._client = client
        self._kwargs = kwargs
        self._text: list[str] = []
        self._tools: dict[int, dict] = {}   # index → {id, name, args}
        self._usage = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        stream = self._client._call(
            self._kwargs, stream=True, stream_options={"include_usage": True})
        for chunk in stream:
            if getattr(chunk, "usage", None):
                self._usage = chunk.usage
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if getattr(delta, "content", None):
                self._text.append(delta.content)
                yield delta.content
            for tc in (getattr(delta, "tool_calls", None) or []):
                slot = self._tools.setdefault(tc.index, {"id": None, "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments

    def get_final_message(self):
        blocks = []
        text = "".join(self._text)
        if text:
            blocks.append(SimpleNamespace(type="text", text=text))
        for slot in self._tools.values():
            blocks.append(SimpleNamespace(
                type="tool_use", id=slot["id"], name=slot["name"],
                input=json.loads(slot["args"] or "{}")))
        usage = self._usage
        return SimpleNamespace(
            stop_reason="tool_use" if self._tools else "end_turn",
            usage=SimpleNamespace(
                input_tokens=getattr(usage, "prompt_tokens", 0),
                output_tokens=getattr(usage, "completion_tokens", 0)),
            content=blocks,
        )

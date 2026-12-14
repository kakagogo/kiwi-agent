"""Redaction — the privacy mask at kiwi's external export boundary.

kiwi has two sinks with two policies (HANDBOOK.md ops/redact):

  - The local JSONL ledger (traces/<date>.jsonl) stays RAW, always. It is
    the full audit trail — after tool_note clips state.db and trim.shrink_seen
    cuts the prompt, it is the only lossless record of what happened
    ("nothing is lost to the person", kiwi/ops/tracing.py). Masking it
    would break post-hoc audit, and its reader is the person standing next
    to the machine.
  - Everything LEAVING the machine (OTel export, kiwi/ops/otel.py) passes
    through redact() FIRST, before any byte is encoded. No exemptions there,
    conversation included: a key pasted into chat must not ride to the
    backend in plaintext.

The detector itself is transport-agnostic and reads no configuration —
zero knobs, always on (waku-agent's stance). Two signals, both traveling
WITH the data, so they work wherever a secret lands:

  1. SHAPE — a string that looks like a credential (sk-/pk-/rk- keys,
     GitHub / fine-grained PATs, AWS AKIA, Slack xox, JWTs, Bearer headers,
     and KEY=value lines naming a secret — the .env form read_file can pull
     into a tool output) becomes ***.
  2. KEY NAME — a string whose dict key is named like a secret becomes ***
     whole, whatever it holds. Key names are matched with separators
     stripped ("api-key", "API_KEY", "apiKey" all hit).

The mask errs toward over-masking: `token: budget_exceeded` (KV shape on
ordinary words) also becomes *** — a lost debug sentence costs a little; a
leaked key in a third-party backend is forever.

redact() CLONES, never mutates: the same event dict object also feeds the
live gateway display and lands in state.db via Session.add_exchange —
masking in place would pollute the memory pipeline with ***.

Known blind spot: a secret with no recognizable shape and no secret-named
key. The fix is adding a pattern below — the pattern list is the one
maintained checklist, not a dispatch table.
"""

from __future__ import annotations

import re

MASK = "***"

# A key whose name says it holds a secret. Matched on the key with every
# non-letter stripped, so "api-key", "API_KEY" and "apiKey" all match.
_SECRET_KEY = re.compile(
    r"(authorization|apikey|token|secret|password|passwd|cookie|"
    r"credential|privatekey|accesskey|xapikey|bearer)", re.IGNORECASE)

# A string shaped like a credential, wherever it appears. Order matters:
# prefix shapes first; the KEY=value line rule last (it is the widest and
# covers .env-style lines a read_file output carries).
_SECRET_VALUE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]{16,}"
    r"|\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|\bxox[abposr]-[A-Za-z0-9-]{8,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|(?i:(?:api[_-]?key|secret|token|password|passwd|authorization))"
    r"\s*[:=]\s*\S{8,})")

_plain_key = re.compile(r"[^A-Za-z]")


def redact(value):
    """A copy of `value` with every secret-named key's value and every
    credential-shaped string replaced by ***. Dicts, lists and tuples are
    walked; the input is never modified."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out[k] = (MASK if v not in (None, "") and _SECRET_KEY.search(_plain_key.sub("", str(k)))
                      else redact(v))
        return out
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(MASK, value)
    return value  # numbers, bools, None — nothing to mask

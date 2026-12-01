"""The loop — observe → reason → act → repeat, with two guardrails."""

from kiwi.loop.agent import LoopResult, Observer, error_text, run_loop
from kiwi.loop.trim import chain, shrink_seen

__all__ = ["LoopResult", "Observer", "error_text", "run_loop", "chain", "shrink_seen"]

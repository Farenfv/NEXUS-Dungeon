"""Request-local prompt accounting, without pretending estimates are a tokenizer.

A native counter must count the provider's fully rendered chat template (including
its generation prefix), not just tokenise the content strings. Injected test
counters remain labelled injected unless their caller explicitly supplies native
metadata. No tokenizer/model is downloaded by this module.
"""
from collections.abc import Callable
from dataclasses import dataclass
import math

MSG_OVERHEAD = 4
REPLY_SAFETY = 128
SENTENCE_FINISH_TOKENS = 48
FINISH_INSTRUCTION = (
    "Finish only the unfinished sentence in the preceding narration. Continue exactly where it ended, "
    "including any necessary leading space or remainder of a cut-off word. Do not repeat or rewrite "
    "any preceding text. Add no new scene beat, paragraph, explanation or heading. End the sentence "
    "and stop. Do not invent the player's actions, thoughts or dialogue. The original response target "
    "has been reached; this is a one-time allowance of at most 48 tokens, not a new turn."
)
SHORTENED = "\n[… shortened for context budget …]"


class ContextBudgetError(ValueError):
    """The unmodified instructions/latest player action cannot fit the window."""


def estimate_text(text: str) -> int:
    # English heuristic plus a deliberately conservative byte fallback for scripts
    # for which characters/3.5 badly undercounts. This is still NOT a guarantee.
    if text.isascii():
        return math.ceil(len(text) / 3.5)
    ascii_chars = len(text.encode("ascii", "ignore"))
    unicode_bytes = len(text.encode("utf-8")) - ascii_chars
    return math.ceil(ascii_chars / 3.5) + unicode_bytes


def estimate_messages(messages: list[dict]) -> int:
    return 3 + sum(estimate_text(m["content"]) + MSG_OVERHEAD for m in messages)


@dataclass(frozen=True)
class TokenCounter:
    count: Callable[[list[dict]], int] = estimate_messages
    name: str = ""
    mode: str = ""

    def __post_init__(self):
        estimated = self.count is estimate_messages
        if self.mode == "native" and estimated:
            raise ValueError("A native counter requires a real model/template counter, not the built-in estimate")
        if self.mode not in {"", "estimated", "injected", "native"}:
            raise ValueError("Unknown prompt counter mode")
        object.__setattr__(self, "name", self.name or ("utf8_chat_v1" if estimated else "custom"))
        object.__setattr__(self, "mode", self.mode or ("estimated" if estimated else "injected"))

    def __call__(self, messages: list[dict]) -> int:
        value = self.count(messages)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("A prompt counter must return a nonnegative integer")
        return value

    @property
    def method(self) -> str:
        return f"{self.mode}:{self.name}"

    def finish_overhead(self, messages: list[dict]) -> int:
        extra = [{"role": "assistant", "content": ""}, {"role": "user", "content": FINISH_INSTRUCTION}]
        return max(0, self(messages + extra) - self(messages))


def ensure_prompt_fits(messages: list[dict], context_tokens: int, output_tokens: int, *,
                       token_counter: TokenCounter | None = None, safety: int = REPLY_SAFETY) -> int:
    """Last-dispatch guard, including the ACTUAL returned narration for a finish.

    Raise rather than silently evict prompt text. Estimated mode promises only
    the accounting bound, not an exact provider/tokenizer guarantee.
    """
    counter = token_counter or TokenCounter()
    used = counter(messages)
    if used + output_tokens + safety > context_tokens:
        raise ContextBudgetError(f"Formatted prompt ({counter.method}) plus output reserve exceeds the context window")
    return used


def shorten_to_fit(text: str, fits: Callable[[str], bool], *, tail: bool = False) -> str:
    """Largest tested character slice that fits. Never split a Unicode codepoint.

    The predicate always measures the final formatted prompt, so wrappers and
    macro expansion cannot escape accounting. Native BPE counts need not be
    monotonic; binary search only sacrifices some utilisation, never the bound.
    """
    if fits(text):
        return text
    best = ""
    if not fits(best):
        return best
    lo, hi = 0, len(text)
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = (SHORTENED + "\n" + text[-mid:] if tail and mid else text[:mid] + SHORTENED) if mid else ""
        if fits(candidate):
            best, lo = candidate, mid + 1
        else:
            hi = mid - 1
    return best

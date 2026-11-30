"""Token counting for chunk sizing.

The default is a dependency-free, script-aware estimate: Latin-script characters
(Basic Latin through Latin Extended-B, which covers French) count 1/4 token each,
every other character (Arabic, CJK, ...) 1/2 token. Set TOKENIZER to a Hugging Face
tokenizer name to count with the embedding model's real tokenizer instead.
"""

import math
from collections.abc import Callable

_LATIN_END = 0x250  # end of Latin Extended-B


def estimate_tokens(text: str) -> int:
    latin = sum(1 for ch in text if ord(ch) < _LATIN_END)
    other = len(text) - latin
    return math.ceil(latin / 4 + other / 2)


def get_token_counter(name: str) -> Callable[[str], int]:
    if name == "estimate":
        return estimate_tokens
    try:
        from transformers import AutoTokenizer
    except ImportError as exc:  # pragma: no cover - depends on optional install
        raise RuntimeError(
            f"TOKENIZER={name!r} needs the 'transformers' package; install it or use 'estimate'"
        ) from exc
    tokenizer = AutoTokenizer.from_pretrained(name)

    def count(text: str) -> int:
        return len(tokenizer.encode(text, add_special_tokens=False))

    return count

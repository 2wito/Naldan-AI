"""Token counting and cost estimation."""
from functools import lru_cache

import tiktoken

from app.config import settings

ENCODING_NAME = "o200k_base"  # gpt-4o family tokenizer


@lru_cache(maxsize=1)
def _enc():
    return tiktoken.get_encoding(ENCODING_NAME)


def count_tokens(text: str) -> int:
    return len(_enc().encode(text))


def token_breakdown(text: str) -> list[str]:
    """Each token as a string. A Hebrew letter is 2 UTF-8 bytes, so a token may
    hold half a letter; decoding such a token alone yields the replacement char."""
    enc = _enc()
    return [enc.decode_single_token_bytes(t).decode("utf-8", errors="replace") for t in enc.encode(text)]


def chat_cost(input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * settings.price_chat_input + output_tokens * settings.price_chat_output) / 1e6


def embedding_cost(tokens: int) -> float:
    return tokens * settings.price_embedding / 1e6

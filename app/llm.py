"""LLM provider layer: Azure OpenAI, or a local mock when no endpoint is set.

Embeddings
- azure: text-embedding-3-small via the AzureOpenAI client
- mock:  hashed character 3-grams of the normalized text -> 1536-dim, L2-normalized.
         Not semantic, but similar wording gives similar vectors, so the whole
         pipeline (pgvector, HNSW, cosine, RRF) works for real without keys.
"""
import hashlib
from functools import lru_cache

import numpy as np

from app import hebrew
from app.config import EMBEDDING_DIM, settings
from app.tokens import count_tokens

NGRAM = 3


@lru_cache(maxsize=1)
def azure_client():
    from openai import AzureOpenAI

    return AzureOpenAI(
        azure_endpoint=settings.azure_endpoint,
        api_key=settings.azure_api_key,
        api_version=settings.azure_api_version,
        max_retries=3,  # 429s back off and retry (the SDK honours Retry-After)
    )


def _mock_embed(text: str) -> np.ndarray:
    vec = np.zeros(EMBEDDING_DIM, dtype=np.float32)
    for word in hebrew.tokenize(text):
        padded = f" {word} "
        for i in range(max(1, len(padded) - NGRAM + 1)):
            gram = padded[i : i + NGRAM]
            # md5 is stable across runs (Python's hash() is salted per process)
            h = int.from_bytes(hashlib.md5(gram.encode("utf-8")).digest()[:8], "little")
            sign = 1.0 if (h >> 63) & 1 else -1.0
            vec[h % EMBEDDING_DIM] += sign
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


def embed_texts(texts: list[str]) -> tuple[list[np.ndarray], int]:
    """Embed a batch. Returns (vectors, tokens used)."""
    if settings.provider == "mock":
        return [_mock_embed(t) for t in texts], sum(count_tokens(t) for t in texts)
    vectors: list[np.ndarray] = []
    tokens = 0
    for i in range(0, len(texts), 64):  # stay well under request limits
        resp = azure_client().embeddings.create(
            model=settings.embedding_deployment, input=texts[i : i + 64]
        )
        vectors.extend(np.array(d.embedding, dtype=np.float32) for d in resp.data)
        tokens += resp.usage.total_tokens
    return vectors, tokens


def embedding_signature() -> str:
    """Stored in meta: if it changes, stored vectors are incompatible -> re-ingest."""
    return f"{settings.provider}:{settings.embedding_model}:{EMBEDDING_DIM}"


# --- Chat ----------------------------------------------------------------------
# Both providers return the same normalized shape:
#   {"content": str|None, "tool_calls": [{"id","name","arguments"}], "usage": {"input","output"}, "estimated": bool}


class RateLimited(Exception):
    """The deployment's tokens-per-minute limit was hit, even after the SDK's retries."""


class ContentFiltered(Exception):
    """Azure's own content filter (e.g. Prompt Shields) refused the request: a platform-level defense layer."""


def chat(messages: list[dict], tools: list[dict] | None, response_format: dict, temperature: float,
         require_tool: bool | str = False) -> dict:
    if settings.provider == "mock":
        from app.mock_agent import mock_chat

        return mock_chat(messages, tools)

    kwargs = dict(
        model=settings.chat_deployment,
        messages=messages,
        temperature=temperature,
        response_format=response_format,
    )
    if tools:
        kwargs["tools"] = tools
        kwargs["parallel_tool_calls"] = False  # required for strict structured outputs
        if isinstance(require_tool, str):
            kwargs["tool_choice"] = {"type": "function", "function": {"name": require_tool}}
        elif require_tool:
            kwargs["tool_choice"] = "required"  # no answering from memory before retrieving
    import openai

    try:
        resp = azure_client().chat.completions.create(**kwargs)
    except openai.BadRequestError as e:
        if getattr(e, "code", None) == "content_filter" or "content_filter" in str(e):
            raise ContentFiltered(str(e)[:300]) from e
        raise
    except openai.RateLimitError as e:
        raise RateLimited(str(e)[:300]) from e
    msg = resp.choices[0].message
    return {
        "content": msg.content,
        "tool_calls": [
            {"id": tc.id, "name": tc.function.name, "arguments": tc.function.arguments}
            for tc in (msg.tool_calls or [])
        ],
        "usage": {"input": resp.usage.prompt_tokens, "output": resp.usage.completion_tokens},
        "estimated": False,
    }

import hashlib
import asyncio
import json
import math
import re
import threading
from functools import lru_cache
from types import SimpleNamespace
from typing import Protocol

import httpx

from app.config.settings import Settings, get_settings


class EmbeddingProvider(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbeddingProvider:
    """Deterministic local embeddings, usable without a second API provider.

    The implementation is deliberately replaceable through EmbeddingProvider. It
    uses word, CJK character and CJK bigram features so retrieval remains useful
    for both English and Chinese learning material.
    """

    def __init__(self, dimensions: int = 1536) -> None:
        self.dimensions = dimensions
        self.space = f"local-hashing-v1:{dimensions}"

    @staticmethod
    def _features(text: str) -> list[str]:
        folded = text.casefold()
        words = re.findall(r"[a-z0-9][a-z0-9_+#.-]*", folded)
        cjk_runs = re.findall(r"[\u4e00-\u9fff]+", folded)
        cjk = [char for run in cjk_runs for char in run]
        cjk += [run[index:index + 2] for run in cjk_runs for index in range(len(run) - 1)]
        return words + cjk

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimensions
        for feature in self._features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
            index = int.from_bytes(digest[:8], "big") % self.dimensions
            sign = 1.0 if digest[8] & 1 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm:
            vector = [value / norm for value in vector]
        return vector

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]


def embedding_space(provider: EmbeddingProvider) -> str:
    return getattr(provider, "space", f"{type(provider).__name__}:{getattr(provider, 'dimensions', 1536)}")


def validate_vectors(vectors, count: int, dimensions: int = 1536) -> list[list[float]]:
    if not isinstance(vectors, list) or len(vectors) != count:
        raise ValueError("embedding provider returned an unexpected vector count")
    result = []
    for vector in vectors:
        if not isinstance(vector, (list, tuple)) or len(vector) != dimensions:
            raise ValueError(f"embedding output must have the configured {dimensions} dimensions")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector):
            raise ValueError("embedding contains non-finite or non-numeric values")
        norm = math.sqrt(sum(v * v for v in vector))
        if not math.isfinite(norm) or norm == 0:
            raise ValueError("embedding model returned a zero or invalid vector")
        result.append([float(v / norm) for v in vector])
    return result


class ModelEmbeddingProvider:
    """A real embedding model; provider failures never fall back to hashing."""
    def __init__(self, settings: Settings):
        self.settings = settings
        self.dimensions = settings.embedding_dimensions
        # Include endpoint and query instruction, never credentials, in vector-space identity.
        identity = [settings.embedding_provider, settings.embedding_model, self.dimensions,
                    settings.embedding_base_url, settings.embedding_query_prefix,
                    settings.embedding_revision, settings.embedding_max_length]
        self.space = "model:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        self._model = None
        self._model_lock = threading.Lock()

    async def embed_query(self, text: str) -> list[float]:
        return (await self.embed([self.settings.embedding_query_prefix + text]))[0]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if any(not isinstance(t, str) or not t.strip() for t in texts):
            raise ValueError("embedding input must be nonempty text")
        if self.settings.embedding_provider == "sentence-transformers":
            return await asyncio.to_thread(self._encode_local, texts)
        cfg = self.settings
        if not cfg.embedding_base_url:
            raise ValueError("EMBEDDING_BASE_URL is required for openai-compatible embeddings")
        headers = {"Authorization": f"Bearer {cfg.embedding_api_key}"} if cfg.embedding_api_key else {}
        vectors = []
        async with httpx.AsyncClient(timeout=cfg.embedding_timeout_seconds) as client:
            for start in range(0, len(texts), cfg.embedding_batch_size):
                batch = texts[start:start + cfg.embedding_batch_size]
                payload = {"model": cfg.embedding_model, "input": batch, "encoding_format": "float"}
                if cfg.embedding_send_dimensions:
                    payload["dimensions"] = self.dimensions
                try:
                    response = await client.post(cfg.embedding_base_url.rstrip('/') + '/embeddings', json=payload, headers=headers)
                    response.raise_for_status()
                    data = response.json()['data']
                    if sorted(row['index'] for row in data) != list(range(len(batch))):
                        raise ValueError("embedding response has missing or duplicate indices")
                    vectors.extend(validate_vectors([row['embedding'] for row in sorted(data, key=lambda r: r['index'])], len(batch), self.dimensions))
                except (httpx.HTTPError, KeyError, TypeError) as exc:
                    raise RuntimeError(f"Embedding request failed ({type(exc).__name__}); no hashing fallback") from None
        return vectors

    def _encode_local(self, texts):
        with self._model_lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer
                cfg = self.settings
                self._model = SentenceTransformer(
                    cfg.embedding_model, device=None if cfg.embedding_device == 'auto' else cfg.embedding_device,
                    revision=cfg.embedding_revision, cache_folder=cfg.embedding_cache_dir,
                    local_files_only=cfg.embedding_local_files_only, trust_remote_code=cfg.embedding_trust_remote_code)
                dimension_method = getattr(self._model, 'get_embedding_dimension', None) or self._model.get_sentence_embedding_dimension
                dimension = dimension_method()
                if dimension != self.dimensions:
                    self._model = None
                    raise ValueError(f'Local model dimension {dimension} does not match configured {self.dimensions}')
                self._model.max_seq_length = min(cfg.embedding_max_length, self._model.max_seq_length)
            values = self._model.encode(texts, batch_size=self.settings.embedding_batch_size,
                                        normalize_embeddings=True, show_progress_bar=False)
        return validate_vectors(values.tolist(), len(texts), self.dimensions)


@lru_cache(maxsize=4)
def _model_provider(config_json: str) -> ModelEmbeddingProvider:
    return ModelEmbeddingProvider(SimpleNamespace(**json.loads(config_json)))


def get_embedding_provider() -> EmbeddingProvider:
    settings = get_settings()
    if settings.embedding_provider == "hashing":
        return HashingEmbeddingProvider(settings.embedding_dimensions)
    # Reuse loaded local weights across indexing and query requests.
    config = {k: v for k, v in settings.model_dump().items() if k.startswith('embedding_')}
    return _model_provider(json.dumps(config, sort_keys=True))

"""向量化：优先调用 OpenAI 兼容的 /embeddings 接口；未配置时使用本地词法向量。

说明：本地词法向量（字符二元组哈希）不具语义能力，仅用于开发/测试与离线演示；
生产环境请配置 EMBEDDING_BASE_URL（OpenAI、通义、bge-m3 / vLLM 等均可）。
"""

from __future__ import annotations

import hashlib
import logging
import re

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

_LOCAL_DIM = 512


class EmbeddingError(RuntimeError):
    pass


def hash_embedding(text: str, dim: int = _LOCAL_DIM) -> list[float]:
    """字符二元组哈希 + L2 归一化：相同/相近措辞可被检索到。"""
    cleaned = re.sub(r"\s+", "", text.lower())
    vector = [0.0] * dim
    if len(cleaned) == 1:
        cleaned = f"{cleaned} "
    for index in range(max(len(cleaned) - 1, 1)):
        gram = cleaned[index : index + 2]
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
        vector[int.from_bytes(digest[:4], "little") % dim] += 1.0
    norm = sum(value * value for value in vector) ** 0.5
    if norm == 0:
        return vector
    return [value / norm for value in vector]


class Embedder:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @property
    def mode(self) -> str:
        return "remote" if self.settings.embedding_configured else "local-hash"

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if not self.settings.embedding_configured:
            return [hash_embedding(text) for text in texts]
        return await self._embed_remote(texts)

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self.embed([text])
        return vectors[0]

    async def _embed_remote(self, texts: list[str]) -> list[list[float]]:
        url = f"{self.settings.embedding_url.rstrip('/')}/embeddings"
        headers = {"Content-Type": "application/json"}
        if self.settings.embedding_key:
            headers["Authorization"] = f"Bearer {self.settings.embedding_key}"

        vectors: list[list[float]] = []
        async with httpx.AsyncClient(timeout=60) as client:
            for start in range(0, len(texts), 64):
                batch = texts[start : start + 64]
                try:
                    response = await client.post(
                        url,
                        headers=headers,
                        json={"model": self.settings.embedding_model, "input": batch},
                    )
                    response.raise_for_status()
                    payload = response.json()
                except (httpx.HTTPError, ValueError) as exc:
                    raise EmbeddingError(f"向量服务调用失败: {exc}") from exc

                items = sorted(payload.get("data", []), key=lambda item: item.get("index", 0))
                if len(items) != len(batch):
                    raise EmbeddingError("向量服务返回数量与输入不一致")
                vectors.extend(item["embedding"] for item in items)
        return vectors

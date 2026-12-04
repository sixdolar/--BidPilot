"""向量检索：SQLite 中直接保存向量，Python 端做余弦相似度（中小规模足够）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rag.embeddings import Embedder
from app.db.models import Chunk, Document

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Hit:
    document_id: str
    document_title: str
    content: str
    score: float


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = sum(a * a for a in left) ** 0.5
    right_norm = sum(b * b for b in right) ** 0.5
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


async def search_chunks(
    db: AsyncSession,
    embedder: Embedder,
    *,
    tenant_id: str,
    query: str,
    top_k: int = 4,
) -> list[Hit]:
    query_vector = await embedder.embed_query(query)

    rows = (
        await db.execute(
            select(Chunk, Document.title)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.tenant_id == tenant_id)
            .where(Chunk.embedding.is_not(None))
        )
    ).all()

    scored: list[Hit] = []
    for chunk, document_title in rows:
        vector = chunk.embedding or []
        if len(vector) != len(query_vector):
            # 切换向量服务后维度不一致的旧数据直接跳过
            continue
        score = _cosine(query_vector, vector)
        scored.append(
            Hit(
                document_id=chunk.document_id,
                document_title=document_title,
                content=chunk.content,
                score=round(score, 4),
            )
        )

    scored.sort(key=lambda hit: hit.score, reverse=True)
    return [hit for hit in scored[:top_k] if hit.score > 0.0]


def format_hits(hits: list[Hit]) -> str:
    if not hits:
        return "知识库中没有检索到相关内容。"
    blocks = []
    for index, hit in enumerate(hits, start=1):
        blocks.append(f"[{index}] 来自《{hit.document_title}》（相关度 {hit.score:.2f}）\n{hit.content}")
    return "\n\n".join(blocks)

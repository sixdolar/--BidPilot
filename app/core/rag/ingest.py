"""文档入库：解析文本 → 切分 → 向量化 → 落库。"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.rag.chunking import split_text
from app.core.rag.embeddings import Embedder, EmbeddingError
from app.db.models import Chunk, Document

logger = logging.getLogger(__name__)

_TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".json", ".log", ".yaml", ".yml"}


class UnsupportedDocument(ValueError):
    pass


def decode_document(data: bytes, filename: str, mime: str) -> str:
    suffix = Path(filename).suffix.lower()
    if mime and not (mime.startswith("text/") or mime in {"application/json"}):
        if suffix not in _TEXT_SUFFIXES:
            raise UnsupportedDocument("目前仅支持纯文本类文档（txt / md / csv / json / log）")
    if suffix and suffix not in _TEXT_SUFFIXES and not mime.startswith("text/"):
        raise UnsupportedDocument("目前仅支持纯文本类文档（txt / md / csv / json / log）")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnsupportedDocument("文件不是 UTF-8 编码，请转码后再上传") from exc


async def ingest_document(
    db: AsyncSession,
    settings: Settings,
    embedder: Embedder,
    *,
    tenant_id: str,
    user_id: str | None,
    title: str,
    filename: str,
    mime: str,
    data: bytes,
) -> Document:
    text = decode_document(data, filename, mime)
    pieces = split_text(text, settings.rag_chunk_size, settings.rag_chunk_overlap)
    if not pieces:
        raise UnsupportedDocument("文档内容为空")

    document = Document(
        tenant_id=tenant_id,
        uploaded_by=user_id,
        title=title or Path(filename).stem or "未命名文档",
        filename=filename,
        mime=mime or "text/plain",
        size_bytes=len(data),
        status="processing",
    )
    db.add(document)
    await db.flush()

    try:
        vectors = await embedder.embed(pieces)
    except EmbeddingError:
        document.status = "failed"
        document.error = "向量化失败，请检查 EMBEDDING_BASE_URL 配置"
        await db.commit()
        raise

    for ordinal, (piece, vector) in enumerate(zip(pieces, vectors, strict=True)):
        db.add(
            Chunk(
                document_id=document.id,
                tenant_id=tenant_id,
                ordinal=ordinal,
                content=piece,
                embedding=vector,
            )
        )
    document.chunk_count = len(pieces)
    document.status = "ready"
    await db.commit()
    await db.refresh(document)
    logger.info("文档入库完成: %s (%d 片)", document.title, document.chunk_count)
    return document

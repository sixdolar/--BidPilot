"""知识库：文档上传（自动切分+向量化）、列表、删除、检索。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, client_ip, get_current_user, get_db, get_embedder, get_settings_dep
from app.config import Settings
from app.core.rag.embeddings import Embedder, EmbeddingError
from app.core.rag.ingest import UnsupportedDocument, ingest_document
from app.core.rag.store import search_chunks
from app.db.models import Document
from app.schemas.documents import DocumentOut, SearchHit, SearchRequest, SearchResponse
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["知识库"])


@router.post("", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    embedder: Embedder = Depends(get_embedder),
) -> DocumentOut:
    max_bytes = settings.rag_max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"文件超过 {settings.rag_max_upload_mb} MB 限制",
        )
    if not data:
        raise HTTPException(status_code=400, detail="文件为空")

    try:
        document = await ingest_document(
            db,
            settings,
            embedder,
            tenant_id=user.tenant_id,
            user_id=user.id,
            title=title.strip(),
            filename=file.filename or "upload.txt",
            mime=file.content_type or "text/plain",
            data=data,
        )
    except UnsupportedDocument as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except EmbeddingError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    target_dir = settings.upload_dir / user.tenant_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{document.id}{Path(file.filename or '').suffix.lower()}"
    await asyncio.to_thread(target.write_bytes, data)

    await record_audit(
        db,
        action="document.upload",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="document",
        resource_id=document.id,
        ip=client_ip(request),
        detail={"title": document.title, "size": document.size_bytes, "chunks": document.chunk_count},
    )
    await db.commit()
    return DocumentOut.model_validate(document)


@router.get("", response_model=list[DocumentOut])
async def list_documents(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[DocumentOut]:
    rows = (
        await db.execute(
            select(Document).where(Document.tenant_id == user.tenant_id).order_by(Document.created_at.desc()).limit(200)
        )
    ).scalars()
    return [DocumentOut.model_validate(document) for document in rows]


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: str,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    document = await db.scalar(select(Document).where(Document.id == document_id, Document.tenant_id == user.tenant_id))
    if document is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    title = document.title
    await db.delete(document)
    await record_audit(
        db,
        action="document.delete",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="document",
        resource_id=document_id,
        ip=client_ip(request),
        detail={"title": title},
    )
    await db.commit()


@router.post("/search", response_model=SearchResponse)
async def search_documents(
    body: SearchRequest,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    embedder: Embedder = Depends(get_embedder),
) -> SearchResponse:
    try:
        hits = await search_chunks(db, embedder, tenant_id=user.tenant_id, query=body.query, top_k=body.top_k)
    except EmbeddingError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return SearchResponse(
        query=body.query,
        hits=[
            SearchHit(
                document_id=hit.document_id,
                document_title=hit.document_title,
                content=hit.content,
                score=hit.score,
            )
            for hit in hits
        ],
    )

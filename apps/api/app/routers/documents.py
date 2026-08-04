"""Document endpoints.

``POST`` uploads a PDF: store the bytes, create the document (status
``indexing``), and enqueue an ingestion job. ``GET`` list/detail return the
requesting user's own documents; ``DELETE`` soft-deletes; ``POST .../reindex``
re-enqueues ingestion. Reads are scoped by business AND uploader, and hide
soft-deleted docs - except ``.../tree`` and ``.../file``, which resolve a
soft-deleted document so past citations still open.
"""

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy.orm import Session

from app import repository
from app.db import get_db
from app.identity import Identity, get_identity, get_provisioned_identity
from app.queue import DbJobQueue
from app.schemas import DocumentOut, DocumentTreeOut
from app.storage import ObjectStorage, get_storage

router = APIRouter(prefix="/documents", tags=["documents"])

_MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MiB

_DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


def _validate_upload(upload: UploadFile, data: bytes) -> None:
    """Trust-boundary checks on the uploaded file.

    Accepts PDF (text or scanned - the engine OCRs scans) and Word ``.docx``
    (the engine converts to PDF). Each format is matched by extension or
    content-type, then confirmed by magic bytes so a mislabeled file is rejected:
    ``%PDF-`` for PDF, the ZIP local-file header for a .docx container.
    """
    if not data:
        raise HTTPException(400, "empty upload")
    if len(data) > _MAX_UPLOAD_BYTES:
        raise HTTPException(413, "file exceeds 50 MiB limit")
    name = (upload.filename or "").lower()
    content_type = upload.content_type or ""
    if name.endswith(".pdf") or content_type == "application/pdf":
        if not data.startswith(b"%PDF-"):
            raise HTTPException(415, "file is not a valid PDF")
        return
    if name.endswith(".docx") or content_type == _DOCX_CONTENT_TYPE:
        if not data.startswith(b"PK\x03\x04"):  # ZIP header; a .docx is a ZIP.
            raise HTTPException(415, "file is not a valid .docx")
        return
    raise HTTPException(415, "only PDF and Word (.docx) uploads are accepted")


@router.post("", response_model=DocumentOut, status_code=201)
def create_document(
    file: UploadFile = File(...),
    identity: Identity = Depends(get_provisioned_identity),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_storage),
) -> DocumentOut:
    data = file.file.read()
    _validate_upload(file, data)

    document_id = uuid.uuid4()
    safe_name = (file.filename or "document.pdf").rsplit("/", 1)[-1]
    s3_key = f"{identity.business_id}/{document_id}/{safe_name}"
    storage.put(s3_key, data)

    doc = repository.create_document(
        db,
        business_id=identity.business_id,
        uploaded_by=identity.user_id,
        filename=safe_name,
        s3_key=s3_key,
    )
    DbJobQueue().enqueue(db, doc.id)
    db.commit()
    db.refresh(doc)
    return doc


@router.get("", response_model=list[DocumentOut])
def list_documents(
    identity: Identity = Depends(get_identity), db: Session = Depends(get_db)
) -> list[DocumentOut]:
    return repository.list_documents(db, identity.business_id, identity.user_id)


@router.get("/{document_id}", response_model=DocumentOut)
def get_document(
    document_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
) -> DocumentOut:
    doc = repository.get_document(
        db, identity.business_id, identity.user_id, document_id
    )
    if doc is None:
        raise HTTPException(404, "document not found")
    return doc


@router.delete("/{document_id}", status_code=204)
def delete_document(
    document_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
) -> Response:
    """Soft-deletes the owner's document (sets ``deleted_at``). The row, tree,
    and stored file survive so past citations keep resolving; no reindex."""
    doc = repository.soft_delete_document(
        db, identity.business_id, identity.user_id, document_id
    )
    if doc is None:
        raise HTTPException(404, "document not found")
    db.commit()
    return Response(status_code=204)


@router.post("/{document_id}/reindex", response_model=DocumentOut)
def reindex_document(
    document_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
) -> DocumentOut:
    """Resets the owner's document to ``indexing`` and enqueues a fresh job."""
    doc = repository.reset_for_reindex(
        db, identity.business_id, identity.user_id, document_id
    )
    if doc is None:
        raise HTTPException(404, "document not found")
    DbJobQueue().reset(db, doc.id)
    db.commit()
    db.refresh(doc)
    return doc


@router.get("/{document_id}/tree", response_model=DocumentTreeOut)
def get_document_tree(
    document_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
) -> DocumentTreeOut:
    tree = repository.get_document_tree(
        db, identity.business_id, identity.user_id, document_id
    )
    if tree is None:
        raise HTTPException(404, "document tree not found")
    return tree


@router.get("/{document_id}/file")
def get_document_file(
    document_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
    storage: ObjectStorage = Depends(get_storage),
) -> Response:
    # include_deleted: citations must open the PDF even after soft-delete.
    doc = repository.get_document(
        db, identity.business_id, identity.user_id, document_id, include_deleted=True
    )
    if doc is None:
        raise HTTPException(404, "document not found")
    # Serve the engine's text-bearing PDF for a converted/OCR'd source; fall back
    # to the original upload (a text PDF is already viewable). Either way /file
    # returns a real PDF so the viewer renders and highlights citations.
    file_key = doc.viewable_s3_key or doc.s3_key
    try:
        data = storage.get(file_key)
    except (OSError, KeyError):
        raise HTTPException(404, "document file not found")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{doc.filename}"'},
    )

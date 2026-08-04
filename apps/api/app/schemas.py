"""Request/response Pydantic models - the frozen v1 API contract shapes."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models import DocumentStatus


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    status: DocumentStatus
    page_count: int | None
    created_at: datetime


class DocumentTreeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: uuid.UUID
    tree: dict
    created_at: datetime


class SessionCreate(BaseModel):
    title: str | None = None


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str | None
    created_at: datetime


class ReferenceOut(BaseModel):
    """One citation. ``match`` says how it was found - ``lexical`` or
    ``filename`` for a proven literal hit, ``structural`` for the engine's own
    reasoning over the tree - so the UI can distinguish proof from inference.
    ``snippet`` is the matching page text where there is one."""

    model_config = ConfigDict(from_attributes=True)

    document_id: uuid.UUID
    node_id: str
    page_start: int | None
    page_end: int | None
    snippet: str | None
    match: str | None


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: str
    content: str
    created_at: datetime
    references: list[ReferenceOut] = []


class ChatRequest(BaseModel):
    """A chat turn. ``session_id`` continues an existing session; omit it to
    start a new one. ``doc_ids`` scopes the answer to those documents; omit to
    search all of the user's ready documents."""

    content: str = Field(min_length=1)
    session_id: uuid.UUID | None = None
    doc_ids: list[uuid.UUID] | None = None

    @field_validator("content")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("content must not be blank")
        return stripped

"""Chat session endpoints. All reads and writes are owner-scoped (business +
user): a user sees and continues only their own sessions and messages."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app import repository
from app.db import get_db
from app.identity import Identity, get_identity, get_provisioned_identity
from app.schemas import MessageOut, SessionCreate, SessionOut

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.get("", response_model=list[SessionOut])
def list_sessions(
    identity: Identity = Depends(get_identity), db: Session = Depends(get_db)
) -> list[SessionOut]:
    return repository.list_sessions(db, identity.business_id, identity.user_id)


@router.post("", response_model=SessionOut, status_code=201)
def create_session(
    payload: SessionCreate,
    identity: Identity = Depends(get_provisioned_identity),
    db: Session = Depends(get_db),
) -> SessionOut:
    session = repository.create_session(
        db, identity.business_id, identity.user_id, payload.title
    )
    db.commit()
    db.refresh(session)
    return session


@router.delete("/{session_id}", status_code=204)
def delete_session(
    session_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
) -> Response:
    """Soft-deletes the caller's own session (sets ``deleted_at``). The row and
    its messages/references survive; the session just stops appearing in the
    owner's list. 404 if it is not this user's session."""
    session = repository.soft_delete_session(
        db, identity.business_id, identity.user_id, session_id
    )
    if session is None:
        raise HTTPException(404, "session not found")
    db.commit()
    return Response(status_code=204)


@router.get("/{session_id}/messages", response_model=list[MessageOut])
def list_messages(
    session_id: uuid.UUID,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
) -> list[MessageOut]:
    messages = repository.list_messages(
        db, identity.business_id, identity.user_id, session_id
    )
    if messages is None:
        raise HTTPException(404, "session not found")
    return messages

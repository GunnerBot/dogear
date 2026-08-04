"""Tenancy identity resolution.

A request's ``business_id`` and ``user_id`` are resolved behind an
``IdentityProvider`` protocol so a real IdP can replace the header stub later
without touching call sites. Endpoints depend on ``get_identity``.
"""

import uuid
from typing import Protocol

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import models
from app.db import get_db


class Identity(BaseModel):
    business_id: uuid.UUID
    user_id: uuid.UUID


class IdentityProvider(Protocol):
    def resolve(self, request: Request) -> Identity: ...


class HeaderIdentityProvider:
    """Reads identity from ``X-Business-Id`` / ``X-User-Id`` request headers.

    ponytail: header stub for Phase 0; swap for a real IdP by implementing
    IdentityProvider and rebinding ``_provider`` below.
    """

    def resolve(self, request: Request) -> Identity:
        business_id = _require_uuid(request, "X-Business-Id")
        user_id = _require_uuid(request, "X-User-Id")
        return Identity(business_id=business_id, user_id=user_id)


def _require_uuid(request: Request, header: str) -> uuid.UUID:
    raw = request.headers.get(header)
    if not raw:
        raise HTTPException(status_code=401, detail=f"missing {header} header")
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"invalid {header} header")


_provider: IdentityProvider = HeaderIdentityProvider()


def get_identity(request: Request) -> Identity:
    return _provider.resolve(request)


def _provision_identity(db: Session, identity: Identity) -> None:
    """Auth stub: get-or-create the ``business``/``user`` rows for the header
    ids so a first-time tenant works end to end without manual seeding.

    ponytail: idempotent get-or-create keyed on the header ids; a real IdP
    would own provisioning (and its placeholder ``name``/``email``). Flushes
    into the request session so the endpoint's own commit persists the rows.
    Two concurrent first-writes for the same id could race to insert - fine for
    a dev stub; real provisioning gets a unique constraint / upsert.
    """
    if db.get(models.Business, identity.business_id) is None:
        db.add(
            models.Business(
                id=identity.business_id,
                name=f"Demo {str(identity.business_id)[:8]}",
            )
        )
    if db.get(models.User, identity.user_id) is None:
        db.add(
            models.User(
                id=identity.user_id,
                business_id=identity.business_id,
                email=f"{identity.user_id}@example.invalid",
            )
        )
    db.flush()


def get_provisioned_identity(
    request: Request, db: Session = Depends(get_db)
) -> Identity:
    """Identity dependency for write paths: resolves identity, then ensures its
    tenant rows exist. Reads use ``get_identity`` (no provisioning needed)."""
    identity = _provider.resolve(request)
    _provision_identity(db, identity)
    return identity

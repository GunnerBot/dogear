"""Ingestion job queue behind an interface.

The queue owns the ``ingestion_job`` table: enqueue inserts a queued job, and
``claim_next`` atomically hands the oldest runnable job to a worker. A DB-backed
implementation ships now; an SQS-backed one swaps in later behind the same
``JobQueue`` protocol.

Jobs are system-internal (keyed by ``document_id``, not tenant-scoped): the
worker is a trusted actor, not a tenant request, so these queries deliberately
live outside the tenancy-scoped ``repository``.
"""

import uuid
from typing import Protocol

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import IngestionJob

# Job lifecycle states (ingestion_job.status is a free String column).
QUEUED = "queued"
RUNNING = "running"
DONE = "done"
FAILED = "failed"


class JobQueue(Protocol):
    def enqueue(self, db: Session, document_id: uuid.UUID) -> IngestionJob: ...

    def claim_next(self, db: Session) -> IngestionJob | None: ...


class DbJobQueue:
    """DB-backed queue over the ``ingestion_job`` table."""

    def enqueue(self, db: Session, document_id: uuid.UUID) -> IngestionJob:
        job = IngestionJob(document_id=document_id, status=QUEUED, attempts=0)
        db.add(job)
        db.flush()
        return job

    def reset(self, db: Session, document_id: uuid.UUID) -> IngestionJob:
        """Drops any existing jobs for the document and enqueues a fresh one
        (reindex): clears stale terminal jobs so the queue holds a single
        runnable job per re-index."""
        db.execute(delete(IngestionJob).where(IngestionJob.document_id == document_id))
        return self.enqueue(db, document_id)

    def claim_next(self, db: Session) -> IngestionJob | None:
        """Atomically claims the oldest queued job, commits it RUNNING, returns it.

        ``SELECT ... FOR UPDATE SKIP LOCKED`` locks the chosen row and makes
        concurrent workers skip it rather than block, so N workers each grab a
        distinct job and never claim the same one (a no-op on SQLite, which
        renders no locking clause and serializes writers anyway). The RUNNING
        transition is committed inside the claim: the job leaves the ``queued``
        set at once, so it stays invisible to other workers via the status
        filter even after the row lock releases - the lock is held only for the
        brief claim, not the minutes-long index call that follows.
        """
        stmt = (
            select(IngestionJob)
            .where(IngestionJob.status == QUEUED)
            .order_by(IngestionJob.created_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        job = db.scalar(stmt)
        if job is None:
            return None
        job.status = RUNNING
        db.commit()
        return job

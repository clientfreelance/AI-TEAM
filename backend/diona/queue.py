"""Durable job queue on PostgreSQL: leases, heartbeats, bounded retries, dead letters."""
import random
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .db import now
from .events import incident, redact
from .models import Job

LEASE = timedelta(minutes=5)


class Defer(Exception):
    """Run again later without consuming an attempt (e.g. kill switch on)."""

    def __init__(self, seconds: int, reason: str):
        super().__init__(reason)
        self.seconds = seconds


def enqueue(db: Session, kind: str, payload: dict, *, key: str | None = None, priority: int = 50,
            run_at: datetime | None = None, max_attempts: int = 4) -> int | None:
    """Returns the new job id, or None when the idempotency key already exists."""
    stmt = insert(Job).values(kind=kind, payload=payload, idempotency_key=key, priority=priority,
                              run_at=run_at or now(), max_attempts=max_attempts,
                              status="queued", attempts=0, created_at=now())
    stmt = stmt.on_conflict_do_nothing(index_elements=["idempotency_key"]).returning(Job.id)
    return db.execute(stmt).scalar()


def claim(db: Session, worker: str) -> Job | None:
    job = db.execute(
        select(Job).where(Job.status == "queued", Job.run_at <= now())
        .order_by(Job.priority.desc(), Job.run_at, Job.id)
        .limit(1).with_for_update(skip_locked=True)
    ).scalar()
    if job:
        job.status, job.lease_owner, job.lease_expires_at = "leased", worker, now() + LEASE
        job.attempts += 1
    return job


def heartbeat(db: Session, job_id: int, worker: str):
    db.execute(update(Job).where(Job.id == job_id, Job.lease_owner == worker)
               .values(lease_expires_at=now() + LEASE))


def complete(db: Session, job_id: int, worker: str):
    db.execute(update(Job).where(Job.id == job_id, Job.lease_owner == worker)
               .values(status="done", lease_owner=None, lease_expires_at=None))


def fail(db: Session, job_id: int, worker: str, error: Exception):
    job = db.get(Job, job_id, with_for_update=True)
    if not job or job.lease_owner != worker:
        return
    job.lease_owner = job.lease_expires_at = None
    job.last_error = redact(str(error))[:2000]
    if isinstance(error, Defer):
        job.attempts -= 1
        job.status, job.run_at = "queued", now() + timedelta(seconds=error.seconds)
    elif job.attempts >= job.max_attempts:
        job.status = "dead"
        incident(db, f"queue:{job.kind}", f"job {job.id} dead-lettered: {job.last_error}")
    else:
        backoff = min(3600, 15 * 2 ** job.attempts) * random.uniform(0.8, 1.2)
        job.status, job.run_at = "queued", now() + timedelta(seconds=backoff)


def reap(db: Session) -> int:
    """Return jobs whose worker died to the queue."""
    stale = db.execute(select(Job).where(Job.status == "leased", Job.lease_expires_at < now())
                       .with_for_update(skip_locked=True)).scalars().all()
    for job in stale:
        job.lease_owner = job.lease_expires_at = None
        job.status = "dead" if job.attempts >= job.max_attempts else "queued"
        job.last_error = "worker lease expired"
        incident(db, f"queue:{job.kind}", "worker lease expired; job recovered")
    return len(stale)

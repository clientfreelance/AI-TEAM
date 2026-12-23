import re

from sqlalchemy.orm import Session

from .models import Activity, Incident

_SECRET = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|Bearer\s+\S+|access_token=[^&\s]+|AIza[0-9A-Za-z_\-]{20,})")


def redact(text: str) -> str:
    return _SECRET.sub("[redacted]", text)


def log(db: Session, actor: str, kind: str, message: str, level: str = "info", **data):
    db.add(Activity(actor=actor, kind=kind, message=redact(message)[:2000], level=level, data=data))


def incident(db: Session, component: str, message: str):
    message = redact(message)[:1000]
    existing = db.query(Incident).filter_by(component=component, message=message, status="open").first()
    if existing:
        existing.count += 1
    else:
        db.add(Incident(component=component, message=message))
        log(db, "SENTINEL", "incident", f"{component}: {message}", level="error")

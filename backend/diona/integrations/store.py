"""Encrypted credential storage and verification status."""
from sqlalchemy.orm import Session

from ..db import now
from ..events import log, redact
from ..models import Integration
from ..security import decrypt, encrypt
from .providers import ADAPTERS, Adapter


def save(db: Session, provider: str, creds: dict, actor: str):
    row = db.get(Integration, provider) or Integration(provider=provider)
    row.secret, row.status, row.last_error = encrypt(creds), "configured", ""
    db.add(row)
    log(db, actor, "integration", f"Credentials saved for {provider} (not yet verified)")


def adapter(db: Session, provider: str, require_verified: bool = True) -> Adapter:
    row = db.get(Integration, provider)
    if not row or not row.secret:
        raise LookupError(f"{provider} is not connected")
    if require_verified and row.status != "verified":
        raise LookupError(f"{provider} has not passed its connection test")
    return ADAPTERS[provider](decrypt(row.secret))


def test(db: Session, provider: str) -> tuple[bool, str]:
    row = db.get(Integration, provider)
    try:
        identity = adapter(db, provider, require_verified=False).test()
        row.status, row.last_error = "verified", ""
        ok, detail = True, f"Connected as {identity}"
    except Exception as e:  # any failure means "not working"
        ok, detail = False, redact(str(e))[:500]
        if row:
            row.status, row.last_error = "error", detail
    if row:
        row.last_tested_at = now()
    log(db, "SENTINEL", "integration", f"Test {provider}: {detail}", level="info" if ok else "warn")
    return ok, detail

"""Encrypted credential storage and verification status."""
import time

from sqlalchemy.orm import Session

from ..db import now, session_scope
from ..events import log, redact
from ..models import Integration
from ..security import decrypt, encrypt
from . import oauth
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
    creds = decrypt(row.secret)
    if creds.get("refresh_token") and creds.get("expires_at", float("inf")) < time.time() + 120:
        creds = _refresh(provider)
    return ADAPTERS[provider](creds)


def _refresh(provider: str) -> dict:
    """Refresh tokens rotate, so the new pair is committed at once, in its own locked transaction."""
    with session_scope() as db:
        row = db.get(Integration, provider, with_for_update=True)
        creds = decrypt(row.secret)
        if creds.get("expires_at", 0) < time.time() + 120:  # another worker may have just done it
            creds |= oauth.refresh(provider, creds["refresh_token"])
            row.secret = encrypt(creds)
        return creds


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

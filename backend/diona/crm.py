import re
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from .events import log
from .models import Lead, LeadKey, Suppression

STAGES = ["discovered", "researched", "qualified", "outreach_prepared", "contacted", "responded",
          "interested", "demo_scheduled", "pilot", "onboarded"]
TERMINAL = ["closed", "not_interested", "do_not_contact"]
SHARED_HOSTS = {"instagram.com", "facebook.com", "linktr.ee", "google.com", "sites.google.com", "wa.me",
                "youtube.com", "x.com", "linkedin.com", "indiamart.com", "justdial.com"}


def identity_keys(name: str, city: str, website: str, email: str, phone: str, socials: dict) -> list[str]:
    keys = []
    if website:
        parsed = urlparse(website if "//" in website else f"https://{website}")
        host = (parsed.hostname or "").removeprefix("www.")
        if host in SHARED_HOSTS:
            if parsed.path.strip("/"):
                keys.append(f"url:{host}/{parsed.path.strip('/').lower()}")
        elif host:
            keys.append(f"domain:{host}")
    if email:
        keys.append(f"email:{email.strip().lower()}")
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) >= 8:
        keys.append(f"phone:{digits[-10:]}")
    for network, handle in (socials or {}).items():
        handle = str(handle).rstrip("/").rsplit("/", 1)[-1].lstrip("@").lower()
        if handle:
            keys.append(f"{network.lower()}:{handle}")
    slug = re.sub(r"[^a-z0-9]", "", name.lower())
    if slug:
        keys.append(f"name:{slug}:{city.strip().lower()}")
    return keys


def upsert_lead(db: Session, *, sandbox: bool = False, actor: str = "SCOUT", **fields) -> tuple[Lead, bool]:
    keys = identity_keys(fields.get("name", ""), fields.get("city", ""), fields.get("website", ""),
                         fields.get("email", ""), fields.get("phone", ""), fields.get("socials", {}))
    if not keys:
        raise ValueError("a lead needs a name or contact identity")
    match = db.query(LeadKey).filter(LeadKey.key.in_(keys)).first()
    if match:
        lead, is_new = db.get(Lead, match.lead_id), False
        for field, value in fields.items():  # fill gaps only, never overwrite known data
            if value and not getattr(lead, field):
                setattr(lead, field, value)
    else:
        lead, is_new = Lead(sandbox=sandbox, **fields), True
        db.add(lead)
    db.flush()
    for key in keys:
        if not db.get(LeadKey, key[:300]):
            db.add(LeadKey(key=key[:300], lead_id=lead.id))
    db.flush()
    if is_new:
        log(db, actor, "lead", f"New lead: {lead.name} ({lead.city})", lead_id=lead.id)
    return lead, is_new


def advance(db: Session, lead: Lead, stage: str, actor: str):
    """Move forward through the pipeline; terminal states are sticky."""
    if stage not in STAGES + TERMINAL:
        raise ValueError(f"unknown stage {stage}")
    if lead.stage in TERMINAL and stage != "do_not_contact":
        return
    if stage in STAGES and lead.stage in STAGES and STAGES.index(stage) <= STAGES.index(lead.stage):
        return
    log(db, actor, "lead", f"{lead.name}: {lead.stage} → {stage}", lead_id=lead.id)
    lead.stage = stage


def normalise_contact(value: str) -> str:
    value = value.strip().lower()
    if re.fullmatch(r"\+?[\d\s\-()]{8,}", value):
        return re.sub(r"\D", "", value)[-10:]
    return value


def suppress(db: Session, value: str, reason: str):
    value = normalise_contact(value)
    if value and not db.get(Suppression, value):
        db.add(Suppression(value=value, reason=reason[:300]))
        db.flush()


def is_suppressed(db: Session, *values: str) -> bool:
    return any(db.get(Suppression, normalise_contact(v)) for v in values if v)


def opt_out(db: Session, lead: Lead, reason: str, actor: str, stage: str = "do_not_contact"):
    for value in (lead.email, lead.phone, *[str(v) for v in lead.socials.values()]):
        if value:
            suppress(db, value, reason)
    advance(db, lead, stage, actor)
    lead.next_action = "None: do not contact"

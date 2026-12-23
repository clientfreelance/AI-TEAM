"""Deterministic quality and compliance checks. Runs on every outbound action, at proposal and at send."""
import re
from datetime import timedelta

from sqlalchemy.orm import Session

from .db import now
from .models import Action, Asset, Content, Memory

_CLAIMS = [
    (r"\bguarantee(d|s)?\b", "guarantee"),
    (r"\b100\s?%", "absolute claim"),
    (r"\b(best|no\.?\s?1|number one) in (the )?(world|india|industry)\b", "unverifiable superlative"),
    (r"\b(our (customers|clients) (say|love)|trusted by \d|used by \d)", "unverified social proof"),
    (r"\b(\d+(\.\d+)?\s?(x|%))\s+(more|increase|boost|higher|lower|fewer|reduction)", "unverified performance figure"),
    (r"\b(discount|free forever|limited[- ]time offer)\b", "unapproved commercial offer"),
    (r"(\[[A-Za-z _]{2,30}\]|\{\{.*?\}\}|<name>|lorem ipsum)", "unfilled placeholder"),
    (r"\b(i am|this is) (a )?(real )?human\b", "claims to be human"),
]
_MONEY = re.compile(r"(?:₹|rs\.?\s?|inr\s?|\$|usd\s?)\s?\d[\d,]*(?:\.\d+)?", re.I)


def text_problems(db: Session, text: str) -> list[str]:
    problems = [f"{label}: '{m.group(0)}'" for pattern, label in _CLAIMS
                if (m := re.search(pattern, text, re.I))]
    approved = " ".join(m.content for m in db.query(Memory).filter_by(layer="commercial", trusted=True))
    squash = lambda s: re.sub(r"[\s,]", "", s).lower()
    for price in _MONEY.findall(text):
        if not re.search(re.escape(squash(price)) + r"(?!\d)", squash(approved)):
            problems.append(f"price not in approved commercial knowledge: '{price.strip()}'")
    return problems


def review(db: Session, action_type: str, payload: dict, action_id: int | None = None) -> list[str]:
    if action_type == "send_report":  # internal mail to the founder's own configured address
        return []
    text = " ".join(str(payload.get(k, "")) for k in ("subject", "body", "caption", "hook", "script"))
    problems = text_problems(db, text)
    if action_type in ("send_email", "send_message", "reply_comment"):
        body = payload.get("body", "")
        if len(body.strip()) < 2:
            problems.append("empty message")
        if len(body) > 4000:
            problems.append("message too long")
        recent = db.query(Action).filter(
            Action.type == action_type, Action.created_at > now() - timedelta(days=30),
            Action.sandbox.is_(False),
            Action.status.in_(["approved", "executing", "succeeded", "unknown", "awaiting_approval", "in_review"]))
        for other in recent:
            if other.id != action_id and other.payload.get("body", "").strip() == body.strip() and len(body) > 80:
                problems.append("identical message already used (no mass messaging)")
                break
        if payload.get("cold") and not re.search(r"\b(unsubscribe|opt[- ]?out|reply (with )?['\"]?(stop|no)\b|not interested)",
                                                 body, re.I):
            problems.append("first-contact outreach must tell the recipient how to opt out")
    if action_type == "publish_post":
        content = db.get(Content, payload.get("content_id"))
        if not content:
            return problems + ["content not found"]
        for scene in content.scenes:
            problems += text_problems(db, f"{scene.get('caption', '')} {scene.get('voiceover', '')}")
            if scene.get("asset_id"):
                asset = db.get(Asset, scene["asset_id"])
                if not asset or not asset.approved:
                    problems.append("uses an asset without approved usage rights")
        if content.format != "text" and not content.files:
            problems.append("no rendered media")
    return problems

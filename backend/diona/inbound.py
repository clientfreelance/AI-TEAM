"""Every incoming message lands here, whatever the channel: dedupe, opt-out, CRM, then wake ECHO."""
import re

from sqlalchemy.orm import Session

from . import crm
from .db import now
from .events import log
from .models import Conversation, Lead, LeadKey, Message
from .tasks import create_task

OPT_OUT = re.compile(r"^\W*(stop|unsubscribe)\W*$|\b(unsubscribe|opt me out|do not (contact|email|message)|"
                     r"don'?t (contact|email|message)|stop (emailing|messaging|contacting))\b", re.I)
DECLINE = re.compile(r"\b(not interested|no thank(s| you))\b", re.I)


def _own_words(body: str) -> str:
    """Ignore quoted replies, so our own opt-out footer is not read as their request."""
    lines = []
    for line in body.splitlines():
        if re.match(r"\s*(On .+wrote:|-{2,}\s*Original Message)", line):
            break
        if not line.lstrip().startswith(">"):
            lines.append(line)
    return "\n".join(lines)


def ingest(db: Session, *, channel: str, contact: str, body: str, external_id: str, subject: str = "",
           sandbox: bool = False) -> Message | None:
    external_id = f"{channel}:{external_id}"[:200]
    if db.query(Message).filter_by(external_id=external_id).first():
        return None
    contact = contact.strip().lower()[:254]
    convo = db.query(Conversation).filter_by(channel=channel, contact=contact).first()
    if not convo:
        key = db.get(LeadKey, f"email:{contact}" if channel == "gmail" else f"phone:{contact[-10:]}")
        convo = Conversation(channel=channel, contact=contact, lead_id=key.lead_id if key else None, sandbox=sandbox)
        db.add(convo)
        db.flush()
    if not sandbox or convo.sandbox:  # a test message must not open a real messaging window
        convo.last_inbound_at = now()
    message = Message(conversation_id=convo.id, direction="in", subject=subject[:300], body=body[:8000],
                      external_id=external_id, sandbox=sandbox)
    db.add(message)
    db.flush()
    lead = db.get(Lead, convo.lead_id) if convo.lead_id else None
    log(db, "ECHO", "inbound", f"Message on {channel} from {lead.name if lead else contact}", conversation_id=convo.id)
    if lead and sandbox and not lead.sandbox:
        lead = None  # test messages never change real CRM records
    words = _own_words(body)
    if OPT_OUT.search(words) or DECLINE.search(words):
        stage = "do_not_contact" if OPT_OUT.search(words) else "not_interested"
        if not sandbox or convo.sandbox:
            crm.suppress(db, contact, f"recipient replied on {channel}")
        if lead:
            crm.opt_out(db, lead, f"recipient replied on {channel}", "ECHO", stage)
        convo.intent = "opt_out"
        return message
    if lead:
        crm.advance(db, lead, "responded", "ECHO")
    create_task(db, "ECHO", f"Handle message #{message.id}",
                f"Conversation {convo.id} has a new message. Understand it, qualify the sender, reply if "
                "appropriate using only verified knowledge, and hand buying intent to ATLAS.",
                context={"conversation_id": convo.id, "lead_id": convo.lead_id}, priority=90, tainted=True,
                dedupe_key=f"inbound:{message.id}", created_by="event:inbound")
    return message

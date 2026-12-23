"""Outbound action pipeline: propose → QA → approval → execute exactly once → verify → record."""
import hashlib
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import crm, guardian, llm, media, queue, runtime_settings
from .config import get_settings
from .db import now, session_scope
from .events import incident, log
from .integrations import AmbiguousError, PermanentError, TransientError, store
from .models import Action, Appointment, Content, Conversation, Job, Lead, Message

WINDOW_CHANNELS = {"instagram", "facebook", "whatsapp"}


def digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def day_start() -> datetime:
    return datetime.now(ZoneInfo(get_settings().timezone)).replace(hour=0, minute=0, second=0, microsecond=0)


def channel_rule(db: Session, type_: str, channel: str, payload: dict) -> str | None:
    """Platform messaging permissions. A returned reason sends the action to the human queue."""
    if type_ == "send_message" and channel in WINDOW_CHANNELS:
        convo = db.get(Conversation, payload.get("conversation_id") or 0)
        if not convo or not convo.last_inbound_at or convo.last_inbound_at < now() - timedelta(hours=24):
            return (f"{channel} only allows replies within 24 hours of the customer's message. "
                    "A person can follow up through an approved route.")
    if type_ == "send_message" and channel not in WINDOW_CHANNELS:
        return f"automated messaging on {channel} is not supported"
    return None


def is_rehearsal(db: Session, payload: dict) -> bool:
    """Decided when proposed: something prepared in sandbox is never sent for real later."""
    if runtime_settings.get(db, "control")["execution_mode"] != "production":
        return True
    lead = db.get(Lead, payload.get("lead_id") or 0)
    if lead and lead.sandbox:
        return True
    if payload.get("conversation_id"):
        last = db.query(Message).filter_by(conversation_id=payload["conversation_id"], direction="in"
                                           ).order_by(Message.id.desc()).first()
        return bool(last and last.sandbox)
    return False


def propose(db: Session, *, type_: str, channel: str, payload: dict, agent: str, key: str,
            task_id: int | None = None, not_before: datetime | None = None) -> Action:
    sandbox = is_rehearsal(db, payload)
    if sandbox:  # rehearsals use their own keys so they never block the real action later
        key = f"sbx:{key}"
    existing = db.query(Action).filter_by(idempotency_key=key).first()
    if existing:
        return existing
    policy = runtime_settings.get(db, "policy")[type_]
    problems = guardian.review(db, type_, payload)
    human = channel_rule(db, type_, channel, payload)
    if policy["mode"] == "blocked":
        status, notes = "rejected", "blocked by founder policy"
    elif problems:
        status, notes = "qa_blocked", "; ".join(problems)
        key = f"{key}:blocked:{digest(payload)[:10]}"  # leave the key free for a corrected version
        if previous := db.query(Action).filter_by(idempotency_key=key).first():
            return previous
    elif human:
        status, notes = "human_queue", human
    elif type_ != "send_report" and llm.available():
        status, notes = "in_review", ""  # GUARDIAN reads it before approval or sending
    else:
        status, notes = ("approved" if policy["mode"] == "auto" else "awaiting_approval"), ""
    action = Action(type=type_, channel=channel, payload=payload, payload_hash=digest(payload), agent=agent,
                    status=status, notes=notes, idempotency_key=key, sandbox=sandbox, task_id=task_id, not_before=not_before,
                    decided_by="standing authorisation" if status == "approved" else None)
    db.add(action)
    db.flush()
    log(db, agent, "action", f"{type_} via {channel}: {status}" + (f" ({notes})" if notes else ""),
        level="warn" if status == "qa_blocked" else "info", action_id=action.id)
    if status == "approved":
        schedule(db, action)
    elif status == "in_review":
        queue.enqueue(db, "review_action", {"action_id": action.id}, key=f"review:{action.id}", priority=85)
    return action


def schedule(db: Session, action: Action):
    queue.enqueue(db, "execute_action", {"action_id": action.id}, key=f"exec:{action.id}", priority=80,
                  run_at=action.not_before, max_attempts=4)


def decide(db: Session, action: Action, approve: bool, user: str, payload_hash: str, reason: str = ""):
    if action.status != "awaiting_approval":
        raise ValueError(f"action is {action.status}, not awaiting approval")
    if payload_hash != action.payload_hash:
        raise ValueError("the content changed after you reviewed it; reload and check again")
    action.decided_by = user
    if approve:
        action.status = "approved"
        schedule(db, action)
    else:
        action.status, action.notes = "rejected", reason
        if reason:
            from .knowledge import remember
            remember(db, "feedback", f"Founder rejected {action.type} #{action.id}",
                     f"{reason}\nRejected content: {json.dumps(action.payload)[:1500]}", source=user)
    log(db, user, "approval", f"{'Approved' if approve else 'Rejected'} {action.type} #{action.id}")


def _recipient(db: Session, action: Action) -> tuple[Lead | None, Conversation | None, str]:
    p = action.payload
    lead = db.get(Lead, p["lead_id"]) if p.get("lead_id") else None
    convo = db.get(Conversation, p["conversation_id"]) if p.get("conversation_id") else None
    contact = convo.contact if convo else (lead.email if lead else p.get("to", ""))
    return lead, convo, contact


def _precheck(db: Session, action: Action):
    """Re-validate at send time: the world may have changed since approval."""
    control = runtime_settings.get(db, "control")
    if control["kill_switch"]:
        raise queue.Defer(300, "emergency stop is on")
    policy = runtime_settings.get(db, "policy")[action.type]
    if policy["mode"] == "blocked":
        return "cancelled", "blocked by founder policy"
    # serialise the daily-cap check across workers
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": action.type})
    used = db.scalar(select(func.count()).select_from(Action).where(
        Action.type == action.type, Action.executed_at >= day_start()))
    if used >= policy["daily_limit"]:
        raise queue.Defer(3600, "daily limit reached")
    if not action.sandbox and control["execution_mode"] != "production":
        raise queue.Defer(600, "production execution is switched off")
    lead, _, contact = _recipient(db, action)
    if action.type in ("send_email", "send_message"):
        if crm.is_suppressed(db, contact, lead.email if lead else "", lead.phone if lead else ""):
            return "cancelled", "recipient opted out"
        if lead and lead.stage in crm.TERMINAL:
            return "cancelled", f"lead is {lead.stage}"
        if action.payload.get("followup") and lead and lead.stage not in ("contacted", "outreach_prepared"):
            return "cancelled", "lead has already responded"
    if digest(action.payload) != action.payload_hash:
        return "cancelled", "content changed after approval"
    if problems := guardian.review(db, action.type, action.payload, action.id):
        return "qa_blocked", "; ".join(problems)
    if rule := channel_rule(db, action.type, action.channel, action.payload):
        return "human_queue", rule
    return None


def _perform(db: Session, action: Action) -> str:
    """The only place external write APIs are called."""
    p = action.payload
    _, _, contact = _recipient(db, action)
    if action.type == "send_email" or (action.type == "send_report"):
        return store.adapter(db, "gmail").send_email(contact, p["subject"], p["body"])
    if action.type == "send_message":
        return store.adapter(db, action.channel).send_message(contact, p["body"])
    if action.type == "reply_comment":
        return store.adapter(db, action.channel).reply_comment(p["comment_id"], p["body"])
    if action.type == "book_meeting":
        appt = db.get(Appointment, p["appointment_id"])
        return store.adapter(db, "gcal").book(action.idempotency_key, p["summary"], appt.starts_at,
                                              appt.minutes, p.get("attendee", ""))
    if action.type == "publish_post":
        content = db.get(Content, p["content_id"])
        adapter = store.adapter(db, action.channel)
        if content.format not in adapter.publishes:
            raise PermanentError(f"{action.channel} adapter cannot publish a {content.format}")
        caption = "\n\n".join(x for x in (p.get("caption", ""), " ".join(content.hashtags)) if x)
        if action.channel == "youtube":
            return adapter.publish(content.format, caption, [], file_path=content.files[0])
        return adapter.publish(content.format, caption, [media.public_url(f) for f in content.files])
    raise PermanentError(f"unknown action type {action.type}")


def execute(action_id: int):
    # 1. commit "executing" before touching the network so a crash can never cause a second send
    with session_scope() as db:
        action = db.get(Action, action_id, with_for_update=True)
        if not action or action.status != "approved":
            return
        blocked = _precheck(db, action)
        if blocked:
            action.status, action.notes = blocked
            log(db, "GUARDIAN", "action", f"#{action.id} {action.status}: {action.notes}", level="warn")
            return
        action.status, action.executed_at = "executing", now()

    # 2. perform
    status, note, external_id, retry = "succeeded", "", "", None
    with session_scope() as db:
        action = db.get(Action, action_id)
        try:
            if action.sandbox:
                external_id, note = f"sandbox-{action.id}", "SANDBOX: nothing left this system"
            else:
                external_id = _perform(db, action)
        except TransientError as e:
            status, note, retry = "approved", str(e), e
        except AmbiguousError as e:
            status, note = "unknown", f"{e}. Check the platform before doing anything; not retried."
        except LookupError as e:
            status, note = "human_queue", str(e)
        except PermanentError as e:
            status, note = "failed", str(e)
        except Exception as e:  # unexpected: assume it may have happened
            status, note = "unknown", f"unexpected {type(e).__name__}: {e}"

    # 3. record
    with session_scope() as db:
        action = db.get(Action, action_id)
        action.status, action.notes, action.external_id = status, note, external_id or None
        if status == "approved":
            action.executed_at = None
        log(db, action.agent, "action", f"#{action.id} {action.type}: {status} {note}".strip(),
            level="info" if status in ("succeeded", "approved") else "error",
            action_id=action.id, sandbox=action.sandbox)
        if status in ("unknown", "failed"):
            incident(db, f"action:{action.type}", f"#{action.id}: {note}")
        if status == "succeeded":
            _after_success(db, action)
    if retry:
        raise retry


def _after_success(db: Session, action: Action):
    p, sandbox = action.payload, action.sandbox
    lead, convo, contact = _recipient(db, action)
    real_lead_untouched = bool(lead and sandbox and not lead.sandbox)  # rehearsals never move real leads
    if real_lead_untouched:
        lead.next_action = "Rehearsed in sandbox only: nothing was sent"
    if action.type in ("send_email", "send_message"):
        if not convo:
            convo = db.query(Conversation).filter_by(channel=action.channel, contact=contact.lower()).first()
        if not convo:
            convo = Conversation(channel=action.channel, contact=contact.lower(), sandbox=sandbox,
                                 lead_id=lead.id if lead else None)
            db.add(convo)
            db.flush()
        db.add(Message(conversation_id=convo.id, direction="out", subject=p.get("subject", ""),
                       body=p["body"], sandbox=sandbox))
        if lead and not real_lead_untouched:
            crm.advance(db, lead, "contacted", action.agent)
            step = p.get("step", 0)
            if p.get("cold") and step < 2:
                queue.enqueue(db, "followup", {"lead_id": lead.id, "step": step + 1},
                              key=f"followup:{lead.id}:{step + 1}", run_at=now() + timedelta(days=4))
                lead.next_action = "Follow up in 4 days unless they reply"
    elif action.type == "publish_post":
        content = db.get(Content, p["content_id"])
        content.status, content.external_id, content.sandbox = "published", action.external_id, sandbox
    elif action.type == "book_meeting":
        appt = db.get(Appointment, p["appointment_id"])
        appt.status, appt.calendar_event_id, appt.sandbox = "booked", action.external_id, sandbox
        booked = db.get(Lead, appt.lead_id)
        if booked.sandbox or not sandbox:
            crm.advance(db, booked, "demo_scheduled", action.agent)


def recover_stuck(db: Session) -> int:
    """Actions left 'executing' by a dead worker have an unknown outcome."""
    for job in db.query(Job).filter_by(kind="review_action", status="dead"):
        action = db.get(Action, job.payload["action_id"])
        if action and action.status == "in_review":
            action.status, action.notes = "awaiting_approval", "AI review failed; check carefully"
    for job in db.query(Job).filter_by(kind="execute_action", status="dead"):
        action = db.get(Action, job.payload["action_id"])
        if action and action.status == "approved":  # retries exhausted and definitely never sent
            action.status, action.notes = "failed", f"gave up after retries: {action.notes}"
    stuck = db.query(Action).filter(Action.status == "executing",
                                    Action.executed_at < now() - timedelta(minutes=15)).all()
    for action in stuck:
        action.status = "unknown"
        action.notes = "worker stopped while sending; verify on the platform. Not retried."
        incident(db, f"action:{action.type}", f"#{action.id} outcome unknown after worker stop")
    return len(stuck)

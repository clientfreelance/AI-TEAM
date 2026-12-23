"""Real operational numbers only. Sandbox records are counted separately and never as results."""
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .db import now
from .models import Action, Appointment, Content, Lead, Message, Task, Usage


def snapshot(db: Session, since: datetime | None = None) -> dict:
    since = since or now() - timedelta(days=1)

    def count(model, *where):
        return db.scalar(select(func.count()).select_from(model).where(*where)) or 0

    def grouped(column, model, *where):
        return {k: v for k, v in db.execute(select(column, func.count()).where(*where).group_by(column))}

    contacted = count(Lead, Lead.sandbox.is_(False), Lead.stage.in_(
        ["contacted", "responded", "interested", "demo_scheduled", "pilot", "onboarded"]))
    responded = count(Lead, Lead.sandbox.is_(False), Lead.stage.in_(
        ["responded", "interested", "demo_scheduled", "pilot", "onboarded"]))
    cost = db.scalar(select(func.coalesce(func.sum(Usage.cost_usd), 0.0)).where(Usage.created_at >= since))
    return {
        "since": since.isoformat(),
        "tasks": grouped(Task.status, Task, Task.created_at >= since),
        "pipeline": grouped(Lead.stage, Lead, Lead.sandbox.is_(False)),
        "new_leads": count(Lead, Lead.sandbox.is_(False), Lead.created_at >= since),
        "qualified_new": count(Lead, Lead.sandbox.is_(False), Lead.created_at >= since, Lead.score >= 60),
        "customer_messages": count(Message, Message.direction == "in", Message.sandbox.is_(False),
                                   Message.created_at >= since),
        "messages_sent": count(Action, Action.type.in_(["send_email", "send_message"]), Action.sandbox.is_(False),
                               Action.status == "succeeded", Action.executed_at >= since),
        "published": count(Content, Content.status == "published", Content.sandbox.is_(False)),
        "demos_booked": count(Appointment, Appointment.status == "booked", Appointment.sandbox.is_(False)),
        "onboarded": count(Lead, Lead.stage == "onboarded", Lead.sandbox.is_(False)),
        "response_rate": round(responded / contacted, 3) if contacted else None,
        "sandbox_actions": count(Action, Action.sandbox.is_(True), Action.status == "succeeded",
                                 Action.executed_at >= since),
        "awaiting_approval": count(Action, Action.status == "awaiting_approval"),
        "failed_tasks": count(Task, Task.status == "failed", Task.created_at >= since),
        "cost_usd": round(float(cost), 4),
    }

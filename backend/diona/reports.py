from datetime import timedelta

from sqlalchemy.orm import Session

from . import actions, metrics, runtime_settings
from .db import now
from .models import Escalation, Incident, Memory, Report, Task


def generate(db: Session, period: str, key: str) -> Report:
    if existing := db.query(Report).filter_by(key=key).first():
        return existing
    since = now() - timedelta(days=1 if period == "daily" else 7)
    data = metrics.snapshot(db, since)
    done = db.query(Task).filter(Task.status == "done", Task.finished_at >= since).order_by(Task.id.desc()).limit(25)
    failed = db.query(Task).filter(Task.status.in_(["failed", "blocked"]), Task.created_at >= since).limit(15)
    lessons = db.query(Memory).filter(Memory.layer.in_(["shared", "campaign"]), Memory.created_at >= since).limit(10)
    bullets = lambda rows: "\n".join(f"- {r}" for r in rows) or "- none"
    rate = data["response_rate"]
    body = f"""Diona AI Workforce — {period} report ({key})

Qualified new leads: {data['qualified_new']} (of {data['new_leads']} discovered)
Messages sent: {data['messages_sent']}    Customer messages: {data['customer_messages']}
Response rate: {'no contacts yet' if rate is None else f'{rate:.0%}'}
Demos booked: {data['demos_booked']}    Onboarded: {data['onboarded']}    Published content: {data['published']}
Operating cost: ${data['cost_usd']:.2f}
Sandbox actions (not real, excluded above): {data['sandbox_actions']}
Awaiting your approval: {data['awaiting_approval']}

Pipeline: {data['pipeline'] or 'empty'}

Completed tasks
{bullets(f'{t.agent}: {t.title}' for t in done)}

Failures and blocks
{bullets(f'{t.agent}: {t.title} — {(t.result or "")[:160]}' for t in failed)}

Open incidents
{bullets(f'{i.component}: {i.message} (x{i.count})' for i in db.query(Incident).filter_by(status='open').limit(10))}

Needs your decision
{bullets(e.subject for e in db.query(Escalation).filter_by(status='open').limit(10))}

Lessons and recommendations
{bullets(f'{m.title}: {m.content[:200]}' for m in lessons)}
"""
    report = Report(period=period, key=key, body=body, data=data)
    db.add(report)
    db.flush()
    recipient = runtime_settings.get(db, "reports")["recipient"]
    if recipient:  # founder-configured address only
        actions.propose(db, type_="send_report", channel="gmail", agent="INSIGHT", key=f"report:{key}",
                        payload={"to": recipient, "subject": f"Diona {period} report {key}", "body": body})
    return report

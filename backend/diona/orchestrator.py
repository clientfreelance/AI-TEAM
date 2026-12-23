"""Scheduler and event loop: system routines, agent schedules, follow-ups and recovery."""
import logging
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import actions, budget, inbound, llm, queue, reports, runtime_settings
from .agents import AGENTS
from .config import get_settings
from .db import engine, now, session_scope
from .events import incident, log
from .integrations import store
from .models import Activity, AgentState, Content, Conversation, Integration, Job, Lead, Message, Task
from .tasks import create_task, release

logger = logging.getLogger("diona.scheduler")


def register_agents(db: Session):
    for a in AGENTS.values():
        if not db.get(AgentState, a.name):
            db.add(AgentState(name=a.name, schedule=a.schedule, daily_budget_usd=a.daily_budget_usd))


def run_agent_now(db: Session, name: str, key: str, created_by: str = "scheduler"):
    agent = AGENTS[name]
    objective = agent.routine or f"Carry out your responsibilities as {agent.title} for current priorities."
    return create_task(db, name, f"{agent.title} routine", objective, dedupe_key=key, created_by=created_by)


def _schedules(db: Session, at: datetime):
    if runtime_settings.get(db, "control")["kill_switch"]:
        return
    local = at.astimezone(ZoneInfo(get_settings().timezone))
    for state in db.query(AgentState).filter(AgentState.enabled.is_(True), AgentState.schedule != ""):
        slot = croniter(state.schedule, local + timedelta(seconds=1)).get_prev(datetime)
        if local - slot > timedelta(hours=3):
            continue
        if not llm.available():
            if queue.enqueue(db, "noop", {}, key=f"nomodel:{local.date()}"):
                log(db, "SENTINEL", "blocked", "Scheduled agent work skipped: no AI model provider is configured",
                    level="warn")
            continue
        if budget.blocked_reason(db, state.name):
            continue
        run_agent_now(db, state.name, f"routine:{state.name}:{slot.isoformat()}")


def _periodic(db: Session, at: datetime):
    local = at.astimezone(ZoneInfo(get_settings().timezone))
    five = int(at.timestamp() // 300)
    for kind, key in (("sentinel", f"sentinel:{five}"), ("poll_gmail", f"gmail:{five}"),
                      ("sync_metrics", f"metrics:{int(at.timestamp() // 10800)}"),
                      ("retention", f"retention:{local.date()}")):
        queue.enqueue(db, kind, {}, key=key, max_attempts=2)
    if local.hour >= 23:
        queue.enqueue(db, "report", {"period": "daily", "key": f"daily-{local.date()}"}, key=f"rep:d:{local.date()}")
        if local.weekday() == 6:
            week = f"{local.year}-W{local.isocalendar().week}"
            queue.enqueue(db, "report", {"period": "weekly", "key": f"weekly-{week}"}, key=f"rep:w:{week}")


def tick(at: datetime | None = None):
    at = at or now()
    with session_scope() as db:
        _periodic(db, at)
        _schedules(db, at)


# ---- system jobs (deterministic: they need no AI model) -------------------

def sentinel(db: Session, _payload: dict):
    queue.reap(db)
    actions.recover_stuck(db)
    for task in db.query(Task).filter(Task.status == "waiting"):
        release(db, task)
    queued = {j.payload.get("task_id") for j in db.query(Job).filter(
        Job.kind == "agent_task", Job.status.in_(["queued", "leased"]))}
    for task in db.query(Task).filter(Task.status.in_(["queued", "running"]),
                                      Task.created_at < now() - timedelta(minutes=10)):
        if task.id not in queued:  # orphaned by a crash or dead letter
            task.status, task.result = "failed", "worker could not complete this task"
            task.finished_at = now()
            incident(db, "orchestrator", f"task #{task.id} had no job and was closed")
    for row in db.query(Integration).filter(Integration.status == "verified"):
        if not row.last_tested_at or row.last_tested_at < now() - timedelta(hours=6):
            ok, detail = store.test(db, row.provider)
            if not ok:
                incident(db, f"integration:{row.provider}", detail)


def poll_gmail(db: Session, _payload: dict):
    if runtime_settings.get(db, "control")["execution_mode"] != "production":
        return
    try:
        gmail = store.adapter(db, "gmail")
    except LookupError:
        return
    from email.utils import parseaddr
    own = gmail.test().lower()
    known = {c.contact for c in db.query(Conversation).filter_by(channel="gmail")}
    known |= {x.email.lower() for x in db.query(Lead).filter(Lead.email != "")}
    for mail in gmail.inbox():
        sender = parseaddr(mail["from"])[1].lower()
        # only read in people we know or evident product enquiries, never automated senders or private mail
        enquiry = re.search(r"diona|try[- ]?on|demo|virtual|kiosk", mail["subject"], re.I)
        if not (sender in known or enquiry):
            continue
        if not sender or sender == own or any(x in sender for x in ("no-reply", "noreply", "mailer-daemon")):
            continue
        inbound.ingest(db, channel="gmail", contact=sender, subject=mail["subject"], body=mail["body"],
                       external_id=mail["id"])


def sync_metrics(db: Session, _payload: dict):
    for content in db.query(Content).filter(Content.status == "published", Content.sandbox.is_(False),
                                            Content.platform == "instagram"):
        try:
            content.metrics = store.adapter(db, "instagram").metrics(content.external_id)
        except LookupError:
            return
        except Exception as e:
            incident(db, "metrics:instagram", str(e))


def followup(db: Session, payload: dict):
    lead = db.get(Lead, payload["lead_id"])
    if not lead or lead.stage != "contacted":
        return
    create_task(db, "HUNTER", f"Follow up with {lead.name} (step {payload['step']})",
                f"Lead {lead.id} has not replied. If still worthwhile, propose_outreach with step {payload['step']}, "
                "adding something genuinely new.", context={"lead_id": lead.id},
                dedupe_key=f"followup:{lead.id}:{payload['step']}", created_by="scheduler")


def report(db: Session, payload: dict):
    reports.generate(db, payload["period"], payload["key"])


def retention(db: Session, _payload: dict):
    keep = runtime_settings.get(db, "retention")
    db.query(Activity).filter(Activity.created_at < now() - timedelta(days=keep["activity_days"])).delete()
    db.query(Message).filter(Message.created_at < now() - timedelta(days=keep["message_days"])).delete()
    db.query(Job).filter(Job.status == "done", Job.created_at < now() - timedelta(days=30)).delete()


SYSTEM_JOBS = {"sentinel": sentinel, "poll_gmail": poll_gmail, "sync_metrics": sync_metrics,
               "followup": followup, "report": report, "retention": retention, "noop": lambda db, p: None}


def main():
    logging.basicConfig(level=logging.INFO)
    with session_scope() as db:
        register_agents(db)
    lock = engine().connect()
    while not lock.execute(text("SELECT pg_try_advisory_lock(424242)")).scalar():
        time.sleep(10)  # standby until the active scheduler goes away
    lock.commit()
    logger.info("scheduler active")
    while True:
        try:
            lock.execute(text("SELECT 1"))  # exits and restarts if the lock connection dies
            lock.commit()
            tick()
            with session_scope() as db:
                log_row = db.query(Activity).filter_by(kind="heartbeat").first()
                if log_row:
                    log_row.created_at = now()
                else:
                    log(db, "SENTINEL", "heartbeat", "scheduler alive")
        except Exception:
            logger.exception("scheduler tick failed")
            raise
        time.sleep(30)


if __name__ == "__main__":
    main()

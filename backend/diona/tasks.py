"""Task creation, delegation and dependency resolution."""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import queue, runtime_settings
from .actions import day_start
from .agents import AGENTS
from .db import now
from .events import log
from .models import Task

DONE = ("done", "failed", "cancelled", "blocked")


def create_task(db: Session, agent: str, title: str, objective: str, *, context: dict | None = None,
                priority: int = 50, depends_on: list[int] | None = None, parent: Task | None = None,
                dedupe_key: str | None = None, created_by: str = "system", tainted: bool = False,
                deadline_minutes: int = 720) -> Task:
    if agent not in AGENTS:
        raise ValueError(f"unknown agent {agent}; choose from {', '.join(AGENTS)}")
    limits = runtime_settings.get(db, "budget")
    if dedupe_key and (existing := db.query(Task).filter_by(dedupe_key=dedupe_key).first()):
        return existing
    depth = parent.depth + 1 if parent else 0
    if depth > limits["max_depth"]:
        raise ValueError("delegation depth limit reached; do the work or finish the task")
    today = db.scalar(select(func.count()).select_from(Task).where(Task.created_at >= day_start()))
    if today >= limits["daily_tasks"]:
        raise ValueError("daily task limit reached")
    duplicate = db.query(Task).filter(Task.agent == agent, Task.title == title[:300],
                                      Task.status.in_(["queued", "waiting", "running"])).first()
    if duplicate:
        return duplicate
    deps = [d for d in depends_on or [] if db.get(Task, d)]
    task = Task(agent=agent, title=title[:300], objective=objective[:6000], context=context or {},
                priority=max(0, min(priority, 100)), depends_on=deps, parent_id=parent.id if parent else None,
                depth=depth, dedupe_key=dedupe_key, created_by=created_by,
                tainted=tainted or bool(parent and parent.tainted),
                deadline_at=now() + timedelta(minutes=deadline_minutes), status="waiting")
    db.add(task)
    db.flush()
    log(db, created_by, "delegation", f"Task #{task.id} → {agent}: {task.title}", task_id=task.id)
    release(db, task)
    return task


def release(db: Session, task: Task):
    """Queue a waiting task once every dependency succeeded."""
    if task.status != "waiting":
        return
    states = [db.get(Task, d).status for d in task.depends_on]
    if any(s in ("failed", "cancelled", "blocked") for s in states):
        task.status, task.result = "blocked", "a dependency did not complete"
    elif all(s == "done" for s in states):
        task.status = "queued"
        queue.enqueue(db, "agent_task", {"task_id": task.id}, key=f"task:{task.id}", priority=task.priority,
                      max_attempts=3)


def finished(db: Session, task: Task):
    db.flush()
    for other in db.query(Task).filter(Task.status == "waiting"):
        if task.id in other.depends_on:
            release(db, other)

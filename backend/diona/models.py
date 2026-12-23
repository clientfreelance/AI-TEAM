from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .db import now

EMBED_DIM = 256


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), dict: JSON, list: JSON}


def pk() -> Mapped[int]:
    return mapped_column(Integer, primary_key=True)


def created() -> Mapped[datetime]:
    return mapped_column(default=now, index=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = pk()
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20), default="viewer")  # founder|operator|viewer
    created_at: Mapped[datetime] = created()


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict] = mapped_column(default=dict)


class AgentState(Base):
    __tablename__ = "agent_states"
    name: Mapped[str] = mapped_column(String(30), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    schedule: Mapped[str] = mapped_column(String(60), default="")  # cron in business timezone
    daily_budget_usd: Mapped[float] = mapped_column(Float, default=2.0)
    daily_token_budget: Mapped[int] = mapped_column(Integer, default=600_000)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_run_at: Mapped[datetime | None]


class Job(Base):
    """Durable queue entry."""
    __tablename__ = "jobs"
    id: Mapped[int] = pk()
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(default=dict)
    priority: Mapped[int] = mapped_column(Integer, default=50)  # higher runs first
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)  # queued|leased|done|dead
    run_at: Mapped[datetime] = mapped_column(default=now, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=4)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None]
    idempotency_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = pk()
    agent: Mapped[str] = mapped_column(String(30), index=True)
    title: Mapped[str] = mapped_column(String(300))
    objective: Mapped[str] = mapped_column(Text)
    context: Mapped[dict] = mapped_column(default=dict)
    # waiting|queued|running|done|failed|blocked|cancelled
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    depends_on: Mapped[list] = mapped_column(default=list)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    depth: Mapped[int] = mapped_column(Integer, default=0)
    tainted: Mapped[bool] = mapped_column(Boolean, default=False)  # saw untrusted external text
    deadline_at: Mapped[datetime | None]
    dedupe_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    created_by: Mapped[str] = mapped_column(String(60), default="system")
    result: Mapped[str | None] = mapped_column(Text)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = created()
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class TaskStep(Base):
    __tablename__ = "task_steps"
    id: Mapped[int] = pk()
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # model|tool|error
    name: Mapped[str] = mapped_column(String(80))
    input: Mapped[dict] = mapped_column(default=dict)
    output: Mapped[str] = mapped_column(Text, default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = created()


class Activity(Base):
    """Append-only audit log and live feed."""
    __tablename__ = "activity"
    id: Mapped[int] = pk()
    actor: Mapped[str] = mapped_column(String(80), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(default=dict)
    level: Mapped[str] = mapped_column(String(8), default="info")
    created_at: Mapped[datetime] = created()


class Memory(Base):
    __tablename__ = "memories"
    id: Mapped[int] = pk()
    # company|agent|shared|conversation|campaign|failed_strategy|brand|commercial|feedback
    layer: Mapped[str] = mapped_column(String(20), index=True)
    agent: Mapped[str | None] = mapped_column(String(30), index=True)
    title: Mapped[str] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text)
    embedding = mapped_column(Vector(EMBED_DIM))
    trusted: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = created()


class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(80), default="")
    city: Mapped[str] = mapped_column(String(80), default="")
    location: Mapped[str] = mapped_column(String(300), default="")
    website: Mapped[str] = mapped_column(String(300), default="")
    email: Mapped[str] = mapped_column(String(254), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    socials: Mapped[dict] = mapped_column(default=dict)
    evidence: Mapped[list] = mapped_column(default=list)  # [{claim, source_url}]
    opportunity: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[int] = mapped_column(Integer, default=0)
    stage: Mapped[str] = mapped_column(String(24), default="discovered", index=True)
    next_action: Mapped[str] = mapped_column(Text, default="")
    sandbox: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class LeadKey(Base):
    """One row per identity (domain, email, phone, handle) so duplicates cannot be stored."""
    __tablename__ = "lead_keys"
    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"))


class Suppression(Base):
    __tablename__ = "suppressions"
    value: Mapped[str] = mapped_column(String(254), primary_key=True)
    reason: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = created()


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("channel", "contact"),)
    id: Mapped[int] = pk()
    channel: Mapped[str] = mapped_column(String(20))
    contact: Mapped[str] = mapped_column(String(254))
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("leads.id", ondelete="SET NULL"))
    intent: Mapped[str] = mapped_column(String(40), default="")
    last_inbound_at: Mapped[datetime | None]
    sandbox: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = created()


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = pk()
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    direction: Mapped[str] = mapped_column(String(3))  # in|out
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(String(200), unique=True)
    sandbox: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = created()


class Campaign(Base):
    __tablename__ = "campaigns"
    id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(String(200))
    brief: Mapped[str] = mapped_column(Text)
    audience: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = created()


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = pk()
    filename: Mapped[str] = mapped_column(String(300))
    path: Mapped[str] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(10))  # image|video|audio|document
    rights: Mapped[str] = mapped_column(String(300), default="")  # who authorised use
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = created()


class Content(Base):
    __tablename__ = "content"
    id: Mapped[int] = pk()
    campaign_id: Mapped[int | None] = mapped_column(ForeignKey("campaigns.id", ondelete="SET NULL"))
    platform: Mapped[str] = mapped_column(String(20))
    format: Mapped[str] = mapped_column(String(20))  # reel|story|post|carousel|short|text
    hook: Mapped[str] = mapped_column(String(300))
    scenes: Mapped[list] = mapped_column(default=list)  # [{caption, voiceover, asset_id, seconds}]
    caption: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list] = mapped_column(default=list)
    files: Mapped[list] = mapped_column(default=list)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|rendered|scheduled|published
    scheduled_at: Mapped[datetime | None]
    external_id: Mapped[str | None] = mapped_column(String(200))
    metrics: Mapped[dict] = mapped_column(default=dict)
    sandbox: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = created()


class Action(Base):
    """Anything with an effect outside this system. Only the executor performs these."""
    __tablename__ = "actions"
    id: Mapped[int] = pk()
    type: Mapped[str] = mapped_column(String(30), index=True)
    channel: Mapped[str] = mapped_column(String(20))
    payload: Mapped[dict] = mapped_column(default=dict)
    payload_hash: Mapped[str] = mapped_column(String(64))
    # awaiting_approval|approved|executing|succeeded|failed|unknown|rejected|qa_blocked|human_queue|cancelled
    status: Mapped[str] = mapped_column(String(20), index=True)
    agent: Mapped[str] = mapped_column(String(30))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    decided_by: Mapped[str | None] = mapped_column(String(254))
    external_id: Mapped[str | None] = mapped_column(String(200))
    sandbox: Mapped[bool] = mapped_column(Boolean, default=True)
    not_before: Mapped[datetime | None]
    executed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = created()


class Appointment(Base):
    __tablename__ = "appointments"
    id: Mapped[int] = pk()
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"))
    starts_at: Mapped[datetime]
    minutes: Mapped[int] = mapped_column(Integer, default=30)
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed|booked
    calendar_event_id: Mapped[str | None] = mapped_column(String(200))
    sandbox: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = created()


class Onboarding(Base):
    __tablename__ = "onboardings"
    id: Mapped[int] = pk()
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), unique=True)
    requirements: Mapped[str] = mapped_column(Text, default="")
    checklist: Mapped[list] = mapped_column(default=list)  # [{item, done}]
    blockers: Mapped[str] = mapped_column(Text, default="")
    next_action: Mapped[str] = mapped_column(Text, default="")
    proposal: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class Escalation(Base):
    __tablename__ = "escalations"
    id: Mapped[int] = pk()
    agent: Mapped[str] = mapped_column(String(30))
    subject: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="open")
    resolution: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = created()


class Integration(Base):
    __tablename__ = "integrations"
    provider: Mapped[str] = mapped_column(String(20), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="not_configured")  # configured|verified|error
    secret: Mapped[str] = mapped_column(Text, default="")  # Fernet ciphertext
    last_tested_at: Mapped[datetime | None]
    last_error: Mapped[str] = mapped_column(Text, default="")


class Usage(Base):
    __tablename__ = "usage"
    id: Mapped[int] = pk()
    agent: Mapped[str] = mapped_column(String(30), index=True)
    task_id: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(80))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = created()


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[int] = pk()
    period: Mapped[str] = mapped_column(String(10))
    key: Mapped[str] = mapped_column(String(40), unique=True)
    body: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(default=dict)
    created_at: Mapped[datetime] = created()


class Incident(Base):
    __tablename__ = "incidents"
    id: Mapped[int] = pk()
    component: Mapped[str] = mapped_column(String(80))
    message: Mapped[str] = mapped_column(Text)
    count: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(10), default="open")
    created_at: Mapped[datetime] = created()

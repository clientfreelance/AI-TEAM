import hashlib
import hmac
import json
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import (actions, budget, crm, inbound, knowledge, llm, media, metrics, queue, reports,
                runtime_settings, telemetry)
from ..agents import AGENTS
from ..config import get_settings
from ..db import now, session_scope
from ..events import log
from ..integrations import oauth, store
from ..integrations.providers import ADAPTERS
from ..models import (Action, Activity, AgentState, Appointment, Asset, Campaign, Content, Conversation,
                      Escalation, Incident, Integration, Job, Lead, Memory, Message, Onboarding, Report, Task,
                      TaskStep, Usage, User)
from ..orchestrator import run_agent_now
from ..security import hash_password, sign, unsign, verify_password
from ..tasks import finished

app = FastAPI(title="Diona AI Workforce OS", docs_url="/api/docs", openapi_url="/api/openapi.json")
telemetry.setup()
ROLES = {"viewer": 0, "operator": 1, "founder": 2}
_hits: dict[str, deque] = defaultdict(deque)


def get_db():
    with session_scope() as db:
        yield db


DB = Depends(get_db, scope="function")  # commit before the response is sent


def limit(key: str, max_calls: int, seconds: int):
    q = _hits[key]
    while q and q[0] < time.monotonic() - seconds:
        q.popleft()
    if len(q) >= max_calls:
        raise HTTPException(429, "too many requests; try again shortly")
    q.append(time.monotonic())


def require(role: str):
    def check(request: Request, db=DB) -> User:
        token = request.cookies.get("diona_session", "")
        try:
            user = db.get(User, unsign(token, "session")["uid"])
        except Exception:
            raise HTTPException(401, "sign in required")
        if not user or ROLES[user.role] < ROLES[role]:
            raise HTTPException(403, "your role does not allow this")
        if request.method != "GET":
            if request.headers.get("x-requested-with") != "diona":
                raise HTTPException(403, "missing request header")
        limit(f"api:{user.id}", 600, 60)
        return user
    return Depends(check, scope="function")


VIEWER, OPERATOR, FOUNDER = require("viewer"), require("operator"), require("founder")


def rows(items, *fields):
    return [{f: getattr(x, f) for f in fields} for x in items]


def cols(x):
    return {c.name: getattr(x, c.name) for c in x.__table__.columns if c.name not in ("embedding", "password_hash")}


def found(obj):
    if obj is None:
        raise HTTPException(404, "not found")
    return obj


# ---- session --------------------------------------------------------------

class Login(BaseModel):
    email: str
    password: str


@app.post("/api/login")
def login(body: Login, request: Request, response: Response, db=DB):
    limit(f"login:{request.client.host}:{body.email.lower()}", 10, 300)
    user = db.query(User).filter_by(email=body.email.lower()).first()
    if not user or not verify_password(body.password, user.password_hash):
        log(db, "auth", "login", "failed sign-in", level="warn")
        return Response(json.dumps({"detail": "wrong email or password"}), 401, media_type="application/json")
    response.set_cookie("diona_session", sign({"uid": user.id}, 43200, "session"), httponly=True,
                        samesite="strict", secure=get_settings().cookie_secure, max_age=43200)
    return {"email": user.email, "role": user.role}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("diona_session")
    return {}


@app.get("/api/me")
def me(user=VIEWER):
    return {"email": user.email, "role": user.role}


class NewUser(BaseModel):
    email: str
    password: str = Field(min_length=12)
    role: str = Field(pattern="^(viewer|operator|founder)$")


@app.post("/api/users")
def add_user(body: NewUser, user=FOUNDER, db=DB):
    if db.query(User).filter_by(email=body.email.lower()).first():
        raise HTTPException(409, "already exists")
    db.add(User(email=body.email.lower(), password_hash=hash_password(body.password), role=body.role))
    log(db, user.email, "settings", f"added {body.role} {body.email}")
    return {}


@app.get("/api/health")
def health(db=DB):
    beat = db.query(Activity).filter_by(kind="heartbeat").first()
    return {"ok": True, "scheduler_alive": bool(beat and beat.created_at > now() - timedelta(minutes=2))}


# ---- overview and activity ------------------------------------------------

@app.get("/api/overview")
def overview(user=VIEWER, db=DB):
    control = runtime_settings.get(db, "control")
    return {"metrics": metrics.snapshot(db, now() - timedelta(days=7)), **control,
            "model_providers": llm.available(), "spent_today": round(budget.spent_today(db)[0], 4),
            "daily_budget": runtime_settings.get(db, "budget")["daily_usd"],
            "priorities": runtime_settings.get(db, "priorities")["text"],
            "open_escalations": db.query(Escalation).filter_by(status="open").count(),
            "open_incidents": db.query(Incident).filter_by(status="open").count(),
            "queued_jobs": db.query(Job).filter_by(status="queued").count(),
            "dead_jobs": db.query(Job).filter_by(status="dead").count(), **health(db)}


@app.get("/api/activity")
def activity(after: int = 0, agent: str = "", limit_: int = 100, user=VIEWER, db=DB):
    q = db.query(Activity).filter(Activity.id > after, Activity.kind != "heartbeat")
    if agent:
        q = q.filter_by(actor=agent)
    return rows(q.order_by(Activity.id.desc()).limit(min(limit_, 500)), "id", "actor", "kind", "message", "level",
                "created_at")


# ---- agents and tasks -----------------------------------------------------

@app.get("/api/agents")
def agents(user=VIEWER, db=DB):
    stats = defaultdict(dict)
    for agent, status, n in db.execute(select(Task.agent, Task.status, func.count()).group_by(Task.agent, Task.status)):
        stats[agent][status] = n
    cost = dict(db.execute(select(Usage.agent, func.sum(Usage.cost_usd)).group_by(Usage.agent)).all())
    out = []
    for name, a in AGENTS.items():
        st = db.get(AgentState, name)
        running = db.query(Task).filter_by(agent=name, status="running").first()
        done, failed = stats[name].get("done", 0), stats[name].get("failed", 0)
        out.append({"name": name, "title": a.title, "prompt": a.prompt, "tools": a.tools,
                    "enabled": st.enabled if st else True, "schedule": st.schedule if st else a.schedule,
                    "daily_budget_usd": st.daily_budget_usd if st else a.daily_budget_usd,
                    "daily_token_budget": st.daily_token_budget if st else 0,
                    "last_run_at": st.last_run_at if st else None,
                    "current_task": running.title if running else None, "tasks": stats[name],
                    "success_rate": round(done / (done + failed), 2) if done + failed else None,
                    "total_cost_usd": round(cost.get(name) or 0, 4)})
    return out


class AgentPatch(BaseModel):
    enabled: bool | None = None
    schedule: str | None = None
    daily_budget_usd: float | None = Field(None, ge=0, le=1000)
    daily_token_budget: int | None = Field(None, ge=0)


@app.patch("/api/agents/{name}")
def patch_agent(name: str, body: AgentPatch, user=FOUNDER, db=DB):
    state = found(db.get(AgentState, name))
    if body.schedule:
        from croniter import croniter
        if not croniter.is_valid(body.schedule):
            raise HTTPException(422, "invalid cron expression")
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(state, k, v)
    log(db, user.email, "settings", f"updated {name}: {body.model_dump(exclude_none=True)}")
    return {}


@app.post("/api/agents/{name}/run")
def run_agent(name: str, user=OPERATOR, db=DB):
    if name not in AGENTS:
        raise HTTPException(404, "unknown agent")
    return {"task_id": run_agent_now(db, name, f"manual:{name}:{uuid.uuid4().hex}", user.email).id}


@app.get("/api/tasks")
def tasks(status: str = "", agent: str = "", user=VIEWER, db=DB):
    q = db.query(Task)
    if status:
        q = q.filter_by(status=status)
    if agent:
        q = q.filter_by(agent=agent)
    return [cols(t) for t in q.order_by(Task.id.desc()).limit(200)]


@app.get("/api/tasks/{task_id}")
def task_detail(task_id: int, user=VIEWER, db=DB):
    task = found(db.get(Task, task_id))
    return {**cols(task), "steps": [cols(s) for s in
                                    db.query(TaskStep).filter_by(task_id=task_id).order_by(TaskStep.id)]}


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: int, user=OPERATOR, db=DB):
    task = found(db.get(Task, task_id))
    if task.status in ("queued", "waiting", "running"):
        task.status, task.result, task.finished_at = "cancelled", f"cancelled by {user.email}", now()
        finished(db, task)
    return {}


# ---- approvals ------------------------------------------------------------

@app.get("/api/actions")
def list_actions(status: str = "", user=VIEWER, db=DB):
    q = db.query(Action)
    if status:
        q = q.filter_by(status=status)
    out = []
    for a in q.order_by(Action.id.desc()).limit(200):
        item = cols(a)
        lead = db.get(Lead, a.payload.get("lead_id") or 0)
        convo = db.get(Conversation, a.payload.get("conversation_id") or 0)
        item["recipient"] = (convo.contact if convo else lead.email if lead else a.payload.get("to", ""))
        content = db.get(Content, a.payload.get("content_id") or 0)
        item["files"] = [media.public_url(f) for f in content.files] if content and not get_settings().s3_bucket else []
        out.append(item)
    return out


class Decision(BaseModel):
    approve: bool
    payload_hash: str
    reason: str = ""


@app.post("/api/actions/{action_id}/decide")
def decide(action_id: int, body: Decision, user=OPERATOR, db=DB):
    action = found(db.get(Action, action_id, with_for_update=True))
    try:
        actions.decide(db, action, body.approve, user.email, body.payload_hash, body.reason)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"status": action.status}


@app.post("/api/actions/{action_id}/resolve")
def resolve_action(action_id: int, outcome: str, user=OPERATOR, db=DB):
    """A person confirms what happened to an 'unknown' or 'human_queue' action."""
    action = found(db.get(Action, action_id, with_for_update=True))
    if action.status not in ("unknown", "human_queue") or outcome not in ("succeeded", "failed", "cancelled"):
        raise HTTPException(409, "cannot resolve this action that way")
    action.status, action.decided_by = outcome, user.email
    action.notes += f" | resolved manually by {user.email}"
    log(db, user.email, "approval", f"resolved #{action.id} as {outcome}")
    return {}


@app.get("/api/escalations")
def escalations(user=VIEWER, db=DB):
    return [cols(e) for e in db.query(Escalation).order_by(Escalation.id.desc()).limit(100)]


class Resolution(BaseModel):
    resolution: str


@app.post("/api/escalations/{eid}/resolve")
def resolve_escalation(eid: int, body: Resolution, user=FOUNDER, db=DB):
    e = found(db.get(Escalation, eid))
    e.status, e.resolution = "resolved", body.resolution
    knowledge.remember(db, "feedback", f"Founder decision: {e.subject}", body.resolution, source=user.email)
    return {}


# ---- CRM ------------------------------------------------------------------

@app.get("/api/leads")
def leads(stage: str = "", q: str = "", user=VIEWER, db=DB):
    query = db.query(Lead)
    if stage:
        query = query.filter_by(stage=stage)
    if q:
        query = query.filter(Lead.name.icontains(q) | Lead.city.icontains(q))
    return [cols(x) for x in query.order_by(Lead.score.desc(), Lead.id.desc()).limit(500)]


class LeadIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    city: str = ""
    category: str = ""
    website: str = ""
    email: str = ""
    phone: str = ""
    opportunity: str = ""
    score: int = Field(50, ge=0, le=100)


@app.post("/api/leads")
def add_lead(body: LeadIn, user=OPERATOR, db=DB):
    lead, is_new = crm.upsert_lead(db, actor=user.email, evidence=[{"claim": "added manually", "source_url": ""}],
                                   **body.model_dump())
    return {"id": lead.id, "new": is_new}


class StageIn(BaseModel):
    stage: str


@app.post("/api/leads/{lead_id}/stage")
def set_stage(lead_id: int, body: StageIn, user=OPERATOR, db=DB):
    lead = found(db.get(Lead, lead_id))
    if body.stage not in crm.STAGES + crm.TERMINAL:
        raise HTTPException(422, "unknown stage")
    if body.stage in ("do_not_contact", "not_interested"):
        crm.opt_out(db, lead, f"set by {user.email}", user.email, body.stage)
    else:  # the founder's team may correct the pipeline in either direction
        log(db, user.email, "lead", f"{lead.name}: {lead.stage} → {body.stage}")
        lead.stage = body.stage
    return {}


@app.get("/api/conversations")
def conversations(user=VIEWER, db=DB):
    out = []
    for c in db.query(Conversation).order_by(Conversation.id.desc()).limit(100):
        lead = db.get(Lead, c.lead_id) if c.lead_id else None
        msgs = db.query(Message).filter_by(conversation_id=c.id).order_by(Message.id)
        out.append({**cols(c), "lead": lead.name if lead else None,
                    "messages": rows(msgs, "direction", "body", "subject", "created_at", "sandbox")})
    return out


class Inbound(BaseModel):
    channel: str = Field(pattern="^(gmail|whatsapp|instagram|facebook)$")
    contact: str
    body: str


@app.post("/api/sandbox/inbound")
def sandbox_inbound(body: Inbound, user=OPERATOR, db=DB):
    """Test the enquiry workflow without a real account. Records are flagged sandbox."""
    if runtime_settings.get(db, "control")["execution_mode"] != "sandbox":
        raise HTTPException(409, "only available in sandbox mode")
    inbound.ingest(db, channel=body.channel, contact=body.contact, body=body.body,
                   external_id=f"sandbox-{uuid.uuid4().hex}", sandbox=True)
    return {}


@app.get("/api/onboarding")
def onboarding(user=VIEWER, db=DB):
    out = []
    for lead in db.query(Lead).filter(Lead.stage.in_(["interested", "demo_scheduled", "pilot", "onboarded"])):
        row = db.query(Onboarding).filter_by(lead_id=lead.id).first()
        out.append({"lead_id": lead.id, "name": lead.name, "stage": lead.stage, "next_action": lead.next_action,
                    "blockers": row.blockers if row else "", "checklist": row.checklist if row else [],
                    "requirements": row.requirements if row else "", "proposal": row.proposal if row else "",
                    "appointments": rows(db.query(Appointment).filter_by(lead_id=lead.id), "starts_at", "status",
                                         "sandbox")})
    return out


# ---- content and assets ---------------------------------------------------

@app.get("/api/campaigns")
def campaigns(user=VIEWER, db=DB):
    return [cols(c) for c in db.query(Campaign).order_by(Campaign.id.desc())]


@app.get("/api/content")
def content(user=VIEWER, db=DB):
    local = not get_settings().s3_bucket
    return [{**cols(c), "urls": [media.public_url(f) for f in c.files] if local else []}
            for c in db.query(Content).order_by(Content.id.desc()).limit(200)]


@app.get("/api/assets")
def assets(user=VIEWER, db=DB):
    return [cols(a) for a in db.query(Asset).order_by(Asset.id.desc()).limit(200)]


KINDS = {".png": "image", ".jpg": "image", ".jpeg": "image", ".mp4": "video", ".mov": "video",
         ".mp3": "audio", ".wav": "audio", ".txt": "document", ".md": "document"}


@app.post("/api/assets")
def upload(file: UploadFile = File(...), rights: str = Form(...), user=OPERATOR, db=DB):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in KINDS:
        raise HTTPException(415, f"allowed types: {', '.join(KINDS)}")
    data = file.file.read(100 * 1024 * 1024 + 1)
    if len(data) > 100 * 1024 * 1024:
        raise HTTPException(413, "file is larger than 100 MB")
    if KINDS[suffix] == "document":  # text documents become company knowledge
        if user.role != "founder":
            raise HTTPException(403, "only the founder can add company knowledge")
        knowledge.remember(db, "company", Path(file.filename).name, data.decode("utf-8", errors="replace"),
                           source=user.email)
    path = media.media_root() / f"{uuid.uuid4().hex}{suffix}"
    path.write_bytes(data)
    asset = Asset(filename=Path(file.filename).name[:300], path=str(path), kind=KINDS[suffix], rights=rights[:300])
    db.add(asset)
    log(db, user.email, "asset", f"uploaded {asset.filename}")
    return {}


@app.post("/api/assets/{asset_id}/approve")
def approve_asset(asset_id: int, user=FOUNDER, db=DB):
    asset = found(db.get(Asset, asset_id))
    asset.approved = True
    log(db, user.email, "asset", f"approved usage rights for {asset.filename}")
    return {}


@app.get("/api/media/{name}")
def serve_media(name: str, token: str):
    try:
        ok = unsign(token, "media")["f"] == name
    except Exception:
        ok = False
    path = media.media_root() / Path(name).name
    if not ok or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


# ---- memory ---------------------------------------------------------------

@app.get("/api/memory")
def memory(q: str = "", layer: str = "", user=VIEWER, db=DB):
    if q:
        items = knowledge.search(db, q, layers=[layer] if layer else None, limit=30)
    else:
        query = db.query(Memory)
        if layer:
            query = query.filter_by(layer=layer)
        items = query.order_by(Memory.id.desc()).limit(200)
    return [cols(m) for m in items]


class MemoryIn(BaseModel):
    layer: str
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)


@app.post("/api/memory")
def add_memory(body: MemoryIn, user=FOUNDER, db=DB):
    try:
        knowledge.remember(db, body.layer, body.title, body.content, source=user.email)
    except ValueError as e:
        raise HTTPException(422, str(e))
    log(db, user.email, "knowledge", f"added to {body.layer}: {body.title}")
    return {}


# ---- integrations ---------------------------------------------------------

@app.get("/api/integrations")
def integrations(user=VIEWER, db=DB):
    out = []
    for name, adapter in ADAPTERS.items():
        row = db.get(Integration, name)
        out.append({"provider": name, "label": adapter.label, "fields": adapter.fields,
                    "status": row.status if row else "not_configured", "oauth": name in oauth.FLOWS,
                    "last_tested_at": row.last_tested_at if row else None,
                    "last_error": row.last_error if row else ""})
    return out


@app.put("/api/integrations/{provider}")
def set_integration(provider: str, body: dict[str, str], user=FOUNDER, db=DB):
    if provider not in ADAPTERS:
        raise HTTPException(404)
    creds = {}
    existing = db.get(Integration, provider)
    if existing and existing.secret:
        from ..security import decrypt
        creds = decrypt(existing.secret)
    creds |= {k: v.strip() for k, v in body.items() if k in ADAPTERS[provider].fields + ["access_token"] and v}
    if not creds:
        raise HTTPException(422, "no credential values given")
    try:
        store.save(db, provider, creds, user.email)
    except RuntimeError as e:
        raise HTTPException(500, str(e))
    return {}


@app.post("/api/integrations/{provider}/test")
def test_integration(provider: str, user=FOUNDER, db=DB):
    if provider not in ADAPTERS:
        raise HTTPException(404)
    ok, detail = store.test(db, provider)
    return {"ok": ok, "detail": detail}


@app.get("/api/oauth/{provider}/start")
def oauth_start(provider: str, user=FOUNDER):
    try:
        return {"url": oauth.start_url(provider)}
    except (LookupError, KeyError) as e:
        raise HTTPException(409, str(e))


@app.get("/api/oauth/callback")
def oauth_callback(code: str, state: str, db=DB):
    # the signed, short-lived state proves a founder started this flow
    try:
        provider, tokens = oauth.exchange(code, state)
    except Exception:
        raise HTTPException(400, "authorisation failed; start again from the integrations page")
    from ..security import decrypt
    row = db.get(Integration, provider)
    creds = decrypt(row.secret) if row and row.secret else {}
    store.save(db, provider, creds | tokens, "oauth")
    return RedirectResponse(f"{get_settings().public_base_url}/integrations")


# ---- Meta webhooks (Instagram, Facebook, WhatsApp) ------------------------

@app.get("/api/webhooks/meta")
def meta_verify(request: Request):
    p, token = request.query_params, get_settings().meta_verify_token
    if token and p.get("hub.mode") == "subscribe" and p.get("hub.verify_token") == token:
        return PlainTextResponse(p.get("hub.challenge", ""))
    raise HTTPException(403)


def parse_meta(data: dict):
    """Yield (channel, contact, body, external_id) from a Meta webhook."""
    obj = data.get("object")
    for entry in data.get("entry", []):
        own = str(entry.get("id"))
        channel = "instagram" if obj == "instagram" else "facebook"
        for event in entry.get("messaging", []):
            msg = event.get("message", {})
            if msg.get("text") and not msg.get("is_echo") and event["sender"]["id"] != own:
                yield channel, event["sender"]["id"], msg["text"], msg["mid"]
        for change in entry.get("changes", []):
            value = change.get("value", {})
            if obj == "whatsapp_business_account":
                for msg in value.get("messages", []):
                    if msg.get("type") == "text":
                        yield "whatsapp", msg["from"], msg["text"]["body"], msg["id"]
            elif change.get("field") in ("comments", "feed"):
                author = str(value.get("from", {}).get("id", ""))
                comment_id = value.get("comment_id") or value.get("id")
                text = value.get("text") or value.get("message")
                if author and author != own and comment_id and text:
                    yield f"{channel}_comment", author, text, comment_id


@app.post("/api/webhooks/meta")
async def meta_events(request: Request):
    raw = await request.body()
    secret = get_settings().meta_app_secret
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(expected, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(403, "bad signature")
    with session_scope() as db:
        for channel, contact, body, external_id in parse_meta(json.loads(raw)):
            inbound.ingest(db, channel=channel, contact=contact, body=body, external_id=external_id)
    return {}


# ---- costs, logs, reports, settings ---------------------------------------

@app.get("/api/costs")
def costs(user=VIEWER, db=DB):
    day = func.date(func.timezone(get_settings().timezone, Usage.created_at))
    q = lambda col: [{"key": str(k), "cost_usd": round(c or 0, 4), "tokens": int(t or 0)} for k, c, t in db.execute(
        select(col, func.sum(Usage.cost_usd), func.sum(Usage.input_tokens + Usage.output_tokens))
        .where(Usage.created_at > now() - timedelta(days=30)).group_by(col).order_by(col))]
    return {"by_agent": q(Usage.agent), "by_model": q(Usage.model), "by_day": q(day)}


@app.get("/api/logs")
def logs(user=VIEWER, db=DB):
    return {"incidents": [cols(i) for i in db.query(Incident).order_by(Incident.id.desc()).limit(100)],
            "dead_jobs": [cols(j) for j in db.query(Job).filter_by(status="dead").order_by(Job.id.desc()).limit(50)],
            "audit": activity(user=user, db=db, limit_=300)}


@app.post("/api/incidents/{iid}/close")
def close_incident(iid: int, user=OPERATOR, db=DB):
    found(db.get(Incident, iid)).status = "closed"
    return {}


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: int, user=FOUNDER, db=DB):
    job = found(db.get(Job, job_id))
    if job.status == "dead":
        job.status, job.attempts, job.run_at = "queued", 0, now()
    return {}


@app.get("/api/reports")
def list_reports(user=VIEWER, db=DB):
    return [cols(r) for r in db.query(Report).order_by(Report.id.desc()).limit(30)]


@app.post("/api/reports")
def make_report(period: str = "daily", user=OPERATOR, db=DB):
    if period not in ("daily", "weekly"):
        raise HTTPException(422)
    reports.generate(db, period, f"{period}-{datetime.now():%Y%m%d-%H%M%S}")
    return {}


@app.get("/api/settings")
def get_all_settings(user=VIEWER, db=DB):
    return {k: runtime_settings.get(db, k) for k in runtime_settings.DEFAULTS}


class SettingsPatch(BaseModel):
    priorities: str | None = None
    execution_mode: str | None = Field(None, pattern="^(sandbox|production)$")
    daily_usd: float | None = Field(None, ge=0, le=10000)
    task_usd: float | None = Field(None, ge=0, le=100)
    report_recipient: str | None = None
    policy: dict[str, dict] | None = None


@app.patch("/api/settings")
def patch_settings(body: SettingsPatch, user=FOUNDER, db=DB):
    if body.priorities is not None:
        runtime_settings.put(db, "priorities", {"text": body.priorities[:2000]})
    if body.execution_mode:
        runtime_settings.put(db, "control", {"execution_mode": body.execution_mode})
    budgets = {k: v for k, v in (("daily_usd", body.daily_usd), ("task_usd", body.task_usd)) if v is not None}
    if budgets:
        runtime_settings.put(db, "budget", budgets)
    if body.report_recipient is not None:
        runtime_settings.put(db, "reports", {"recipient": body.report_recipient.strip()})
    for name, rule in (body.policy or {}).items():
        current = runtime_settings.get(db, "policy")
        if (name not in current or rule.get("mode") not in ("approval", "auto", "blocked")
                or not isinstance(rule.get("daily_limit"), int) or not 0 <= rule["daily_limit"] <= 1000):
            raise HTTPException(422, f"invalid policy for {name}")
        runtime_settings.put(db, "policy", {name: {"mode": rule["mode"], "daily_limit": rule["daily_limit"]}})
    log(db, user.email, "settings", f"changed {', '.join(body.model_dump(exclude_none=True))}")
    return {}


class Kill(BaseModel):
    on: bool


@app.post("/api/kill-switch")
def kill_switch(body: Kill, user=OPERATOR, db=DB):
    if not body.on and user.role != "founder":
        raise HTTPException(403, "only the founder can resume outbound activity")
    runtime_settings.put(db, "control", {"kill_switch": body.on})
    log(db, user.email, "control", "EMERGENCY STOP engaged" if body.on else "emergency stop released",
        level="error" if body.on else "info")
    return {}

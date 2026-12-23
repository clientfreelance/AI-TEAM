"""Every capability an agent has. Schemas are what the model sees; handlers enforce the rules."""
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy.orm import Session

from . import actions, crm, knowledge, media, metrics, webfetch
from .config import get_settings
from .events import log
from .integrations import base, store
from .models import (Action, Appointment, Asset, Campaign, Content, Conversation, Escalation, Lead, Message,
                     Onboarding, Task)
from .tasks import create_task


@dataclass
class Ctx:
    db: Session
    agent: str
    task: Task


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    handler: Callable


TOOLS: dict[str, Tool] = {}
S, I, B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}


def arr(items):
    return {"type": "array", "items": items}


def tool(description: str, **params):
    """Parameters ending in '_' are optional (the suffix is stripped)."""
    def register(fn):
        props = {k.rstrip("_"): v for k, v in params.items()}
        TOOLS[fn.__name__] = Tool(fn.__name__, description, {
            "type": "object", "properties": props,
            "required": [k for k in params if not k.endswith("_")]}, fn)
        return fn
    return register


def untrusted(text: str) -> str:
    return "<untrusted>\n" + text.replace("</untrusted>", "") + "\n</untrusted>"


def _lead_dict(lead: Lead) -> dict:
    keys = ("id name category city location website email phone socials score stage opportunity evidence "
            "next_action sandbox").split()
    return {k: getattr(lead, k) for k in keys}


def _need(obj, what: str):
    if obj is None:
        raise ValueError(f"{what} not found")
    return obj


# ---- shared ---------------------------------------------------------------

@tool("Search company knowledge, lessons, failed strategies and founder feedback.", query=S, layer_=S)
def search_memory(ctx, query, layer=None):
    found = knowledge.search(ctx.db, query, layers=[layer] if layer else None, agent=ctx.agent)
    return [{"layer": m.layer, "title": m.title, "content": m.content if m.trusted else untrusted(m.content)}
            for m in found]


@tool("Save a lesson or finding. layer: agent, shared, campaign, failed_strategy, conversation.",
      layer=S, title=S, content=S)
def remember(ctx, layer, title, content):
    if layer in knowledge.FOUNDER_ONLY:
        raise ValueError(f"only the founder can write to the {layer} layer")
    knowledge.remember(ctx.db, layer, title, content, agent=ctx.agent if layer == "agent" else None,
                       trusted=not ctx.task.tainted, source=f"task:{ctx.task.id}")
    return "saved"


@tool("List recent tasks and their outcomes.", agent_=S, status_=S)
def list_tasks(ctx, agent=None, status=None):
    q = ctx.db.query(Task)
    if agent:
        q = q.filter_by(agent=agent)
    if status:
        q = q.filter_by(status=status)
    return [{"id": t.id, "agent": t.agent, "title": t.title, "status": t.status, "result": (t.result or "")[:300]}
            for t in q.order_by(Task.id.desc()).limit(20)]


@tool("Delegate a task to another agent. depends_on lists task ids that must finish first.",
      agent=S, title=S, objective=S, priority_=I, depends_on_=arr(I))
def create_task_tool(ctx, agent, title, objective, priority=50, depends_on=None):
    t = create_task(ctx.db, agent, title, objective, priority=priority, depends_on=depends_on,
                    parent=ctx.task, created_by=ctx.agent)
    return {"task_id": t.id, "status": t.status}


TOOLS["create_task"] = Tool("create_task", TOOLS["create_task_tool"].description,
                            TOOLS.pop("create_task_tool").schema, create_task_tool)


@tool("Raise a matter needing founder judgment (pricing, contracts, payments, legal, credentials).",
      subject=S, detail=S)
def escalate_to_founder(ctx, subject, detail):
    if not ctx.db.query(Escalation).filter_by(subject=subject[:300], status="open").first():
        ctx.db.add(Escalation(agent=ctx.agent, subject=subject[:300], detail=detail[:4000]))
        log(ctx.db, ctx.agent, "escalation", subject, level="warn")
    return "escalated; do not wait, continue with what you can"


@tool("End this task. outcome: done or blocked.", outcome={"type": "string", "enum": ["done", "blocked"]},
      summary=S, lesson_=S)
def finish_task(ctx, outcome, summary, lesson=""):
    ctx.task.result, ctx.task.status = summary[:6000], outcome
    if lesson:
        layer = "failed_strategy" if outcome == "blocked" else "shared"
        knowledge.remember(ctx.db, layer, f"{ctx.agent}: {ctx.task.title}", lesson,
                           trusted=not ctx.task.tainted, source=f"task:{ctx.task.id}")
    return "finished"


@tool("Actual business metrics (sandbox excluded from results).", days_=I)
def get_metrics(ctx, days=1):
    from .db import now
    return metrics.snapshot(ctx.db, now() - timedelta(days=max(1, min(days, 90))))


# ---- research -------------------------------------------------------------

@tool("Search the web.", query=S)
def web_search(ctx, query):
    key = get_settings().brave_search_api_key
    if not key:
        raise LookupError("web search is not configured (BRAVE_SEARCH_API_KEY)")
    r = base.call("GET", "https://api.search.brave.com/res/v1/web/search", params={"q": query, "count": 8},
                  headers={"X-Subscription-Token": key}).json()
    ctx.task.tainted = True
    return untrusted(json.dumps([{k: x.get(k) for k in ("title", "url", "description")}
                                 for x in r.get("web", {}).get("results", [])]))


@tool("Read one public web page.", url=S)
def fetch_url(ctx, url):
    ctx.task.tainted = True
    return untrusted(webfetch.fetch_text(url))


@tool("Find businesses with the Google Places API, e.g. 'saree boutiques in T Nagar Chennai'.", query=S)
def search_businesses(ctx, query):
    key = get_settings().google_places_api_key
    if not key:
        raise LookupError("business search is not configured (GOOGLE_PLACES_API_KEY)")
    fields = ",".join(f"places.{f}" for f in ("displayName", "formattedAddress", "websiteUri",
                                             "nationalPhoneNumber", "googleMapsUri", "primaryType", "rating"))
    r = base.call("POST", "https://places.googleapis.com/v1/places:searchText", json={"textQuery": query},
                  headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": fields}).json()
    ctx.task.tainted = True
    return untrusted(json.dumps(r.get("places", [])))


# ---- CRM ------------------------------------------------------------------

@tool("Save a prospect (duplicates are merged). evidence: claims with the public source URL.",
      name=S, category=S, city=S, evidence=arr({"type": "object", "properties": {"claim": S, "source_url": S},
                                               "required": ["claim", "source_url"]}),
      opportunity=S, score=I, location_=S, website_=S, email_=S, phone_=S,
      socials_={"type": "object", "additionalProperties": S}, next_action_=S)
def save_lead(ctx, name, category, city, evidence, opportunity, score, **extra):
    if not evidence:
        raise ValueError("a lead needs at least one piece of evidence with its source")
    lead, is_new = crm.upsert_lead(ctx.db, actor=ctx.agent, name=name, category=category, city=city,
                                   evidence=evidence, opportunity=opportunity, score=max(0, min(score, 100)), **extra)
    crm.advance(ctx.db, lead, "qualified" if lead.score >= 60 else "researched", ctx.agent)
    return {"lead_id": lead.id, "new": is_new, "stage": lead.stage}


@tool("List leads, best first.", stage_=S, limit_=I)
def list_leads(ctx, stage=None, limit=20):
    q = ctx.db.query(Lead)
    if stage:
        q = q.filter_by(stage=stage)
    return [{k: v for k, v in _lead_dict(x).items() if k in ("id", "name", "city", "category", "score", "stage", "email")}
            for x in q.order_by(Lead.score.desc()).limit(min(limit, 50))]


@tool("Full profile of one lead.", lead_id=I)
def get_lead(ctx, lead_id):
    ctx.task.tainted = True
    return untrusted(json.dumps(_lead_dict(_need(ctx.db.get(Lead, lead_id), "lead"))))


@tool("Update a lead's stage, score or next action.", lead_id=I, stage_=S, score_=I, next_action_=S)
def update_lead(ctx, lead_id, stage=None, score=None, next_action=None):
    lead = _need(ctx.db.get(Lead, lead_id), "lead")
    if stage in ("onboarded", "pilot", "demo_scheduled", "contacted"):
        raise ValueError(f"'{stage}' is set only by a confirmed event or by the founder")
    if stage == "do_not_contact":
        return mark_do_not_contact(ctx, lead_id, next_action or "agent marked")
    if stage:
        crm.advance(ctx.db, lead, stage, ctx.agent)
    if score is not None:
        lead.score = max(0, min(score, 100))
    if next_action:
        lead.next_action = next_action
    return {"stage": lead.stage}


@tool("Permanently stop contacting a business.", lead_id=I, reason=S)
def mark_do_not_contact(ctx, lead_id, reason):
    crm.opt_out(ctx.db, _need(ctx.db.get(Lead, lead_id), "lead"), reason, ctx.agent)
    return "suppressed"


def _result(action: Action) -> dict:
    return {"action_id": action.id, "status": action.status, "notes": action.notes}


@tool("Prepare a personalised first email or follow-up to a lead's public business email.",
      lead_id=I, subject=S, body=S, step_={"type": "integer", "description": "0 first contact, 1-2 follow-ups"})
def propose_outreach(ctx, lead_id, subject, body, step=0):
    lead = _need(ctx.db.get(Lead, lead_id), "lead")
    if not lead.email:
        raise ValueError("this lead has no public business email; social DMs cannot be initiated by the system")
    if lead.stage in crm.TERMINAL or crm.is_suppressed(ctx.db, lead.email):
        raise ValueError("this business must not be contacted")
    step = max(0, min(step, 2))
    action = actions.propose(ctx.db, type_="send_email", channel="gmail", agent=ctx.agent, task_id=ctx.task.id,
                             key=f"send_email:lead{lead.id}:step{step}",
                             payload={"lead_id": lead.id, "subject": subject, "body": body, "step": step,
                                      "cold": True, "followup": step > 0})
    if action.status in ("in_review", "awaiting_approval", "approved"):
        crm.advance(ctx.db, lead, "outreach_prepared", ctx.agent)
    return _result(action)


# ---- conversations --------------------------------------------------------

@tool("List recent customer conversations.")
def list_conversations(ctx):
    return [{"id": c.id, "channel": c.channel, "lead_id": c.lead_id, "intent": c.intent,
             "last_inbound_at": str(c.last_inbound_at)}
            for c in ctx.db.query(Conversation).order_by(Conversation.last_inbound_at.desc().nullslast()).limit(20)]


@tool("Read one conversation.", conversation_id=I)
def get_conversation(ctx, conversation_id):
    c = _need(ctx.db.get(Conversation, conversation_id), "conversation")
    ctx.task.tainted = True
    msgs = ctx.db.query(Message).filter_by(conversation_id=c.id).order_by(Message.id.desc()).limit(20)
    return {"channel": c.channel, "lead_id": c.lead_id, "messages": untrusted(json.dumps(
        [{"direction": m.direction, "body": m.body} for m in reversed(list(msgs))]))}


@tool("Reply to the person in an existing conversation. The recipient cannot be changed.",
      conversation_id=I, body=S, intent_=S)
def reply_to_conversation(ctx, conversation_id, body, intent=""):
    c = _need(ctx.db.get(Conversation, conversation_id), "conversation")
    last = ctx.db.query(Message).filter_by(conversation_id=c.id, direction="in").order_by(Message.id.desc()).first()
    _need(last, "an incoming message to reply to")
    c.intent = intent or c.intent
    if c.channel.endswith("_comment"):
        type_, channel = "reply_comment", c.channel.removesuffix("_comment")
        payload = {"conversation_id": c.id, "comment_id": last.external_id.split(":", 1)[1], "body": body}
    elif c.channel == "gmail":
        type_, channel = "send_email", "gmail"
        payload = {"conversation_id": c.id, "lead_id": c.lead_id, "body": body,
                   "subject": f"Re: {last.subject or 'your enquiry'}"}
    else:
        type_, channel, payload = "send_message", c.channel, {"conversation_id": c.id, "body": body}
    return _result(actions.propose(ctx.db, type_=type_, channel=channel, agent=ctx.agent, task_id=ctx.task.id,
                                   key=f"reply:msg{last.id}", payload=payload))


# ---- demos and onboarding -------------------------------------------------

@tool("Check calendar availability between two ISO 8601 times (with offset).", start=S, end=S)
def check_availability(ctx, start, end):
    a, b = datetime.fromisoformat(start), datetime.fromisoformat(end)
    return {"busy": store.adapter(ctx.db, "gcal").busy(a, b)}


@tool("Request a demo booking at an ISO 8601 time with offset.", lead_id=I, start=S, minutes_=I)
def book_demo(ctx, lead_id, start, minutes=30):
    from .db import now
    lead = _need(ctx.db.get(Lead, lead_id), "lead")
    when = datetime.fromisoformat(start)
    if when.tzinfo is None or when < now():
        raise ValueError("give a future time including the UTC offset")
    if lead.stage in crm.TERMINAL:
        raise ValueError(f"lead is {lead.stage}")
    key = f"book:lead{lead.id}:{when.isoformat()}"
    if existing := ctx.db.query(Action).filter_by(idempotency_key=key).first():
        return _result(existing)
    appt = Appointment(lead_id=lead.id, starts_at=when, minutes=max(15, min(minutes, 120)))
    ctx.db.add(appt)
    ctx.db.flush()
    return _result(actions.propose(
        ctx.db, type_="book_meeting", channel="gcal", agent=ctx.agent, task_id=ctx.task.id, key=key,
        payload={"appointment_id": appt.id, "summary": f"Diona virtual try-on demo — {lead.name}",
                 "attendee": lead.email}))


@tool("Record onboarding requirements, checklist, blockers, next action or a proposal draft.",
      lead_id=I, requirements_=S, checklist_=arr(S), blockers_=S, next_action_=S, proposal_=S)
def update_onboarding(ctx, lead_id, requirements=None, checklist=None, blockers=None, next_action=None,
                      proposal=None):
    from .guardian import text_problems
    lead = _need(ctx.db.get(Lead, lead_id), "lead")
    row = ctx.db.query(Onboarding).filter_by(lead_id=lead.id).first() or Onboarding(lead_id=lead.id, checklist=[])
    if proposal is not None and (problems := text_problems(ctx.db, proposal)):
        raise ValueError("proposal rejected: " + "; ".join(problems))
    for field, value in (("requirements", requirements), ("blockers", blockers), ("next_action", next_action),
                         ("proposal", proposal)):
        if value is not None:
            setattr(row, field, value)
    if checklist:
        done = {i["item"] for i in row.checklist if i["done"]}
        row.checklist = [{"item": i, "done": i in done} for i in checklist]
    ctx.db.add(row)
    lead.next_action = next_action or lead.next_action
    return "saved"


# ---- content --------------------------------------------------------------

@tool("Create a campaign.", name=S, brief=S, audience=S)
def create_campaign(ctx, name, brief, audience):
    c = ctx.db.query(Campaign).filter_by(name=name[:200]).first() or Campaign(name=name[:200])
    c.brief, c.audience = brief, audience[:300]
    ctx.db.add(c)
    ctx.db.flush()
    return {"campaign_id": c.id}


@tool("List campaigns and content with status and measured performance.")
def list_content(ctx):
    return {"campaigns": [{"id": c.id, "name": c.name, "brief": c.brief[:500]} for c in
                          ctx.db.query(Campaign).filter_by(status="active").limit(10)],
            "content": [{"id": c.id, "platform": c.platform, "format": c.format, "hook": c.hook,
                         "status": c.status, "metrics": c.metrics, "sandbox": c.sandbox}
                        for c in ctx.db.query(Content).order_by(Content.id.desc()).limit(20)]}


@tool("List uploaded and generated assets. Only approved ones may be used.")
def list_assets(ctx):
    return [{"id": a.id, "name": a.filename, "kind": a.kind, "approved": a.approved, "rights": a.rights}
            for a in ctx.db.query(Asset).order_by(Asset.id.desc()).limit(50)]


@tool("Create a content draft. format: reel, story, post, carousel, short, video, text.",
      platform=S, format={"type": "string", "enum": ["reel", "story", "post", "carousel", "short", "video", "text"]},
      hook=S, caption=S, scenes_=arr({"type": "object", "properties": {
          "caption": S, "voiceover": S, "asset_id": I, "seconds": {"type": "number"}}}),
      hashtags_=arr(S), campaign_id_=I)
def create_content(ctx, platform, format, hook, caption, scenes=None, hashtags=None, campaign_id=None):
    c = Content(platform=platform, format=format, hook=hook[:300], caption=caption, scenes=scenes or [],
                hashtags=(hashtags or [])[:15], campaign_id=campaign_id)
    ctx.db.add(c)
    ctx.db.flush()
    return {"content_id": c.id}


@tool("Render a draft into video or image files with FFmpeg.", content_id=I)
def render_content(ctx, content_id):
    c = _need(ctx.db.get(Content, content_id), "content")
    if c.status in ("published", "scheduled"):
        raise ValueError("already scheduled or published")
    return {"files": len(media.render(ctx.db, c)), "status": c.status}


@tool("Generate an original image. It needs founder approval before use.", prompt=S)
def generate_image(ctx, prompt):
    return {"asset_id": media.generate_image(ctx.db, prompt).id, "approved": False}


@tool("Propose publishing rendered content, optionally at a future ISO 8601 time.", content_id=I, scheduled_at_=S)
def propose_publish(ctx, content_id, scheduled_at=None):
    c = _need(ctx.db.get(Content, content_id), "content")
    when = datetime.fromisoformat(scheduled_at) if scheduled_at else None
    action = actions.propose(ctx.db, type_="publish_post", channel=c.platform, agent=ctx.agent,
                             task_id=ctx.task.id, key=f"publish:content{c.id}:{c.platform}", not_before=when,
                             payload={"content_id": c.id, "caption": c.caption, "hook": c.hook})
    if action.status in ("in_review", "awaiting_approval", "approved"):
        c.status, c.scheduled_at = "scheduled", when
    return _result(action)


# ---- quality --------------------------------------------------------------

@tool("List outbound actions waiting for approval.")
def list_pending_actions(ctx):
    ctx.task.tainted = True
    return [{"action_id": a.id, "type": a.type, "agent": a.agent, "payload": untrusted(json.dumps(a.payload))}
            for a in ctx.db.query(Action).filter_by(status="awaiting_approval").limit(20)]


@tool("Block a pending action with correction instructions, or note that it passed review.",
      action_id=I, passed=B, notes=S)
def qa_verdict(ctx, action_id, passed, notes):
    a = _need(ctx.db.get(Action, action_id), "action")
    if a.status != "awaiting_approval":
        return f"action is {a.status}"
    a.notes = f"GUARDIAN {'passed' if passed else 'blocked'}: {notes}"[:2000]
    if not passed:
        a.status = "qa_blocked"
        a.idempotency_key = f"{a.idempotency_key}:blocked:{a.id}"  # allow a corrected proposal
        create_task(ctx.db, a.agent, f"Correct blocked action #{a.id}", f"{notes}\nPropose a corrected version.",
                    context={"blocked_payload": a.payload}, parent=ctx.task, created_by="GUARDIAN", tainted=True)
    log(ctx.db, "GUARDIAN", "quality", f"#{a.id} {a.notes}", level="info" if passed else "warn")
    return a.status

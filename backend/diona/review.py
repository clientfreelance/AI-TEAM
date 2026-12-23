"""GUARDIAN's AI review of each outbound action, on top of the rule checks.

It can only block or pass to the normal policy. If it cannot give a clear verdict, a person decides.
"""
import json

from . import actions, budget, knowledge, llm, runtime_settings
from .agents import AGENTS
from .db import session_scope
from .events import log, redact
from .models import Action, Content, Usage
from .tasks import create_task
from .tools import untrusted

VERDICT = {"name": "verdict", "description": "Give your decision. Call exactly once.", "schema": {
    "type": "object", "properties": {"passed": {"type": "boolean"}, "notes": {"type": "string"}},
    "required": ["passed", "notes"]}}


def _ask(system: str, question: str):
    provider = llm.get_provider()
    if not provider:
        return None, "no AI model provider is configured", None
    reply = provider.chat(system, [VERDICT]).send(user=question)
    for call in reply.tool_calls:
        if call.name == "verdict" and isinstance(call.args.get("passed"), bool):
            return call.args["passed"], str(call.args.get("notes", ""))[:1500], reply
    return None, "no clear verdict", reply


def run(action_id: int):
    with session_scope() as db:
        action = db.get(Action, action_id)
        if not action or action.status != "in_review":
            return
        content = db.get(Content, action.payload.get("content_id") or 0)
        subject = {"type": action.type, "channel": action.channel, **action.payload}
        if content:
            subject |= {"scenes": content.scenes, "hashtags": content.hashtags}
        facts = knowledge.search(db, json.dumps(subject)[:2000], layers=["company", "brand", "commercial", "feedback"],
                                 limit=8)
        question = ("Verified knowledge:\n" + "\n".join(f"[{m.layer}] {m.title}: {m.content}" for m in facts)
                    + "\n\nProposed outbound action. Fail it for claims the knowledge does not support, misleading "
                      "or inappropriate wording, privacy or platform problems:\n"
                    + untrusted(json.dumps(subject, default=str)))
        over_budget = budget.blocked_reason(db, "GUARDIAN")

    passed, notes, reply = None, over_budget, None
    if not over_budget:
        try:
            passed, notes, reply = _ask(AGENTS["GUARDIAN"].prompt, question)
        except Exception as e:  # a failed review must never let the action through unattended
            notes = redact(f"{type(e).__name__}: {e}")[:300]

    with session_scope() as db:
        if reply:
            db.add(Usage(agent="GUARDIAN", provider=reply.provider, model=reply.model,
                         input_tokens=reply.input_tokens, output_tokens=reply.output_tokens, cost_usd=reply.cost_usd))
        action = db.get(Action, action_id, with_for_update=True)
        if action.status != "in_review":
            return
        if passed is False:
            original = action.idempotency_key
            action.status, action.notes = "qa_blocked", f"GUARDIAN blocked: {notes}"
            action.idempotency_key = f"{original}:blocked:{action.id}"  # allow one corrected proposal
            create_task(db, action.agent, f"Correct blocked action #{action.id}",
                        f"{notes}\nPropose a corrected version.", context={"blocked_payload": action.payload},
                        created_by="GUARDIAN", tainted=True, dedupe_key=f"fix:{original}"[:200])
        elif passed and runtime_settings.get(db, "policy")[action.type]["mode"] == "auto":
            action.status, action.decided_by = "approved", "standing authorisation"
            action.notes = f"GUARDIAN passed: {notes}"
            actions.schedule(db, action)
        else:
            action.status = "awaiting_approval"
            action.notes = f"GUARDIAN passed: {notes}" if passed else f"AI review unavailable ({notes}); check carefully"
        log(db, "GUARDIAN", "quality", f"#{action.id} {action.status}: {action.notes}",
            level="warn" if not passed else "info", action_id=action.id)

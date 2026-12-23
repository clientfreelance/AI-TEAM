"""One agent task: retrieve context → reason → call tools → verify → record. Bounded on every axis."""
import json
from datetime import timedelta

from sqlalchemy.orm import Session

from . import budget, knowledge, llm, runtime_settings, telemetry
from .agents import AGENTS, OPERATING_RULES
from .db import now, session_scope
from .events import log, redact
from .models import Action, AgentState, Task, TaskStep, Usage
from .queue import Defer
from .tasks import finished
from .tools import TOOLS, Ctx, untrusted


def _briefing(db: Session, task: Task) -> str:
    memories = knowledge.search(db, f"{task.title} {task.objective}", agent=task.agent, limit=8)
    must = knowledge.search(db, task.objective, layers=["company", "brand", "commercial"], limit=4)
    seen = {m.id: m for m in [*must, *memories]}
    lines = [f"[{m.layer}] {m.title}: {m.content if m.trusted else untrusted(m.content)}" for m in seen.values()]
    parts = [f"Now: {now().isoformat()}",
             f"Founder priorities: {runtime_settings.get(db, 'priorities')['text']}",
             "Relevant knowledge and past outcomes:\n" + "\n".join(lines),
             f"Task #{task.id}: {task.title}\n{task.objective}"]
    if task.context:
        dumped = json.dumps(task.context, default=str)
        parts.append("Task data:\n" + (untrusted(dumped) if task.tainted else dumped))
    for dep in task.depends_on:
        parts.append(f"Result of task #{dep}: {(db.get(Task, dep).result or '')[:1500]}")
    earlier = db.query(TaskStep).filter_by(task_id=task.id, kind="tool").limit(30).all()
    if earlier:  # resuming after an interruption
        parts.append("This task was interrupted. Already executed (do not repeat):\n" + "\n".join(
            f"- {s.name} {json.dumps(s.input)[:200]} -> {'ok' if s.ok else 'failed'}: {s.output[:200]}"
            for s in earlier))
    return "\n\n".join(parts)


def _call_tool(task_id: int, agent: str, name: str, args: dict) -> tuple[str, bool, bool]:
    """Each tool call is its own transaction. Returns (output, ok, task_finished)."""
    tool = TOOLS.get(name)
    ok, done, out = False, False, ""
    if not tool or name not in AGENTS[agent].tools:
        out = f"permission denied: {agent} may not use {name}"
    elif missing := [k for k in tool.schema["required"] if k not in args]:
        out = f"missing required arguments: {missing}"
    elif unknown := [k for k in args if k not in tool.schema["properties"]]:
        out = f"unknown arguments: {unknown}"
    else:
        tainted = False
        try:
            with session_scope() as db:
                task = db.get(Task, task_id)
                result = tool.handler(Ctx(db, agent, task), **args)
                out = result if isinstance(result, str) else json.dumps(result, default=str)
                ok, done, tainted = True, name == "finish_task", task.tainted
        except Exception as e:
            out = redact(f"{type(e).__name__}: {e}")[:1000]
    with session_scope() as db:
        db.add(TaskStep(task_id=task_id, kind="tool", name=name, input=args, output=out[:4000], ok=ok))
        log(db, agent, "tool", f"{name}: {'ok' if ok else out[:200]}", level="info" if ok else "warn",
            task_id=task_id)
    return out[:12000], ok, done


def run_task(task_id: int, attempt: int = 1):
    with session_scope() as db:
        task = db.get(Task, task_id, with_for_update=True)
        if not task or task.status not in ("queued", "running"):
            return
        state = db.get(AgentState, task.agent)
        if runtime_settings.get(db, "control")["kill_switch"]:
            raise Defer(300, "emergency stop is on")
        if state and not state.enabled:
            raise Defer(600, f"{task.agent} is paused")
        if task.deadline_at and task.deadline_at < now():
            task.status, task.result, task.finished_at = "cancelled", "deadline passed", now()
            finished(db, task)
            return
        if reason := budget.blocked_reason(db, task.agent):
            log(db, "VAULT", "budget", f"Task #{task.id} deferred: {reason}", level="warn")
            raise Defer(3600, reason)
        provider = llm.get_provider(skip=attempt - 1)
        if not provider:
            task.status, task.result = "blocked", "No AI model provider is configured."
            log(db, task.agent, "blocked", f"Task #{task.id}: {task.result}", level="warn")
            finished(db, task)
            return
        limits = runtime_settings.get(db, "budget")
        task.status, task.started_at = "running", task.started_at or now()
        agent = AGENTS[task.agent]
        system = f"{agent.prompt}\n{OPERATING_RULES}"
        briefing = _briefing(db, task)
        log(db, agent.name, "start", f"Task #{task.id}: {task.title}", task_id=task.id)

    with telemetry.span("agent_task", agent=agent.name, task_id=task_id):
        chat = provider.chat(system, [{"name": t, "description": TOOLS[t].description, "schema": TOOLS[t].schema}
                                      for t in agent.tools])
        user, results, failures, nudged = briefing, None, {}, False
        for _ in range(limits["task_max_steps"]):
            with telemetry.span("model_call", agent=agent.name, provider=provider.name):
                reply = chat.send(user=user, results=results)
            user = None
            with session_scope() as db:
                db.add(Usage(agent=agent.name, task_id=task_id, provider=reply.provider, model=reply.model,
                             input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                             cost_usd=reply.cost_usd))
                db.add(TaskStep(task_id=task_id, kind="model", name=reply.model or provider.name,
                                output=reply.text[:4000]))
                task = db.get(Task, task_id)
                task.cost_usd += reply.cost_usd
                stop = None
                if runtime_settings.get(db, "control")["kill_switch"]:
                    stop = "emergency stop"
                elif task.status == "cancelled":
                    return
                elif task.cost_usd > limits["task_usd"]:
                    stop = "task cost ceiling reached"
                elif task.deadline_at and task.deadline_at < now():
                    stop = "deadline passed"
                elif reason := budget.blocked_reason(db, agent.name):
                    stop = reason
            if stop:
                return _close(task_id, "blocked", f"Stopped: {stop}")
            if not reply.tool_calls:
                if nudged:
                    return _close(task_id, "done", reply.text or "completed without a summary")
                user, results, nudged = "Call finish_task with your outcome and summary.", None, True
                continue
            results = []
            for call in reply.tool_calls:
                signature = f"{call.name}:{json.dumps(call.args, sort_keys=True, default=str)}"
                if failures.get(signature, 0) >= 2:
                    results.append((call.id, "refused: this exact call already failed twice", False))
                    continue
                out, ok, done = _call_tool(task_id, agent.name, call.name, call.args)
                if not ok:
                    failures[signature] = failures.get(signature, 0) + 1
                if done:
                    return _close(task_id)
                results.append((call.id, out, ok))
        _close(task_id, "failed", "step limit reached without finishing")


def _close(task_id: int, status: str | None = None, result: str | None = None):
    with session_scope() as db:
        task = db.get(Task, task_id)
        task.status, task.result = status or task.status, result or task.result
        task.finished_at = now()
        state = db.get(AgentState, task.agent)
        if state:
            state.last_run_at = now()
            state.consecutive_failures = state.consecutive_failures + 1 if task.status == "failed" else 0
        if task.status == "failed":
            knowledge.remember(db, "failed_strategy", f"{task.agent} failed: {task.title}", task.result or "",
                               source=f"task:{task.id}")
        log(db, task.agent, "finish", f"Task #{task.id} {task.status}: {(task.result or '')[:300]}",
            level="info" if task.status == "done" else "warn", task_id=task.id)
        finished(db, task)


def task_crashed(task_id: int, error: str, final: bool):
    with session_scope() as db:
        task = db.get(Task, task_id)
        db.add(TaskStep(task_id=task_id, kind="error", name="exception", output=redact(error)[:4000], ok=False))
        task.status = "queued"
    if final:
        _close(task_id, "failed", redact(error)[:1000])

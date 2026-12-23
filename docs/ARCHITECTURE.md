# Architecture

```
Next.js command center ──► FastAPI ──► PostgreSQL + pgvector ◄── workers ──► models / provider APIs
        webhooks ─────────►                   ▲
                                          scheduler
```

| Process | Job |
|---|---|
| `api` | Dashboard API, sign-in, OAuth, Meta webhooks, signed media links |
| `worker` | Claims jobs: agent tasks, outbound execution, system jobs. Scale with more replicas |
| `scheduler` | One active instance (database lock): agent schedules, health checks, inbox polling, reports |

## The loop

Observe (events, schedules) → retrieve context (memory, priorities, dependency results) → plan and delegate
(`create_task`) → execute (permitted tools only) → verify (tool results, action status) → record (task steps,
audit log, lessons) → adapt (lessons, failed strategies and founder rejections are retrieved next time).

Each task is bounded by a step limit, cost ceiling, deadline, delegation depth, daily task count, per-agent and
workforce budgets, and refusal to repeat an identical call that failed twice.

## Outbound safety

Agents cannot call a provider's write API. They create an **action**, which goes through rule checks, a
GUARDIAN AI review (when a model is configured; if it gives no clear verdict, a person decides), then
approval (or your standing authorisation), then the executor, which re-checks the emergency stop, daily limit,
suppression list, approved content hash and platform messaging rules.

- One idempotency key per intent, so the same outreach, reply, post or booking cannot be created twice.
- `executing` is committed before the network call. A timeout or crash afterwards leaves the action `unknown`;
  it is never retried automatically. You check the platform and resolve it.
- Recipients come from database records; a model cannot type an arbitrary address.
- Instagram, Facebook and WhatsApp messages only go out within 24 hours of the customer's message. Cold social
  DMs go to the human queue.
- Text from websites and customers is marked untrusted, and tools are restricted per agent. This reduces prompt
  injection risk but cannot remove it, so keep approval mode on for anything that matters.
- Rule checks catch common problems (invented prices, guarantees, placeholders, missing opt-out, duplicates,
  unapproved assets). They are pattern checks, not a fact checker.

## Choices that differ from the original brief

| Suggested | Used | Why |
|---|---|---|
| Redis + Celery | Queue in PostgreSQL (`SKIP LOCKED`, leases, dead letters) | One durable store; tasks and jobs commit in the same transaction; one less service |
| LangGraph | A small stateful loop (`runtime.py`) with persisted steps | Same resume and limit behaviour with less to maintain |
| Supabase Auth | Built-in accounts with founder, operator and viewer roles | Works self-hosted with no external dependency |
| n8n | Not included | Provider APIs are called directly |
| Langfuse | OpenTelemetry export | Point the OTLP variables at Langfuse or any collector |

## Not built yet

- AI video generation (Reels are composed with FFmpeg from approved images, footage and captions) and music.
- Slack or WhatsApp report delivery (reports are in the dashboard and optionally emailed).
- LinkedIn image and video posts, and LinkedIn and X comment or message handling.
- YouTube comments, and performance metrics for platforms other than Instagram.
- Semantic embeddings: memory search uses a local word-matching vector. Replace `knowledge.embed` to upgrade.
- Editing a proposal or message inside the approval screen: reject it with a reason instead.
- Multi-tenant use. The system is for one company.
- Rate limiting is per API process.

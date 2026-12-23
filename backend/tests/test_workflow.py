import socket

import httpx
import pytest

from diona import actions, crm, inbound, queue, runtime_settings, webfetch
from diona.db import now, session_scope
from diona.integrations import store
from diona.models import (Action, Appointment, Asset, Content, Incident, Integration, Job, Lead, Message, Task,
                          TaskStep)
from diona.orchestrator import followup, sentinel, tick
from diona.tasks import create_task
from diona.worker import drain

DONE = [("finish_task", {"outcome": "done", "summary": "ok", "lesson": "worked"})]
LEAD = {"name": "Lakshmi Sarees", "category": "saree boutique", "city": "Chennai", "score": 80,
        "website": "https://lakshmisarees.example", "email": "hello@lakshmisarees.example",
        "opportunity": "Shoppers cannot try many sarees", "evidence": [{"claim": "sells sarees", "source_url": "x"}]}
EMAIL = {"lead_id": 1, "subject": "Trying sarees without draping each one",
         "body": "Hello, your boutique's saree range is wide. Diona lets shoppers preview a saree on themselves. "
                 "Would a short demo help? Reply 'stop' and we will not write again."}


def one(model_, **kw):
    with session_scope() as db:
        return db.query(model_).filter_by(**kw).one()


def every(model_, **kw):
    with session_scope() as db:
        return db.query(model_).filter_by(**kw).all()


def approve_all():
    with session_scope() as db:
        for a in db.query(Action).filter_by(status="awaiting_approval"):
            actions.decide(db, a, True, "founder@x", a.payload_hash)


def task(agent, title="t", **kw):
    with session_scope() as db:
        return create_task(db, agent, title, "objective", **kw).id


def propose_email(body=EMAIL["body"], key="k1"):
    with session_scope() as db:
        lead = crm.upsert_lead(db, **{k: v for k, v in LEAD.items()})[0]
        return actions.propose(db, type_="send_email", channel="gmail", agent="HUNTER", key=key,
                               payload={"lead_id": lead.id, "subject": "Hi", "body": body, "cold": True}).id


def production(http, handler):
    seen = http(handler)
    with session_scope() as db:
        runtime_settings.put(db, "control", {"execution_mode": "production"})
        store.save(db, "gmail", {"access_token": "tok"}, "test")
        assert store.test(db, "gmail")[0]
    return seen


def gmail_api(send):
    def handler(request):
        if request.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "team@diona.example"})
        return send(request)
    return handler


def google_api(sent):
    def handler(request):
        url = str(request.url)
        if url.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "team@diona.example"})
        if url.endswith("/calendars/primary"):
            return httpx.Response(200, json={"id": "primary"})
        if url.endswith("/freeBusy"):
            return httpx.Response(200, json={"calendars": {"primary": {"busy": []}}})
        sent.append(url)
        return httpx.Response(200, json={"id": f"ext{len(sent)}"})
    return handler


def test_sandbox_rehearsal_never_counts_as_contact(http):
    propose_email()
    approve_all()
    drain()
    assert one(Action).sandbox and one(Action).status == "succeeded"
    assert one(Lead).stage == "discovered" and not every(Job, kind="followup")
    sent = []
    production(http, gmail_api(lambda r: sent.append(1) or httpx.Response(200, json={"id": "g"})))
    propose_email()  # the rehearsal does not block the real send
    approve_all()
    drain()
    assert len(sent) == 1 and one(Lead).stage == "contacted"


def test_end_to_end_lead_to_booked_demo(model, http):
    sent = []
    production(http, google_api(sent))
    with session_scope() as db:
        store.save(db, "gcal", {"access_token": "tok"}, "test")
        assert store.test(db, "gcal")[0]
    model({
        "NEXUS": [[("create_task", {"agent": "SCOUT", "title": "Find boutiques", "objective": "Chennai"})], DONE],
        "SCOUT": [[("save_lead", LEAD), ("save_lead", LEAD)],
                  [("create_task", {"agent": "HUNTER", "title": "Contact Lakshmi", "objective": "lead 1"})], DONE],
        "HUNTER": [[("propose_outreach", EMAIL)], DONE],
    })
    task("NEXUS")
    drain()
    assert len(every(Lead)) == 1, "duplicate was merged"
    action = one(Action)
    assert action.status == "awaiting_approval" and not every(Message), "nothing sent without approval"
    assert one(Lead).stage == "outreach_prepared"

    approve_all()
    drain()
    action = one(Action)
    assert action.status == "succeeded" and not action.sandbox and len(sent) == 1
    assert one(Lead).stage == "contacted"
    assert one(Job, idempotency_key="followup:1:1").run_at > now()

    model({"ECHO": [[("reply_to_conversation", {"conversation_id": 1, "intent": "demo",
                                                "body": "Happy to show you. Would Friday 11am work?"}),
                     ("create_task", {"agent": "ATLAS", "title": "Book demo", "objective": "lead 1"})], DONE],
           "ATLAS": [[("book_demo", {"lead_id": 1, "start": "2031-01-10T11:00:00+05:30"}),
                      ("update_onboarding", {"lead_id": 1, "checklist": ["Collect saree images"],
                                             "next_action": "Run demo"})], DONE]})
    with session_scope() as db:
        assert inbound.ingest(db, channel="gmail", contact=LEAD["email"], body="Sounds interesting, can we see it?",
                              external_id="m1")
        assert inbound.ingest(db, channel="gmail", contact=LEAD["email"], body="dup", external_id="m1") is None
    drain()
    assert one(Lead).stage == "responded"
    approve_all()
    drain()
    assert one(Appointment).status == "booked" and len(sent) == 3  # email, reply, calendar event
    assert one(Lead).stage == "demo_scheduled"
    assert {t.status for t in every(Task)} == {"done"}

    with session_scope() as db:  # the reply arrived, so the follow-up does nothing
        followup(db, {"lead_id": 1, "step": 1})
    assert not [t for t in every(Task) if t.title.startswith("Follow up")]


def test_real_send_happens_exactly_once(http):
    sent = []
    production(http, gmail_api(lambda r: sent.append(r) or httpx.Response(200, json={"id": "g1"})))
    aid = propose_email()
    assert propose_email() == aid, "same idempotency key, same action"
    approve_all()
    drain()
    actions.execute(aid)
    assert len(sent) == 1
    action = one(Action)
    assert (action.status, action.external_id, action.sandbox) == ("succeeded", "g1", False)


def test_ambiguous_failure_is_never_retried(http):
    calls = []

    def timeout(request):
        calls.append(1)
        raise httpx.ReadTimeout("slow")

    production(http, gmail_api(timeout))
    aid = propose_email()
    approve_all()
    drain()
    actions.execute(aid)
    assert len(calls) == 1 and one(Action).status == "unknown"
    assert every(Incident)


def test_transient_failure_is_retried_then_sent_once(http):
    replies = [httpx.Response(429), httpx.Response(200, json={"id": "g2"})]
    production(http, gmail_api(lambda r: replies.pop(0)))
    propose_email()
    approve_all()
    drain()
    assert one(Action).status == "approved"
    with session_scope() as db:
        db.query(Job).filter_by(kind="execute_action").one().run_at = now()
    drain()
    assert one(Action).status == "succeeded" and not replies


def test_kill_switch_holds_outbound(http):
    sent = []
    production(http, gmail_api(lambda r: sent.append(1) or httpx.Response(200, json={"id": "g"})))
    propose_email()
    approve_all()
    with session_scope() as db:
        runtime_settings.put(db, "control", {"kill_switch": True})
    drain()
    assert not sent and one(Action).status == "approved"
    assert one(Job, kind="execute_action").status == "queued"


def test_opt_out_cancels_approved_message():
    propose_email()
    approve_all()
    with session_scope() as db:
        inbound.ingest(db, channel="gmail", contact=LEAD["email"], body="Please unsubscribe me", external_id="x")
    drain()
    assert one(Action).status == "cancelled" and one(Lead).stage == "do_not_contact"


def test_quoted_footer_is_not_an_opt_out():
    propose_email()
    with session_scope() as db:
        inbound.ingest(db, channel="gmail", contact=LEAD["email"], external_id="q",
                       body="Yes please!\nOn Tue, Diona wrote:\n> Reply 'stop' to unsubscribe")
    assert one(Lead).stage == "responded"


@pytest.mark.parametrize("body", [
    "We guarantee 40% more sales. Reply stop to opt out.",
    "Only ₹999 per month. Reply stop to opt out.",
    "Dear [Name], see our try-on. Reply stop to opt out.",
    "A first email with no way out of it at all.",
])
def test_guardian_blocks(body):
    propose_email(body=body)
    assert one(Action).status == "qa_blocked"


def test_social_dm_cannot_be_initiated():
    with session_scope() as db:
        a = actions.propose(db, type_="send_message", channel="instagram", agent="ECHO", key="dm",
                            payload={"body": "hello"})
        assert a.status == "human_queue"


def test_permissions_repeat_guard_and_step_limit(model):
    bad = [("web_search", {"query": "x"})]
    provider = model({"ECHO": [bad, bad, bad] + [[("list_conversations", {})]] * 30})
    tid = task("ECHO")
    drain()
    steps = every(TaskStep, task_id=tid, kind="tool")
    assert "permission denied" in steps[0].output and len([s for s in steps if s.name == "web_search"]) == 2
    assert any(r and "already failed twice" in r[0][1] for _, _, r in provider.log)
    assert one(Task).status == "failed" and "step limit" in one(Task).result


def test_dependencies_budget_and_missing_model(model):
    model({})
    with session_scope() as db:
        first = create_task(db, "SCOUT", "first", "o")
        second = create_task(db, "HUNTER", "second", "o", depends_on=[first.id])
        assert second.status == "waiting"
    drain()
    assert one(Task, title="second").status == "done"
    with session_scope() as db:
        runtime_settings.put(db, "budget", {"daily_usd": 0})
    task("SCOUT", "third")
    drain()
    assert one(Task, title="third").status == "queued", "deferred by budget"
    from diona.llm import providers
    providers.set_override(None)
    with session_scope() as db:
        runtime_settings.put(db, "budget", {"daily_usd": 5})
        db.query(Job).filter_by(status="queued").one().run_at = now()
    drain()
    assert one(Task, title="third").status == "blocked"


def test_crash_recovery(model):
    model({})
    task("SCOUT")
    with session_scope() as db:
        queue.claim(db, "dead-worker")
    with session_scope() as db:
        db.query(Job).one().lease_expires_at = now().replace(year=2000)
    with session_scope() as db:
        sentinel(db, {})
    drain()
    assert one(Task).status == "done"


def test_interrupted_send_becomes_unknown():
    aid = propose_email()
    with session_scope() as db:
        a = db.get(Action, aid)
        a.status, a.executed_at = "executing", now().replace(year=2000)
    with session_scope() as db:
        sentinel(db, {})
    assert one(Action).status == "unknown"


def test_content_pipeline_renders_and_publishes(model):
    with session_scope() as db:
        import subprocess
        from diona.media import media_root
        path = media_root() / "saree.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=600x800",
                        "-frames:v", "1", str(path)], check=True)
        db.add(Asset(filename="saree.png", path=str(path), kind="image", approved=True, rights="own photo"))
    model({"PIXEL": [[("create_content", {"platform": "instagram", "format": "reel", "hook": "See it on you",
                                          "caption": "Preview sarees virtually: it's quick",
                                          "scenes": [{"caption": "Choose a saree: 100 colours, it's easy",
                                                      "asset_id": 1, "seconds": 1},
                                                     {"caption": "Book a demo", "seconds": 1}]})],
                     [("render_content", {"content_id": 1})], [("propose_publish", {"content_id": 1})], DONE]})
    task("PIXEL")
    drain()
    content = one(Content)
    assert content.files[0].endswith(".mp4") and open(content.files[0], "rb").read(12)[4:8] == b"ftyp"
    approve_all()
    drain()
    assert one(Content).status == "published" and one(Content).sandbox


def test_scheduler_is_idempotent(model):
    model({})
    at = now().replace(hour=0, minute=31)  # 06:01 IST, SCOUT's slot
    tick(at)
    tick(at)
    assert len([t for t in every(Task) if t.agent == "SCOUT"]) == 1


def auto_email():
    with session_scope() as db:
        runtime_settings.put(db, "policy", {"send_email": {"mode": "auto", "daily_limit": 5}})
    propose_email()


@pytest.mark.parametrize("verdict,status", [(True, "succeeded"), (False, "qa_blocked"), (None, "awaiting_approval")])
def test_ai_review_gates_automatic_sending(model, verdict, status):
    turns = [] if verdict is None else [[("verdict", {"passed": verdict, "notes": "because"})]]
    model({"GUARDIAN": turns})
    auto_email()
    assert one(Action).status == "in_review"
    drain()
    assert one(Action).status == status
    assert len([t for t in every(Task) if t.title.startswith("Correct")]) == (verdict is False)


def test_expired_x_token_is_refreshed_and_kept(http, monkeypatch):
    from diona.config import get_settings
    from diona.security import decrypt
    monkeypatch.setattr(get_settings(), "x_client_id", "id")
    seen = http(lambda r: httpx.Response(200, json={"access_token": "new", "refresh_token": "r2", "expires_in": 7200}))
    with session_scope() as db:
        store.save(db, "x", {"access_token": "old", "refresh_token": "r1", "expires_at": 0}, "test")
    for _ in range(2):
        with session_scope() as db:
            assert store.adapter(db, "x", require_verified=False).creds["access_token"] == "new"
    assert len(seen) == 1
    with session_scope() as db:
        assert decrypt(db.get(Integration, "x").secret)["refresh_token"] == "r2"


def test_ssrf_is_refused(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("169.254.169.254", 0))])
    for url in ("http://metadata.example/", "file:///etc/passwd", "http://x.example:5432/"):
        with pytest.raises(ValueError):
            webfetch.check_url(url)

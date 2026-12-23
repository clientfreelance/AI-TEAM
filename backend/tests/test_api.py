import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from diona.api.main import app
from diona.db import session_scope
from diona.integrations.providers import ADAPTERS
from diona.models import Action, Integration, Message, User
from diona.security import hash_password

from .test_workflow import propose_email

H = {"x-requested-with": "diona"}


def client(role="founder"):
    with session_scope() as db:
        db.add(User(email=f"{role}@x.in", password_hash=hash_password("a-long-password"), role=role))
    c = TestClient(app)
    assert c.post("/api/login", json={"email": f"{role}@x.in", "password": "a-long-password"}).status_code == 200
    return c


def test_auth_roles_and_csrf():
    assert TestClient(app).get("/api/overview").status_code == 401
    viewer = client("viewer")
    assert viewer.get("/api/overview").status_code == 200
    assert viewer.post("/api/kill-switch", json={"on": True}, headers=H).status_code == 403
    founder = client()
    assert founder.post("/api/kill-switch", json={"on": True}).status_code == 403, "header required"
    assert founder.post("/api/kill-switch", json={"on": True}, headers=H).status_code == 200


def test_every_dashboard_read_works():
    propose_email()
    c = client()
    for path in ("overview", "activity", "agents", "tasks", "actions", "escalations", "leads", "conversations",
                 "onboarding", "campaigns", "content", "assets", "memory", "memory?q=saree", "integrations",
                 "costs", "logs", "reports", "settings", "health"):
        assert c.get(f"/api/{path}").status_code == 200, path
    assert c.post("/api/reports", headers=H).status_code == 200
    assert "Sandbox actions" in c.get("/api/reports").json()[0]["body"]
    assert c.post("/api/agents/SCOUT/run", headers=H).status_code == 200


def test_approval_is_bound_to_reviewed_content():
    aid = propose_email()
    c = client()
    assert c.post(f"/api/actions/{aid}/decide", json={"approve": True, "payload_hash": "stale"},
                  headers=H).status_code == 409
    shown = c.get("/api/actions").json()[0]
    assert shown["recipient"] == "hello@lakshmisarees.example"
    assert c.post(f"/api/actions/{aid}/decide", json={"approve": True, "payload_hash": shown["payload_hash"]},
                  headers=H).status_code == 200


def test_credentials_are_encrypted_and_untested_is_not_connected():
    c = client()
    assert c.put("/api/integrations/x", json={"access_token": "super-secret"}, headers=H).status_code == 200
    with session_scope() as db:
        assert "super-secret" not in db.get(Integration, "x").secret
    listing = c.get("/api/integrations")
    assert "super-secret" not in listing.text and len(listing.json()) == len(ADAPTERS)
    assert {i["provider"]: i["status"] for i in listing.json()}["x"] == "configured"


def test_meta_webhook_requires_signature():
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"value": {
        "messages": [{"type": "text", "from": "919800000000", "id": "w1", "text": {"body": "Price?"}}]}}]}]}).encode()
    c = TestClient(app)
    assert c.post("/api/webhooks/meta", content=body).status_code == 403
    sig = "sha256=" + hmac.new(b"meta-secret", body, hashlib.sha256).hexdigest()
    for _ in range(2):
        assert c.post("/api/webhooks/meta", content=body, headers={"x-hub-signature-256": sig}).status_code == 200
    with session_scope() as db:
        assert db.query(Message).count() == 1 and not db.query(Action).count()

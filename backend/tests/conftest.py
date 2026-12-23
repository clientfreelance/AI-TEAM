import os
import tempfile

os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", "postgresql+psycopg://diona:diona@localhost:5432/diona_test")
os.environ.update(SECRET_KEY="t" * 48, DATA_DIR=tempfile.mkdtemp(), META_APP_SECRET="meta-secret",
                  ENCRYPTION_KEY="3q2-7wEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE=",
                  ANTHROPIC_API_KEY="", OPENAI_API_KEY="", GEMINI_API_KEY="")

import httpx
import pytest
from sqlalchemy import text

from diona import knowledge
from diona.db import engine, session_scope
from diona.integrations import base
from diona.llm import providers
from diona.models import Base
from diona.orchestrator import register_agents


@pytest.fixture(autouse=True)
def fresh_db():
    with engine().begin() as c:
        c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.drop_all(engine())
    Base.metadata.create_all(engine())
    with session_scope() as db:
        register_agents(db)
        knowledge.seed(db)
    yield
    providers.set_override(None)
    base.TRANSPORT = None


class Scripted:
    """Stand-in model. script[agent] is a list of turns; each turn is a list of (tool, args)."""
    name = "scripted"

    def __init__(self, script):
        self.script, self.log = script, []

    def chat(self, system, tools):
        provider = self
        agent = next((a for a in self.script if f"You are {a}" in system), None)
        turns = list(self.script.get(agent, []))

        class Chat:
            def send(self, user=None, results=None):
                provider.log.append((agent, user, results))
                calls = turns.pop(0) if turns else [("finish_task", {"outcome": "done", "summary": "nothing to do"})]
                if callable(calls):
                    calls = calls(user, results)
                return providers.LLMReply(tool_calls=[providers.ToolCall(f"c{i}", n, a) for i, (n, a) in enumerate(calls)],
                                          input_tokens=10, output_tokens=5, cost_usd=0.001, provider="scripted",
                                          model="scripted")

        return Chat()


@pytest.fixture
def model():
    def install(script):
        provider = Scripted(script)
        providers.set_override(provider)
        return provider
    return install


@pytest.fixture
def http():
    """Mock the providers' HTTP APIs. Returns the list of requests made."""
    def install(handler):
        seen = []

        def record(request):
            seen.append(request)
            return handler(request)

        base.TRANSPORT = httpx.MockTransport(record)
        return seen
    return install

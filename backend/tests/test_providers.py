"""The real SDK adapters against a local stand-in API: request shape and reply parsing."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from diona.config import get_settings
from diona.llm import providers

TOOL = [{"name": "finish_task", "description": "end", "schema": {"type": "object", "properties": {}}}]
ANTHROPIC = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
             "content": [{"type": "tool_use", "id": "tu_1", "name": "finish_task", "input": {}}],
             "stop_reason": "tool_use", "usage": {"input_tokens": 1000, "output_tokens": 100}}
OPENAI = {"id": "c1", "object": "chat.completion", "created": 1, "model": "m",
          "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
              "role": "assistant", "tool_calls": [{"id": "call_1", "type": "function",
                                                   "function": {"name": "finish_task", "arguments": "{}"}}]}}],
          "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}}


@pytest.fixture
def server():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            body = json.dumps(ANTHROPIC if "messages" in self.path and "chat" not in self.path else OPENAI).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()


@pytest.mark.parametrize("name", ["anthropic", "openai"])
def test_tool_round_trip(name, server, monkeypatch):
    url, seen = server
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv(f"{name.upper()}_BASE_URL", url if name == "anthropic" else f"{url}/v1")
    s = get_settings()
    monkeypatch.setattr(s, f"{name}_api_key", "test")
    monkeypatch.setattr(s, "llm_providers", name)
    if name == "openai":
        for field, value in (("openai_model", "m"), ("openai_input_price", 1.0), ("openai_output_price", 2.0)):
            monkeypatch.setattr(s, field, value)
    chat = providers.get_provider().chat("system", TOOL)
    reply = chat.send(user="go")
    assert [c.name for c in reply.tool_calls] == ["finish_task"] and reply.cost_usd > 0
    chat.send(results=[(reply.tool_calls[0].id, "ok", True)])
    assert reply.tool_calls[0].id in json.dumps(seen[1]["messages"])

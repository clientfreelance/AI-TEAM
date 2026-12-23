"""Replaceable model providers behind one tool-calling conversation interface.

A provider opens a Chat; Chat.send() takes the user text or the tool results and returns an LLMReply.
"""
import json
from dataclasses import dataclass, field

from ..config import get_settings

# USD per million tokens (input, output) for Claude models
ANTHROPIC_PRICES = {"claude-opus-5-6": (4.0, 20.0), "claude-sonnet-5-6": (2.0, 10.0),
                    "claude-haiku-5-5": (0.10, 0.50)}


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class LLMReply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    provider: str = ""
    model: str = ""


class AnthropicChat:
    def __init__(self, system: str, tools: list[dict]):
        import anthropic
        s = get_settings()
        self.client = anthropic.Anthropic(api_key=s.anthropic_api_key)
        self.model, self.system, self.messages = s.anthropic_model, system, []
        self.tools = [{"name": t["name"], "description": t["description"], "input_schema": t["schema"]}
                      for t in tools]

    def send(self, user: str | None = None, results: list[tuple[str, str, bool]] | None = None) -> LLMReply:
        content = [{"type": "tool_result", "tool_use_id": i, "content": out, "is_error": not ok}
                   for i, out, ok in results or []]
        if user:
            content.append({"type": "text", "text": user})
        self.messages.append({"role": "user", "content": content})
        r = self.client.beta.messages.create(
            model=self.model, max_tokens=16000, system=self.system, messages=self.messages, tools=self.tools,
            output_config={"effort": get_settings().anthropic_effort}, cache_control={"type": "ephemeral"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        if r.stop_reason not in ("end_turn", "tool_use", "stop_sequence"):
            raise RuntimeError(f"model stopped early: {r.stop_reason}")  # never run calls from such a turn
        self.messages.append({"role": "assistant", "content": r.content})  # keeps thinking blocks intact
        u = r.usage
        written, read = u.cache_creation_input_tokens or 0, u.cache_read_input_tokens or 0
        price_in, price_out = ANTHROPIC_PRICES.get(r.model, ANTHROPIC_PRICES.get(self.model, (5.0, 25.0)))
        cost = ((u.input_tokens + 1.25 * written + 0.1 * read) * price_in + u.output_tokens * price_out) / 1e6
        return LLMReply(
            text="".join(b.text for b in r.content if b.type == "text"),
            tool_calls=[ToolCall(b.id, b.name, b.input) for b in r.content if b.type == "tool_use"],
            input_tokens=u.input_tokens + written + read, output_tokens=u.output_tokens,
            cost_usd=cost, provider="anthropic", model=r.model)


class OpenAIChat:
    def __init__(self, system: str, tools: list[dict]):
        from openai import OpenAI
        s = get_settings()
        self.client, self.model = OpenAI(api_key=s.openai_api_key), s.openai_model
        self.messages = [{"role": "system", "content": system}]
        self.tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["schema"]}} for t in tools]

    def send(self, user=None, results=None) -> LLMReply:
        for call_id, out, ok in results or []:
            self.messages.append({"role": "tool", "tool_call_id": call_id, "content": out if ok else f"ERROR: {out}"})
        if user:
            self.messages.append({"role": "user", "content": user})
        r = self.client.chat.completions.create(model=self.model, messages=self.messages, tools=self.tools)
        msg = r.choices[0].message
        self.messages.append(msg.model_dump(exclude_none=True))
        s, u = get_settings(), r.usage
        calls = []
        for c in msg.tool_calls or []:
            try:
                args = json.loads(c.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_invalid_json": c.function.arguments}
            calls.append(ToolCall(c.id, c.function.name, args))
        cost = (u.prompt_tokens * s.openai_input_price + u.completion_tokens * s.openai_output_price) / 1e6
        return LLMReply(msg.content or "", calls, u.prompt_tokens, u.completion_tokens, cost, "openai", self.model)


class GeminiChat:
    def __init__(self, system: str, tools: list[dict]):
        from google import genai
        from google.genai import types
        s = get_settings()
        self.types, self.model = types, s.gemini_model
        self.client = genai.Client(api_key=s.gemini_api_key)
        declarations = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                                  parameters_json_schema=t["schema"]) for t in tools]
        self.config = types.GenerateContentConfig(system_instruction=system,
                                                  tools=[types.Tool(function_declarations=declarations)])
        self.history, self.names = [], {}

    def send(self, user=None, results=None) -> LLMReply:
        parts = [self.types.Part.from_function_response(
            name=self.names[i], response={"result": out} if ok else {"error": out}) for i, out, ok in results or []]
        if user:
            parts.append(self.types.Part.from_text(text=user))
        self.history.append(self.types.Content(role="user", parts=parts))
        r = self.client.models.generate_content(model=self.model, contents=self.history, config=self.config)
        content = r.candidates[0].content
        self.history.append(content)
        calls, texts = [], []
        for n, part in enumerate(content.parts or []):
            if part.function_call:
                call_id = f"g{len(self.history)}-{n}"
                self.names[call_id] = part.function_call.name
                calls.append(ToolCall(call_id, part.function_call.name, dict(part.function_call.args or {})))
            elif part.text and not part.thought:
                texts.append(part.text)
        s, u = get_settings(), r.usage_metadata
        tin = u.prompt_token_count or 0
        tout = (u.candidates_token_count or 0) + (u.thoughts_token_count or 0)
        cost = (tin * s.gemini_input_price + tout * s.gemini_output_price) / 1e6
        return LLMReply("".join(texts), calls, tin, tout, cost, "gemini", self.model)


class Provider:
    def __init__(self, name: str, chat_class):
        self.name, self.chat_class = name, chat_class

    def chat(self, system: str, tools: list[dict]):
        return self.chat_class(system, tools)


_override: Provider | None = None  # tests inject a scripted provider


def set_override(provider):
    global _override
    _override = provider


def available() -> list[str]:
    if _override:
        return [_override.name]
    s = get_settings()
    ready = {
        "anthropic": bool(s.anthropic_api_key and s.anthropic_model),
        "openai": bool(s.openai_api_key and s.openai_model and s.openai_input_price and s.openai_output_price),
        "gemini": bool(s.gemini_api_key and s.gemini_model and s.gemini_input_price and s.gemini_output_price),
    }
    return [n for n in (x.strip() for x in s.llm_providers.split(",")) if ready.get(n)]


def get_provider(skip: int = 0):
    """Model routing: configured preference order; retries fall through to the next provider."""
    if _override:
        return _override
    names = available()
    if not names:
        return None
    name = names[skip % len(names)]
    return Provider(name, {"anthropic": AnthropicChat, "openai": OpenAIChat, "gemini": GeminiChat}[name])

"""164A: provider adapter standard for HTTP APIs.

Every provider exposes the same small interface as the CLI providers:

    id, name, local, kind
    available() -> bool          cheap, no network
    async models() -> [{"id"}]   may call the API
    stream(payload) -> async generator of OpenAI style SSE lines
    async health() -> dict       latency + model count or error

Adapters:
- OpenAICompatProvider: OpenAI, LM Studio, Ollama (/v1), vLLM, llama.cpp,
  another Splash, OpenRouter ... anything that speaks /v1/chat/completions.
- AnthropicProvider: Anthropic Messages API, translated to OpenAI SSE.

API keys come from the API Vault (Keychain) by reference, never from the
connection file.
"""
import json
import time

import httpx

TIMEOUT = httpx.Timeout(connect=10, read=900, write=60, pool=10)
ANTHROPIC_VERSION = "2023-06-01"


class ProviderError(RuntimeError):
    pass


def sse(payload):
    return "data: " + json.dumps(payload)


class HttpProvider:
    kind = "http"
    transport = None  # tests inject an httpx.MockTransport

    def __init__(self, conn, secret=None):
        self.conn = conn
        self.id = "conn:" + conn["id"]
        self.name = conn["name"]
        self.local = bool(conn.get("local"))
        self.base_url = conn["base_url"].rstrip("/")
        self.secret = secret

    def available(self):
        if not self.conn.get("enabled", True):
            return False
        if self.conn.get("secret_ref") and not self.secret:
            return False
        return True

    def client(self, timeout=TIMEOUT):
        kwargs = {"base_url": self.base_url, "timeout": timeout,
                  "headers": self.headers()}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.AsyncClient(**kwargs)

    def headers(self):
        return {}

    def static_models(self):
        return [{"id": m} for m in self.conn.get("models") or []]

    async def models(self):
        static = self.static_models()
        if static:
            return static
        return await self.fetch_models()

    async def fetch_models(self):
        raise NotImplementedError

    async def health(self):
        started = time.monotonic()
        try:
            models = await self.fetch_models()
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            return {"ok": False, "error": describe(exc),
                    "latency_ms": round((time.monotonic() - started) * 1000)}
        return {"ok": True, "models": len(models),
                "latency_ms": round((time.monotonic() - started) * 1000)}


def describe(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        hint = {401: "invalid API key", 403: "access denied",
                404: "wrong base URL", 429: "rate limited"}.get(code, "")
        return f"HTTP {code}" + (f" ({hint})" if hint else "")
    if isinstance(exc, httpx.ConnectError):
        return "cannot connect"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    return str(exc)[:200] or exc.__class__.__name__


class OpenAICompatProvider(HttpProvider):
    def headers(self):
        return {"Authorization": f"Bearer {self.secret}"} if self.secret else {}

    async def fetch_models(self):
        async with self.client(httpx.Timeout(10)) as c:
            r = await c.get("/models")
            r.raise_for_status()
            data = r.json().get("data") or []
        # Gemini lists "models/gemini-…"; its chat endpoint takes the bare id.
        return [{"id": m["id"].removeprefix("models/")} for m in data if m.get("id")]

    def with_effort(self, payload):
        """Nodes can skip thinking unless the chat or agent asks for a level itself."""
        effort = self.conn.get("default_effort")
        return {"reasoning_effort": effort, **payload} if effort else payload

    async def stream(self, payload):
        body = dict(self.with_effort(payload), stream=True)
        body.setdefault("stream_options", {"include_usage": True})
        async with self.client() as c:
            async with c.stream("POST", "/chat/completions", json=body) as r:
                if r.status_code >= 400:
                    await r.aread()
                    r.raise_for_status()
                async for line in r.aiter_lines():
                    yield line

    async def completion(self, payload):
        async with self.client() as c:
            r = await c.post("/chat/completions", json=dict(self.with_effort(payload), stream=False))
            r.raise_for_status()
            return r.json()


EFFORT_BUDGET = {"low": 2048, "medium": 8192, "high": 24576}


def anthropic_body(payload):
    from app.services.images import to_anthropic
    system = "\n\n".join(m["content"] for m in payload["messages"]
                         if m["role"] == "system")
    messages = []
    for m in payload["messages"]:
        if m["role"] == "system":
            continue
        content = m["content"]
        if messages and messages[-1]["role"] == m["role"]:
            prev = messages[-1]["content"]
            if isinstance(prev, str) and isinstance(content, str):
                messages[-1]["content"] = prev + "\n\n" + content
            else:
                messages[-1]["content"] = to_anthropic(prev) + to_anthropic(content)
        else:
            messages.append({"role": m["role"],
                             "content": content if isinstance(content, str) else to_anthropic(content)})
    body = {
        "model": payload["model"],
        "max_tokens": payload.get("max_tokens", 4096),
        "messages": messages,
        "stream": True,
    }
    if system:
        body["system"] = system
    budget = EFFORT_BUDGET.get(payload.get("reasoning_effort"))
    if budget and body["max_tokens"] > budget:
        # Extended thinking needs temperature 1 (API rule).
        body["thinking"] = {"type": "enabled", "budget_tokens": budget}
    elif "temperature" in payload:
        body["temperature"] = min(float(payload["temperature"]), 1.0)
    return body


class AnthropicProvider(HttpProvider):
    def headers(self):
        h = {"anthropic-version": ANTHROPIC_VERSION}
        if self.secret:
            h["x-api-key"] = self.secret
        return h

    async def fetch_models(self):
        async with self.client(httpx.Timeout(10)) as c:
            r = await c.get("/models", params={"limit": 100})
            r.raise_for_status()
            data = r.json().get("data") or []
        return [{"id": m["id"]} for m in data if m.get("id")]

    async def stream(self, payload):
        usage = {}
        finish = "stop"
        async with self.client() as c:
            async with c.stream("POST", "/messages",
                                json=anthropic_body(payload)) as r:
                if r.status_code >= 400:
                    await r.aread()
                    r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    kind = event.get("type")
                    if kind == "message_start":
                        u = (event.get("message") or {}).get("usage") or {}
                        usage["prompt_tokens"] = u.get("input_tokens", 0)
                    elif kind == "content_block_delta":
                        d = event.get("delta") or {}
                        out = {}
                        if d.get("type") == "text_delta":
                            out["content"] = d.get("text", "")
                        elif d.get("type") == "thinking_delta":
                            out["reasoning_content"] = d.get("thinking", "")
                        if out:
                            yield sse({"choices": [{"index": 0, "delta": out}]})
                            yield ""
                    elif kind == "message_delta":
                        u = event.get("usage") or {}
                        if "output_tokens" in u:
                            usage["completion_tokens"] = u["output_tokens"]
                        reason = (event.get("delta") or {}).get("stop_reason")
                        if reason == "max_tokens":
                            finish = "length"
                    elif kind == "error":
                        err = event.get("error") or {}
                        raise ProviderError(err.get("message") or "API error")
                    elif kind == "message_stop":
                        break
        final = {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
        if usage:
            final["usage"] = usage
        yield sse(final)
        yield ""
        yield "data: [DONE]"
        yield ""


ADAPTERS = {
    "openai_compatible": OpenAICompatProvider,
    "ollama": OpenAICompatProvider,
    "lmstudio": OpenAICompatProvider,
    "openai": OpenAICompatProvider,
    "anthropic": AnthropicProvider,
    # Google Gemini through its OpenAI compatible endpoint (API key from
    # Google AI Studio, sent as a Bearer token).
    "gemini": OpenAICompatProvider,
    # templates: OpenAI compatible clouds with their own address
    "xai": OpenAICompatProvider,
    "groq": OpenAICompatProvider,
    "openrouter": OpenAICompatProvider,
    # Agent gateways on this Mac (OpenAI compatible): they run their own
    # tools and may call cloud models themselves, so they count as cloud
    # for privacy (masking and policies apply) even on 127.0.0.1.
    "hermes": OpenAICompatProvider,
    "openclaw": OpenAICompatProvider,
}
AGENT_GATEWAYS = {"hermes": "hermes-agent", "openclaw": "openclaw/default"}


def _cli_adapter(conn, secret=None):
    from app.providers.custom_cli import CustomCliProvider
    return CustomCliProvider(conn, secret)


ADAPTERS["cli"] = _cli_adapter

DEFAULT_URLS = {
    "ollama": "http://127.0.0.1:11434/v1",
    "lmstudio": "http://127.0.0.1:1234/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "xai": "https://api.x.ai/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "hermes": "http://127.0.0.1:8642/v1",
    "openclaw": "http://127.0.0.1:18789/v1",
}

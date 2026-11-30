"""LLM client (spec §9): structured JSON output, temperature 0, prompt+model version
logged by callers. Stdlib-only transport so tests can inject a fake.
Providers: OpenAI (OPENAI_API_KEY) or Anthropic (ANTHROPIC_API_KEY), chosen by env
LLM_PROVIDER. With no key, get_client() returns None and the pipeline uses its
deterministic drafting model — the pipeline must never hard-depend on a live LLM."""
import json, os, urllib.request

class LLMClient:
    def __init__(self, provider, api_key, model=None, transport=None):
        self.provider = provider
        self.api_key = api_key
        self.model = model or ("gpt-4o-mini" if provider == "openai" else "claude-sonnet-4-5")
        self.transport = transport or self._http

    def _http(self, url, headers, payload):
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={**headers, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())

    def complete_json(self, prompt, schema_hint):
        """Return a parsed JSON object, or raise. Callers fall back on any failure."""
        full = prompt + "\n\nRespond with a single JSON object matching: " + schema_hint + "\nNo prose, no code fences."
        if self.provider == "openai":
            resp = self.transport("https://api.openai.com/v1/chat/completions",
                {"Authorization": f"Bearer {self.api_key}"},
                {"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
                 "messages": [{"role": "user", "content": full}]})
            text = resp["choices"][0]["message"]["content"]
        else:
            resp = self.transport("https://api.anthropic.com/v1/messages",
                {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
                {"model": self.model, "temperature": 0, "max_tokens": 2000,
                 "messages": [{"role": "user", "content": full}]})
            text = resp["content"][0]["text"]
        return json.loads(text)

def get_client():
    provider = os.environ.get("LLM_PROVIDER", "openai").lower()
    key = os.environ.get("OPENAI_API_KEY") if provider == "openai" else os.environ.get("ANTHROPIC_API_KEY")
    if not key: return None
    return LLMClient(provider, key)

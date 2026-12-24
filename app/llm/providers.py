"""Configurable LLM providers over plain HTTPS (no vendor SDK required)."""
import requests

from .base import LLMError, LLMProvider


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, api_key, model, timeout, base_url=None):
        self.key, self.model = api_key, model
        self.timeout = int(timeout) if timeout else 120
        self.url = (base_url or "https://api.anthropic.com").rstrip("/") + "/v1/messages"

    def complete(self, system, user, max_tokens=1200):
        try:
            r = requests.post(self.url, timeout=self.timeout,
                              headers={"x-api-key": self.key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                              json={"model": self.model, "max_tokens": max_tokens, "system": system,
                                    "messages": [{"role": "user", "content": user}]})
        except requests.RequestException as e:
            raise LLMError(f"LLM request failed: {e}")
        if r.status_code != 200:
            raise LLMError(f"LLM returned HTTP {r.status_code}.")
        try:
            return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text")
        except (KeyError, ValueError, TypeError):
            raise LLMError("Unexpected LLM response shape.")


class OpenAIProvider(LLMProvider):
    """OpenAI Chat Completions; also any OpenAI-compatible server (vLLM, LM Studio...) via LLM_BASE_URL."""
    name = "openai"

    def __init__(self, api_key, model, timeout, base_url=None):
        self.key, self.model = api_key, model
        self.timeout = int(timeout) if timeout else 120
        base = (base_url or "https://api.openai.com/v1").rstrip("/")
        if base.endswith("/chat/completions"):      # accept a full endpoint too, never double it
            base = base[: -len("/chat/completions")]
        self.url = base + "/chat/completions"

    def _post(self, payload):
        headers = {"content-type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        try:
            r = requests.post(self.url, timeout=self.timeout, headers=headers, json=payload)
        except requests.RequestException as e:
            raise LLMError(f"LLM request failed: {e}")
        if r.status_code != 200:
            raise LLMError(f"LLM returned HTTP {r.status_code}.")
        try:
            choice = r.json()["choices"][0]
            return (choice["message"].get("content") or ""), choice.get("finish_reason")
        except (KeyError, IndexError, ValueError, TypeError):
            raise LLMError("Unexpected LLM response shape.")

    def complete(self, system, user, max_tokens=1200, temperature=0.2, **extra):
        payload = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": 0.2 if temperature is None else temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            **extra,
        }
        content, finish = self._post(payload)
        if not content.strip() and finish == "length" and max_tokens < 16000:
            content, finish = self._post({**payload, "max_tokens": 16000})
        if not content.strip() and finish == "length":
            raise LLMError("LLM response truncated before producing output (finish_reason=length).")
        return content

    def complete_json(self, system, user, max_tokens=1500, temperature=None):
        from .base import parse_json_object
        sys_prompt = system + "\n\nRespond with a single JSON object and nothing else."
        if "openrouter.ai" in self.url:
            try:
                raw = self.complete(
                    sys_prompt, user, max_tokens=max(max_tokens, 8000), temperature=temperature,
                    response_format={"type": "json_object"}, reasoning={"effort": "low"},
                )
                return parse_json_object(raw)
            except LLMError as e:
                if "HTTP 400" not in str(e):
                    raise
        raw = self.complete(sys_prompt, user, max_tokens=max_tokens, temperature=temperature)
        return parse_json_object(raw)


class OllamaProvider(LLMProvider):
    """Direct Ollama provider with native JSON mode and parameter support."""
    name = "ollama"

    def __init__(self, model, timeout, base_url=None):
        self.model = model
        self.timeout = int(timeout) if timeout else 180
        url = (base_url or "http://localhost:11434").rstrip("/")
        if not url.endswith("/api/chat"):
            url = f"{url}/api/chat"
        self.url = url

    def complete(self, system, user, max_tokens=1500):
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": user})
        try:
            r = requests.post(self.url, timeout=self.timeout, json={
                "model": self.model,
                "messages": messages,
                "stream": False,
                "options": {"num_predict": max_tokens, "temperature": 0.2}
            })
        except requests.RequestException as e:
            raise LLMError(f"LLM request failed: {e}")
        if r.status_code != 200:
            raise LLMError(f"LLM returned HTTP {r.status_code}.")
        try:
            return r.json().get("message", {}).get("content", "") or ""
        except (KeyError, ValueError, TypeError):
            raise LLMError("Unexpected LLM response shape.")

    def complete_json(self, system, user, max_tokens=2500, temperature=0.2):
        messages = []
        if system:
            messages.append({"role": "system", "content": system + "\n\nRespond ONLY with a valid JSON object matching the requested schema."})
        messages.append({"role": "user", "content": user})
        try:
            r = requests.post(self.url, timeout=self.timeout, json={
                "model": self.model,
                "messages": messages,
                "stream": False,
                "format": "json",
                "options": {"num_predict": max_tokens, "temperature": temperature}
            })
        except requests.RequestException as e:
            raise LLMError(f"LLM request failed: {e}")
        if r.status_code != 200:
            raise LLMError(f"LLM returned HTTP {r.status_code}.")
        try:
            content = r.json().get("message", {}).get("content", "") or ""
        except (KeyError, ValueError, TypeError):
            raise LLMError("Unexpected LLM response shape.")
        from .base import parse_json_object
        return parse_json_object(content)


def build_provider(cfg):
    """Return a provider from config, or None when no LLM is configured (rule-based fallback is used)."""
    p = (cfg.LLM_PROVIDER or "none").lower()
    if p in ("", "none"):
        return None
    if p == "ollama":
        return OllamaProvider(cfg.LLM_MODEL, cfg.LLM_TIMEOUT_SECONDS, cfg.LLM_BASE_URL)
    if p == "anthropic":
        return AnthropicProvider(cfg.LLM_API_KEY, cfg.LLM_MODEL, cfg.LLM_TIMEOUT_SECONDS, cfg.LLM_BASE_URL or None) if cfg.LLM_API_KEY else None
    if p == "openai":
        return OpenAIProvider(cfg.LLM_API_KEY, cfg.LLM_MODEL, cfg.LLM_TIMEOUT_SECONDS, cfg.LLM_BASE_URL or None) if cfg.LLM_API_KEY else None
    if p == "openai_compatible":
        if cfg.LLM_BASE_URL and "/api/chat" in cfg.LLM_BASE_URL:
            return OllamaProvider(cfg.LLM_MODEL, cfg.LLM_TIMEOUT_SECONDS, cfg.LLM_BASE_URL)
        return OpenAIProvider(cfg.LLM_API_KEY, cfg.LLM_MODEL, cfg.LLM_TIMEOUT_SECONDS, cfg.LLM_BASE_URL) if cfg.LLM_BASE_URL else None
    # Any other provider name typed in the Admin Panel (openrouter, groq, together, mistral, vllm, lmstudio, ...): almost all of them expose the
    # OpenAI-compatible chat API, so it is handled dynamically from the connection's base URL, model and key.
    if cfg.LLM_BASE_URL:
        if "/api/chat" in cfg.LLM_BASE_URL:
            return OllamaProvider(cfg.LLM_MODEL, cfg.LLM_TIMEOUT_SECONDS, cfg.LLM_BASE_URL)
        return OpenAIProvider(cfg.LLM_API_KEY, cfg.LLM_MODEL, cfg.LLM_TIMEOUT_SECONDS, cfg.LLM_BASE_URL)
    return None

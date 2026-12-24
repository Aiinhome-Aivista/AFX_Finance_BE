import pytest
from app.config import describe_llm, Config
from app.llm.providers import OllamaProvider, OpenAIProvider, build_provider

LOCAL = {"LOCAL_LLM_PROVIDER": "ollama", "LOCAL_LLM_MODEL": "mistral:latest", "LOCAL_LLM_BASE_URL": "http://h:3041/api/chat"}
OR = {"OPENROUTER_LLM_PROVIDER": "openai_compatible", "OPENROUTER_LLM_MODEL": "google/gemma-4-31b-it",
      "OPENROUTER_LLM_BASE_URL": "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY": "sk-or-v1-abcdef123456"}


def test_openrouter_url_not_duplicated_and_bearer_header(monkeypatch):
    for base in ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1/", "https://openrouter.ai/api/v1/chat/completions"):
        assert OpenAIProvider("k", "m", 5, base).url == "https://openrouter.ai/api/v1/chat/completions"
    sent = {}
    class R: status_code = 200; json = lambda s: {"choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setattr("app.llm.providers.requests.post", lambda url, **kw: sent.update(url=url, **kw) or R())
    OpenAIProvider("sk-x", "m", 5, "https://openrouter.ai/api/v1").complete("s", "u")
    assert sent["headers"]["Authorization"] == "Bearer sk-x"


def test_config_has_no_llm_until_a_connection_is_loaded(monkeypatch):
    monkeypatch.setattr("app.config.load_dotenv", lambda *a, **k: None)
    cfg = Config.from_env()
    assert cfg.LLM_PROVIDER == "none" and build_provider(cfg) is None
    assert describe_llm(cfg).startswith("LLM backend")


def test_openai_provider_retries_empty_length_and_uses_json_mode_on_openrouter(monkeypatch):
    calls = []

    class R:
        def __init__(self, payload):
            self._payload = payload
            self.status_code = 200

        def json(self):
            return self._payload

    def fake_post(url, **kw):
        calls.append(kw["json"])
        if len(calls) == 1:
            return R({"choices": [{"finish_reason": "length", "message": {"content": "", "reasoning": "thinking..."}}]})
        return R({"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]})

    monkeypatch.setattr("app.llm.providers.requests.post", fake_post)
    p = OpenAIProvider("sk-x", "mistralai/mistral-large-4-0", 5, "https://openrouter.ai/api/v1")
    out = p.complete_json("sys", "usr", max_tokens=2500, temperature=0)
    assert out == {"ok": True}
    assert len(calls) == 2
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert calls[0]["reasoning"] == {"effort": "low"}
    assert calls[0]["temperature"] == 0
    assert calls[0]["max_tokens"] == 8000
    assert calls[1]["max_tokens"] == 16000

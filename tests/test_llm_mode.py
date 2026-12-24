import pytest
from app.config import LLMConfigError, resolve_llm_config, describe_llm, Config
from app.llm.providers import OllamaProvider, OpenAIProvider, build_provider

LOCAL = {"LOCAL_LLM_PROVIDER": "ollama", "LOCAL_LLM_MODEL": "mistral:latest", "LOCAL_LLM_BASE_URL": "http://h:3041/api/chat"}
OR = {"OPENROUTER_LLM_PROVIDER": "openai_compatible", "OPENROUTER_LLM_MODEL": "google/gemma-4-31b-it",
      "OPENROUTER_LLM_BASE_URL": "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY": "sk-or-v1-abcdef123456"}


def test_default_is_local():
    r = resolve_llm_config(dict(LOCAL))
    assert (r["mode"], r["provider"], r["model"], r["api_key"]) == ("local", "ollama", "mistral:latest", "")


def test_mode_is_case_insensitive_trimmed_and_ignores_inline_comment():
    assert resolve_llm_config({**LOCAL, **OR, "MODE": "  OpenRouter   # local | openrouter"})["mode"] == "openrouter"


def test_openrouter_values():
    r = resolve_llm_config({**LOCAL, **OR, "MODE": "openrouter"})
    assert (r["provider"], r["model"], r["base_url"], r["api_key"]) == ("openai_compatible", "google/gemma-4-31b-it", "https://openrouter.ai/api/v1", OR["OPENROUTER_API_KEY"])


def test_openrouter_requires_key():
    with pytest.raises(LLMConfigError, match="OPENROUTER_API_KEY"):
        resolve_llm_config({**OR, "OPENROUTER_API_KEY": " ", "MODE": "openrouter"})


def test_invalid_mode_lists_options():
    with pytest.raises(LLMConfigError, match="local, openrouter"):
        resolve_llm_config({"MODE": "cloud"})


def test_openrouter_url_not_duplicated_and_bearer_header(monkeypatch):
    for base in ("https://openrouter.ai/api/v1", "https://openrouter.ai/api/v1/", "https://openrouter.ai/api/v1/chat/completions"):
        assert OpenAIProvider("k", "m", 5, base).url == "https://openrouter.ai/api/v1/chat/completions"
    sent = {}
    class R: status_code = 200; json = lambda s: {"choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setattr("app.llm.providers.requests.post", lambda url, **kw: sent.update(url=url, **kw) or R())
    OpenAIProvider("sk-x", "m", 5, "https://openrouter.ai/api/v1").complete("s", "u")
    assert sent["headers"]["Authorization"] == "Bearer sk-x"


def test_build_provider_per_mode(monkeypatch):
    for k in list(LOCAL) + list(OR) + ["MODE", "LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL"]:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("app.config.load_dotenv", lambda *a, **k: None)
    for k, v in {**LOCAL, **OR}.items(): monkeypatch.setenv(k, v)
    monkeypatch.setenv("MODE", "local")
    assert isinstance(build_provider(Config.from_env()), OllamaProvider)
    monkeypatch.setenv("MODE", "openrouter")
    cfg = Config.from_env()
    assert isinstance(build_provider(cfg), OpenAIProvider)
    assert "sk-or-v1-abcdef123456" not in describe_llm(cfg)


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

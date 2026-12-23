import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

_ENV_PATH = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(_ENV_PATH, override=True)


VALID_MODES = ("local", "openrouter")


class LLMConfigError(ValueError):
    """MODE / LLM settings in .env are invalid."""


def _clean(v):
    """Env value without surrounding whitespace or a trailing ' # comment'."""
    return (v or "").split(" #")[0].strip()


def resolve_llm_config(env=None) -> dict:
    """Resolve the active chatbot LLM from MODE (local | openrouter).

    Returns provider/model/base_url/api_key/timeout so the rest of the code keeps using
    cfg.LLM_PROVIDER / LLM_MODEL / LLM_BASE_URL / LLM_API_KEY unchanged.
    """
    e = os.environ if env is None else env
    g = lambda k, d="": _clean(e.get(k, d))
    mode = (g("MODE", "local") or "local").lower()
    if mode not in VALID_MODES:
        raise LLMConfigError(f"Invalid MODE '{g('MODE')}'. Valid options: {', '.join(VALID_MODES)}.")
    if mode == "local":
        # LOCAL_LLM_* first; the old LLM_* names are only a fallback for existing .env files
        out = dict(provider=(g("LOCAL_LLM_PROVIDER") or g("LLM_PROVIDER") or "ollama").lower(),
                   model=g("LOCAL_LLM_MODEL") or g("LLM_MODEL"),
                   base_url=g("LOCAL_LLM_BASE_URL") or g("LLM_BASE_URL"), api_key="")
    else:
        key = g("OPENROUTER_API_KEY")
        if not key:
            raise LLMConfigError("MODE=openrouter requires OPENROUTER_API_KEY to be set in .env.")
        out = dict(provider=(g("OPENROUTER_LLM_PROVIDER") or "openai_compatible").lower(),
                   model=g("OPENROUTER_LLM_MODEL") or "google/gemma-4-31b-it",
                   base_url=g("OPENROUTER_LLM_BASE_URL") or "https://openrouter.ai/api/v1", api_key=key)
    out["mode"] = mode
    out["timeout"] = int(g("LLM_TIMEOUT_SECONDS", "180") or 180)
    return out


def _mask(key):
    return "" if not key else (key[:4] + "…" + key[-2:] if len(key) > 10 else "****")


def describe_llm(cfg) -> str:
    return (f"LLM backend: MODE={cfg.MODE} provider={cfg.LLM_PROVIDER} model={cfg.LLM_MODEL} "
            f"base_url={cfg.LLM_BASE_URL} api_key={_mask(cfg.LLM_API_KEY) or '(none)'}")


def _bool(v, default=False):
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    SECRET_KEY: str = ""
    PORT: int = 5008
    BASE_URL: str = ""
    JWT_EXPIRES_HOURS: int = 12
    CORS_ORIGINS: list = field(default_factory=list)
    DB_HOST: str = ""
    DB_PORT: int = 0
    DB_USER: str = ""
    DB_PASSWORD: str = ""
    DB_NAME: str = ""
    ARANGO_URL: str = ""
    ARANGO_USER: str = ""
    ARANGO_PASSWORD: str = ""
    ARANGO_DB: str = ""
    UPLOAD_DIR: str = "./uploads"
    GRAPH_DIR: str = "./graphs"
    MAX_UPLOAD_MB: int = 25
    PROCESSING_MODE: str = "async"
    MODE: str = "local"
    LLM_PROVIDER: str = "none"
    LLM_MODEL: str = ""
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = ""
    LLM_TIMEOUT_SECONDS: int = 180
    TESTING: bool = False

    @classmethod
    def from_env(cls, **overrides):
        load_dotenv(_ENV_PATH, override=True)
        e = os.environ
        llm = resolve_llm_config(e)
        cfg = cls(
            SECRET_KEY=e.get("SECRET_KEY", ""),
            PORT=overrides.get("PORT", 5008),
            BASE_URL=e.get("BASE_URL", "").rstrip("/") or "http://127.0.0.1:5008",
            JWT_EXPIRES_HOURS=int(e.get("JWT_EXPIRES_HOURS", 12)),
            CORS_ORIGINS=[o.strip() for o in e.get("CORS_ORIGINS", "").split(",") if o.strip()],
            DB_HOST=e.get("DB_HOST", ""),
            DB_PORT=int(e.get("DB_PORT", 0)),
            DB_USER=e.get("DB_USER", ""),
            DB_PASSWORD=e.get("DB_PASSWORD", ""),
            DB_NAME=e.get("DB_NAME", ""),
            ARANGO_URL=e.get("ARANGO_URL", "").rstrip("/"),
            ARANGO_USER=e.get("ARANGO_USER", ""),
            ARANGO_PASSWORD=e.get("ARANGO_PASSWORD", ""),
            ARANGO_DB=e.get("ARANGO_DB", ""),
            UPLOAD_DIR=e.get("UPLOAD_DIR", "./uploads"),
            GRAPH_DIR=e.get("GRAPH_DIR", "./graphs"),
            MAX_UPLOAD_MB=int(e.get("MAX_UPLOAD_MB", 25)),
            PROCESSING_MODE=e.get("PROCESSING_MODE", "async"),
            MODE=llm["mode"],
            LLM_PROVIDER=llm["provider"],
            LLM_MODEL=llm["model"],
            LLM_API_KEY=llm["api_key"],
            LLM_BASE_URL=llm["base_url"],
            LLM_TIMEOUT_SECONDS=llm["timeout"],
        )
        for k, v in overrides.items():
            setattr(cfg, k, v)
        Path(cfg.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
        Path(cfg.GRAPH_DIR).mkdir(parents=True, exist_ok=True)
        return cfg

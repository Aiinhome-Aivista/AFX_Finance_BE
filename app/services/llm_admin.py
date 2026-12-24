"""LLM connections managed from the Admin Panel (table llm_connections, created by admin_panel_schema.sql).

Every connection is its own row with its own id. Exactly one may be active; the running app uses it. .env no longer carries any LLM
setting. API keys are stored encrypted (Fernet, keyed from SECRET_KEY) and are never returned: lists show only a masked hint.
Activating, or editing the active row, swaps the values on the shared APP_CONFIG and rebuilds app.extensions["llm"] at once.
"""
import base64
import hashlib
import logging
import re
import time

from ..db import jdump, jload
from ..errors import ConflictError, NotFoundError, ValidationError

log = logging.getLogger(__name__)
KEY = "llm_configs"
MODES = ("local", "openrouter")
PROVIDERS = ("ollama", "openai_compatible", "openai", "anthropic", "none")
NEEDS_KEY = ("openai", "anthropic")


def _fernet(secret):
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("afx-llm|" + secret).encode()).digest()))


def encrypt(secret_key, value):
    if not secret_key:
        raise ConflictError("SECRET_KEY is not configured on the server, so an API key cannot be stored safely.")
    return _fernet(secret_key).encrypt(value.encode()).decode()


def decrypt(secret_key, token):
    try:
        return _fernet(secret_key).decrypt(token.encode()).decode()
    except Exception:  # noqa: BLE001 - SECRET_KEY changed or corrupt value
        log.warning("stored LLM api key could not be decrypted")
        return ""


def mask(key):
    return "" if not key else (key[:4] + "…" + key[-2:] if len(key) > 10 else "****")


def from_cfg(cfg):
    return {"mode": cfg.MODE, "provider": cfg.LLM_PROVIDER, "model": cfg.LLM_MODEL, "base_url": cfg.LLM_BASE_URL,
            "api_key": cfg.LLM_API_KEY, "timeout": int(cfg.LLM_TIMEOUT_SECONDS or 180)}


NONE_CONF = {"mode": "local", "provider": "none", "model": "", "base_url": "", "api_key": "", "timeout": 180}
BLANK = {"mode": "local", "provider": "openai_compatible", "model": "", "base_url": "", "api_key": "", "timeout": 180}
COLS = "id, name, mode, provider, model, base_url, api_key_enc, timeout_seconds, is_active"


def _missing_table():
    return ConflictError("The LLM connections table is not installed yet. The administrator must run migrations/admin_panel/admin_panel_schema.sql first.")


def row_conf(cfg, r):
    return {"mode": r["mode"], "provider": r["provider"], "model": r["model"] or "", "base_url": r["base_url"] or "",
            "api_key": decrypt(cfg.SECRET_KEY, r["api_key_enc"]) if r.get("api_key_enc") else "", "timeout": int(r["timeout_seconds"] or 180)}


def public(cfg, r):
    c = row_conf(cfg, r)
    return {"id": r["id"], "name": r["name"], "mode": c["mode"], "provider": c["provider"], "model": c["model"], "base_url": c["base_url"],
            "timeout": c["timeout"], "api_key_set": bool(c["api_key"]), "api_key_masked": mask(c["api_key"]), "active": bool(r["is_active"])}


def all_rows(db):
    try:
        return db.query(f"SELECT {COLS} FROM llm_connections ORDER BY id")
    except Exception:  # noqa: BLE001
        raise _missing_table()


def get_row(db, cid):
    try:
        r = db.one(f"SELECT {COLS} FROM llm_connections WHERE id=%s", (int(cid),))
    except (TypeError, ValueError):
        r = None
    except Exception:  # noqa: BLE001
        raise _missing_table()
    if not r:
        raise NotFoundError("Connection not found.")
    return r


def listing(db, cfg):
    return {"items": [public(cfg, r) for r in all_rows(db)], "modes": list(MODES), "providers": list(PROVIDERS)}


def clean_name(db, name, own_id=None):
    name = (name or "").strip()
    if not 2 <= len(name) <= 80:
        raise ValidationError("Give the connection a name (2-80 characters).")
    if any(r["name"].lower() == name.lower() and r["id"] != own_id for r in all_rows(db)):
        raise ValidationError("A connection with this name already exists.")
    return name


def validate(body, current):
    """Merge a request over the current config and validate it. A blank / masked api_key keeps the stored key."""
    new = dict(current)
    for k in ("mode", "provider", "model", "base_url"):
        if k in body and body[k] is not None:
            new[k] = str(body[k]).strip()
    new["provider"] = new["provider"].lower()
    new["mode"] = (new.get("mode") or "local").lower()
    if "timeout" in body and body["timeout"] not in (None, ""):
        try:
            new["timeout"] = int(body["timeout"])
        except (TypeError, ValueError):
            raise ValidationError("Timeout must be a whole number of seconds.")
    key = body.get("api_key")
    if body.get("clear_api_key"):
        new["api_key"] = ""
    elif isinstance(key, str) and key.strip() and "…" not in key and key.strip() != "****":
        new["api_key"] = key.strip()
    if new["mode"] not in MODES:
        raise ValidationError("Mode must be local or openrouter.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._ -]{0,39}", new["provider"]):
        raise ValidationError("Provider is required (letters, digits, dot, dash or space; up to 40 characters), e.g. ollama, openai, anthropic, openrouter, groq.")
    if not 5 <= new["timeout"] <= 900:
        raise ValidationError("Timeout must be between 5 and 900 seconds.")
    if new["base_url"] and not new["base_url"].lower().startswith(("http://", "https://")):
        raise ValidationError("Base URL must start with http:// or https://.")
    if new["provider"] != "none":
        if not new["model"]:
            raise ValidationError("Model is required.")
        if new["provider"] not in ("openai", "anthropic") and not new["base_url"]:
            raise ValidationError("Base URL is required for this provider.")
        if (new["provider"] in NEEDS_KEY or new["mode"] == "openrouter") and not new["api_key"]:
            raise ValidationError("An API key is required for this provider / mode.")
    return new


def apply(app, conf):
    """Make the running app use this configuration now: shared cfg object + the cached provider."""
    from ..llm.providers import build_provider
    cfg = app.config["APP_CONFIG"]
    cfg.MODE, cfg.LLM_PROVIDER, cfg.LLM_MODEL = conf["mode"], conf["provider"], conf["model"]
    cfg.LLM_BASE_URL, cfg.LLM_API_KEY, cfg.LLM_TIMEOUT_SECONDS = conf["base_url"], conf["api_key"], int(conf["timeout"])
    app.extensions["llm"] = build_provider(cfg)
    return app.extensions["llm"]


def load_at_startup(app, db):
    """Called once when the server boots: the active connection (if any) becomes the app's LLM."""
    try:
        cfg = app.config["APP_CONFIG"]
        r = db.one(f"SELECT {COLS} FROM llm_connections WHERE is_active=1 LIMIT 1")
        if r:
            apply(app, row_conf(cfg, r))
            log.info("LLM connection '%s' loaded from the database (provider=%s model=%s)", r["name"], r["provider"], r["model"])
    except Exception as e:  # noqa: BLE001 - never block start-up; the app then runs without an LLM
        log.warning("LLM connection not loaded: %s", e)


def test(conf):
    """Send a tiny prompt with the candidate configuration. Never raises: returns {ok, ...} with a readable reason."""
    from ..llm.providers import build_provider
    from types import SimpleNamespace
    started = time.time()
    try:
        provider = build_provider(SimpleNamespace(LLM_PROVIDER=conf["provider"], LLM_MODEL=conf["model"], LLM_BASE_URL=conf["base_url"],
                                                  LLM_API_KEY=conf["api_key"], LLM_TIMEOUT_SECONDS=min(int(conf["timeout"]), 60)))
        if provider is None:
            return {"ok": False, "error": "No LLM is configured for this provider (rule-based fallback)."}
        out = provider.complete("You are a connectivity check.", "Reply with the single word OK.", 16)
        return {"ok": True, "latency_ms": int((time.time() - started) * 1000), "reply": (out or "").strip()[:80], "provider": provider.name}
    except Exception as e:  # noqa: BLE001
        msg = str(e) or e.__class__.__name__
        if conf.get("api_key"):
            msg = msg.replace(conf["api_key"], "***")
        return {"ok": False, "latency_ms": int((time.time() - started) * 1000), "error": msg[:300]}

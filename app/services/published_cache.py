"""Persisted copies of the read-only views of a PUBLISHED workspace (Review graph + comparison payload).

A published workspace does not change underneath its viewers, so the first read stores the finished payload on disk,
keyed by the workspace id and a fingerprint of what it was built from; every later read, by any Data Architect, is a file read.
The fingerprint changes when the owner edits anything, so a stale copy is never served.
"""
import hashlib
import json
import logging
from pathlib import Path

log = logging.getLogger(__name__)


def fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:24]


def _path(cfg, kind, owner_id, name, fp):
    key = hashlib.sha256(f"{owner_id}|{str(name).lower()}".encode()).hexdigest()[:16]
    d = Path(cfg.UPLOAD_DIR) / "_published_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d, f"{kind}_{key}_{fp}.json", f"{kind}_{key}_"


def load(cfg, kind, owner_id, name, fp):
    try:
        d, fname, _ = _path(cfg, kind, owner_id, name, fp)
        p = d / fname
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


def store(cfg, kind, owner_id, name, fp, payload):
    try:
        d, fname, prefix = _path(cfg, kind, owner_id, name, fp)
        for old in d.glob(f"{prefix}*.json"):
            old.unlink(missing_ok=True)
        (d / fname).write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
    except OSError:
        log.warning("could not write the published-workspace cache (%s)", kind)

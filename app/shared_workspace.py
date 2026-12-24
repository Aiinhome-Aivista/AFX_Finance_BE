"""Published workspaces are shared with every Data Architect in strict read-only (explore) mode.

For a request that names a PUBLISHED workspace owned by someone else (by workflow id or by name), reads are served as
that workspace's owner (so every graph, comparison, file list and journey query finds the data) and writes are rejected.
Drafts are never shared: a workspace counts as published only when its workflow is finalized or its custom workspace row
is PUBLISHED. The caller's own id stays available as g.viewer_id.
"""
import re
import urllib.parse

from flask import g, request

from . import lifecycle
from .errors import ForbiddenError

# GET endpoints that read one workspace's data
READ_RE = re.compile(r"^/api/(domains/[^/]+/[^/]+|workspace/(kg0|comparison|journey|review|ontologies|company-profile))(/.*)?$")
# non-GET endpoints that only read (an LLM write-up of the change) and so stay allowed
READ_POSTS = {"/api/workspace/review-impact"}
# everything that edits a workspace
WRITE_RE = re.compile(r"^/api/(domains/[^/]+/.+|files/\d+|workspace/(review-comments|base-template|kg0/generate|finalize|reset|review))$")
FILE_RE = re.compile(r"^/api/files/(\d+)$")

READ_ONLY_MESSAGE = "This workspace is published and read-only. Open your own workspace to make changes."


def _published(db, wf):
    if wf.get("finalized_version_number") and not lifecycle.workflow_blocked(db, wf["id"]):
        return True
    row = db.one("SELECT id FROM custom_finance_models WHERE workflow_id=%s AND (status='PUBLISHED' OR published_at IS NOT NULL)"
                 + lifecycle.visible_sql(db) + " LIMIT 1", (wf["id"],))
    return bool(row)


def _variants(name):
    raw = urllib.parse.unquote_plus(str(name)).strip()
    s = raw.replace("_", " ").replace("+", " ")
    return list({raw, s, s.replace(" ", "_"), s.replace(" ", "+"), str(name).strip()})


def _ids():
    body = request.get_json(silent=True) if request.is_json else None
    body = body if isinstance(body, dict) else {}
    wf = request.headers.get("X-Workflow-Id") or request.args.get("wf") or body.get("wf")
    model = request.args.get("model") or body.get("model") or request.headers.get("X-Model-Name")
    return wf, model


def shared_owner(db, caller_id, wf_raw=None, model=None):
    """Owner id when the request targets another user's PUBLISHED workspace, else None."""
    try:
        if wf_raw not in (None, ""):
            wf = db.one("SELECT id, user_id, name, finalized_version_number FROM workflows WHERE id=%s", (int(wf_raw),))
            if not wf or int(wf["user_id"]) == int(caller_id) or not _published(db, wf):
                return None
            if model:  # a name that points at some other workspace of the owner must never ride on this id
                v = _variants(model)
                ok = wf.get("name") in v or db.one(
                    f"SELECT id FROM custom_finance_models WHERE user_id=%s AND name IN ({', '.join(['%s'] * len(v))}) "
                    "AND (status='PUBLISHED' OR published_at IS NOT NULL)" + lifecycle.visible_sql(db) + " LIMIT 1", tuple([wf["user_id"]] + v))
                if not ok:
                    return None
            return int(wf["user_id"])
        if model:
            v = _variants(model)
            ph = ", ".join(["%s"] * len(v))
            if db.one(f"SELECT id FROM custom_finance_models WHERE user_id=%s AND name IN ({ph}) LIMIT 1", tuple([caller_id] + v)):
                return None
            row = db.one(f"SELECT user_id FROM custom_finance_models WHERE name IN ({ph}) "
                         "AND (status='PUBLISHED' OR published_at IS NOT NULL)" + lifecycle.visible_sql(db) + " ORDER BY published_at DESC LIMIT 1", tuple(v))
            return int(row["user_id"]) if row else None
    except Exception:  # unreadable ids / table absent: behave as before (no sharing)
        return None
    return None


def _file_owner(db, caller_id, fid):
    try:
        f = db.one("SELECT user_id, workflow_id FROM uploaded_files WHERE id=%s", (fid,))
        if not f or not f.get("workflow_id") or int(f["user_id"]) == int(caller_id):
            return None
        wf = db.one("SELECT id, user_id, finalized_version_number FROM workflows WHERE id=%s", (f["workflow_id"],))
        return int(f["user_id"]) if wf and _published(db, wf) else None
    except Exception:
        return None


SAVE_PATHS = {"/api/workspace/custom-models/save", "/api/workspace/custom-models/publish"}


def _save_targets_shared(db, caller):
    """A save/publish that names (by id or by name) a published workspace of someone else would write a copy under the
    caller's account. Creating a brand-new workspace (is_new / check_duplicate) is a different thing and stays allowed."""
    body = request.get_json(silent=True) if request.is_json else None
    body = body if isinstance(body, dict) else {}
    if body.get("is_new") or body.get("check_duplicate") or body.get("mode") == "new":
        return False
    if body.get("wf") not in (None, "") and shared_owner(db, caller, body.get("wf"), None):
        return True
    return bool(body.get("name") and shared_owner(db, caller, None, body.get("name")))


def apply(db):
    """Called by auth_required once the caller is known. Switches reads to the owner; rejects writes."""
    if getattr(g, "user_role", "data_architect") != "data_architect":
        return
    path, method, caller = request.path, request.method, g.user_id
    if method == "POST" and path in SAVE_PATHS:
        if _save_targets_shared(db, caller):
            raise ForbiddenError(READ_ONLY_MESSAGE, code="workspace_read_only")
        return
    is_read = method in ("GET", "HEAD")
    if is_read and not READ_RE.match(path) and not FILE_RE.match(path):
        return
    if not is_read and path not in READ_POSTS and not WRITE_RE.match(path):
        return
    fm = FILE_RE.match(path)
    owner = _file_owner(db, caller, int(fm.group(1))) if fm else shared_owner(db, caller, *_ids())
    if not owner:
        return
    if is_read or path in READ_POSTS:
        g.viewer_id, g.shared_workspace, g.user_id = caller, True, owner
    else:
        raise ForbiddenError(READ_ONLY_MESSAGE, code="workspace_read_only")


def guard_published_delete(db, caller_id, name):
    """A published workspace can only be deleted by the person who created it."""
    v = _variants(name)
    row = db.one(f"SELECT user_id FROM custom_finance_models WHERE name IN ({', '.join(['%s'] * len(v))}) "
                 "AND (status='PUBLISHED' OR published_at IS NOT NULL) AND user_id<>%s LIMIT 1", tuple(v + [caller_id]))
    if row:
        raise ForbiddenError(READ_ONLY_MESSAGE, code="workspace_read_only")

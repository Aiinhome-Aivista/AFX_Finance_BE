"""Published workspaces are shared with every Data Architect; drafts stay private to the creator."""
from types import SimpleNamespace

from controller import _helpers as h


import pytest


@pytest.fixture(autouse=True)
def _fresh_lifecycle():
    from app import lifecycle
    lifecycle.reset()
    yield
    lifecycle.reset()


class DB:
    def __init__(self, row):
        self.row, self.sql = row, []

    def one(self, sql, params=()):
        self.sql.append(sql)
        return self.row


def test_finalized_workflow_is_published_without_a_query():
    from app import lifecycle
    import time
    lifecycle._state.update(ready=False, checked=time.time())  # admin lifecycle columns not installed: the check costs no query
    db = DB(None)
    assert h.workflow_is_published(db, {"id": 1, "finalized_version_number": 2}) is True
    assert db.sql == []
    lifecycle.reset()


def test_custom_published_workspace_is_shared():
    db = DB({"id": 9})
    assert h.workflow_is_published(db, {"id": 1, "finalized_version_number": None}) is True
    main = [q for q in db.sql if "PUBLISHED" in q][0]
    assert "workflow_id" in main


def test_draft_is_not_shared_and_missing_table_is_safe():
    assert h.workflow_is_published(DB(None), {"id": 1}) is False
    assert h.workflow_is_published(DB(None), None) is False

    class Boom(DB):
        def one(self, *a, **k):
            raise RuntimeError("no table")
    assert h.workflow_is_published(Boom(None), {"id": 1}) is False


# ---- read-only sharing of published workspaces (app/shared_workspace.py)
import pytest
from flask import Flask, g

from app import shared_workspace as sw
from app.errors import ForbiddenError

WF = {5: {"id": 5, "user_id": 7, "name": "Pub WS", "finalized_version_number": None},
      6: {"id": 6, "user_id": 7, "name": "Draft WS", "finalized_version_number": None},
      8: {"id": 8, "user_id": 9, "name": "Mine", "finalized_version_number": None}}


class ShareDB:
    """workflows 5 (published, owner 7), 6 (draft, owner 7), 8 (caller 9's own)."""
    def one(self, sql, params=()):
        if "FROM workflows WHERE id" in sql:
            return WF.get(params[0])
        if "FROM uploaded_files" in sql:
            return {1: {"user_id": 7, "workflow_id": 5}, 2: {"user_id": 7, "workflow_id": 6}}.get(params[0])
        if "workflow_id=%s AND (status" in sql:
            return {"id": 1} if params[0] == 5 else None
        if "WHERE name IN" in sql and "AND (status" in sql:  # published by name
            return {"user_id": 7} if "Pub WS" in params else None
        if "user_id=%s AND name IN" in sql and "(status" in sql:  # owner's published row by name
            return {"id": 1} if "Pub WS" in params else None
        if "user_id=%s AND name IN" in sql:  # caller's own row by name
            return {"id": 3} if "Mine" in params else None
        return None


def run(method, path, headers=None, role="data_architect", query="", body=None):
    app = Flask(__name__)
    with app.test_request_context(path + query, method=method, headers=headers or {}, json=body):
        g.user_id, g.user_role = 9, role
        try:
            sw.apply(ShareDB())
        except ForbiddenError as e:
            return "blocked", e.code
        return g.get("viewer_id"), g.user_id


def test_reads_of_another_users_published_workspace_are_served_as_the_owner():
    assert run("GET", "/api/domains/f1/graph", {"X-Workflow-Id": "5"}) == (9, 7)
    assert run("GET", "/api/workspace/comparison", query="?model=Pub WS") == (9, 7)
    assert run("GET", "/api/files/1") == (9, 7)
    assert run("POST", "/api/workspace/review-impact", {"X-Workflow-Id": "5"}) == (9, 7)


def test_drafts_and_unrelated_requests_are_never_shared():
    assert run("GET", "/api/domains/f1/graph", {"X-Workflow-Id": "6"}) == (None, 9)  # draft of another user
    assert run("GET", "/api/files/2") == (None, 9)
    assert run("GET", "/api/domains/f1/graph", {"X-Workflow-Id": "8"}) == (None, 9)  # my own
    assert run("GET", "/api/workspace/custom-models", {"X-Workflow-Id": "5"}) == (None, 9)  # not a workspace-data route
    # an owner's other (draft) workspace cannot ride on a published id
    assert run("GET", "/api/workspace/comparison", {"X-Workflow-Id": "5", "X-Model-Name": "Secret Draft"}) == (None, 9)
    assert run("GET", "/api/domains/f1/graph", {"X-Workflow-Id": "5"}, role="data_analyst") == (None, 9)


def test_every_edit_of_a_published_workspace_is_rejected():
    h = {"X-Workflow-Id": "5"}
    for m, p in [("POST", "/api/domains/f1/files"), ("DELETE", "/api/files/1"), ("POST", "/api/domains/f1/finalize"),
                 ("POST", "/api/domains/f1/conversation/answer"), ("PUT", "/api/workspace/review-comments"),
                 ("POST", "/api/workspace/finalize"), ("POST", "/api/domains/f1/generate-graph")]:
        assert run(m, p, h) == ("blocked", "workspace_read_only"), (m, p)
    # an auto-save that names the shared workspace would write a copy under the caller: rejected
    assert run("POST", "/api/workspace/custom-models/save", h, body={"name": "Pub WS", "wf": 5}) == ("blocked", "workspace_read_only")
    assert run("POST", "/api/workspace/custom-models/save", h, body={"name": "Pub WS"}) == ("blocked", "workspace_read_only")
    assert run("POST", "/api/workspace/custom-models/publish", h, body={"name": "Pub WS"}) == ("blocked", "workspace_read_only")
    # creating a new workspace (or saving your own) is not an edit of the shared one, even with a stale header
    assert run("POST", "/api/workspace/custom-models/save", h, body={"name": "Brand New", "is_new": True}) == (None, 9)
    assert run("POST", "/api/workspace/custom-models/save", h, body={"name": "Mine", "wf": 8}) == (None, 9)


def test_only_the_creator_may_delete_a_published_workspace():
    class D:
        def one(self, sql, params=()):
            return {"user_id": 7} if params[-1] == 9 else None
    with pytest.raises(ForbiddenError):
        sw.guard_published_delete(D(), 9, "Pub WS")
    sw.guard_published_delete(D(), 7, "Pub WS")


# ---- persisted views of a published workspace
def test_published_cache_roundtrip_and_stale_copies_are_replaced(tmp_path):
    from app.services import published_cache as pc
    cfg = SimpleNamespace(UPLOAD_DIR=str(tmp_path))
    fp1, fp2 = pc.fingerprint([1, "a"]), pc.fingerprint([1, "b"])
    assert fp1 != fp2 and pc.load(cfg, "review", 7, "Pub WS", fp1) is None
    pc.store(cfg, "review", 7, "Pub WS", fp1, {"ok": True, "n": 1})
    assert pc.load(cfg, "review", 7, "pub ws", fp1) == {"ok": True, "n": 1}  # keyed by workspace, not by who asks
    pc.store(cfg, "review", 7, "Pub WS", fp2, {"ok": True, "n": 2})  # the owner changed something
    assert pc.load(cfg, "review", 7, "Pub WS", fp1) is None and pc.load(cfg, "review", 7, "Pub WS", fp2)["n"] == 2


def test_comparison_of_a_shared_workspace_uses_the_persisted_states_and_never_rebuilds():
    from controller import kg0_controller as kc
    app = Flask(__name__)
    with app.test_request_context("/api/workspace/comparison"):
        g.shared_workspace = True
        ws = {"kg_temp_1": {"nodes": [1]}, "kg_temp_2": {"nodes": [2]}}
        assert kc._states(ws) == ({"nodes": [1]}, {"nodes": [2]}, False)  # no service, no LLM, no writes

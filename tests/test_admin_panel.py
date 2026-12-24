"""Admin Panel backend tests. They use an in-memory fake database: nothing touches the real MySQL / ArangoDB."""
from types import SimpleNamespace

import pytest

from app import lifecycle
from app.errors import ConflictError, ForbiddenError, ValidationError
from app.services import admin_service as A


class FakeDB:
    """Tiny scriptable DB: handlers are (substring, fn(params)) checked in order against the SQL text."""

    def __init__(self):
        self.handlers, self.log, self.tx = [], [], 0

    def on(self, frag, result):
        self.handlers.append((frag, result))
        return self

    def _run(self, sql, params):
        self.log.append((sql, params))
        for frag, res in self.handlers:
            if frag in sql:
                return res(params) if callable(res) else res
        return None

    def one(self, sql, params=()):
        r = self._run(sql, params)
        return r[0] if isinstance(r, list) else r

    def query(self, sql, params=()):
        r = self._run(sql, params)
        return r if isinstance(r, list) else ([r] if r else [])

    def execute(self, sql, params=()):
        self._run(sql, params)

    def insert(self, sql, params=()):
        self._run(sql, params)
        return 99

    def transaction(self):
        db = self

        class T:
            def __enter__(s):
                db.tx += 1

            def __exit__(s, *a):
                return False
        return T()

    def writes(self):
        return [s for s, _ in self.log if s.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE"))]


def svc(db, actor=1):
    return A.AdminService(db, actor, SimpleNamespace(UPLOAD_DIR=""), "127.0.0.1")


def user(uid=2, role="data_architect", status="active", ws=0, email="x@y.com"):
    return {"id": uid, "display_name": "U", "email": email, "role": role, "status": status, "created_at": None,
            "last_login_at": None, "company_profile": None, "workspaces": ws, "assigned_models": 0}


def test_admin_required_blocks_non_admin(monkeypatch):
    from flask import Flask, g
    from app.errors import AppError
    from app.security import admin_required
    app = Flask(__name__)

    @admin_required
    def f():
        return "ok"
    with app.test_request_context():
        g.user_role = "data_architect"
        with pytest.raises(ForbiddenError):
            f()
        g.user_role = "data_analyst"
        with pytest.raises(ForbiddenError):
            f()
        g.user_role = "admin"
        assert f() == "ok"


def test_admin_routes_all_guarded():
    import controller.admin_controller as c
    # every endpoint is wrapped by auth_required(admin_required(...)) -> calling without a token must be rejected, not run
    from flask import Flask
    from app.errors import AuthError
    app = Flask(__name__)
    for name in ("overview", "users_list", "workspaces_list", "assignments_create", "audit_list", "settings_update", "workspace_purge"):
        fn = getattr(c, name)
        with app.test_request_context("/x"):
            with pytest.raises(AuthError):
                fn() if "uid" not in fn.__code__.co_varnames[:1] else fn(1)


def test_cannot_change_own_role_or_demote_last_admin():
    db = FakeDB().on("FROM users u WHERE u.id", user(1, "admin"))
    with pytest.raises(ForbiddenError):
        svc(db, actor=1).update_user(1, {"role": "data_analyst"})
    db = FakeDB().on("FROM users u WHERE u.id", user(2, "admin")).on("role='admin' AND status='active'", {"n": 1})
    with pytest.raises(ConflictError):
        svc(db, actor=1).update_user(2, {"role": "data_architect"})


def test_architect_with_workspaces_cannot_become_analyst():
    db = FakeDB().on("FROM users u WHERE u.id", user(2, "data_architect", ws=3))
    with pytest.raises(ConflictError):
        svc(db).update_user(2, {"role": "data_analyst"})
    assert not [w for w in db.writes() if "audit_logs" not in w]  # only the failed-attempt audit row


def test_role_change_and_deactivate_write_audit_in_transaction():
    db = FakeDB().on("FROM users u WHERE u.id", user(2, "data_analyst"))
    svc(db).update_user(2, {"role": "data_architect", "status": "deactivated"})
    assert db.tx == 1
    assert any("UPDATE users SET" in s for s in db.writes())
    actions = [p[1] for s, p in db.log if "INSERT INTO audit_logs" in s]
    assert "admin.user.role_change" in actions and "admin.user.deactivate" in actions


def test_delete_user_requires_confirmation_and_workspace_choice_never_cascades():
    db = FakeDB().on("FROM users u WHERE u.id", user(2, ws=2, email="a@b.com")).on("SELECT id FROM custom_finance_models WHERE user_id", [{"id": 5}, {"id": 6}])
    with pytest.raises(ValidationError):
        svc(db).delete_user(2, {"confirm_email": "wrong"})
    with pytest.raises(ValidationError):  # must pick transfer / keep
        svc(db).delete_user(2, {"confirm_email": "a@b.com"})
    assert not db.writes()


def test_delete_user_keeps_workspaces_under_admin_and_soft_deletes():
    ws = {"id": 5, "user_id": 2, "workflow_id": 7, "name": "W"}
    db = (FakeDB().on("FROM users u WHERE u.id", user(2, ws=1, email="a@b.com"))
          .on("SELECT id FROM custom_finance_models WHERE user_id=%s AND name", None)
          .on("SELECT id FROM custom_finance_models WHERE user_id=%s", [{"id": 5}])
          .on("SELECT id, user_id, workflow_id, name FROM custom_finance_models WHERE id", ws)
          .on("FROM workflows w", [{"id": 7, "domain_id": 1}]))
    out = svc(db, actor=1).delete_user(2, {"confirm_email": "A@B.com", "workspace_action": "keep_with_admin"})
    assert out["new_owner"] == 1
    sql = " ".join(db.writes())
    assert "UPDATE custom_finance_models SET user_id=%s" in sql
    assert "UPDATE users SET status='deleted'" in sql
    assert "DELETE FROM users" not in sql and "DELETE FROM workflows" not in sql and "DELETE FROM custom_finance_models" not in sql


def test_transfer_blocked_when_name_clash():
    ws = {"id": 5, "user_id": 2, "workflow_id": 7, "name": "W"}
    db = (FakeDB().on("SELECT id, user_id, workflow_id, name FROM custom_finance_models WHERE id", ws)
          .on("FROM workflows w", [{"id": 7, "domain_id": 1}])
          .on("WHERE user_id=%s AND name=%s", {"id": 9}))
    with pytest.raises(ConflictError):
        svc(db)._move_workspace(5, 3)
    assert not db.writes()


def _ws_row(**kw):
    base = {"id": 5, "user_id": 2, "workflow_id": 7, "name": "Acme", "slug": "acme", "status": "PUBLISHED", "org_type": None, "published_at": "2026-01-01",
            "created_at": None, "updated_at": None, "archived_at": None, "deleted_at": None, "unpublished_at": None, "published_by": 2,
            "has_kg2": 1, "has_kg3": 1, "has_kg4": 0, "client_company_profile": '{"company_name": "Acme Ltd"}', "owner_profile": None,
            "owner_name": "Own", "owner_email": "o@x.com", "analysts": 0, "step": 5, "finalized": 1}
    base.update(kw)
    return base


def test_workspace_states_and_company():
    assert A.workspace_state(_ws_row()) == "published"
    assert A.workspace_state(_ws_row(unpublished_at="x")) == "draft"
    assert A.workspace_state(_ws_row(archived_at="x")) == "archived"
    assert A.workspace_state(_ws_row(deleted_at="x", archived_at="x")) == "deleted"
    assert A._company_of(_ws_row()) == "Acme Ltd"


def test_soft_delete_default_and_permanent_needs_prior_soft_delete():
    db = FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row()])
    with pytest.raises(ValidationError):
        svc(db).delete_workspace(5, {"confirm_name": "nope"})
    out = svc(db).delete_workspace(5, {"confirm_name": "Acme"})
    assert out["mode"] == "soft"
    assert "UPDATE custom_finance_models SET deleted_at=NOW()" in " ".join(db.writes())
    assert "DELETE FROM custom_finance_models" not in " ".join(db.writes())
    with pytest.raises(ConflictError):  # not soft-deleted yet
        svc(db).delete_workspace(5, {"confirm_name": "Acme"}, permanent=True)


def test_permanent_delete_removes_everything_and_cleans_arango(monkeypatch):
    calls = []
    fake = SimpleNamespace(query=lambda aql, b=None: calls.append((aql, b)))
    monkeypatch.setattr("app.arango_db.get_arango", lambda cfg=None: fake)
    db = (FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row(deleted_at="x")])
          .on("FROM workflows w", [{"id": 7, "domain_id": 1}])
          .on("SELECT user_id, stored_name FROM uploaded_files", [{"user_id": 2, "stored_name": "a.csv"}]))
    out = svc(db).delete_workspace(5, {"confirm_name": "Acme"}, permanent=True)
    sql = " ".join(db.writes())
    assert "DELETE FROM model_assignments" in sql and "DELETE FROM workflows" in sql and "DELETE FROM custom_finance_models" in sql
    assert out["arango"] == "cleaned" and calls and calls[0][1]["ids"] == [7]
    assert db.tx == 1


def test_restore_soft_deleted():
    db = FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row(deleted_at="x")])
    svc(db).update_workspace(5, {"action": "restore"})
    assert "deleted_at=NULL" in " ".join(db.writes())


def test_assign_only_published_and_no_duplicates():
    db = FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row(status="SAVED", published_at=None)])
    with pytest.raises(ConflictError):
        svc(db).create_assignments({"workspace_id": 5, "analyst_ids": [3]})
    db = (FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row()])
          .on("SELECT id, role, status FROM users", {"id": 3, "role": "data_analyst", "status": "active"})
          .on("revoked_at IS NULL", {"id": 1}))
    with pytest.raises(ConflictError):
        svc(db).create_assignments({"workspace_id": 5, "analyst_ids": [3]})
    assert not any("INSERT INTO model_assignments" in w for w in db.writes())


def test_assign_rejects_non_analyst_and_creates_audit():
    db = (FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row()])
          .on("SELECT id, role, status FROM users", {"id": 3, "role": "data_architect", "status": "active"}))
    with pytest.raises(ValidationError):
        svc(db).create_assignments({"workspace_id": 5, "analyst_ids": [3]})
    db = (FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row()])
          .on("SELECT id, role, status FROM users", {"id": 3, "role": "data_analyst", "status": "active"})
          .on("SELECT id FROM model_assignments", None))
    out = svc(db).create_assignments({"workspace_id": 5, "analyst_ids": [3]})
    assert out["created"] == [99]
    assert any("admin.assignment.create" in str(p) for s, p in db.log if "audit_logs" in s)


def test_revoke_is_soft_and_not_repeatable():
    db = FakeDB().on("FROM model_assignments WHERE id", {"id": 1, "workspace_id": 5, "analyst_user_id": 3, "revoked_at": None})
    svc(db).revoke_assignment(1)
    sql = " ".join(db.writes())
    assert "UPDATE model_assignments SET revoked_at=NOW()" in sql and "DELETE FROM model_assignments" not in sql
    db = FakeDB().on("FROM model_assignments WHERE id", {"id": 1, "workspace_id": 5, "analyst_user_id": 3, "revoked_at": "x"})
    with pytest.raises(ConflictError):
        svc(db).revoke_assignment(1)


def test_assignment_enforcement_isolation():
    off = FakeDB()
    assert A.analyst_may_view(off, 3, [5]) is True  # setting absent / off -> open (backward compatible)
    on = FakeDB().on("admin_settings", {"setting_value": '{"enabled": true}'}).on("FROM model_assignments", None)
    assert A.analyst_may_view(on, 3, [5]) is False
    on = FakeDB().on("admin_settings", {"setting_value": '{"enabled": true}'}).on("FROM model_assignments", {"id": 1})
    assert A.analyst_may_view(on, 3, [5]) is True


def test_audit_metadata_hides_secrets():
    assert A._clean({"email": "a", "password": "p", "api_token": "t", "n": {"secret_key": 1, "ok": 2}}) == {"email": "a", "n": {"ok": 2}}


def test_unpublish_revokes_assignments():
    db = FakeDB().on("FROM custom_finance_models c LEFT JOIN users", [_ws_row()])
    svc(db).update_workspace(5, {"action": "unpublish"})
    sql = " ".join(db.writes())
    assert "unpublished_at=NOW()" in sql and "UPDATE model_assignments SET revoked_at" in sql


def test_lifecycle_noop_until_schema_applied():
    lifecycle.reset()
    bad = SimpleNamespace(one=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Unknown column")))
    assert lifecycle.visible_sql(bad, "c") == ""
    lifecycle.reset()
    ok = SimpleNamespace(one=lambda *a, **k: {})
    assert "archived_at IS NULL" in lifecycle.visible_sql(ok, "c")
    lifecycle.reset()


def test_create_user_validates_hashes_and_audits():
    good = {"email": "N@Ex.com", "display_name": "New One", "password": "abcdefg1", "role": "data_analyst"}
    for bad in ({**good, "role": "root"}, {**good, "email": "nope"}, {**good, "password": "short1"}, {**good, "display_name": "x"}):
        with pytest.raises(ValidationError):
            svc(FakeDB()).create_user(bad)
    db = FakeDB().on("SELECT id FROM users WHERE email", {"id": 1})
    with pytest.raises(ConflictError):
        svc(db).create_user(good)
    db = FakeDB().on("FROM users u WHERE u.id", user(99, "data_analyst"))
    svc(db).create_user(good)
    ins = [p for s, p in db.log if "INSERT INTO users" in s][0]
    assert ins[0] == "n@ex.com" and ins[3] != "abcdefg1" and ins[3].startswith("pbkdf2")
    assert any("admin.user.create" in str(p) and "abcdefg1" not in str(p) for s, p in db.log if "audit_logs" in s)

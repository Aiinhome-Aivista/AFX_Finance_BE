"""Workspace lifecycle (archive / soft delete / unpublish) helpers shared by the existing listing and access code.

The columns come from migrations/admin_panel/admin_panel_schema.sql, which the administrator applies by hand. Until it is applied
every helper here is a no-op, so the existing Data Architect / Analyst flows keep working unchanged.
"""
import time

_state = {"ready": False, "checked": 0.0}


def reset():
    _state.update(ready=False, checked=0.0)


def ready(db):
    if _state["ready"]:
        return True
    if time.time() - _state["checked"] < 30:
        return False
    _state["checked"] = time.time()
    try:
        db.one("SELECT archived_at, deleted_at, unpublished_at FROM custom_finance_models LIMIT 1")
        _state["ready"] = True
    except Exception:  # noqa: BLE001
        _state["ready"] = False
    return _state["ready"]


def visible_sql(db, alias=""):
    """Extra WHERE terms hiding archived, deleted and unpublished workspaces ('' before the schema exists)."""
    if not ready(db):
        return ""
    a = f"{alias}." if alias else ""
    return f" AND {a}archived_at IS NULL AND {a}deleted_at IS NULL AND {a}unpublished_at IS NULL"


def not_removed_sql(db, alias=""):
    """Hide only archived / deleted (drafts that an admin unpublished stay visible to their owner)."""
    if not ready(db):
        return ""
    a = f"{alias}." if alias else ""
    return f" AND {a}archived_at IS NULL AND {a}deleted_at IS NULL"


def workflow_blocked(db, workflow_id):
    """True when an admin archived / deleted / unpublished the workspace behind this workflow (a finalized workflow alone
    must not keep it published)."""
    if not ready(db):
        return False
    try:
        row = db.one("SELECT id FROM custom_finance_models WHERE workflow_id=%s AND (archived_at IS NOT NULL OR deleted_at IS NOT NULL "
                     "OR unpublished_at IS NOT NULL) LIMIT 1", (workflow_id,))
        return bool(row)
    except Exception:  # noqa: BLE001
        return False


def workspace_ids_for_workflow(db, workflow_id):
    try:
        return [r["id"] for r in db.query("SELECT id FROM custom_finance_models WHERE workflow_id=%s", (workflow_id,))]
    except Exception:  # noqa: BLE001
        return []

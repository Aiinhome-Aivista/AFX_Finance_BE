"""Admin Panel business logic: dashboard, users, companies / workspaces, published models, analyst assignments, audit, settings.

Everything here runs on the existing MySQL session. The database objects it needs are created by
migrations/admin_panel/admin_panel_schema.sql, which the administrator runs by hand (this code never alters the schema).
Every mutation writes an audit record (actor, role, action, target, outcome) and runs in one transaction.
"""
import logging
import re
import shutil
import uuid
from pathlib import Path

from ..db import jload
from ..errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from ..repositories.audit import AuditRepository

log = logging.getLogger(__name__)

ROLES = ("data_architect", "data_analyst", "admin")
USER_STATUSES = ("active", "deactivated")
SETTINGS = ("analyst_assignment_enforced", "architect_workspace_restriction")
_PUBLISHED_SQL = "(c.status='PUBLISHED' OR c.published_at IS NOT NULL) AND c.unpublished_at IS NULL AND c.archived_at IS NULL AND c.deleted_at IS NULL"
_SECRET = re.compile(r"pass|token|secret|key|credential", re.I)


# ------------------------------------------------------------------------------------------------ shared, cheap checks
def setting_enabled(db, key):
    """True when an admin switch is on. Safe before the schema exists (returns False)."""
    try:
        row = db.one("SELECT setting_value FROM admin_settings WHERE setting_key=%s", (key,))
    except Exception:  # noqa: BLE001 - admin_panel_schema.sql not applied yet
        return False
    val = jload((row or {}).get("setting_value"), {})
    return bool(isinstance(val, dict) and val.get("enabled"))


def analyst_may_view(db, analyst_id, workspace_ids):
    """Assignment gate used by the analyst side. Open (True) while enforcement is off."""
    if not setting_enabled(db, "analyst_assignment_enforced"):
        return True
    ids = [int(i) for i in workspace_ids if i]
    if not ids:
        return False
    marks = ", ".join(["%s"] * len(ids))
    row = db.one(f"SELECT id FROM model_assignments WHERE analyst_user_id=%s AND revoked_at IS NULL AND workspace_id IN ({marks}) LIMIT 1",
                 tuple([int(analyst_id)] + ids))
    return bool(row)


def _clean(detail):
    """Audit metadata never carries credentials."""
    if isinstance(detail, dict):
        return {k: _clean(v) for k, v in detail.items() if not _SECRET.search(str(k))}
    if isinstance(detail, list):
        return [_clean(v) for v in detail]
    return detail


def _page(args, default=25):
    try:
        page = max(1, int(args.get("page") or 1))
        size = min(100, max(1, int(args.get("page_size") or default)))
    except (TypeError, ValueError):
        raise ValidationError("page and page_size must be numbers.")
    return page, size


def _iso(v):
    return v.isoformat(sep=" ", timespec="seconds") if hasattr(v, "isoformat") else v


def _company_of(row):
    """Company name: the consultant's client profile, else the owner's own profile."""
    for key in ("client_company_profile", "owner_profile"):
        prof = jload(row.get(key), None)
        if isinstance(prof, dict) and prof.get("company_name"):
            return str(prof["company_name"]).strip()
    return None


def workspace_state(row):
    if row.get("deleted_at"):
        return "deleted"
    if row.get("archived_at"):
        return "archived"
    if (row.get("status") == "PUBLISHED" or row.get("published_at")) and not row.get("unpublished_at"):
        return "published"
    return "draft"


class AdminService:
    def __init__(self, db, actor_id, cfg=None, ip=None):
        self.db, self.actor, self.cfg, self.ip = db, int(actor_id), cfg, ip
        self.audit_repo = AuditRepository(db)

    # ------------------------------------------------------------------------------------------------ audit
    def _audit(self, action, entity_type, entity_id, detail=None, status="success"):
        self.audit_repo.log(self.actor, action, entity_type, entity_id, _clean(detail), self.ip, actor_role="admin", status=status)

    def _fail(self, action, entity_type, entity_id, err, detail=None):
        """Record a refused / failed sensitive operation, then let the caller raise."""
        try:
            self._audit(action, entity_type, entity_id, {**(detail or {}), "error": str(err)[:200]}, status="failed")
        except Exception:  # noqa: BLE001
            log.warning("could not record failed admin action %s", action)

    # ------------------------------------------------------------------------------------------------ dashboard
    def dashboard(self):
        db = self.db
        u = db.one(
            "SELECT COUNT(*) AS total, "
            "SUM(status='active') AS active, "
            "SUM(role='data_architect') AS architects, SUM(role='data_analyst') AS analysts, SUM(role='admin') AS admins "
            "FROM users WHERE status<>'deleted'") or {}
        w = db.one(
            "SELECT COUNT(*) AS total, "
            "SUM(archived_at IS NULL) AS active, "
            f"SUM(CASE WHEN {_PUBLISHED_SQL.replace('c.', '')} THEN 1 ELSE 0 END) AS published "
            "FROM custom_finance_models WHERE deleted_at IS NULL") or {}
        total_ws, published = int(w.get("total") or 0), int(w.get("published") or 0)
        assigned = db.one("SELECT COUNT(DISTINCT analyst_user_id) AS n FROM model_assignments a JOIN users x ON x.id=a.analyst_user_id "
                          "WHERE a.revoked_at IS NULL AND x.status='active'")["n"]
        analysts_active = db.one("SELECT COUNT(*) AS n FROM users WHERE role='data_analyst' AND status='active'")["n"]
        recent = self._audit_rows(
            "WHERE a.action IN ('auth.register','admin.user.create','workspace.create','workspace.publish','admin.workspace.unpublish',"
            "'admin.assignment.create','admin.assignment.revoke','admin.user.activate','admin.user.deactivate','admin.user.delete',"
            "'admin.workspace.delete','admin.workspace.archive','admin.workspace.transfer') ", (), limit=15)
        failed = self._audit_rows("WHERE a.status<>'success' AND a.created_at >= (NOW() - INTERVAL 7 DAY) ", (), limit=10)
        regs = db.query("SELECT DATE(created_at) AS day, COUNT(*) AS n FROM users WHERE created_at >= (NOW() - INTERVAL 14 DAY) GROUP BY DATE(created_at) ORDER BY day")
        return {
            "users": {"total": int(u.get("total") or 0), "active": int(u.get("active") or 0), "architects": int(u.get("architects") or 0),
                      "analysts": int(u.get("analysts") or 0), "admins": int(u.get("admins") or 0)},
            "workspaces": {"total": total_ws, "active": int(w.get("active") or 0), "published": published, "unpublished_or_draft": total_ws - published},
            "analysts": {"with_models": int(assigned or 0), "unassigned": max(0, int(analysts_active or 0) - int(assigned or 0))},
            "registrations_by_day": [{"day": str(r["day"]), "count": int(r["n"])} for r in regs],
            "recent_activity": recent, "failed_or_pending": failed,
        }

    # ------------------------------------------------------------------------------------------------ users
    def list_users(self, args):
        page, size = _page(args)
        where, params = ["u.status<>'deleted'" if not args.get("include_deleted") else "1=1"], []
        q = (args.get("q") or "").strip()
        if q:
            like = f"%{q}%"
            where.append("(u.display_name LIKE %s OR u.email LIKE %s OR CAST(u.company_profile AS CHAR) LIKE %s)")
            params += [like, like, like]
        if args.get("role"):
            if args["role"] not in ROLES:
                raise ValidationError("Unknown role filter.")
            where.append("u.role=%s")
            params.append(args["role"])
        if args.get("status"):
            where.append("u.status=%s")
            params.append(args["status"])
        if args.get("date_from"):
            where.append("u.created_at >= %s")
            params.append(args["date_from"])
        if args.get("date_to"):
            where.append("u.created_at < DATE_ADD(%s, INTERVAL 1 DAY)")
            params.append(args["date_to"])
        w = " AND ".join(where)
        total = self.db.one(f"SELECT COUNT(*) AS n FROM users u WHERE {w}", tuple(params))["n"]
        rows = self.db.query(
            "SELECT u.id, u.display_name, u.email, u.role, u.status, u.created_at, u.last_login_at, u.company_profile, "
            "(SELECT COUNT(*) FROM custom_finance_models c WHERE c.user_id=u.id AND c.deleted_at IS NULL) AS workspaces, "
            "(SELECT COUNT(*) FROM model_assignments a WHERE a.analyst_user_id=u.id AND a.revoked_at IS NULL) AS assigned_models "
            f"FROM users u WHERE {w} ORDER BY u.created_at DESC, u.id DESC LIMIT %s OFFSET %s", tuple(params + [size, (page - 1) * size]))
        return {"items": [self._user_row(r) for r in rows], "total": int(total), "page": page, "page_size": size}

    @staticmethod
    def _user_row(r):
        prof = jload(r.get("company_profile"), None)
        return {"id": r["id"], "name": r["display_name"], "email": r["email"], "role": r["role"], "status": r["status"],
                "registered_at": _iso(r["created_at"]), "last_login": _iso(r.get("last_login_at")),
                "company": prof.get("company_name") if isinstance(prof, dict) else None,
                "workspaces": int(r.get("workspaces") or 0), "assigned_models": int(r.get("assigned_models") or 0)}

    def _user(self, uid):
        r = self.db.one("SELECT u.id, u.display_name, u.email, u.role, u.status, u.created_at, u.last_login_at, u.company_profile, "
                        "(SELECT COUNT(*) FROM custom_finance_models c WHERE c.user_id=u.id AND c.deleted_at IS NULL) AS workspaces, "
                        "(SELECT COUNT(*) FROM model_assignments a WHERE a.analyst_user_id=u.id AND a.revoked_at IS NULL) AS assigned_models "
                        "FROM users u WHERE u.id=%s", (int(uid),))
        if not r:
            raise NotFoundError("User not found.")
        return r

    def user_detail(self, uid):
        r = self._user(uid)
        out = self._user_row(r)
        out["workspace_list"] = [
            {"id": w["id"], "name": w["name"], "state": workspace_state(w), "updated_at": _iso(w["updated_at"])}
            for w in self.db.query("SELECT id, name, status, published_at, unpublished_at, archived_at, deleted_at, updated_at FROM custom_finance_models "
                                   "WHERE user_id=%s AND deleted_at IS NULL ORDER BY updated_at DESC", (int(uid),))]
        out["assigned_model_list"] = [
            {"assignment_id": a["id"], "workspace_id": a["workspace_id"], "name": a["name"], "assigned_at": _iso(a["assigned_at"])}
            for a in self.db.query("SELECT a.id, a.workspace_id, a.assigned_at, c.name FROM model_assignments a JOIN custom_finance_models c ON c.id=a.workspace_id "
                                   "WHERE a.analyst_user_id=%s AND a.revoked_at IS NULL ORDER BY a.assigned_at DESC", (int(uid),))]
        out["activity"] = self._audit_rows("WHERE (a.user_id=%s OR (a.entity_type='user' AND a.entity_id=%s)) ", (int(uid), str(int(uid))), limit=50)
        return out

    def create_user(self, body):
        """Admin-created account (any of the three roles). The password is chosen by the admin and stored hashed; it is never logged."""
        from ..security import hash_password
        email = (body.get("email") or "").strip().lower()
        name = (body.get("display_name") or "").strip()
        role = (body.get("role") or "data_architect").strip().lower()
        password = body.get("password") or ""
        if role not in ROLES:
            raise ValidationError("Role must be data_architect, data_analyst or admin.")
        if not re.match(r"^[^@\s]{1,64}@[^@\s]{1,120}\.[^@\s]{2,24}$", email):
            raise ValidationError("Enter a valid email address.")
        if not (2 <= len(name) <= 120):
            raise ValidationError("Name must be between 2 and 120 characters.")
        if len(password) < 8 or not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
            raise ValidationError("Password must be at least 8 characters and include a letter and a number.")
        if self.db.one("SELECT id FROM users WHERE email=%s", (email,)):
            self._fail("admin.user.create", "user", None, "email exists", {"email": email})
            raise ConflictError("An account with this email already exists.")
        with self.db.transaction():
            uid = self.db.insert("INSERT INTO users(email,display_name,role,password_hash) VALUES (%s,%s,%s,%s)", (email, name, role, hash_password(password)))
            self._audit("admin.user.create", "user", uid, {"email": email, "role": role})
        return self.user_detail(uid)

    def _active_admins(self):
        return int(self.db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin' AND status='active'")["n"])

    def update_user(self, uid, body):
        uid = int(uid)
        u = self._user(uid)
        if u["status"] == "deleted":
            raise ConflictError("A deleted account cannot be changed.")
        changes = {}
        role, status = body.get("role"), body.get("status")
        if role is None and status is None:
            raise ValidationError("Nothing to change: send role and/or status.")
        if uid == self.actor and ((role and role != u["role"]) or (status and status != u["status"])):
            self._fail("admin.user.update", "user", uid, "self change refused")
            raise ForbiddenError("You cannot change your own role or status.")
        if role is not None and role != u["role"]:
            if role not in ROLES:
                raise ValidationError("Role must be data_architect, data_analyst or admin.")
            if u["role"] == "admin" and u["status"] == "active" and self._active_admins() <= 1:
                self._fail("admin.user.role_change", "user", uid, "last admin")
                raise ConflictError("This is the last active administrator.")
            if u["role"] == "data_architect" and role != "data_architect" and int(u["workspaces"]) > 0:
                self._fail("admin.user.role_change", "user", uid, "owns workspaces")
                raise ConflictError("This architect still owns workspaces. Transfer them first, then change the role.")
            changes["role"] = (u["role"], role)
        if status is not None and status != u["status"]:
            if status not in USER_STATUSES:
                raise ValidationError("Status must be active or deactivated (use delete to remove an account).")
            if status == "deactivated" and u["role"] == "admin" and self._active_admins() <= 1:
                self._fail("admin.user.deactivate", "user", uid, "last admin")
                raise ConflictError("This is the last active administrator.")
            changes["status"] = (u["status"], status)
        if not changes:
            return self.user_detail(uid)
        with self.db.transaction():
            sets, params = [], []
            if "role" in changes:
                sets.append("role=%s")
                params.append(changes["role"][1])
            if "status" in changes:
                sets += ["status=%s", "status_changed_at=NOW()", "status_changed_by=%s"]
                params += [changes["status"][1], self.actor]
            self.db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=%s", tuple(params + [uid]))
            if "role" in changes:
                if changes["role"][1] != "data_analyst":  # an assignment only makes sense for an analyst
                    self.db.execute("UPDATE model_assignments SET revoked_at=NOW(), revoked_by=%s WHERE analyst_user_id=%s AND revoked_at IS NULL", (self.actor, uid))
                self._audit("admin.user.role_change", "user", uid, {"from": changes["role"][0], "to": changes["role"][1]})
            if "status" in changes:
                self._audit("admin.user.activate" if changes["status"][1] == "active" else "admin.user.deactivate", "user", uid,
                            {"from": changes["status"][0], "to": changes["status"][1]})
        return self.user_detail(uid)

    def delete_preview(self, uid):
        u = self._user(uid)
        ws = self.db.query("SELECT id, name, status, published_at, unpublished_at, archived_at, deleted_at FROM custom_finance_models "
                           "WHERE user_id=%s AND deleted_at IS NULL", (int(uid),))
        published = [w for w in ws if workspace_state(w) == "published"]
        ids = [w["id"] for w in published]
        dependants = 0
        if ids:
            dependants = int(self.db.one(f"SELECT COUNT(*) AS n FROM model_assignments WHERE revoked_at IS NULL AND workspace_id IN ({', '.join(['%s'] * len(ids))})", tuple(ids))["n"])
        mine = int(self.db.one("SELECT COUNT(*) AS n FROM model_assignments WHERE analyst_user_id=%s AND revoked_at IS NULL", (int(uid),))["n"])
        return {
            "user": {"id": u["id"], "name": u["display_name"], "email": u["email"], "role": u["role"]},
            "workspaces": [{"id": w["id"], "name": w["name"], "state": workspace_state(w)} for w in ws],
            "published_models": [{"id": w["id"], "name": w["name"]} for w in published],
            "analyst_assignments_on_their_models": dependants, "their_own_assignments": mine,
            "will_happen": [
                "The account is removed from the application: it can no longer sign in, and its email stays reserved.",
                "Its audit history is kept.",
                "Workspaces are NOT deleted: you choose to transfer them to another Data Architect or keep them under your administrator account.",
                "Published models stay published; analysts assigned to them keep their access.",
                "Assignments held by this user as an analyst are revoked (history kept).",
            ],
            "needs_workspace_decision": len(ws) > 0,
        }

    def delete_user(self, uid, body):
        uid = int(uid)
        u = self._user(uid)
        if u["status"] == "deleted":
            raise ConflictError("This account is already deleted.")
        if uid == self.actor:
            self._fail("admin.user.delete", "user", uid, "self delete refused")
            raise ForbiddenError("You cannot delete your own account.")
        if (body.get("confirm_email") or "").strip().lower() != u["email"].lower():
            raise ValidationError("Type the user's email address to confirm the deletion.")
        if u["role"] == "admin" and u["status"] == "active" and self._active_admins() <= 1:
            self._fail("admin.user.delete", "user", uid, "last admin")
            raise ConflictError("This is the last active administrator.")
        ws_ids = [w["id"] for w in self.db.query("SELECT id FROM custom_finance_models WHERE user_id=%s", (uid,))]
        target, moved_files = None, []
        if ws_ids:
            action = body.get("workspace_action")
            if action == "keep_with_admin":
                target = self.actor
            elif action == "transfer":
                target = int(body.get("transfer_to") or 0)
                t = self.db.one("SELECT id, role, status FROM users WHERE id=%s", (target,))
                if not t or t["role"] != "data_architect" or t["status"] != "active" or target == uid:
                    raise ValidationError("Choose an active Data Architect to receive the workspaces.")
            else:
                raise ValidationError("Choose what happens to the user's workspaces: transfer them or keep them under your account.")
        with self.db.transaction():
            for wid in ws_ids:
                moved_files += self._move_workspace(wid, target)
            self.db.execute("UPDATE model_assignments SET revoked_at=NOW(), revoked_by=%s WHERE analyst_user_id=%s AND revoked_at IS NULL", (self.actor, uid))
            self.db.execute("DELETE FROM workspace_architects WHERE user_id=%s", (uid,))
            self.db.execute("UPDATE users SET status='deleted', status_changed_at=NOW(), status_changed_by=%s WHERE id=%s", (self.actor, uid))
            self._audit("admin.user.delete", "user", uid, {"email": u["email"], "role": u["role"], "workspaces": len(ws_ids),
                                                            "workspace_action": body.get("workspace_action"), "new_owner": target})
        self._move_files(moved_files)
        return {"ok": True, "workspaces_moved": len(ws_ids), "new_owner": target}

    # ------------------------------------------------------------------------------------------------ workspaces / companies
    def _ws_rows(self):
        return self.db.query(
            "SELECT c.id, c.user_id, c.workflow_id, c.name, c.slug, c.status, c.org_type, c.published_at, c.created_at, c.updated_at, "
            "c.archived_at, c.deleted_at, c.unpublished_at, c.published_by, "
            "(c.kg_0 IS NOT NULL) AS has_kg2, (c.kg_temp_1 IS NOT NULL) AS has_kg3, (c.kg_temp_2 IS NOT NULL) AS has_kg4, "
            "c.client_company_profile, u.company_profile AS owner_profile, u.display_name AS owner_name, u.email AS owner_email, "
            "(SELECT COUNT(*) FROM model_assignments a WHERE a.workspace_id=c.id AND a.revoked_at IS NULL) AS analysts, "
            "(SELECT MAX(w.current_step) FROM workflows w WHERE w.user_id=c.user_id AND (w.id=c.workflow_id OR w.name=c.name)) AS step, "
            "(SELECT MAX(w.finalized_version_number) FROM workflows w WHERE w.user_id=c.user_id AND (w.id=c.workflow_id OR w.name=c.name)) AS finalized "
            "FROM custom_finance_models c LEFT JOIN users u ON u.id=c.user_id")

    def _ws_item(self, r):
        state = workspace_state(r)
        return {
            "id": r["id"], "workflow_id": r["workflow_id"], "name": r["name"], "company": _company_of(r), "owner_id": r["user_id"],
            "owner": r["owner_name"], "owner_email": r["owner_email"], "state": state, "org_type": r["org_type"],
            "stage": ("Finalized" if r.get("finalized") else f"Step {int(r['step'])}") if r.get("step") or r.get("finalized") else "Not started",
            "kg": {"kg1": True, "kg2": bool(r["has_kg2"]), "kg3": bool(r["has_kg3"]), "kg4": bool(r["has_kg4"]), "final": bool(r.get("finalized")) or state == "published"},
            "published_at": _iso(r["published_at"]), "analysts": int(r["analysts"] or 0),
            "created_at": _iso(r["created_at"]), "updated_at": _iso(r["updated_at"]),
        }

    def list_workspaces(self, args, published_only=False):
        page, size = _page(args)
        items = [self._ws_item(r) for r in self._ws_rows()]
        state = args.get("state")
        if published_only:
            items = [i for i in items if i["state"] == "published"]
        elif state and state != "all":
            items = [i for i in items if i["state"] == state]
        elif not state:
            items = [i for i in items if i["state"] != "deleted"]
        q = (args.get("q") or "").strip().lower()
        if q:
            items = [i for i in items if q in " ".join(str(i.get(k) or "") for k in ("name", "company", "owner", "owner_email")).lower()]
        if args.get("company"):
            items = [i for i in items if (i["company"] or "").lower() == args["company"].lower()]
        if args.get("owner_id"):
            items = [i for i in items if str(i["owner_id"]) == str(args["owner_id"])]
        items.sort(key=lambda i: i["updated_at"] or "", reverse=True)
        return {"items": items[(page - 1) * size: page * size], "total": len(items), "page": page, "page_size": size}

    def list_companies(self, args):
        page, size = _page(args)
        groups = {}
        for r in self._ws_rows():
            if r.get("deleted_at"):
                continue
            name = _company_of(r) or "(no company profile)"
            g = groups.setdefault(name.lower(), {"company": name, "workspaces": 0, "published": 0, "owners": set(), "last_updated": None})
            g["workspaces"] += 1
            g["published"] += 1 if workspace_state(r) == "published" else 0
            g["owners"].add(r["owner_name"])
            g["last_updated"] = max(filter(None, [g["last_updated"], _iso(r["updated_at"])]), default=None)
        q = (args.get("q") or "").strip().lower()
        items = [{**g, "owners": sorted(o for o in g["owners"] if o)} for g in groups.values() if not q or q in g["company"].lower()]
        items.sort(key=lambda g: g["company"].lower())
        return {"items": items[(page - 1) * size: page * size], "total": len(items), "page": page, "page_size": size}

    def _ws(self, wid):
        for r in self._ws_rows():
            if int(r["id"]) == int(wid):
                return r
        raise NotFoundError("Workspace not found.")

    def _ws_workflows(self, ws):
        return self.db.query(
            "SELECT w.id, w.domain_id, w.current_step, w.finalized_version_number, d.name AS domain_name, d.code FROM workflows w "
            "LEFT JOIN domains d ON d.id=w.domain_id WHERE w.user_id=%s AND (w.id=%s OR w.name=%s)", (ws["user_id"], ws["workflow_id"] or 0, ws["name"]))

    def workspace_detail(self, wid):
        ws = self._ws(wid)
        item = self._ws_item(ws)
        wfs = self._ws_workflows(ws)
        ids = [w["id"] for w in wfs]
        marks = ", ".join(["%s"] * len(ids)) if ids else "NULL"
        item["workflows"] = [{"id": w["id"], "domain": w["domain_name"], "code": w["code"], "step": w["current_step"], "finalized_version": w["finalized_version_number"]} for w in wfs]
        item["graph_versions"] = [{"workflow_id": v["workflow_id"], "version": v["version_number"], "label": v["label"], "kind": v["kind"], "status": v["status"], "created_at": _iso(v["created_at"])}
                                  for v in self.db.query(f"SELECT workflow_id, version_number, label, kind, status, created_at FROM user_graph_versions WHERE workflow_id IN ({marks}) ORDER BY workflow_id, version_number", tuple(ids))]
        item["files"] = [{"id": f["id"], "name": f["original_name"], "size": f["size_bytes"], "status": f["status"], "created_at": _iso(f["created_at"])}
                         for f in self.db.query(f"SELECT id, original_name, size_bytes, status, created_at FROM uploaded_files WHERE workflow_id IN ({marks}) ORDER BY id DESC LIMIT 100", tuple(ids))]
        item["architects"] = [{"id": ws["user_id"], "name": ws["owner_name"], "email": ws["owner_email"], "owner": True}] + [
            {"id": a["id"], "name": a["display_name"], "email": a["email"], "owner": False}
            for a in self.db.query("SELECT u.id, u.display_name, u.email FROM workspace_architects wa JOIN users u ON u.id=wa.user_id WHERE wa.workspace_id=%s", (int(wid),))]
        item["assigned_analysts"] = [{"assignment_id": a["id"], "id": a["analyst_user_id"], "name": a["display_name"], "email": a["email"], "assigned_at": _iso(a["assigned_at"])}
                                     for a in self.db.query("SELECT a.id, a.analyst_user_id, a.assigned_at, u.display_name, u.email FROM model_assignments a JOIN users u ON u.id=a.analyst_user_id "
                                                            "WHERE a.workspace_id=%s AND a.revoked_at IS NULL", (int(wid),))]
        item["dependencies"] = {"workflows": len(wfs), "graph_versions": len(item["graph_versions"]), "files": len(item["files"]), "analyst_assignments": len(item["assigned_analysts"])}
        item["activity"] = self._audit_rows("WHERE (a.entity_type='workspace' AND a.entity_id=%s) ", (str(int(wid)),), limit=40)
        return item

    def update_workspace(self, wid, body):
        wid = int(wid)
        ws = self._ws(wid)
        action = body.get("action")
        state = workspace_state(ws)
        if state == "deleted" and action != "restore":
            raise ConflictError("This workspace is deleted. Restore it first.")
        if action == "archive":
            if state == "archived":
                raise ConflictError("Already archived.")
            with self.db.transaction():
                self.db.execute("UPDATE custom_finance_models SET archived_at=NOW(), archived_by=%s WHERE id=%s", (self.actor, wid))
                self._audit("admin.workspace.archive", "workspace", wid, {"name": ws["name"]})
        elif action == "restore":
            if state not in ("archived", "deleted"):
                raise ConflictError("Only an archived or deleted workspace can be restored.")
            with self.db.transaction():
                self.db.execute("UPDATE custom_finance_models SET archived_at=NULL, archived_by=NULL, deleted_at=NULL, deleted_by=NULL WHERE id=%s", (wid,))
                self._audit("admin.workspace.restore", "workspace", wid, {"name": ws["name"], "from": state})
        elif action == "unpublish":
            if state != "published":
                raise ConflictError("Only a published model can be unpublished.")
            with self.db.transaction():
                self.db.execute("UPDATE custom_finance_models SET unpublished_at=NOW(), unpublished_by=%s, status='SAVED', published_at=NULL WHERE id=%s", (self.actor, wid))
                self.db.execute("UPDATE model_assignments SET revoked_at=NOW(), revoked_by=%s WHERE workspace_id=%s AND revoked_at IS NULL", (self.actor, wid))
                self._audit("admin.workspace.unpublish", "workspace", wid, {"name": ws["name"]})
        elif action == "transfer_owner":
            new_owner = int(body.get("new_owner_id") or 0)
            t = self.db.one("SELECT id, role, status FROM users WHERE id=%s", (new_owner,))
            if not t or t["role"] != "data_architect" or t["status"] != "active":
                raise ValidationError("The new owner must be an active Data Architect.")
            if new_owner == int(ws["user_id"]):
                raise ConflictError("That user already owns this workspace.")
            old = ws["user_id"]
            with self.db.transaction():
                files = self._move_workspace(wid, new_owner)
                self.db.execute("DELETE FROM workspace_architects WHERE workspace_id=%s AND user_id=%s", (wid, new_owner))
                self._audit("admin.workspace.transfer", "workspace", wid, {"name": ws["name"], "from": old, "to": new_owner})
            self._move_files(files)
        elif action == "set_architects":
            ids = sorted({int(i) for i in (body.get("architect_ids") or [])} - {int(ws["user_id"])})
            for i in ids:
                t = self.db.one("SELECT role, status FROM users WHERE id=%s", (i,))
                if not t or t["role"] != "data_architect" or t["status"] != "active":
                    raise ValidationError(f"User {i} is not an active Data Architect.")
            with self.db.transaction():
                self.db.execute("DELETE FROM workspace_architects WHERE workspace_id=%s", (wid,))
                for i in ids:
                    self.db.execute("INSERT INTO workspace_architects(workspace_id, user_id, granted_by) VALUES (%s,%s,%s)", (wid, i, self.actor))
                self._audit("admin.workspace.architects", "workspace", wid, {"name": ws["name"], "architects": ids})
        else:
            raise ValidationError("action must be archive, restore, unpublish, transfer_owner or set_architects.")
        return self.workspace_detail(wid)

    def delete_workspace(self, wid, body, permanent=False):
        wid = int(wid)
        ws = self._ws(wid)
        state = workspace_state(ws)
        if (body.get("confirm_name") or "").strip() != ws["name"]:
            raise ValidationError("Type the workspace name to confirm.")
        if not permanent:
            if state == "deleted":
                raise ConflictError("Already deleted.")
            with self.db.transaction():
                self.db.execute("UPDATE custom_finance_models SET deleted_at=NOW(), deleted_by=%s WHERE id=%s", (self.actor, wid))
                self.db.execute("UPDATE model_assignments SET revoked_at=NOW(), revoked_by=%s WHERE workspace_id=%s AND revoked_at IS NULL", (self.actor, wid))
                self._audit("admin.workspace.delete", "workspace", wid, {"name": ws["name"], "mode": "soft", "was": state})
            return {"ok": True, "mode": "soft"}
        if state != "deleted":
            self._fail("admin.workspace.purge", "workspace", wid, "not soft-deleted first")
            raise ConflictError("Delete the workspace first (soft delete). Permanent deletion is only allowed on an already-deleted workspace.")
        wfs = self._ws_workflows(ws)
        ids = [w["id"] for w in wfs]
        files = self.db.query(f"SELECT user_id, stored_name FROM uploaded_files WHERE workflow_id IN ({', '.join(['%s'] * len(ids))})", tuple(ids)) if ids else []
        with self.db.transaction():
            self.db.execute("DELETE FROM model_assignments WHERE workspace_id=%s", (wid,))
            if ids:  # versions, nodes, edges, files, blobs, proposals, conversations, steps cascade from the workflow
                self.db.execute(f"DELETE FROM workflows WHERE id IN ({', '.join(['%s'] * len(ids))})", tuple(ids))
            self.db.execute("DELETE FROM custom_finance_models WHERE id=%s", (wid,))
            self._audit("admin.workspace.purge", "workspace", wid, {"name": ws["name"], "workflows": ids, "files": len(files)})
        arango = self._purge_arango(ws.get("slug"), ids)
        removed = self._remove_files(files)
        return {"ok": True, "mode": "permanent", "workflows_removed": len(ids), "files_removed": removed, "arango": arango}

    # -- ownership moves (MySQL rows now, files and Arango after commit) ------------------------------------------------
    def _move_workspace(self, wid, new_owner):
        """Transfers one workspace and everything keyed to it. Returns [(old_user, new_user, stored_name)] for the on-disk files."""
        ws = self.db.one("SELECT id, user_id, workflow_id, name FROM custom_finance_models WHERE id=%s", (int(wid),))
        old = int(ws["user_id"])
        if old == int(new_owner):
            return []
        wfs = self._ws_workflows(ws)
        ids = [w["id"] for w in wfs]
        clash = self.db.one("SELECT id FROM custom_finance_models WHERE user_id=%s AND name=%s AND id<>%s", (new_owner, ws["name"], ws["id"]))
        if clash:
            raise ConflictError(f"The new owner already has a workspace named “{ws['name']}”.")
        if ids:
            doms = [w["domain_id"] for w in wfs]
            c2 = self.db.one(f"SELECT id FROM workflows WHERE user_id=%s AND domain_id IN ({', '.join(['%s'] * len(doms))}) AND id NOT IN ({', '.join(['%s'] * len(ids))}) LIMIT 1",
                             tuple([new_owner] + doms + ids))
            if c2:
                raise ConflictError("The new owner already has a workflow for one of this workspace's domains.")
        marks = ", ".join(["%s"] * len(ids)) if ids else "NULL"
        files = self.db.query(f"SELECT stored_name FROM uploaded_files WHERE workflow_id IN ({marks})", tuple(ids)) if ids else []
        if ids:
            fids = [f["id"] for f in self.db.query(f"SELECT id FROM uploaded_files WHERE workflow_id IN ({marks})", tuple(ids))]
            for table in ("workflows", "change_proposals", "user_graph_versions", "conversations", "business_experience", "uploaded_files", "model_eval_runs"):
                col = "id" if table == "workflows" else "workflow_id"
                self.db.execute(f"UPDATE {table} SET user_id=%s WHERE {col} IN ({marks}) AND user_id=%s", tuple([new_owner] + ids + [old]))
            if fids:
                self.db.execute(f"UPDATE processing_jobs SET user_id=%s WHERE file_id IN ({', '.join(['%s'] * len(fids))})", tuple([new_owner] + fids))
        self.db.execute("UPDATE custom_finance_models SET user_id=%s WHERE id=%s", (new_owner, ws["id"]))
        return [(old, int(new_owner), f["stored_name"]) for f in files]

    def _move_files(self, moves):
        base = Path(getattr(self.cfg, "UPLOAD_DIR", "") or "")
        if not moves or not str(base):
            return
        for old, new, stored in moves:
            try:
                src, dst = base / str(old) / stored, base / str(new) / stored
                if src.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
            except OSError as e:
                log.warning("could not move upload %s: %s", stored, e)

    def _remove_files(self, files):
        base, n = Path(getattr(self.cfg, "UPLOAD_DIR", "") or ""), 0
        for f in files:
            try:
                p = base / str(f["user_id"]) / f["stored_name"]
                if str(base) and p.exists():
                    p.unlink()
                    n += 1
            except OSError as e:
                log.warning("could not remove upload %s: %s", f.get("stored_name"), e)
        return n

    def _purge_arango(self, slug, workflow_ids):
        """Permanent delete only: drop the workspace's documents from its telemetry collection in ArangoDB."""
        if not slug or not workflow_ids:
            return "skipped"
        try:
            from ..arango_db import get_arango
            ar = get_arango()
            if not ar:
                return "skipped_no_arango"
            col = f"telemetry_{slug.replace('-', '_')}"
            ar.query("FOR d IN @@c FILTER d.workflow_id IN @ids REMOVE d IN @@c", {"@c": col, "ids": list(workflow_ids)})
            return "cleaned"
        except Exception as e:  # noqa: BLE001 - the collection may not exist; MySQL is already consistent
            log.warning("arango cleanup skipped: %s", e)
            return "skipped"

    # ------------------------------------------------------------------------------------------------ published models
    def published_model(self, wid):
        d = self.workspace_detail(wid)
        pub = self.db.one("SELECT u.display_name AS name FROM custom_finance_models c LEFT JOIN users u ON u.id=c.published_by WHERE c.id=%s", (int(wid),)) or {}
        d["published_by"] = pub.get("name") or d["owner"]
        d["version"] = max((v["version"] for v in d["graph_versions"]), default=None)
        d["assignment_history"] = self.assignment_history(workspace_id=wid)
        return d

    def assignment_history(self, workspace_id=None, analyst_id=None, limit=100):
        where, params = [], []
        if workspace_id:
            where.append("a.workspace_id=%s")
            params.append(int(workspace_id))
        if analyst_id:
            where.append("a.analyst_user_id=%s")
            params.append(int(analyst_id))
        w = ("WHERE " + " AND ".join(where)) if where else ""
        rows = self.db.query(self._assignment_sql(w) + " ORDER BY a.id DESC LIMIT %s", tuple(params + [limit]))
        return [self._assignment_item(r) for r in rows]

    # ------------------------------------------------------------------------------------------------ assignments
    @staticmethod
    def _assignment_sql(where=""):
        return ("SELECT a.id, a.workspace_id, a.analyst_user_id, a.assigned_at, a.revoked_at, c.name AS model, "
                "u.display_name AS analyst, u.email AS analyst_email, b.display_name AS assigned_by_name, r.display_name AS revoked_by_name "
                "FROM model_assignments a JOIN custom_finance_models c ON c.id=a.workspace_id JOIN users u ON u.id=a.analyst_user_id "
                f"LEFT JOIN users b ON b.id=a.assigned_by LEFT JOIN users r ON r.id=a.revoked_by {where}")

    @staticmethod
    def _assignment_item(r):
        return {"id": r["id"], "workspace_id": r["workspace_id"], "model": r["model"], "analyst_id": r["analyst_user_id"], "analyst": r["analyst"],
                "analyst_email": r["analyst_email"], "assigned_at": _iso(r["assigned_at"]), "assigned_by": r["assigned_by_name"],
                "revoked_at": _iso(r["revoked_at"]), "revoked_by": r["revoked_by_name"], "status": "revoked" if r["revoked_at"] else "active"}

    def list_assignments(self, args):
        page, size = _page(args)
        where, params = [], []
        status = args.get("status") or "active"
        if status == "active":
            where.append("a.revoked_at IS NULL")
        elif status == "revoked":
            where.append("a.revoked_at IS NOT NULL")
        if args.get("analyst_id"):
            where.append("a.analyst_user_id=%s")
            params.append(int(args["analyst_id"]))
        if args.get("workspace_id"):
            where.append("a.workspace_id=%s")
            params.append(int(args["workspace_id"]))
        q = (args.get("q") or "").strip()
        if q:
            where.append("(c.name LIKE %s OR u.display_name LIKE %s OR u.email LIKE %s)")
            params += [f"%{q}%"] * 3
        w = ("WHERE " + " AND ".join(where)) if where else ""
        total = self.db.one("SELECT COUNT(*) AS n FROM model_assignments a JOIN custom_finance_models c ON c.id=a.workspace_id JOIN users u ON u.id=a.analyst_user_id " + w, tuple(params))["n"]
        rows = self.db.query(self._assignment_sql(w) + " ORDER BY a.id DESC LIMIT %s OFFSET %s", tuple(params + [size, (page - 1) * size]))
        analysts = self.db.query("SELECT u.id, u.display_name, u.email, (SELECT COUNT(*) FROM model_assignments a WHERE a.analyst_user_id=u.id AND a.revoked_at IS NULL) AS models "
                                 "FROM users u WHERE u.role='data_analyst' AND u.status='active' ORDER BY u.display_name")
        return {"items": [self._assignment_item(r) for r in rows], "total": int(total), "page": page, "page_size": size,
                "analysts": [{"id": a["id"], "name": a["display_name"], "email": a["email"], "models": int(a["models"])} for a in analysts],
                "available_models": [{"id": i["id"], "name": i["name"], "company": i["company"], "analysts": i["analysts"]}
                                     for i in (self._ws_item(r) for r in self._ws_rows()) if i["state"] == "published"]}

    def create_assignments(self, body):
        wid = int(body.get("workspace_id") or 0)
        raw = body.get("analyst_ids") if body.get("analyst_ids") is not None else [body.get("analyst_id")]
        analyst_ids = sorted({int(i) for i in raw if i})
        if not wid or not analyst_ids:
            raise ValidationError("Choose a published model and at least one Data Analyst.")
        ws = self._ws(wid)
        if workspace_state(ws) != "published":
            self._fail("admin.assignment.create", "workspace", wid, "not published")
            raise ConflictError("Only published models can be assigned. Drafts, archived and deleted workspaces cannot.")
        created, skipped = [], []
        with self.db.transaction():
            for aid in analyst_ids:
                a = self.db.one("SELECT id, role, status FROM users WHERE id=%s", (aid,))
                if not a or a["role"] != "data_analyst" or a["status"] != "active":
                    raise ValidationError(f"User {aid} is not an active Data Analyst.")
                if self.db.one("SELECT id FROM model_assignments WHERE workspace_id=%s AND analyst_user_id=%s AND revoked_at IS NULL", (wid, aid)):
                    skipped.append(aid)
                    continue
                new_id = self.db.insert("INSERT INTO model_assignments(workspace_id, analyst_user_id, assigned_by) VALUES (%s,%s,%s)", (wid, aid, self.actor))
                created.append(new_id)
                self._audit("admin.assignment.create", "assignment", new_id, {"workspace_id": wid, "model": ws["name"], "analyst_id": aid})
        if not created:
            raise ConflictError("These analysts already have this model assigned.")
        return {"created": created, "skipped_duplicates": skipped}

    def revoke_assignment(self, aid):
        a = self.db.one("SELECT id, workspace_id, analyst_user_id, revoked_at FROM model_assignments WHERE id=%s", (int(aid),))
        if not a:
            raise NotFoundError("Assignment not found.")
        if a["revoked_at"]:
            raise ConflictError("This assignment was already removed.")
        with self.db.transaction():
            self.db.execute("UPDATE model_assignments SET revoked_at=NOW(), revoked_by=%s WHERE id=%s AND revoked_at IS NULL", (self.actor, a["id"]))
            self._audit("admin.assignment.revoke", "assignment", a["id"], {"workspace_id": a["workspace_id"], "analyst_id": a["analyst_user_id"]})
        return {"ok": True}

    # ------------------------------------------------------------------------------------------------ audit
    def _audit_rows(self, where_sql, params, limit=25, offset=0):
        rows = self.db.query(
            "SELECT a.id, a.user_id, a.actor_role, a.action, a.entity_type, a.entity_id, a.status, a.detail, a.created_at, u.display_name AS actor, u.email AS actor_email "
            f"FROM audit_logs a LEFT JOIN users u ON u.id=a.user_id {where_sql} ORDER BY a.id DESC LIMIT %s OFFSET %s", tuple(params) + (limit, offset))
        return [{"id": r["id"], "actor_id": r["user_id"], "actor": r["actor"], "actor_email": r["actor_email"], "actor_role": r.get("actor_role"), "action": r["action"],
                 "entity_type": r["entity_type"], "entity_id": r["entity_id"], "status": r.get("status") or "success", "detail": _clean(jload(r["detail"], None)),
                 "at": _iso(r["created_at"])} for r in rows]

    def audit_logs(self, args):
        page, size = _page(args, 50)
        where, params = [], []
        for arg, col in (("user_id", "a.user_id"), ("entity_type", "a.entity_type"), ("entity_id", "a.entity_id"), ("status", "a.status")):
            if args.get(arg):
                where.append(f"{col}=%s")
                params.append(args[arg])
        if args.get("action"):
            where.append("a.action LIKE %s")
            params.append(f"{args['action']}%")
        if args.get("date_from"):
            where.append("a.created_at >= %s")
            params.append(args["date_from"])
        if args.get("date_to"):
            where.append("a.created_at < DATE_ADD(%s, INTERVAL 1 DAY)")
            params.append(args["date_to"])
        w = ("WHERE " + " AND ".join(where) + " ") if where else ""
        total = self.db.one(f"SELECT COUNT(*) AS n FROM audit_logs a {w}", tuple(params))["n"]
        return {"items": self._audit_rows(w, tuple(params), size, (page - 1) * size), "total": int(total), "page": page, "page_size": size}

    # ------------------------------------------------------------------------------------------------ settings
    def get_settings(self):
        return {k: setting_enabled(self.db, k) for k in SETTINGS}

    def update_settings(self, body):
        changed = {}
        for k in SETTINGS:
            if k in body:
                if not isinstance(body[k], bool):
                    raise ValidationError(f"{k} must be true or false.")
                changed[k] = body[k]
        if not changed:
            raise ValidationError("Send analyst_assignment_enforced and/or architect_workspace_restriction.")
        with self.db.transaction():
            for k, v in changed.items():
                self.db.execute("INSERT INTO admin_settings(setting_key, setting_value, updated_by) VALUES (%s, JSON_OBJECT('enabled', %s), %s) "
                                "ON DUPLICATE KEY UPDATE setting_value=VALUES(setting_value), updated_by=VALUES(updated_by)", (k, v, self.actor))
            self._audit("admin.settings.update", "settings", ",".join(changed), changed)
        return self.get_settings()

    # ------------------------------------------------------------------------------------------------ LLM configuration
    def list_llm(self):
        from . import llm_admin
        return llm_admin.listing(self.db, self.cfg)

    @staticmethod
    def _llm_fields(conf, name):
        return {"name": name, "mode": conf["mode"], "provider": conf["provider"], "model": conf["model"], "base_url": conf["base_url"], "timeout_seconds": conf["timeout"]}

    def create_llm(self, body, app):
        from . import llm_admin as L
        name = L.clean_name(self.db, body.get("name"))
        conf = L.validate(body, L.BLANK)
        enc = L.encrypt(self.cfg.SECRET_KEY, conf["api_key"]) if conf["api_key"] else None
        activate = bool(body.get("activate"))
        with self.db.transaction():
            if activate:
                self.db.execute("UPDATE llm_connections SET is_active=0 WHERE is_active=1")
            cid = self.db.insert("INSERT INTO llm_connections(name, mode, provider, model, base_url, api_key_enc, timeout_seconds, is_active, created_by, updated_by) "
                                 "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                                 (name, conf["mode"], conf["provider"], conf["model"], conf["base_url"], enc, conf["timeout"], 1 if activate else 0, self.actor, self.actor))
            self._audit("admin.llm.create", "llm_connection", cid, {"name": name, "provider": conf["provider"], "model": conf["model"], "activated": activate})
        if activate:
            L.apply(app, conf)
        return self.list_llm()

    def update_llm(self, cid, body, app):
        from . import llm_admin as L
        r = L.get_row(self.db, cid)
        cur = L.row_conf(self.cfg, r)
        name = L.clean_name(self.db, body.get("name", r["name"]), own_id=r["id"])
        conf = L.validate(body, cur)
        changed = [k for k in ("mode", "provider", "model", "base_url", "timeout") if conf[k] != cur[k]] + (["name"] if name != r["name"] else [])
        enc = L.encrypt(self.cfg.SECRET_KEY, conf["api_key"]) if conf["api_key"] else None
        with self.db.transaction():
            self.db.execute("UPDATE llm_connections SET name=%s, mode=%s, provider=%s, model=%s, base_url=%s, api_key_enc=%s, timeout_seconds=%s, updated_by=%s WHERE id=%s",
                            (name, conf["mode"], conf["provider"], conf["model"], conf["base_url"], enc, conf["timeout"], self.actor, r["id"]))
            self._audit("admin.llm.update", "llm_connection", r["id"], {"name": name, "changed": changed, "auth_updated": conf["api_key"] != cur["api_key"]})
        if r["is_active"]:
            L.apply(app, conf)  # editing the active connection is live immediately
        return self.list_llm()

    def delete_llm(self, cid, app):
        from . import llm_admin as L
        r = L.get_row(self.db, cid)
        with self.db.transaction():
            self.db.execute("DELETE FROM llm_connections WHERE id=%s", (r["id"],))
            self._audit("admin.llm.delete", "llm_connection", r["id"], {"name": r["name"], "was_active": bool(r["is_active"])})
        if r["is_active"]:
            L.apply(app, L.NONE_CONF)  # nothing active any more: rule-based fallback, as when no LLM is configured
        return self.list_llm()

    def activate_llm(self, cid, app):
        from . import llm_admin as L
        r = L.get_row(self.db, cid)
        with self.db.transaction():
            self.db.execute("UPDATE llm_connections SET is_active=0 WHERE is_active=1 AND id<>%s", (r["id"],))
            self.db.execute("UPDATE llm_connections SET is_active=1, updated_by=%s WHERE id=%s", (self.actor, r["id"]))
            self._audit("admin.llm.activate", "llm_connection", r["id"], {"name": r["name"], "provider": r["provider"], "model": r["model"]})
        L.apply(app, L.row_conf(self.cfg, r))
        return self.list_llm()

    def toggle_llm(self, cid, body, app):
        """ON turns this connection on and every other one off; OFF turns just this one off (no LLM active)."""
        if not isinstance(body.get("is_active"), bool):
            raise ValidationError("is_active must be true or false.")
        if body["is_active"]:
            return self.activate_llm(cid, app)
        from . import llm_admin as L
        r = L.get_row(self.db, cid)
        if not r["is_active"]:
            return self.list_llm()
        with self.db.transaction():
            self.db.execute("UPDATE llm_connections SET is_active=0, updated_by=%s WHERE id=%s", (self.actor, r["id"]))
            self._audit("admin.llm.deactivate", "llm_connection", r["id"], {"name": r["name"]})
        L.apply(app, L.NONE_CONF)
        return self.list_llm()

    def deactivate_llm(self, app):
        from . import llm_admin as L
        with self.db.transaction():
            self.db.execute("UPDATE llm_connections SET is_active=0 WHERE is_active=1")
            self._audit("admin.llm.deactivate", "llm_connection", None, {})
        L.apply(app, L.NONE_CONF)
        return self.list_llm()

    def test_llm(self, body):
        """Test the values in the form (or a stored connection by id) without saving anything."""
        from . import llm_admin as L
        cid = body.get("id")
        base = L.row_conf(self.cfg, L.get_row(self.db, cid)) if cid else L.BLANK
        conf = L.validate(body, base)
        res = L.test(conf)
        self._audit("admin.llm.test", "llm_connection", cid or "new", {"provider": conf["provider"], "model": conf["model"], "ok": res["ok"]},
                    status="success" if res["ok"] else "failed")
        return res

    def schema_ready(self):
        try:
            self.db.one("SELECT 1 AS ok FROM model_assignments LIMIT 1")
            self.db.one("SELECT status FROM users LIMIT 1")
            self.db.one("SELECT archived_at FROM custom_finance_models LIMIT 1")
            self.db.one("SELECT actor_role FROM audit_logs LIMIT 1")
            return True
        except Exception:  # noqa: BLE001
            return False

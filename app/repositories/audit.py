from ..db import Session, jdump


class AuditRepository:
    """Append-only: this class only ever INSERTs (and reads); nothing in the app updates or deletes audit rows."""

    def __init__(self, db: Session):
        self.db = db

    def log(self, user_id, action, entity_type=None, entity_id=None, detail=None, ip=None, actor_role=None, status="success"):
        args = (user_id, action, entity_type, str(entity_id) if entity_id is not None else None,
                jdump(detail) if detail is not None else None, ip)
        try:
            self.db.execute("INSERT INTO audit_logs(user_id,action,entity_type,entity_id,detail,ip,actor_role,status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                            args + (actor_role, status or "success"))
        except Exception:  # admin_panel_schema.sql not applied yet: keep the original columns working
            self.db.execute("INSERT INTO audit_logs(user_id,action,entity_type,entity_id,detail,ip) VALUES (%s,%s,%s,%s,%s,%s)", args)

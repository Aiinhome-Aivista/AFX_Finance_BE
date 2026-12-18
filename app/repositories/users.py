import pymysql

from ..db import Session, jdump, jload

_UNKNOWN_COLUMN = 1054  # MySQL error: the ALTER TABLE for company profiles has not been run yet


class UserRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, email, display_name, password_hash, role="data_architect"):
        return self.db.insert(
            "INSERT INTO users(email,display_name,role,password_hash) VALUES (%s,%s,%s,%s)",
            (email, display_name, role, password_hash),
        )

    def by_email(self, email):
        return self.db.one("SELECT * FROM users WHERE email=%s", (email,))

    def by_id(self, uid):
        try:
            return self.db.one(
                "SELECT id,email,display_name,role,selected_app,created_at,last_login_at FROM users WHERE id=%s",
                (uid,),
            )
        except Exception:
            row = self.db.one(
                "SELECT id,email,display_name,selected_app,created_at,last_login_at FROM users WHERE id=%s",
                (uid,),
            )
            if row is not None:
                row.setdefault("role", "data_architect")
            return row

    def company_profile(self, uid):
        """(company_profile dict | None, is_profile_locked bool). Kept separate from by_id() so sign-in keeps
        working on a database that does not have these columns yet."""
        try:
            row = self.db.one("SELECT company_profile, is_profile_locked FROM users WHERE id=%s", (uid,))
        except pymysql.err.MySQLError as e:
            if not e.args or e.args[0] != _UNKNOWN_COLUMN:
                raise
            row = None
        row = row or {}
        return jload(row.get("company_profile")), bool(row.get("is_profile_locked"))

    def save_company_profile(self, uid, profile, replace_incomplete=False):
        """Saves the profile and locks it in one statement. One-time only: returns False if already locked."""
        changed = self.db.execute(
            "UPDATE users SET company_profile=%s, is_profile_locked=TRUE "
            "WHERE id=%s" + ("" if replace_incomplete else " AND COALESCE(is_profile_locked, FALSE)=FALSE"),
            (jdump(profile), uid),
        )
        return bool(changed)

    def list_subscriptions(self, uid):
        try:
            rows = self.db.query(
                "SELECT app_key FROM user_app_subscriptions WHERE user_id=%s ORDER BY subscribed_at ASC, id ASC",
                (uid,),
            )
            return [r["app_key"] for r in rows]
        except Exception:
            return []

    def subscribe_app(self, uid, app_key):
        self.db.execute(
            "INSERT IGNORE INTO user_app_subscriptions(user_id,app_key) VALUES (%s,%s)",
            (uid, app_key),
        )

    def unsubscribe_app(self, uid, app_key):
        self.db.execute(
            "DELETE FROM user_app_subscriptions WHERE user_id=%s AND app_key=%s",
            (uid, app_key),
        )

    def touch_login(self, uid):
        self.db.execute("UPDATE users SET last_login_at=NOW() WHERE id=%s", (uid,))

    def set_selected_app(self, uid, app):
        self.db.execute("UPDATE users SET selected_app=%s WHERE id=%s", (app, uid))

    def revoke_token(self, jti, uid, exp):
        self.db.execute("INSERT IGNORE INTO revoked_tokens(jti,user_id,expires_at) VALUES (%s,%s,%s)", (jti, uid, exp))
        self.db.execute("DELETE FROM revoked_tokens WHERE expires_at < NOW()")

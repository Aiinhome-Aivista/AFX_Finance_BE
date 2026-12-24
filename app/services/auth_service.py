import datetime as dt
import re

from ..errors import AuthError, ConflictError, ValidationError
from ..repositories.users import UserRepository
from ..security import hash_password, issue_token, verify_password

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,120}\.[^@\s]{2,24}$")
VALID_ROLES = {"data_architect", "data_analyst"}


def _public(u, subscribed_apps=None, profile=(None, False)):
    company_profile, is_profile_locked = profile
    return {
        "id": u["id"],
        "email": u["email"],
        "display_name": u["display_name"],
        "role": u.get("role") or "data_architect",
        "selected_app": u.get("selected_app"),
        "subscribed_apps": list(subscribed_apps or []),
        "company_profile": company_profile,
        "is_profile_locked": is_profile_locked,
    }


class AuthService:
    def __init__(self, db):
        self.users = UserRepository(db)

    def _user_payload(self, uid):
        return _public(self.users.by_id(uid), self.users.list_subscriptions(uid), self.users.company_profile(uid))

    def register(self, email, display_name, password, role="data_architect"):
        email = (email or "").strip().lower()
        display_name = (display_name or "").strip()
        role = (role or "data_architect").strip().lower()
        if role not in VALID_ROLES:
            raise ValidationError("Role must be 'data_architect' or 'data_analyst'.")
        if not EMAIL_RE.match(email):
            raise ValidationError("Enter a valid email address.")
        if not (2 <= len(display_name) <= 120):
            raise ValidationError("Name must be between 2 and 120 characters.")
        if len(password or "") < 8 or not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
            raise ValidationError("Password must be at least 8 characters and include a letter and a number.")
        if self.users.by_email(email):
            raise ConflictError("An account with this email already exists.")
        uid = self.users.create(email, display_name, hash_password(password), role=role)
        token, exp = issue_token(uid, role=role)
        return {
            "token": token,
            "expires_at": exp.isoformat(),
            "user": self._user_payload(uid),
        }

    def login(self, email, password):
        u = self.users.by_email((email or "").strip().lower())
        # same message for unknown email / wrong password (no account enumeration)
        if not u or not verify_password(u["password_hash"], password or ""):
            raise AuthError("Incorrect email or password.")
        if (u.get("status") or "active") != "active":
            raise AuthError("This account is deactivated. Contact an administrator.")
        self.users.touch_login(u["id"])
        role = u.get("role") or "data_architect"
        token, exp = issue_token(u["id"], role=role)
        return {
            "token": token,
            "expires_at": exp.isoformat(),
            "user": self._user_payload(u["id"]),
        }

    def logout(self, claims):
        exp = dt.datetime.fromtimestamp(claims["exp"], dt.timezone.utc).replace(tzinfo=None)
        self.users.revoke_token(claims["jti"], int(claims["sub"]), exp)

    def me(self, user_id):
        u = self.users.by_id(user_id)
        if not u:
            raise AuthError("Account no longer exists.")
        return _public(u, self.users.list_subscriptions(user_id), self.users.company_profile(user_id))

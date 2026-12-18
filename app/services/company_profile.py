"""Validation and one-time saving of a user's company profile."""
import math
import re

import pymysql

from ..errors import AppError, ConflictError, ValidationError
from ..repositories.users import UserRepository
from . import value_model

# field: (label, max length, required)
FIELDS = {
    "company_name": ("Company name", 160, True),
    "company_nickname": ("Company nickname", 30, False),
    "country": ("Country", 80, False),
    "industry": ("Industry", 120, False),
    "website": ("Website", 200, False),
    "stock_symbol": ("Stock symbol", 30, False),
    "description": ("Business description", 1500, False),
}


INCOMPLETE_CODE = "company_profile_incomplete"
INCOMPLETE_MEMBER = "Please complete your Company Profile first before creating a new workspace."
INCOMPLETE_CLIENT = ("Please complete the client's Company Profile first (company name, nickname and every value "
                     "driver greater than 0) before creating a new workspace.")
INCOMPLETE_FORM = ("Please complete all fields: company name, company nickname and all 15 value drivers "
                   "(each must be greater than 0).")


def is_complete(profile):
    """True only for a saved profile with a name, a nickname and all 15 value drivers as numbers > 0."""
    if not isinstance(profile, dict):
        return False
    if len(str(profile.get("company_name") or "").strip()) < 2 or not str(profile.get("company_nickname") or "").strip():
        return False
    fin = profile.get("financials")
    drivers = fin.get("drivers") if isinstance(fin, dict) else None
    if not isinstance(drivers, dict):
        return False
    for key in value_model.DRIVERS:
        v = drivers.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0:
            return False
    return True


def ensure_workspace_profile(org_type, user_profile, client_profile):
    """Gate for creating a workspace. Member: the user's own saved profile must be complete. Consultant: the client's
    profile (submitted with the request) must be complete. Returns the cleaned client profile (None for members)."""
    if org_type == "consultant":
        try:
            return clean_profile(client_profile or {}, strict=True)
        except ValidationError as e:
            if e.code == INCOMPLETE_CODE:  # keep specific messages (e.g. "WACC (%) must be between 0 and 100.")
                raise ValidationError(INCOMPLETE_CLIENT, code=INCOMPLETE_CODE)
            raise
    if not is_complete(user_profile):
        raise ValidationError(INCOMPLETE_MEMBER, code=INCOMPLETE_CODE)
    return None


def clean_profile(data, strict=False):
    if not isinstance(data, dict):
        raise ValidationError("Company profile must be an object.")
    out = {}
    for key, (label, limit, required) in FIELDS.items():
        value = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(data.get(key) or "")).strip()
        if required and len(value) < 2:
            raise ValidationError(f"{label} is required.")
        if len(value) > limit:
            raise ValidationError(f"{label} must be at most {limit} characters.")
        if value:
            out[key] = value
    site = out.get("website")
    if site:
        if "://" not in site:
            site = "https://" + site
        if not re.match(r"^https?://[^\s/?#]+\.[^\s/?#]{2,}", site, re.I):
            raise ValidationError("Enter a valid website address.")
        out["website"] = site
    if data.get("financials") is not None:
        out["financials"] = clean_financials(data["financials"])
    if strict and not is_complete(out):
        raise ValidationError(INCOMPLETE_FORM, code=INCOMPLETE_CODE)
    return out


def _number(value, label, lo, hi):
    if isinstance(value, bool) or value in (None, ""):
        raise ValidationError(f"{label} is required.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{label} must be a number.")
    if number != number or number in (float("inf"), float("-inf")):
        raise ValidationError(f"{label} must be a number.")
    if not lo <= number <= hi:
        raise ValidationError(f"{label} must be between {lo:g} and {hi:g}.")
    return int(number) if number == int(number) else number


def clean_financials(data):
    """Validates the value drivers and recomputes the headline on the server (the client's copy is not trusted)."""
    if not isinstance(data, dict):
        raise ValidationError("Financial baseline must be an object.")
    raw = data.get("drivers")
    if not isinstance(raw, dict):
        raise ValidationError("Financial baseline needs its value drivers.")
    drivers = {key: _number(raw.get(key), label, -math.inf, math.inf) for key, (label, _default) in value_model.DRIVERS.items()}
    adoption = _number(data.get("adoption_pct", value_model.DEFAULT_ADOPTION), "Adoption ramp",
                       value_model.ADOPTION_MIN, value_model.ADOPTION_MAX)
    return {"drivers": drivers, "adoption_pct": adoption, "headline": value_model.compute(drivers, adoption)}


class CompanyProfileService:
    def __init__(self, db):
        self.users = UserRepository(db)

    def get(self, user_id):
        profile, locked = self.users.company_profile(user_id)
        return {"company_profile": profile, "is_profile_locked": locked}

    def save(self, user_id, data):
        profile = clean_profile(data, strict=True)
        current, locked = self.users.company_profile(user_id)
        # Once a COMPLETE profile is saved it stays locked; an incomplete one (saved before this rule) may be finished.
        if locked and is_complete(current):
            raise ConflictError("Your company profile is already saved and locked.")
        try:
            saved = self.users.save_company_profile(user_id, profile, replace_incomplete=locked)
        except pymysql.err.MySQLError as e:
            if e.args and e.args[0] == 1054:
                raise AppError("The database is missing the company profile columns. Run migration 006.",
                               status=503, code="migration_required")
            raise
        if not saved:
            raise ConflictError("Your company profile is already saved and locked.")
        return self.get(user_id)

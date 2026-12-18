import pymysql
import pytest

from app.repositories.users import UserRepository
from app.repositories.workspaces import WorkspaceRepository


class DB:
    def __init__(self, row=None, error=None, changed=1):
        self.row, self.error, self.changed, self.calls = row, error, changed, []

    def one(self, sql, params=()):
        if self.error:
            raise self.error
        return dict(self.row) if self.row else None

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return self.changed


def test_company_profile_decoded_and_defaults():
    assert UserRepository(DB({"company_profile": '{"name": "Acme"}', "is_profile_locked": 1})).company_profile(1) == ({"name": "Acme"}, True)
    assert UserRepository(DB()).company_profile(1) == (None, False)


def test_missing_columns_do_not_break_sign_in_but_other_errors_surface():
    assert UserRepository(DB(error=pymysql.err.OperationalError(1054, "Unknown column"))).company_profile(1) == (None, False)
    with pytest.raises(pymysql.err.OperationalError):
        UserRepository(DB(error=pymysql.err.OperationalError(2013, "Lost connection"))).company_profile(1)


def test_profile_can_only_be_saved_once():
    assert UserRepository(DB(changed=1)).save_company_profile(1, {"name": "Acme"}) is True
    assert UserRepository(DB(changed=0)).save_company_profile(1, {"name": "Other"}) is False


def test_workspace_update_is_whitelisted():
    db = DB()
    repo = WorkspaceRepository(db)
    repo.update_details(7, 3, org_type="consultant", kg_0={"nodes": []})
    assert db.calls[0][1] == ("consultant", '{"nodes": []}', 3, 7)
    for bad in ({"name": "x"}, {"org_type": "other"}):
        with pytest.raises(ValueError):
            repo.update_details(7, 3, **bad)

"""My Profile > Client Profiles: client companies from the user's own consultant workspaces."""
import json
from types import SimpleNamespace

from flask import Flask, g

from controller import kg0_controller


class DB:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    def query(self, sql, params=()):
        self.sql.append((sql, params))
        return self.rows

    def one(self, sql, params=()):
        if "company_profile FROM users" in sql:
            return {"company_profile": json.dumps({"company_name": "Own Co Pvt Ltd", "company_nickname": "OWN"})}
        raise RuntimeError("lifecycle columns absent")


def _row(i, name, company, nick="", updated=0, org="consultant"):
    return {"org_type": org, "id": i, "workflow_id": 100 + i, "name": name, "slug": "planning-budgeting-forecasting", "updated_at": updated,
            "client_company_profile": json.dumps({"company_name": company, "company_nickname": nick}) if company else json.dumps({})}


def call(rows, monkeypatch):
    db = DB(rows)
    monkeypatch.setattr(kg0_controller, "get_db", lambda: db)
    app = Flask(__name__)
    with app.test_request_context():
        g.user_id, g.user_role = 7, "data_architect"
        fn = kg0_controller.client_profiles.__wrapped__.__wrapped__ if hasattr(kg0_controller.client_profiles, "__wrapped__") else kg0_controller.client_profiles
        return fn().get_json(), db


def test_lists_companies_from_backend_rows_sorted_deduped(monkeypatch):
    rows = [_row(3, "WS_C", "Tata Steel Ltd", "TATA"), _row(2, "WS_B", "JK Tyre & Industries Ltd"), _row(1, "WS_A", "tata steel ltd"), _row(4, "WS_D", "")]
    out, db = call(rows, monkeypatch)
    names = [c["company_name"] for c in out["client_profiles"]]
    assert names == ["JK Tyre & Industries Ltd", "Tata Steel Ltd"]                 # sorted, same company once, nameless profile skipped
    tata = out["client_profiles"][1]
    assert tata["workspace_name"] == "WS_C" and tata["workspaces"] == 2 and tata["nickname"] == "TATA"   # newest workspace wins
    sql, params = db.sql[0]
    assert "user_id=%s" in sql and params == (7,)    # only this user's own workspaces


def test_empty_when_user_has_no_client_workspaces(monkeypatch):
    out, _ = call([], monkeypatch)
    assert out == {"my_profile": [], "client_profiles": []}


def test_own_company_goes_under_my_profile_and_clients_under_client_profiles(monkeypatch):
    rows = [_row(5, "Mine_2", None, org="member", updated=9), _row(4, "Mine_1", None, org=None), _row(3, "WS_C", "Tata Steel Ltd", org="consultant")]
    out, _ = call(rows, monkeypatch)
    assert [(c["company_name"], c["workspace_name"], c["workspaces"]) for c in out["my_profile"]] == [("Own Co Pvt Ltd", "Mine_2", 2)]
    assert [c["company_name"] for c in out["client_profiles"]] == ["Tata Steel Ltd"]          # never mixed between the two sections


def test_a_section_is_empty_when_it_has_no_workspaces(monkeypatch):
    only_clients, _ = call([_row(1, "A", "ITC Ltd")], monkeypatch)
    assert only_clients["my_profile"] == [] and len(only_clients["client_profiles"]) == 1
    only_mine, _ = call([_row(1, "A", None, org="member")], monkeypatch)
    assert len(only_mine["my_profile"]) == 1 and only_mine["client_profiles"] == []

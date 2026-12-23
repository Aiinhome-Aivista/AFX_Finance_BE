import pytest

from app.errors import ValidationError
from app.services import value_model
from app.services.company_profile import clean_profile, ensure_workspace_profile, is_complete


def full(**over):
    p = {"company_name": "Acme", "company_nickname": "ACM",
         "financials": {"drivers": {k: 7 for k in value_model.DRIVERS}, "adoption_pct": 60}}
    p.update(over)
    return p


def test_is_complete_needs_name_nickname_and_all_15_positive_drivers():
    assert is_complete(clean_profile(full(), strict=True))
    assert not is_complete(None)
    assert not is_complete({"company_name": "Acme"})
    saved = clean_profile(full(), strict=True)
    assert not is_complete({**saved, "company_nickname": ""})
    for key in value_model.DRIVERS:
        broken = {**saved, "financials": {"drivers": {**saved["financials"]["drivers"], key: 0}}}
        assert not is_complete(broken), key


def test_strict_save_rejects_zero_and_missing_values_with_a_clear_message():
    zero = full(financials={"drivers": {k: 0 for k in value_model.DRIVERS}, "adoption_pct": 60})
    for bad in (zero, full(company_nickname=""), {"company_name": "Acme", "company_nickname": "A"}):
        with pytest.raises(ValidationError) as e:
            clean_profile(bad, strict=True)
        assert "complete all fields" in e.value.message and e.value.code == "company_profile_incomplete"


def test_member_needs_the_users_own_complete_profile():
    with pytest.raises(ValidationError) as e:
        ensure_workspace_profile("member", None, None)
    assert e.value.message == "Please complete your Company Profile first before creating a new workspace."
    assert ensure_workspace_profile("member", clean_profile(full(), strict=True), None) is None


def test_consultant_needs_a_complete_client_profile_and_ignores_the_users_own():
    with pytest.raises(ValidationError) as e:
        ensure_workspace_profile("consultant", clean_profile(full(), strict=True), {"company_name": "Client"})
    assert e.value.code == "company_profile_incomplete"
    client = ensure_workspace_profile("consultant", None, full(company_name="Client Co"))
    assert client["company_name"] == "Client Co" and is_complete(client)


def test_workspace_create_endpoint_is_blocked_without_a_complete_profile(monkeypatch):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("afx_guard_entry", Path(__file__).resolve().parents[1] / "app.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    from app import security
    from app.services import company_profile
    from controller import domain_controller as c

    writes = []

    class DB:
        def one(self, sql, params=()):
            if "revoked_tokens" in sql or "custom_finance_models" in sql:
                return None
            return {"role": "data_architect", "id": 1}

        def execute(self, sql, params=()):
            writes.append(sql)
            return 1

    class Profiles:
        profile = None

        def __init__(self, db):
            pass

        def get(self, uid):
            return {"company_profile": Profiles.profile}

    app = entry.create_app()
    monkeypatch.setattr(security, "get_db", lambda: DB())
    monkeypatch.setattr(c, "get_db", lambda: DB())
    monkeypatch.setattr(company_profile, "CompanyProfileService", Profiles)
    with app.app_context():
        token, _ = security.issue_token(1)
    client, auth = app.test_client(), {"Authorization": f"Bearer {token}"}
    body = {"name": "WS1", "check_duplicate": True}

    r = client.post("/api/workspace/custom-models/save", headers=auth, json=body)
    assert r.status_code == 422
    assert "complete your Company Profile first" in str(r.get_json())
    assert "company_profile_incomplete" in str(r.get_json())
    r = client.post("/api/workspace/custom-models/save", headers=auth,
                    json={**body, "org_type": "consultant", "client_company_profile": {"company_name": "Client"}})
    assert r.status_code == 422
    assert writes == []  # nothing was written


def test_consultant_driver_over_100_is_accepted():
    big = full(financials={"drivers": {**{k: 7 for k in value_model.DRIVERS}, "wacc": 250, "invoices": 1e12}, "adoption_pct": 60})
    assert is_complete(ensure_workspace_profile("consultant", None, big))


def _value_service(ws_row, owner_profile):
    import json
    from app.services.analyst_dashboard_service import AnalystDashboardService

    class DB:
        def one(self, sql, params=()):
            if "custom_finance_models" in sql:
                return ws_row
            if "FROM users" in sql:
                return {"company_profile": json.dumps(owner_profile) if owner_profile else None}

    svc = AnalystDashboardService.__new__(AnalystDashboardService)
    svc.db = DB()
    svc.resolve_model = lambda uid, role, wf: ({"id": wf, "user_id": 7, "name": "WS"}, {})
    return svc


def test_business_value_uses_client_profile_for_consultant_and_owner_profile_for_member():
    client = clean_profile(full(company_name="Client Co"), strict=True)
    owner = clean_profile(full(company_name="Owner Co"), strict=True)
    consultant = _value_service({"name": "W", "user_id": 7, "org_type": "consultant",
                                 "client_company_profile": client}, owner).business_value(1, "data_analyst", 5)
    assert consultant["source"] == "client_company_profile" and consultant["profile"]["company_name"] == "Client Co"
    assert consultant["profile"]["financials"]["drivers"]["wacc"] == 7
    member = _value_service({"name": "W", "user_id": 7, "org_type": "member", "client_company_profile": None},
                            owner).business_value(1, "data_analyst", 5)
    assert member["source"] == "company_profile" and member["profile"]["company_name"] == "Owner Co"
    assert "description" not in member["profile"] and "website" not in member["profile"]
    empty = _value_service({"name": "W", "user_id": 7, "org_type": "member"}, None).business_value(1, "data_architect", 5)
    assert empty["profile"] is None


def test_workspace_company_profile_tells_own_from_client(monkeypatch):
    from flask import Flask, g
    from controller import kg0_controller as kc

    rows = {"Own WS": {"name": "Own WS", "org_type": "member", "client_company_profile": None},
            "Client WS": {"name": "Client WS", "org_type": "consultant", "client_company_profile": {"company_name": "Client Co"}}}

    class Repo:
        def __init__(self, db): pass
        def by_name(self, uid, name): return rows.get(name)

    monkeypatch.setattr(kc, "WorkspaceRepository", Repo)
    monkeypatch.setattr(kc, "get_db", lambda: None)
    app = Flask(__name__)

    def ask(q):
        with app.test_request_context("/api/workspace/company-profile" + q):
            g.user_id, g.user_role = 1, "data_architect"
            return kc.workspace_company_profile.__wrapped__.__wrapped__().get_json()

    assert ask("?model=Own WS")["mode"] == "own"
    c = ask("?model=Client WS")
    assert c["mode"] == "client" and c["company_profile"]["company_name"] == "Client Co"
    assert ask("?model=Nope")["mode"] is None and ask("")["mode"] is None

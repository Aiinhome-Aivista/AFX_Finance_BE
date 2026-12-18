import json

import pytest

from app.llm.base import LLMError
from app.services import ontology_compare, review_impact

BASE = {
    "nodes": [{"id": "bm", "name": "BudgetMethodology", "definition": "How budgets are built.", "attributes": ["cycle"]},
              {"id": "fc", "name": "ForecastModel", "definition": "Rolling forecast."},
              {"id": "pl", "name": "P&L Line", "definition": "Reported lines."}],
    "edges": [{"source": "bm", "target": "fc", "label": "feeds"}, {"source": "fc", "target": "pl", "label": "reports_to"}],
}
BUSINESS = {
    "nodes": [{"id": "bm", "name": "BudgetMethodology", "definition": "How budgets are built.",
               "attributes": ["cycle", "variance_owner"], "formulas": ["Budget = Driver x Rate"]}, *BASE["nodes"][1:]],
    "edges": BASE["edges"],
}
DATA = {"nodes": [*BASE["nodes"][:1], {"id": "fc", "name": "ForecastModel", "definition": "Rolling forecast.",
                                       "data_sources": [{"file": "gl.csv", "columns": ["amount"]}], "attributes": ["amount"]},
                  BASE["nodes"][2]], "edges": BASE["edges"]}
PROFILE = {"company_name": "Acme Foods", "company_nickname": "ACM",
           "financials": {"drivers": {"revenueM": 500, "financeFtes": 40}, "headline": {"total_annual_value": 345026}}}


def _item(name):
    found = ontology_compare.compare(BASE, BUSINESS, DATA)
    return next(i for i in found["items"] if i["name"] == name)


def _ctx(name, domain="F1 Planning, Budgeting & Forecasting"):
    return review_impact.build_context(_item(name), [BASE, BUSINESS, DATA], domain, PROFILE)


@pytest.fixture(autouse=True)
def _fresh_cache():
    review_impact._CACHE.clear()


class Good:
    calls = 0

    def complete_json(self, system, user, max_tokens=0):
        Good.calls += 1
        self.seen = (system, json.loads(user))
        return {k: f"A sufficiently long sentence for {k} section." for k in review_impact.SECTIONS}


class Broken:
    def complete_json(self, *a, **k):
        raise LLMError("down")


def test_context_carries_change_graph_domain_and_company():
    ctx = _ctx("BudgetMethodology")
    assert ctx["sub_domain"].startswith("F1")
    change = ctx["change"]
    assert change["changed_by"] == ["Business Input"]
    assert change["business_input_change"]["attributes_added"] == ["variance_owner"]
    assert [d["entity"] for d in ctx["graph"]["direct_connections"]] == ["ForecastModel"]
    assert ctx["graph"]["second_order_entities"] == ["P&L Line"]
    assert ctx["company"]["name"] == "Acme Foods" and ctx["company"]["financial_drivers"]["revenueM"] == 500


def test_data_input_origin_is_reported():
    assert _ctx("ForecastModel")["change"]["changed_by"] == ["Data Input"]


def test_llm_text_is_used_and_sees_the_whole_context():
    llm = Good()
    out = review_impact.generate(_ctx("BudgetMethodology"), llm)
    assert out["source"] == "ai" and set(review_impact.SECTIONS) <= set(out)
    system, user = llm.seen
    assert "KG Temp" not in json.dumps(user) and user["company"]["name"] == "Acme Foods"


def test_ai_results_are_cached_by_context():
    Good.calls = 0
    ctx = _ctx("BudgetMethodology", domain="cache probe")
    review_impact.generate(ctx, Good())
    review_impact.generate(ctx, Good())
    assert Good.calls == 1


@pytest.mark.parametrize("llm", [None, Broken()])
def test_fallback_is_composed_from_the_facts_of_each_change(llm):
    a = review_impact.generate(_ctx("BudgetMethodology"), llm)
    b = review_impact.generate(_ctx("ForecastModel"), llm)
    assert a["source"] == b["source"] == "composed"
    assert "variance_owner" in a["executive_summary"] and "Budget = Driver x Rate" in a["financial_impact"]
    assert "ForecastModel" in a["ripple_effect"] and "P&L Line" in a["ripple_effect"]
    assert "gl.csv" in b["executive_summary"] + b["governance_recommendation"]
    assert "Acme Foods" not in b["executive_summary"] or "ACM" in b["executive_summary"]
    assert a["executive_summary"] != b["executive_summary"]
    assert all(a[k] and b[k] for k in review_impact.SECTIONS)
    assert "KG Temp" not in json.dumps([a, b])


def test_incomplete_llm_output_falls_back():
    class Thin:
        def complete_json(self, *a, **k):
            return {"executive_summary": "ok"}

    assert review_impact.generate(_ctx("BudgetMethodology", domain="thin probe"), Thin())["source"] == "composed"


def test_relationship_impact_uses_the_link():
    found = ontology_compare.compare(BASE, {**BUSINESS, "edges": [*BASE["edges"], {"source": "bm", "target": "pl", "label": "funds"}]}, DATA)
    rel = dict(found["relationships"][0], source_key="bm")
    ctx = review_impact.build_context(rel, [BASE, BUSINESS, DATA], "F2 Reporting", PROFILE, kind="relationship")
    out = review_impact.generate(ctx, None)
    assert "funds" in out["executive_summary"] and "BudgetMethodology" in out["executive_summary"]
    assert ctx["change"]["changed_by"] == ["Business Input"]


def test_endpoint_returns_impact_for_an_entity_and_a_link(monkeypatch):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("afx_impact_entry", Path(__file__).resolve().parents[1] / "app.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    from app import security
    from app.services import ontology_state_service
    from controller import kg0_controller as c

    class DB:
        def one(self, sql, params=()):
            return None if "revoked_tokens" in sql else {"role": "data_architect"}

    class Repo:
        def __init__(self, db):
            pass

        def by_name(self, uid, name):
            return {"id": 5, "org_type": "member"}

    class Profiles:
        def __init__(self, db):
            pass

        def get(self, uid):
            return {"company_profile": PROFILE}

    class States:
        def __init__(self, db, cfg):
            pass

        def current(self, uid, ws, llm=None):
            return BUSINESS, DATA, False

        def base_of(self, ws):
            return BASE, "kg_0", None

    app = entry.create_app()
    app.extensions["llm"] = Good()
    monkeypatch.setattr(security, "get_db", lambda: DB())
    monkeypatch.setattr(c, "get_db", lambda: DB())
    monkeypatch.setattr(c, "WorkspaceRepository", Repo)
    monkeypatch.setattr(c, "CompanyProfileService", Profiles)
    monkeypatch.setattr(ontology_state_service, "OntologyStateService", States)
    with app.app_context():
        token, _ = security.issue_token(1)
    client, auth = app.test_client(), {"Authorization": f"Bearer {token}"}
    ok = client.post("/api/workspace/review-impact", headers=auth,
                     json={"model": "W", "item_id": "node:bm", "domain": "F1 Planning"})
    assert ok.status_code == 200 and ok.get_json()["impact"]["source"] == "ai"
    missing = client.post("/api/workspace/review-impact", headers=auth, json={"model": "W", "item_id": "node:nope"})
    assert missing.status_code == 404
    bad = client.post("/api/workspace/review-impact", headers=auth, json={"model": "W", "item_id": "x"})
    assert bad.status_code == 422

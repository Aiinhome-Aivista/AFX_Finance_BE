import pytest

from app.errors import ConflictError, ValidationError
from app.services import company_research as research
from app.services import kg0_service
from app.services.company_profile import CompanyProfileService, clean_profile

BASE = {"nodes": [{"id": "sku", "name": "Product SKU", "def": "Products."}, {"id": "org", "name": "Legal Org Node"}], "edges": []}


class LLM:
    def complete_json(self, system, user, max_tokens=0):
        return {"business_lines": [{"name": "Steel", "detail": "Makes steel."}, {"name": "Spaceships", "detail": "invented"}],
                "product_lines": [{"name": "Rebar", "detail": "Bars."}], "geographies": []}


def _offline(monkeypatch, found=True):
    monkeypatch.setattr(kg0_service, "_research", lambda n, p, l: None)  # no network: the official-site research has its own tests
    monkeypatch.setattr(research, "wikipedia", lambda n: {"title": n, "text": "Acme makes Steel and Rebar.", "qid": "Q1", "url": "https://w/acme"} if found else None)
    monkeypatch.setattr(research, "wikidata", lambda q: None)
    monkeypatch.setattr(research, "screener", lambda n, s=None: None)
    monkeypatch.setattr(research, "news", lambda n: [{"headline": "Acme grows", "date": "2026-01-01", "url": ""}] if found else [])


def test_enrich_streams_thoughts_and_drops_ungrounded_facts(monkeypatch):
    _offline(monkeypatch)
    events = list(kg0_service.enrich({"company_name": "Acme", "country": "India"}, BASE, LLM()))
    assert "I have got the details of your organization" in events[0]["text"]
    done = events[-1]
    names = [n["name"] for n in done["graph"]["nodes"]]
    assert "Steel" in names and "Rebar" in names and "Spaceships" not in names
    ids = {n["id"] for n in done["graph"]["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in done["graph"]["edges"])
    assert "turnover" in done["graph"]["gaps"]
    assert "Rebar" in done["graph"]["nodes"][0]["def"]
    assert "Company context" not in BASE["nodes"][0]["def"]  # the reference graph is not mutated
    assert kg0_service.closing_message(done["graph"], done["found"]).startswith("Now I have complete data")


def test_nothing_found_is_reported_honestly(monkeypatch):
    _offline(monkeypatch, found=False)
    done = list(kg0_service.enrich({"company_name": "Zzz", "country": "UK"}, BASE, None))[-1]
    assert done["found"] is False
    assert "couldn't find public information" in kg0_service.closing_message(done["graph"], False)


def test_company_name_matching():
    assert research.same_company("Tata Motors Ltd", "Tata Motors")
    assert not research.same_company("Tata Motors", "Tata Steel")


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://10.0.0.5/x", "http://169.254.169.254/", "file:///etc/passwd", "http://localhost:5008"])
def test_website_fetch_refuses_internal_addresses(url):
    assert research.is_public_url(url) is False


def test_profile_validation_and_one_time_save():
    with pytest.raises(ValidationError):
        clean_profile({"company_name": "A"})
    assert clean_profile({"company_name": " Acme ", "country": "India", "website": "acme.com", "x": "y"}) == {
        "company_name": "Acme", "country": "India", "website": "https://acme.com"}
    assert clean_profile({"company_name": "Acme", "company_nickname": "ACM"}) == {
        "company_name": "Acme", "company_nickname": "ACM"}  # country and the other basics are optional

    from app.services import value_model
    full = {"company_name": "Acme", "company_nickname": "ACM",
            "financials": {"drivers": {k: 5 for k in value_model.DRIVERS}, "adoption_pct": 60}}
    stored = clean_profile(full, strict=True)

    class DB:
        def execute(self, sql, params=()):
            return 0

        def one(self, sql, params=()):
            import json
            return {"company_profile": json.dumps(stored), "is_profile_locked": 1}  # complete and locked

    with pytest.raises(ConflictError):
        CompanyProfileService(DB()).save(1, full)


def test_generate_endpoint_streams_ndjson_and_saves(monkeypatch):
    import importlib.util
    import json
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("afx_kg0_entry", Path(__file__).resolve().parents[1] / "app.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    from app import security
    from controller import kg0_controller as c

    class DB:
        def one(self, sql, params=()):
            return None if "revoked_tokens" in sql else {"role": "data_architect"}

    saved = {}

    class Repo:
        def __init__(self, db):
            pass

        def by_name(self, uid, name):
            return {"id": 5, "org_type": "member", "kg_0": None}

        def update_details(self, uid, ws_id, **fields):
            saved.update(fields, ids=(uid, ws_id))

    class Session:
        def close(self):
            pass

    class Profiles:
        def __init__(self, db):
            pass

        def get(self, uid):
            return {"company_profile": {"company_name": "Acme", "country": "UK"}}

    class Reference:
        def __init__(self, db):
            pass

        def overview_graph(self):
            return BASE

    _offline(monkeypatch)
    app = entry.create_app()
    app.extensions["llm"] = None
    monkeypatch.setattr(security, "get_db", lambda: DB())
    monkeypatch.setattr(c, "get_db", lambda: DB())
    monkeypatch.setattr(c, "open_session", lambda cfg: Session())
    monkeypatch.setattr(c, "WorkspaceRepository", Repo)
    monkeypatch.setattr(c, "CompanyProfileService", Profiles)
    monkeypatch.setattr(c, "ReferenceService", Reference)
    monkeypatch.setattr(c, "audit", lambda *a, **k: None)
    with app.app_context():
        token, _ = security.issue_token(1)
    res = app.test_client().post("/api/workspace/kg0/generate", json={"model": "W"},
                                 headers={"Authorization": f"Bearer {token}"})
    events = [json.loads(line) for line in res.get_data(as_text=True).splitlines()]
    assert res.status_code == 200 and res.mimetype == "application/x-ndjson"
    assert events[-1]["type"] == "done" and events[-1]["saved"] is True
    assert saved["ids"] == (1, 5) and saved["kg_0"]["company"] == "Acme"

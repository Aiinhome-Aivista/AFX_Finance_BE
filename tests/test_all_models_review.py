from app.services import all_models_review as amr

KG0 = {"company": "Acme", "nodes": [
    {"id": "sku", "name": "Product SKU"},
    {"id": "client:company", "name": "Acme", "kind": "client", "group_name": "Business & Product Lines"},
    {"id": "client:segment:0", "name": "Retail", "kind": "client", "group_name": "Business Segments"},
    {"id": "client:risk:0", "name": "FX", "kind": "client", "group_name": "Company Risks"}],
    "edges": [{"source": "client:company", "target": "client:segment:0", "label": "operates_segment"},
              {"source": "client:segment:0", "target": "sku", "label": "maps_to"}, {"source": "sku", "target": "sku2", "label": "x"}]}


def test_company_nodes_and_links_are_the_additions_over_the_reference_graph():
    nodes, edges = amr.company_delta(KG0, [{"id": "sku"}], [])
    assert [n["id"] for n in nodes] == ["client:company", "client:segment:0", "client:risk:0"]
    assert [(e["source"], e["target"]) for e in edges] == [("client:company", "client:segment:0"), ("client:segment:0", "sku")]
    s = amr.company_summary(KG0, [{"id": "sku"}], [])
    assert s["nodes_added"] == 3 and s["edges_added"] == 2 and s["groups"]["Business Segments"] == 1
    assert amr.company_summary(None)["nodes_added"] == 0


def _j(code, **kw):
    base = {"domain_code": code, "workflow_id": 1, "user_messages_count": 0, "files_count": 0, "proposals_count": 0, "is_finalized": False,
            "uploaded_files_list": [], "qa_list": [], "updated_at": "2026-01-01"}
    return {**base, **kw}


def test_all_models_journey_is_one_entry_that_sums_every_sub_domain_and_is_never_empty():
    only_template = amr.journey_entry([], None, "WS", "planning-budgeting-forecasting", "WS")
    assert only_template["domain_name"] == amr.ALL_NAME and only_template["checkpoint_key"] == "template"
    researched = amr.journey_entry([], KG0, "WS", "p", "WS")
    assert researched["checkpoint_key"] == "company_research" and researched["company_nodes_count"] == 3 and researched["company_links_count"] == 2
    work = amr.journey_entry([_j("F1", user_messages_count=3, qa_list=[{"q": 1}]), _j("F2", files_count=2, uploaded_files_list=[{"id": 9}])], KG0, "WS", "p", "WS")
    assert work["checkpoint_key"] == "data_input" and work["user_messages_count"] == 3 and work["files_count"] == 2
    assert work["domains_worked"] == ["F1", "F2"] and len(work["qa_list"]) == 1 and "scope=all" in work["resume_url"]
    done = amr.journey_entry([_j("F1", is_finalized=True), _j("F2", is_finalized=True)], KG0, "WS", "p", "WS")
    assert done["checkpoint_key"] == "finalized"


def test_company_research_alone_makes_the_business_input_ontology_available():
    from types import SimpleNamespace
    from app.services.ontology_state_service import OntologyStateService
    saved = {}
    svc = OntologyStateService.__new__(OntologyStateService)
    svc.workspaces = SimpleNamespace(update_details=lambda uid, wid, **kw: saved.update(kw))
    svc._business_versions = lambda uid, ws: iter(())
    ws = {"id": 1, "kg_0": {**KG0, "generated_at": "t"}}
    state = svc.rebuild_business(1, ws)
    assert state and state["company_research"] is True and saved["kg_temp_1"] is state
    assert {n["id"] for n in state["nodes"]} >= {"client:segment:0", "client:risk:0"}
    # nothing researched and nothing answered -> still no Business Input
    ws2 = {"id": 2, "kg_0": {"nodes": [{"id": "sku", "name": "Product SKU"}], "edges": []}}
    svc.base_of = lambda w: (w["kg_0"], "kg_0", None)
    assert svc.rebuild_business(1, ws2) is None

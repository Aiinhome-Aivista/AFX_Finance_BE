from app.services import ontology_state_service as states
from app.services.graph_ops import GraphState

KG0 = {"generated_at": "t0", "edges": [{"source": "budget", "target": "coa", "label": "uses"}],
       "nodes": [{"id": "budget", "key": "budget", "name": "Budget", "definition": "Plan.", "attributes": ["amount"]},
                 {"id": "coa", "key": "coa", "name": "Chart of Accounts", "attributes": ["account_code"]},
                 {"id": "old", "key": "old", "name": "Old Thing", "attributes": []}]}


def state(nodes, edges=()):
    return GraphState.from_lists(nodes, [{"source": s, "target": t, "label": x} for s, t, x in edges])


def node(key, name, **extra):
    return {"key": key, "name": name, "definition": "Plan." if key == "budget" else None, "attributes": [], **extra}


def test_business_delta_is_applied_to_a_copy_of_kg0():
    baseline = state([node("budget", "Budget"), node("old", "Old Thing")])
    version = state([node("budget", "Annual Budget"), node("old", "Old Thing"), node("grant", "Grant"),
                     node("t", "Sensor", origin="telemetry")], [("grant", "budget", "funds")])
    graph = states.Graph(KG0)
    counts = states.apply_business_delta(graph, baseline, version, "planning")
    out = graph.dump()
    by_key = {n["key"]: n for n in out["nodes"]}
    assert counts == {"added": 1, "changed": 1, "removed": 0}
    assert by_key["budget"]["name"] == "Annual Budget" and by_key["budget"]["change_state"] == "changed"
    assert by_key["grant"]["change_state"] == "added" and "t" not in by_key
    assert any(e["label"] == "funds" for e in out["edges"])
    assert KG0["nodes"][0]["name"] == "Budget"  # KG 0 untouched


def test_removal_applies_but_a_wholesale_regeneration_is_only_additive():
    baseline = state([node("budget", "Budget"), node("old", "Old Thing")])
    graph = states.Graph(KG0)
    assert states.apply_business_delta(graph, baseline, state([node("budget", "Budget")]), "p")["removed"] == 1
    graph = states.Graph(KG0)
    assert states.apply_business_delta(graph, baseline, state([node("x", "X")]), "p")["removed"] == 0
    assert "old" in graph.nodes


class LLM:
    def complete_json(self, system, user, max_tokens=0):
        return {"entities": [{"name": "Cost Centre", "detail": "Unit.", "related_to": "Budget"},
                             {"name": "Unicorn", "detail": "made up", "related_to": ""},
                             {"name": "4000", "detail": "a cell value", "related_to": ""}]}


def test_data_file_is_mapped_onto_kg0_and_ungrounded_entities_are_dropped():
    parsed = {"metadata": {"kind": "table"}, "terms": ["account_code", "amount", "Cost Centre"], "text": None,
              "preview": {"rows": [["4000", "10", "Sales"]]}}
    extraction = states.extract_file(parsed, "gl_data.csv", LLM())
    graph = states.Graph(KG0)
    states.apply_file(graph, "7", extraction)
    out = graph.dump()
    names = [n["name"] for n in out["nodes"]]
    assert "gl data" in names and "Cost Centre" in names and "Unicorn" not in names and "4000" not in names
    targets = {e["target"] for e in out["edges"] if e["label"] == "provides_data_for"}
    assert {"coa", "budget"} <= targets
    assert graph.nodes["coa"]["data_sources"][0]["columns"] == ["account_code"]


def test_two_files_naming_the_same_entity_share_one_node_and_columns_are_not_entities():
    extraction = {"name": "a.csv", "entities": [{"label": "a", "columns": ["owner_id"]}], "text": "",
                  "found": [{"name": "Grant Fund", "detail": "", "related_to": ""},
                            {"name": "owner_id", "detail": "", "related_to": ""}]}
    graph = states.Graph(KG0)
    states.apply_file(graph, "1", extraction)
    states.apply_file(graph, "2", {**extraction, "name": "b.csv"})
    names = [n["name"] for n in graph.dump()["nodes"]]
    assert names.count("Grant Fund") == 1 and "owner_id" not in names


def test_data_state_is_stale_when_files_or_kg0_change():
    service = states.OntologyStateService.__new__(states.OntologyStateService)
    ws = {"kg_0": KG0, "kg_temp_2": {"files": [{"id": 1}], "base_source": "kg_0", "base_generated_at": "t0"}}
    assert not service.data_is_stale(ws, [{"id": 1}])
    assert service.data_is_stale(ws, [{"id": 1}, {"id": 2}])
    assert service.data_is_stale({**ws, "kg_0": {**KG0, "generated_at": "t1"}}, [{"id": 1}])

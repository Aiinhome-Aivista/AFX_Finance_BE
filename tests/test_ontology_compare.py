from app.services.ontology_compare import compare


def node(key, name, **extra):
    return {"key": key, "name": name, "definition": "", "attributes": [], **extra}


BASE = {"nodes": [node("budget", "Budget", attributes=["amount"]), node("coa", "Accounts"), node("same", "Same")],
        "edges": [{"source": "budget", "target": "coa", "label": "uses"}]}


def test_each_side_is_read_as_changes_to_the_common_base():
    business = {"nodes": [node("budget", "Budget", attributes=["amount", "owner"]), node("coa", "Accounts"),
                          node("same", "Same"), node("b1", "Cost Centre")], "edges": BASE["edges"]}
    data = {"nodes": [node("budget", "Budget", attributes=["amount"], data_sources=[{"file": "gl.csv", "columns": ["amount"]}]),
                      node("coa", "Accounts"), node("same", "Same"), node("data:1:e0", "cost centre", definition="Seen in the file.")],
            "edges": BASE["edges"] + [{"source": "data:1:e0", "target": "coa", "label": "feeds"}]}
    out = compare(BASE, business, data)
    items = {i["name"]: i for i in out["items"]}
    assert set(items) == {"Budget", "Cost Centre"}  # same new entity merged, untouched ones omitted
    assert items["Budget"]["conflict"]
    assert items["Cost Centre"]["key"] == "b1" and items["Cost Centre"]["conflict"]
    assert items["Budget"]["kg_temp_1"]["attributes_added"] == ["owner"]
    assert items["Budget"]["kg_temp_2"]["data_sources"][0]["file"] == "gl.csv"
    assert [(r["source_name"], r["target_name"], r["kg_temp_1"], r["kg_temp_2"]) for r in out["relationships"]] == [
        ("Cost Centre", "Accounts", None, "added")]


def test_a_missing_input_reports_no_changes_instead_of_removals():
    business = {"nodes": [node("budget", "Budget", attributes=["amount"]), node("coa", "Accounts")], "edges": []}
    out = compare(BASE, business, None)
    assert [(i["name"], i["kg_temp_1"]["status"], i["kg_temp_2"]["status"]) for i in out["items"]] == [
        ("Same", "removed", "unchanged")]
    assert out["relationships"][0]["kg_temp_1"] == "removed" and out["relationships"][0]["kg_temp_2"] is None
    assert compare(BASE, None, None) == {"items": [], "relationships": []}


def test_raw_field_codes_are_not_review_cards_and_data_side_is_explained():
    from app.services import ontology_compare as oc
    base = {"nodes": [{"key": "ar", "name": "Receivables", "definition": "Money customers owe"}], "edges": []}
    data = {"nodes": [dict(base["nodes"][0], data_sources=[{"file": "bsid.csv", "table": "Open Items", "columns": ["DMBTR"],
                                                            "samples": {"DMBTR": ["1200.50", "88"]}}]),
                      {"key": "data:1:0", "name": "BANKN"}, {"key": "data:1:1", "name": "BELNR"},
                      {"key": "data:1:2", "name": "Open Items"}],
            "edges": [{"source": "data:1:1", "target": "ar", "label": "provides_data_for"}],
            "extracted": {"1": {"entities": [{"label": "Open Items", "columns": ["BANKN", "BELNR", "DMBTR"]}]}}}
    out = oc.compare(base, None, data)
    names = [i["name"] for i in out["items"]]
    assert "BANKN" not in names and "BELNR" not in names and "Open Items" in names and "Receivables" in names
    assert out["relationships"] == []
    ar = next(i for i in out["items"] if i["name"] == "Receivables")
    text = ar["kg_temp_2"]["data_explanation"]
    assert "Open Items" in text and "DMBTR" in text and "1200.50" in text and "bsid.csv" in text

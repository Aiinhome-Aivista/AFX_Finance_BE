import datetime as dt

import pandas as pd

from app.services import analyst_kpis as ak
from app.services import vector_store as vs

TODAY = dt.date(2026, 6, 30)


def _items():
    return pd.DataFrame({
        "BLART": ["RV", "RV", "RV", "SD", "DZ"],
        "DMBTR": [1000.0, 3000.0, 6000.0, 20000.0, 500.0],
        "BUDAT": pd.to_datetime(["2026-06-20", "2026-05-01", "2026-01-01", "2026-06-01", "2026-06-01"]),
        "BLDAT": pd.to_datetime(["2026-07-20", "2026-05-31", "2026-02-15", "2026-06-10", "2026-06-02"]),
        "KUNNR": ["A", "B", "A", "C", "C"],
    })


def _dealers():
    return pd.DataFrame({
        "KUNNR": ["D1", "D2", "D3", "D4"], "REGIO": ["MH", "MH", "KA", "TN"],
        "GST State": ["27", "27", "29", "33"], "P_ZONE": ["West", "West", "South", "South"],
        "J_1IPANNO": ["P1", "P2", "P3", "P4"],
    })


def _by_key(kpis):
    return {k["key"]: k for k in kpis}


def test_receivable_kpis_from_real_rows():
    k = _by_key(ak.receivable_kpis({"items": _items()}, TODAY))
    assert k["oar"]["value"] == 10000.0 and k["oar"]["status"] == "available"
    assert k["dso"]["value"] == round((30 + 30 + 45) / 3, 1)
    assert k["art"]["value"] == 2.0
    aged = {d["label"]: d["amount"] for d in k["aged_receivables"]["detail"]}
    assert aged["0-30 days"] == 1000.0 and aged["Over 180 days"] == 0.0 and aged["91-180 days"] == 6000.0
    assert k["credit_concentration"]["value"] == 70.0  # customer A holds 7000 of 10000
    assert k["payment_terms"]["detail"]


def test_missing_fields_reported_not_guessed():
    df = _items().drop(columns=["BLDAT", "KUNNR"])
    k = _by_key(ak.receivable_kpis({"items": df}, TODAY))
    assert k["dso"]["status"] == "needs_data" and k["dso"]["value"] is None and k["dso"]["missing"]
    assert k["credit_concentration"]["status"] == "needs_data"
    assert k["oar"]["status"] == "available"
    df = _items()[_items()["BLART"] != "SD"]
    assert _by_key(ak.receivable_kpis({"items": df}, TODAY))["art"]["status"] == "needs_data"


def test_dealer_kpis():
    kpis, master = ak.dealer_kpis({"dealers": _dealers()})
    k = _by_key(kpis)
    assert master == ("dealers", "KUNNR")
    assert k["dealer_count"]["value"] == 4
    assert k["dealer_regions"]["value"] == 3 and k["zones"]["value"] == 2 and k["gst_states"]["value"] == 3
    assert "unique of 4" in k["unique_ids"]["display"]


def test_compute_orders_all_twelve_and_handles_no_dealer_table():
    tables = {"items": ({}, _items())}
    kpis, master = ak.compute(tables, TODAY)
    assert [k["key"] for k in kpis] == list(ak.KPI_KEYS) and master is None
    assert _by_key(kpis)["dealer_count"]["status"] == "needs_data"


def test_sap_negative_and_comma_amounts():
    out = ak._numbers(pd.Series(["1,000.50", "250-", "(40)", "x"]))
    assert list(out.dropna()) == [1000.5, -250.0, -40.0]


def test_vector_index_retrieval_and_persistence(tmp_path):
    tables = {"dealers": ({"roles": {}}, _dealers()), "items": ({"roles": {"DMBTR": "measure"}}, _items())}
    kpis, _ = ak.compute(tables, TODAY)
    idx = vs.VectorIndex.build(vs.chunks_from_tables(tables, kpis))
    hit = idx.search("dealers in KA", k=3)
    assert hit and any("KA" in h["text"] for h in hit)
    idx.save(tmp_path / "x")
    again = vs.VectorIndex.load(tmp_path / "x")
    assert [h["text"] for h in again.search("dealers in KA", k=3)] == [h["text"] for h in hit]
    assert idx.search("zzzz qqqq unrelated", k=3) == []


def test_similarity_kpi():
    import numpy as np
    kpi = {"missing": ["x"]}
    ak.similarity_kpi(kpi, np.array([[1, 0], [0, 1], [1, 0]], dtype="float32"))
    assert kpi["status"] == "available" and kpi["missing"] == [] and kpi["detail"][1]["value"] == 1.0

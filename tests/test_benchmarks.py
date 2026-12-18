import json
from types import SimpleNamespace

import pytest

from app.llm.base import LLMError
from app.services import benchmark_service as bs
from app.services import value_model

LINES = value_model.value_lines()
KG0 = {"nodes": [{"name": "Invoice Matching Rule", "group_name": "Payables"}, {"name": "Month-End Close Calendar", "group_name": "Close"}]}
DATA = {"nodes": [{"name": "Bank Reconciliation Item", "group_name": "Close"}]}
PROFILE = {"company_name": "Acme", "financials": {"drivers": {k: 5 for k in value_model.DRIVERS}, "adoption_pct": 60}}


class FakeDB:
    def __init__(self, org="member"):
        self.org = org

    def one(self, sql, params=()):
        if "custom_finance_models" in sql:
            return {"name": "WS", "user_id": 7, "org_type": self.org, "client_company_profile": json.dumps({**PROFILE, "company_name": "Client Co"}),
                    "kg_0": json.dumps(KG0), "kg_temp_1": None, "kg_temp_2": json.dumps(DATA), "nodes_json": None}
        return {"company_profile": json.dumps(PROFILE)}


class Llm:
    def __init__(self, out):
        self.out, self.calls, self.user = out, 0, None

    def complete_json(self, system, user, max_tokens=0):
        self.calls += 1
        self.user = user
        if isinstance(self.out, Exception):
            raise self.out
        return self.out


def svc(tmp_path, llm, org="member"):
    s = bs.BenchmarkService(FakeDB(org), SimpleNamespace(UPLOAD_DIR=str(tmp_path)), llm)
    s.access = SimpleNamespace(resolve_model=lambda uid, role, wf: ({"id": 5, "user_id": 7}, {}))
    return s


def good():
    return {"benchmarks": [{"key": l["param"], "benchmark": l["label"], "value": "99%", "source": "Touchless AP: 3-way match across PO, receipt and invoice. This is drawn from the 'Invoice Matching Rule' entity in KG Temp 1."}
                           for l in LINES] + [
        {"key": None, "benchmark": "Close calendar adherence", "value": "target 100%", "source": "Month-End Close Calendar is in the baseline."},
        {"key": None, "benchmark": "Invented thing", "value": "5x", "source": "A famous study says so."}],
        "basis_note": "Figures combine drivers, benchmarks and adoption."}


def test_context_contains_profile_graphs_and_parameters_for_the_right_org(tmp_path):
    ctx = bs.build_context({"name": "WS", "org_type": "consultant", "client_company_profile": {**PROFILE, "company_name": "Client Co"},
                            "kg_0": KG0, "kg_temp_2": DATA}, PROFILE, LINES)
    assert ctx["company"]["name"] == "Client Co" and ctx["company"]["financial_drivers"]["wacc"] == 5
    assert "Invoice Matching Rule (Payables)" in ctx["entities"]["researched_baseline_kg0"]
    assert ctx["entities"]["data_input"] == ["Bank Reconciliation Item (Close)"]
    assert [p["key"] for p in ctx["parameters"]] == [l["param"] for l in LINES]


def test_llm_rows_are_used_but_values_are_forced_and_ungrounded_extras_dropped(tmp_path):
    llm = Llm(good())
    out = svc(tmp_path, llm).get(1, "data_analyst", 5)
    assert out["source"] == "ai" and llm.calls == 1
    assert [r["value"] for r in out["benchmarks"][:5]] == [f"{bs._pct(l['value'])} {l['unit']}" for l in LINES]  # not the model's "99%"
    names = [r["benchmark"] for r in out["benchmarks"]]
    assert "Close calendar adherence" in names and "Invented thing" not in names
    blob = json.dumps(out)
    assert "KG Temp" not in blob and not bs.JARGON.search(" ".join(r["source"] for r in out["benchmarks"]))
    assert out["benchmarks"][0]["source"] == "Touchless AP: 3-way match across PO, receipt and invoice"
    assert "Client Co" not in llm.user and "Acme" in llm.user  # member workspace -> the owner's profile


def test_result_is_cached_per_context_and_composed_results_are_not(tmp_path):
    llm = Llm(good())
    s = svc(tmp_path, llm)
    s.get(1, "data_analyst", 5)
    again = s.get(2, "data_architect", 5)
    assert again["cached"] is True and llm.calls == 1
    down = Llm(LLMError("timeout"))
    s2 = svc(tmp_path / "other", down)
    first = s2.get(1, "data_analyst", 5)
    s2.get(1, "data_analyst", 5)
    assert first["source"] == "composed" and down.calls == 2  # retried: a fallback is never persisted


@pytest.mark.parametrize("bad", [{"benchmarks": "x"}, {"benchmarks": [{"key": "apBots", "benchmark": "a", "value": "b", "source": "c"}]}, None])
def test_unusable_llm_output_falls_back_to_composed_rows(tmp_path, bad):
    out = svc(tmp_path, Llm(bad)).get(1, "data_analyst", 5)
    assert out["source"] == "composed" and len(out["benchmarks"]) == len(LINES)
    assert all(r["source"] for r in out["benchmarks"])


def test_composed_rows_come_from_value_lines_and_graph_entities(tmp_path):
    out = svc(tmp_path, None).get(1, "data_analyst", 5)
    recon = next(r for r in out["benchmarks"] if r["key"] == "reconAuto")
    assert recon["value"] == "70% share of task hours" and "Bank Reconciliation Item" in recon["source"]
    assert "Acme" in out["basis_note"]


def test_clean_source_is_a_single_business_phrase():
    assert bs.clean_source("**Finance-ops study**: 3x cycle time, >50% cost reduction. The ontology node says so.") == \
        "Finance-ops study: 3x cycle time, >50% cost reduction"
    assert bs.clean_source("Is drawn from the 'Invoice' entity.") == ""
    assert len(bs.clean_source("word " * 80)) <= 131

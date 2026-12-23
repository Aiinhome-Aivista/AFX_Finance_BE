from types import SimpleNamespace

from app.services import company_intel as ci
from app.services import kg0_service

REPORT_PAGES = ["Acme Limited\nAnnual Report 2025-26", "Contents\nBusiness Overview ........ 4\nManagement Discussion and Analysis ........ 8\nRisks and Concerns ........ 10\nFinancial Statements ........ 12\n", "", "",
                "Business Overview\nOur Business Segments: Retail, Wholesale. Brands: Alpha and Beta. Plants in Pune and Leeds.",
                "x", "x", "x",
                "Management Discussion and Analysis\nRaw material costs and freight drive our margins.",
                "x", "Risks and Concerns\nForeign exchange volatility and cyber threats are our principal risks.", "x",
                "Financial Statements\nRevenue from operations 500 crore", "x"]


def test_toc_sections_are_read_and_used_to_boost_the_right_pages():
    toc = ci.toc_sections(REPORT_PAGES)
    assert [t for t, _, _ in toc][:2] == ["Business Overview", "Management Discussion and Analysis"]
    ops = ci.select_pages(REPORT_PAGES, "ops", toc)
    risk = ci.select_pages(REPORT_PAGES, "risk", toc)
    assert 4 in ops and 10 in risk and 12 not in ops
    assert 12 in ci.select_pages(REPORT_PAGES, "fin", toc)


def test_entities_must_be_written_in_the_source_and_junk_is_dropped():
    src = "Segments: Retail and Wholesale. Plants in Pune."
    got = ci._grounded_list([{"name": "Retail", "detail": "d"}, {"name": "Wholesale"}, {"name": "retail"}, {"name": "Spaceships"}, {"name": "Not Applicable"}, "Pune", {"name": "x"}, {"name": "9 in India"}], src + " 9 in India")
    assert [g["name"] for g in got] == ["Retail", "Wholesale", "Pune"]


def test_topic_pages_are_recognised_for_any_company():
    assert ci.topic_of("/about/overview", "About us")[0] == "about"
    assert ci.topic_of("/our-business/segments", "Our Businesses")[0] == "segments"
    assert ci.topic_of("/global-presence", "Locations")[0] == "presence"
    assert ci.topic_of("/leadership/board", "Board of Directors")[0] == "leadership"


class LLM:
    def __init__(self): self.calls = []
    def complete_json(self, system, user, max_tokens=0, temperature=None):
        self.calls.append(system[:20])
        if "business_segments" in system and "cost_drivers" in system:
            return {"business_segments": [{"name": "Retail", "detail": "Stores."}, {"name": "Made Up"}], "offerings": [{"name": "Alpha"}],
                    "locations": [{"name": "Pune", "kind": "plant"}, {"name": "Leeds", "kind": "region"}], "customers_channels": [], "leadership": [],
                    "cost_drivers": [{"name": "Raw material"}], "risks": [{"name": "Foreign exchange volatility", "category": "financial"}], "strategy": []}
        if "business_segments" in system:
            return {"business_segments": [{"name": "Retail", "detail": "Stores."}, {"name": "Made Up"}], "offerings": [{"name": "Alpha"}],
                    "locations": [{"name": "Pune", "kind": "plant"}, {"name": "Leeds", "kind": "region"}], "customers_channels": [], "leadership": []}
        if "cost_drivers" in system:
            return {"cost_drivers": [{"name": "Raw material"}], "risks": [{"name": "Foreign exchange volatility", "category": "financial"}], "strategy": []}
        return {"years": []}


def _fake_site(monkeypatch):
    page = lambda url, text: SimpleNamespace(content=text.encode(), final_url=url)
    pages = {"https://www.acme.com/": '<a href="/about">About</a><a href="/our-business">Our Businesses</a><a href="/investor">Investor</a><p>home</p>',
             "https://www.acme.com/about": "<p>We run Retail and Wholesale; brands Alpha and Beta; plants in Pune and Leeds.</p>",
             "https://www.acme.com/our-business": "<p>Raw material and freight are key costs; Foreign exchange volatility is a risk.</p>",
             "https://www.acme.com/investor": '<a href="https://cdn.x.com/ar.pdf">Annual Report 2025</a><p>Investors</p>'}
    fetch = lambda url: page(url, pages[url]) if url in pages else (page(url, "") if url.endswith(".pdf") else None)
    monkeypatch.setattr(ci, "pdf_pages", lambda res, url, budget_s=0: REPORT_PAGES)
    monkeypatch.setattr(ci.cr, "is_public_url", lambda u: True)
    return fetch


def test_research_runs_three_batches_in_parallel_and_returns_grounded_entities(monkeypatch):
    fetch = _fake_site(monkeypatch)
    llm = LLM()
    out = ci.research("Acme", llm, website="https://www.acme.com/", fetch=fetch, allowed=lambda u: True, cache=False)
    assert len(llm.calls) == 2  # one combined call per report chunk (small report: one) plus the financial call
    assert [e["name"] for e in out["business_segments"]] == ["Retail"]                       # "Made Up" is not in the text
    assert {e["name"] for e in out["locations"]} == {"Pune", "Leeds"} and out["offerings"][0]["name"] == "Alpha"
    assert out["risks"][0]["category"] == "financial" and out["cost_drivers"][0]["name"] == "Raw material"
    assert out["report"] == "https://cdn.x.com/ar.pdf" and "https://www.acme.com/about" in out["sources"]
    assert "Business segments: Retail" in ci.context_text(out)


def test_research_returns_none_without_an_official_site(monkeypatch):
    assert ci.research("Nowhere Inc", LLM(), site_of=lambda n: None, cache=False) is None


BASE = {"domains": [{"code": f"F{i}", "name": f"F{i} Cluster"} for i in range(1, 9)],
        "nodes": [{"id": f"n{c}", "name": nm, "group_key": c, "kind": "domain"} for c, nm in
                  (("f1", "PlanningVersion"), ("f1", "RollingForecast"), ("f2", "ManagementReportingPack"), ("f3", "StandardCosting"),
                   ("f4", "TreasuryFunction"), ("f5", "StatutoryReporting"), ("f7", "RiskControlFramework"))], "edges": []}


def test_research_becomes_nodes_linked_to_the_right_finance_clusters_and_scales_with_the_data():
    intel = {"business_segments": [{"name": "Retail"}, {"name": "Wholesale"}], "offerings": [{"name": "Alpha"}],
             "customers_channels": [{"name": "Dealers"}], "locations": [{"name": "Pune", "kind": "plant"}], "cost_drivers": [{"name": "Raw material"}],
             "risks": [{"name": "FX volatility", "category": "financial"}]}
    plan = kg0_service.research_nodes(intel, BASE["nodes"], {"f1": "F1 Cluster", "f2": "F2 Cluster"}, set())
    by_group = {items[0]["group_key"]: (items, anchors) for items, _, anchors, _ in plan}
    link = lambda g: {a["group_key"] for a in by_group[g][1]}
    assert link("client-segment") == {"f1", "f2"} and link("client-offering") == {"f2", "f3"} and link("client-channel") == {"f2", "f3"}
    assert link("client-location") == {"f5", "f4"} and link("client-costdriver") == {"f3"} and link("client-risk") == {"f7"}
    assert len(by_group["client-segment"][0]) == 2 and by_group["client-location"][0][0]["attributes"][0] == "Kind: plant"
    # nothing found -> nothing added; names already in the graph are not duplicated
    assert kg0_service.research_nodes({}, BASE["nodes"], {}, set()) == []
    assert kg0_service.research_nodes({"business_segments": [{"name": "Retail"}]}, BASE["nodes"], {}, {"retail"}) == []


def test_enrich_adds_the_researched_nodes_to_the_graph_with_edges_to_the_clusters(monkeypatch):
    from app.services import company_research as research
    for fn, val in (("wikipedia", lambda n: None), ("wikidata", lambda q: None), ("screener", lambda n, s=None: None), ("news", lambda n: [])):
        monkeypatch.setattr(research, fn, val)
    intel = {"business_segments": [{"name": "Retail"}], "risks": [{"name": "FX volatility"}], "sources": ["https://www.acme.com/about"]}
    monkeypatch.setattr(kg0_service, "_research", lambda n, p, l: intel)
    done = list(kg0_service.enrich({"company_name": "Acme", "country": "UK"}, BASE, None))[-1]
    g = done["graph"]
    ids = {n["id"]: n for n in g["nodes"]}
    seg = next(n for n in g["nodes"] if n["name"] == "Retail")
    targets = {ids[e["target"]]["group_key"] for e in g["edges"] if e["source"] == seg["id"]}
    assert {"f1", "f2"} <= targets and g["research"] == intel and "https://www.acme.com/about" in g["sources"]
    assert all(e["source"] in ids and e["target"] in ids for e in g["edges"]) and done["found"] is True


def test_chat_context_carries_the_company_research_into_the_prompt(monkeypatch):
    import json as _j
    from flask import Flask, g
    from app.services.chat_service import ChatService
    svc = ChatService.__new__(ChatService)
    svc.db = SimpleNamespace(one=lambda sql, args=(): {"kg_0": _j.dumps({"company": "Acme", "research": {"business_segments": [{"name": "Retail"}], "risks": [{"name": "FX volatility"}]}})})
    monkeypatch.setattr(ChatService, "_full_graph_ctx_base", lambda self, st, d=None: {"entity_count": 1, "relationship_count": 0, "entities_text": "- Node A", "relationships_text": ""})
    app = Flask(__name__)
    with app.app_context():
        g._active_wf = {"id": 7}
        ctx = svc._full_graph_ctx(None, {"name": "F1"})
        assert "COMPANY-SPECIFIC CONTEXT for Acme" in ctx["entities_text"] and "Business segments: Retail" in ctx["entities_text"] and ctx["entities_text"].endswith("- Node A")
    with app.app_context():
        assert svc._full_graph_ctx(None, {"name": "F1"})["entities_text"] == "- Node A"      # no active workspace -> unchanged

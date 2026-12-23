"""'All Models' (Template step -> Next): the Business Input chat works on the whole Finance Knowledge Graph."""
from types import SimpleNamespace

from flask import Flask

from app.services.chat_service import ChatService
from controller import _helpers as h

F1 = {"id": 1, "slug": "planning-budgeting-forecasting", "name": "Planning, Budgeting and Forecasting"}


def ctx(path="/api/domains/x/conversation", headers=None):
    return Flask(__name__).test_request_context(path, headers=headers or {})


def test_scope_applies_only_when_all_models_is_requested():
    with ctx(headers={"X-Finance-Scope": "all"}):
        d = h.scoped_domain(F1)
        assert d["name"] == h.ALL_MODELS_NAME and d["all_models"] and d["slug"] == F1["slug"] and d["id"] == 1
    with ctx("/api/domains/x/conversation?scope=all"):
        assert h.scoped_domain(F1)["all_models"]
    with ctx():  # a single sub-domain (F1-F8): untouched
        assert h.scoped_domain(F1) is F1
    with ctx(headers={"X-Finance-Scope": "f2"}):
        assert h.scoped_domain(F1) is F1


def test_old_welcome_line_shows_the_active_scope_but_other_text_is_left_alone():
    with ctx(headers={"X-Finance-Scope": "all"}):
        d = h.scoped_domain(F1)
    out = h.scope_snapshot({"messages": [{"text": "Hello A! Welcome to “Planning, Budgeting and Forecasting”. I'm here"},
                                         {"text": "Tell me about Planning, Budgeting and Forecasting."}]}, d)
    assert "Welcome to “Finance Knowledge Graph (All Models)”" in out["messages"][0]["text"]
    assert out["messages"][1]["text"] == "Tell me about Planning, Budgeting and Forecasting."
    same = {"messages": [{"text": "Welcome to “Planning, Budgeting and Forecasting”"}]}
    assert h.scope_snapshot(same, F1) == same  # not all-models: unchanged


def test_all_models_context_covers_every_sub_domain_and_the_workspace_entities():
    ov = {"nodes": [{"id": "a", "name": "Budget", "group_name": "F1 Planning"}, {"id": "b", "name": "Gross-to-Net", "group_name": "F2 Reporting"}],
          "edges": [{"source": "a", "target": "b", "label": "feeds"}]}
    svc = ChatService.__new__(ChatService)
    svc.refs = SimpleNamespace(overview_graph=lambda: ov)
    state = SimpleNamespace(nodes={"x": {"name": "My KPI", "definition": "d", "attributes": [], "formulas": []}}, edges={})
    c = svc._full_graph_ctx(state, {"all_models": True})
    assert "Budget [F1 Planning]" in c["entities_text"] and "Gross-to-Net [F2 Reporting]" in c["entities_text"]
    assert "My KPI" in c["entities_text"] and "Budget —[feeds]→ Gross-to-Net" in c["relationships_text"]
    single = svc._full_graph_ctx(state, {"name": "F1"})
    assert "Gross-to-Net" not in single["entities_text"]  # a single sub-domain keeps its own context

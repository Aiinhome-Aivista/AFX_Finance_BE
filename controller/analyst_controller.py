from flask import current_app, g, jsonify, request

from app.db import get_db
from app.security import auth_required
from app.services.analyst_dashboard_service import AnalystDashboardService
from ._helpers import audit, llm


def _svc():
    return AnalystDashboardService(get_db(), current_app.config["APP_CONFIG"], llm())


@auth_required
def dashboard(wf_id: int):
    """Read-only dashboard for a published model. Access is decided server-side from the authenticated role."""
    refresh = request.args.get("refresh", "").lower() in ("1", "true", "yes")
    out = _svc().dashboard(g.user_id, g.user_role, wf_id, refresh=refresh)
    audit("analyst.dashboard", "workflow", wf_id)
    return jsonify(out)


@auth_required
def business_value(wf_id: int):
    """Saved company / client financial baseline for the Business Value Simulation tab (same access as the dashboard)."""
    out = _svc().business_value(g.user_id, g.user_role, wf_id)
    audit("analyst.business_value", "workflow", wf_id)
    return jsonify(out)


@auth_required
def benchmarks(wf_id: int):
    """Benchmarks table for the Business Value Simulation tab, generated from the workspace context and cached."""
    from app.services.benchmark_service import BenchmarkService
    refresh = request.args.get("refresh", "").lower() in ("1", "true", "yes")
    out = BenchmarkService(get_db(), current_app.config["APP_CONFIG"], llm()).get(g.user_id, g.user_role, wf_id, refresh=refresh)
    audit("analyst.benchmarks", "workflow", wf_id)
    return jsonify(out)


@auth_required
def kpis(wf_id: int):
    """Workbook KPIs computed from the model's uploaded data; recomputed once a day (or on refresh)."""
    from app.services.analyst_kpi_service import AnalystKpiService
    import datetime as dt
    from app.errors import ValidationError
    refresh = request.args.get("refresh", "").lower() in ("1", "true", "yes")
    as_of = None
    if request.args.get("as_of"):  # optional reporting date (history, or a future-date simulation)
        try:
            as_of = dt.date.fromisoformat(request.args["as_of"])
        except ValueError:
            raise ValidationError("as_of must be a date like 2026-10-31.")
    out = AnalystKpiService(get_db(), current_app.config["APP_CONFIG"], llm()).kpis(g.user_id, g.user_role, wf_id, refresh=refresh, as_of=as_of)
    audit("analyst.kpis", "workflow", wf_id)
    return jsonify(out)


@auth_required
def chat(wf_id: int):
    """Read-only Q&A over the selected published model's own data. Access is re-checked on every request."""
    from app.services.analyst_chat_service import AnalystChatService
    from ._helpers import json_body
    body = json_body()
    out = AnalystChatService(get_db(), current_app.config["APP_CONFIG"], llm()).ask(
        g.user_id, g.user_role, wf_id, body.get("question"), body.get("history"))
    audit("analyst.chat", "workflow", wf_id, {"question": str(body.get("question") or "")[:200]})
    return jsonify(out)

"""Company profile and KG 0 (company-enriched knowledge graph) endpoints."""
import json
import datetime as dt
import logging
import re

from flask import Response, current_app, g, jsonify, request, stream_with_context

from app.db import get_db, jload, open_session
from app.errors import NotFoundError, ValidationError
from app.repositories.workspaces import WorkspaceRepository
from app.security import auth_required, role_required
from app.services import kg0_service, ontology_compare, ontology_state_service, review_impact
from app.services.company_profile import CompanyProfileService
from app.services.reference_service import ReferenceService
from ._helpers import audit, json_body

log = logging.getLogger(__name__)


@auth_required
def get_company_profile():
    return jsonify(CompanyProfileService(get_db()).get(g.user_id))


@auth_required
@role_required("data_architect")
def search_companies():
    """Autocomplete for the Company name box. Always 200 with a (possibly empty) list."""
    from app.services import company_search
    return jsonify({"companies": company_search.search(request.args.get("q"))})


@auth_required
@role_required("data_architect")
def company_baseline():
    """Verified multi-year figures from the company's own official documents, in USD. Never an error for 'nothing found'."""
    from app.services import company_baseline as cb
    name = str(request.args.get("name") or "").strip()
    if len(name) < 2:
        raise ValidationError("Enter the company name first.")
    out = cb.lookup(name, current_app.config["APP_CONFIG"], current_app.extensions.get("llm"), website=request.args.get("website") or None)
    audit("company.baseline", "company", name[:60])
    return jsonify(out)


@auth_required
@role_required("data_architect")
def save_company_profile():
    out = CompanyProfileService(get_db()).save(g.user_id, json_body())
    audit("company_profile.save", "user", g.user_id)
    return jsonify(out)


def _workspace(name):
    name = str(name or "").strip()
    if not name:
        raise ValidationError("A workspace name is required.")
    ws = WorkspaceRepository(get_db()).by_name(g.user_id, name)
    if not ws:
        raise NotFoundError("Workspace not found.")
    return ws


def _profile_for(ws):
    """Consultant workspaces describe the client organisation; member workspaces use the user's own profile."""
    if ws.get("org_type") == "consultant":
        return ws.get("client_company_profile")
    return CompanyProfileService(get_db()).get(g.user_id)["company_profile"]


@auth_required
@role_required("data_architect")
def workspace_company_profile():
    """Which Company Profile the open workspace was created with: the user's own ('own') or a client's ('client').
    Never an error: with no workspace open (or an unknown one) the answer is simply that there is no workspace context."""
    name = str(request.args.get("model") or request.headers.get("X-Model-Name") or "").strip()
    ws = WorkspaceRepository(get_db()).by_name(g.user_id, name) if name else None
    if not ws:
        return jsonify({"mode": None, "workspace_name": name or None, "company_profile": None})
    client = ws.get("org_type") == "consultant"
    profile = ws.get("client_company_profile") if client else None
    return jsonify({"mode": "client" if client else "own", "workspace_name": ws["name"], "company_profile": profile})


@auth_required
@role_required("data_architect")
def client_profiles():
    """Companies for the profile dropdown, split by the profile type chosen when each workspace was created:
    my_profile = workspaces made for the user's own organisation (company = the user's own Company Profile);
    client_profiles = consultant workspaces (company = the client's profile). One entry per company, linked to its most recently updated
    workspace. A section is empty when the user has no workspace of that type."""
    from app import lifecycle
    db = get_db()
    rows = db.query(
        "SELECT id, workflow_id, name, slug, org_type, client_company_profile, updated_at FROM custom_finance_models "
        "WHERE user_id=%s" + lifecycle.not_removed_sql(db) + " ORDER BY updated_at DESC, id DESC", (g.user_id,))
    try:
        own = jload((db.one("SELECT company_profile FROM users WHERE id=%s", (g.user_id,)) or {}).get("company_profile"), None)
    except Exception:  # noqa: BLE001 - company profile column not installed
        own = None
    own_name = str((own or {}).get("company_name") or "").strip()

    def entry(r, company, nick):
        return {"company_name": company, "nickname": nick or "", "workspace_id": r["id"], "workspace_name": r["name"], "workflow_id": r["workflow_id"],
                "slug": r.get("slug") or "planning-budgeting-forecasting", "workspaces": 1}

    mine, clients, seen = [], [], {"member": {}, "consultant": {}}
    for r in rows:
        if r.get("org_type") == "consultant":
            kind, bucket = "consultant", clients
            prof = jload(r.get("client_company_profile"), None) or {}
            company, nick = str(prof.get("company_name") or "").strip(), prof.get("company_nickname")
        else:
            kind, bucket = "member", mine
            company, nick = own_name, (own or {}).get("company_nickname")
        if not company:
            continue
        key = company.lower()
        if key in seen[kind]:
            seen[kind][key]["workspaces"] += 1
        else:
            seen[kind][key] = entry(r, company, nick)
            bucket.append(seen[kind][key])
    mine.sort(key=lambda x: x["company_name"].lower())
    clients.sort(key=lambda x: x["company_name"].lower())
    return jsonify({"my_profile": mine, "client_profiles": clients})


@auth_required
@role_required("data_architect")
def get_kg0():
    ws = _workspace(request.args.get("model"))
    profile = _profile_for(ws)
    return jsonify({"workspace_id": ws["id"], "kg_0": ws.get("kg_0"),
                    "company_name": (profile or {}).get("company_name")})


@auth_required
@role_required("data_architect")
def generate_kg0():
    """Streams newline-delimited JSON events while the company graph is researched, then saves it to kg_0."""
    ws = _workspace(json_body().get("model"))
    profile = _profile_for(ws)
    if not profile or not profile.get("company_name"):
        raise ValidationError("Complete your company profile first.")
    base = ReferenceService(get_db()).overview_graph()
    cfg = current_app.config["APP_CONFIG"]
    llm = current_app.extensions.get("llm")
    user_id, ws_id = g.user_id, ws["id"]
    audit("kg0.generate", "workspace", ws_id)

    def save(graph):
        try:
            session = open_session(cfg)  # the request's own session may already be closed
            try:
                WorkspaceRepository(session).update_details(user_id, ws_id, kg_0=graph)
            finally:
                session.close()
            return True
        except Exception:  # noqa: BLE001
            log.exception("Saving KG 0 failed")
            return False

    def events():
        try:
            for ev in kg0_service.enrich(profile, base, llm):
                if ev["type"] == "done":
                    saved = save(ev["graph"])
                    try:  # start the company-specific wording of the Operational Cycles now, so the page finds it ready
                        from app.services import flow_tailor
                        flow_tailor.start(cfg, llm, ev["graph"], base.get("flows") or [])
                    except Exception:  # noqa: BLE001
                        pass
                    text = kg0_service.closing_message(ev["graph"], ev["found"])
                    if not saved:
                        text += " (I could not save it, so it will be lost when you leave this page.)"
                    yield json.dumps(kg0_service.thought(text)) + "\n"
                    ev = {"type": "done", "graph": ev["graph"], "saved": saved}
                yield json.dumps(ev, default=str) + "\n"
        except Exception:  # noqa: BLE001
            log.exception("KG 0 generation failed")
            yield json.dumps({"type": "error", "message": "I ran into a problem while researching. Please try again."}) + "\n"

    return Response(stream_with_context(events()), mimetype="application/x-ndjson",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@auth_required
@role_required("data_architect")
def get_ontologies():
    """KG 0, KG Temp 1 (Business Input) and KG Temp 2 (Data Input) of a workspace, ready to compare."""
    ws = _workspace(request.args.get("model"))
    business, data, building = _states(ws)
    if data:
        data = {k: v for k, v in data.items() if k != "extracted"}  # internal per-file cache
    return jsonify({"workspace_id": ws["id"], "kg_0": ws.get("kg_0"), "kg_temp_1": business,
                    "kg_temp_2": data, "kg_temp_2_building": building})


def _states(ws):
    if getattr(g, "shared_workspace", False) and ws.get("kg_temp_1") is not None:
        # a published workspace opened by another Data Architect: serve what was persisted, never rebuild or call the LLM
        return ws.get("kg_temp_1"), ws.get("kg_temp_2"), False
    service = ontology_state_service.OntologyStateService(get_db(), current_app.config["APP_CONFIG"])
    return service.current(g.user_id, ws, current_app.extensions.get("llm"))


@auth_required
@role_required("data_architect")
def get_comparison():
    """Step 4: the differences between KG Temp 1 and KG Temp 2, plus what the user has decided so far."""
    ws = _workspace(request.args.get("model"))
    business, data, building = _states(ws)
    service = ontology_state_service.OntologyStateService(get_db(), current_app.config["APP_CONFIG"])
    base, source, _ = service.base_of(ws)
    out = ontology_compare.compare(base, business, None if building else data)
    from app.services import all_models_review as amr
    reference = ReferenceService(get_db()).overview_graph() if source == "kg_0" else {}
    company = amr.company_summary(base if source == "kg_0" else None, reference.get("nodes", []), reference.get("edges", []))
    return jsonify({**out, "company_research": company, "workspace_id": ws["id"], "base_source": source, "building": building,
                    "has_business": bool(business), "has_data": bool(data) and not building,
                    "review_comments": ws.get("review_comments") or {},
                    "selected_base_template": ws.get("selected_base_template")})


@auth_required
@role_required("data_architect")
def save_review_comment():
    body = json_body()
    ws = _workspace(body.get("model"))
    item_id = str(body.get("item_id") or "").strip()
    choice = str(body.get("choice") or "")
    note = str(body.get("note") or "").strip()
    if not item_id.startswith(("node:", "edge:")) or len(item_id) > 300:
        raise ValidationError("Unknown difference item.")
    if choice and choice not in ontology_compare.CHOICES:
        raise ValidationError("Choice must be kg_temp_1 or kg_temp_2.")
    if len(note) > ontology_compare.MAX_NOTE:
        raise ValidationError(f"Notes are limited to {ontology_compare.MAX_NOTE} characters.")
    db = get_db()
    repo = WorkspaceRepository(db)
    with db.transaction():  # row lock: two boxes saved at once must not overwrite each other
        row = db.one("SELECT review_comments FROM custom_finance_models WHERE id=%s AND user_id=%s FOR UPDATE",
                     (ws["id"], g.user_id))
        comments = jload((row or {}).get("review_comments"), {}) or {}
        if choice or note:
            comments[item_id] = {"choice": choice, "note": note,
                                 "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
        else:
            comments.pop(item_id, None)
        repo.update_details(g.user_id, ws["id"], review_comments=comments or None)
    return jsonify({"item_id": item_id, "comment": comments.get(item_id)})


@auth_required
@role_required("data_architect")
def save_base_template():
    body = json_body()
    ws = _workspace(body.get("model"))
    template = str(body.get("template") or "")
    if template not in ontology_compare.CHOICES:
        raise ValidationError("Template must be kg_temp_1 or kg_temp_2.")
    business, data, building = _states(ws)
    if not (business if template == "kg_temp_1" else data and not building):
        raise ValidationError("That template is not available yet.")
    WorkspaceRepository(get_db()).update_details(g.user_id, ws["id"], selected_base_template=template)
    audit("workspace.base_template", "workspace", ws["id"])
    return jsonify({"selected_base_template": template})


@auth_required
@role_required("data_architect")
def get_review_impact():
    """Business impact of one Step 4 difference, written for the CFO from the facts of that change (see review_impact)."""
    body = json_body()
    ws = _workspace(body.get("model"))
    item_id = str(body.get("item_id") or "").strip()
    if not item_id.startswith(("node:", "edge:")) or len(item_id) > 300:
        raise ValidationError("Unknown difference item.")
    domain = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", str(body.get("domain") or "")).split())[:120]
    business, data, building = _states(ws)
    service = ontology_state_service.OntologyStateService(get_db(), current_app.config["APP_CONFIG"])
    base, _source, _ = service.base_of(ws)
    found = ontology_compare.compare(base, business, None if building else data)
    graphs = [base, business, None if building else data]
    profile = _profile_for(ws)
    if item_id.startswith("node:"):
        item = next((i for i in found["items"] if i["id"] == item_id), None)
        kind = "entity"
    else:
        item = next((dict(r, source_key=item_id[5:].split("|")[0]) for r in found["relationships"] if r["id"] == item_id), None)
        kind = "relationship"
    if item is None:
        raise NotFoundError("That difference no longer exists. Reload the comparison.")
    ctx = review_impact.build_context(item, graphs, domain, profile, kind)
    return jsonify({"item_id": item_id, "impact": review_impact.generate(ctx, current_app.extensions.get("llm"))})

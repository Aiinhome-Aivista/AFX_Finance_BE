from flask import g, jsonify

from app.db import get_db
from app.security import auth_required, role_required
from app.services.chat_service import ChatService
from ._helpers import audit, domain_ctx, domain_wf, json_body, llm, scope_snapshot, scoped_domain


def _svc():
    return ChatService(get_db(), llm())


@auth_required
@role_required("data_architect")
def get(slug: str):
    domain, _ = domain_wf(slug)
    domain = scoped_domain(domain)
    return jsonify(scope_snapshot(_svc().get(g.user_id, domain), domain))


@auth_required
@role_required("data_architect")
def start(slug: str):
    domain, _ = domain_wf(slug)
    domain = scoped_domain(domain)
    out = scope_snapshot(_svc().start(g.user_id, domain), domain)
    audit("chat.start", "domain", slug)
    return jsonify(out), 201


@auth_required
@role_required("data_architect")
def answer(slug: str):
    #if anything happens just uncomment this and comment the one what uncommented
    # domain, _ = domain_wf(slug)
    domain, _ = domain_ctx(slug)
    domain = scoped_domain(domain)
    return jsonify(_svc().answer(g.user_id, domain, json_body().get("message")))


@auth_required
@role_required("data_architect")
def message(slug: str):
    # domain, _ = domain_wf(slug)
    domain, _ = domain_ctx(slug)
    domain = scoped_domain(domain)
    d = json_body()
    return jsonify(_svc().chat_message(g.user_id, domain, d.get("message"), d.get("node_key")))


@auth_required
@role_required("data_architect")
def ask_node(slug: str):
    domain, _ = domain_wf(slug)
    domain = scoped_domain(domain)
    d = json_body()
    return jsonify(_svc().ask_node(g.user_id, domain, d.get("node_key"), d.get("question")))


@auth_required
@role_required("data_architect")
def focus(slug: str):
    domain, _ = domain_wf(slug)
    domain = scoped_domain(domain)
    return jsonify(_svc().focus(g.user_id, domain, json_body().get("node_key")))


@auth_required
@role_required("data_architect")
def propose(slug: str):
    domain, _ = domain_wf(slug)
    domain = scoped_domain(domain)
    out = _svc().propose(g.user_id, domain)
    audit("chat.propose", "proposal", (out.get("proposal") or {}).get("id"))
    return jsonify(out)


@auth_required
@role_required("data_architect")
def session_decision(slug: str):
    domain, _ = domain_wf(slug)
    domain = scoped_domain(domain)
    d = json_body()
    return jsonify(_svc().decide_session(g.user_id, domain, d.get("action")))

"""'All Models' on the Review step: what the whole-graph scope adds to the journey and to the comparison.

With All Models active the work is spread over the sub-domain workflows (the chat runs on one anchor workflow, uploads and
proposals on others) and the company research lives in the saved company graph (KG 0). These helpers turn that into the one
"All Models (Full Finance Graph)" journey entry and into the company-specific nodes/links that count as additions.
"""
from collections import Counter

ALL_NAME = "All Models (Full Finance Graph)"
ALL_CODE = "ALL"


def is_company_node(node):
    return node.get("kind") == "client" or str(node.get("id") or node.get("key") or "").startswith("client:")


def company_delta(kg0, base_nodes=(), base_edges=()):
    """(nodes, edges) the company research added on top of the reference graph: client nodes not already in it and the
    links that touch them."""
    have = {str(n.get("key") or n.get("id")) for n in base_nodes}
    nodes = [n for n in (kg0 or {}).get("nodes") or [] if is_company_node(n) and str(n.get("key") or n.get("id")) not in have]
    ids = {str(n.get("key") or n.get("id")) for n in nodes}
    seen = {(str(e.get("srcId") or e.get("source")), str(e.get("tgtId") or e.get("target"))) for e in base_edges}
    edges = []
    for e in (kg0 or {}).get("edges") or []:
        s, t = str(e.get("source") or e.get("srcId")), str(e.get("target") or e.get("tgtId"))
        if (s in ids or t in ids) and (s, t) not in seen:
            seen.add((s, t))
            edges.append({"source": s, "target": t, "srcId": s, "tgtId": t, "label": e.get("label") or "relates to"})
    return nodes, edges


def company_summary(kg0, base_nodes=(), base_edges=()):
    nodes, edges = company_delta(kg0, base_nodes, base_edges)
    groups = Counter(n.get("group_name") or "Company" for n in nodes)
    return {"nodes_added": len(nodes), "edges_added": len(edges), "groups": dict(groups), "company": (kg0 or {}).get("company"),
            "sample": [n.get("name") for n in nodes if n.get("group_key") != "client-corporate" and n.get("id") != "client:company"][:6]}


def journey_entry(per_domain, kg0, model_name, anchor_slug, encoded_model):
    """The single journey item for All Models, summed over every sub-domain workflow of the workspace (never empty:
    the company research and the template choice are themselves checkpoints)."""
    files = sum(j["files_count"] for j in per_domain)
    msgs = sum(j["user_messages_count"] for j in per_domain)
    props = sum(j["proposals_count"] for j in per_domain)
    company = company_summary(kg0)
    finalized = bool(per_domain) and all(j["is_finalized"] for j in per_domain)
    if finalized:
        key, label, color = "finalized", "Finalized", "emerald"
    elif files:
        key, label, color = "data_input", "Data Input", "sky"
    elif msgs or props:
        key, label, color = "business_input", "Business Input", "indigo"
    elif company["nodes_added"]:
        key, label, color = "company_research", "Company Research", "amber"
    else:
        key, label, color = "template", "Template", "slate"
    return {
        "domain_code": ALL_CODE, "domain_slug": "all-models", "domain_name": ALL_NAME, "domain_color": "#0ea5e9",
        "workflow_id": next((j["workflow_id"] for j in per_domain), None),
        "checkpoint": label, "checkpoint_key": key, "checkpoint_badge": label, "checkpoint_color": color,
        "user_messages_count": msgs, "files_count": files,
        "uploaded_files_list": [f for j in per_domain for f in j["uploaded_files_list"]],
        "qa_list": [q for j in per_domain for q in j["qa_list"]],
        "proposals_count": props, "is_finalized": finalized,
        "company_nodes_count": company["nodes_added"], "company_links_count": company["edges_added"],
        "company_groups": company["groups"], "domains_worked": [j["domain_code"] for j in per_domain],
        "resume_url": f"/finance/{anchor_slug}?scope=all&model={encoded_model}",
        "updated_at": max((j["updated_at"] for j in per_domain if j.get("updated_at")), default=None),
    }

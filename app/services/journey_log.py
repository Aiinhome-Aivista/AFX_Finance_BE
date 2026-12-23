"""The step-by-step activity log behind "My domainwise journey": what really happened on each page of the workspace.

Everything here is read from the workspace's stored state (nothing is invented), so the card and its modal always show
the same facts the pages themselves hold:

  Step 1  Template & company research    kg_0 (sources scraped, company entities/links added), company profile, scope
  Step 2  Business input                 chat questions (answered / skipped / waiting) and change proposals
  Step 3  Data input                     uploaded files and which entities each one was mapped to (kg_temp_2)
  Step 4  Review                         the live differences between kg_temp_1 and kg_temp_2 and the decision on each
  Step 5  Finalize                       pending until the user finalizes on the Finalize page

"Finalized" is decided from the Finalize page's own audit trail, not from workflows.finalized_version_number: that
column is also set when a workspace is only *published* for sharing, which happens long before Step 5.
"""
import logging

from . import all_models_review as amr
from . import ontology_compare

log = logging.getLogger(__name__)

STEPS = (
    ("template", "Step 1", "Template & Company Research"),
    ("business_input", "Step 2", "Business Input"),
    ("data_input", "Step 3", "Data Input"),
    ("review", "Step 4", "Review & Conflict Resolution"),
    ("finalize", "Step 5", "Finalize Knowledge Graph"),
)
FINAL_TEXT = "Model finalized and published as a governed knowledge graph."


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else None)


def finalize_event(db, user_id, slugs, workspace_names):
    """(is_finalized, timestamp): the latest finalize/reopen event for this workspace decides."""
    try:
        rows = db.query(
            "SELECT action, entity_id, created_at FROM audit_logs WHERE user_id=%s "
            "AND action IN ('ontology.finalize','ontology.reopen','workspace.finalize') ORDER BY id DESC LIMIT 60",
            (user_id,))
    except Exception:  # noqa: BLE001
        log.warning("journey: audit trail unavailable", exc_info=True)
        return False, None
    names = {str(n).strip().lower().replace("_", " ") for n in workspace_names}
    for r in rows:
        ent = str(r.get("entity_id") or "").strip().lower()
        mine = ent in {s.lower() for s in slugs} or ent.replace("_", " ") in names
        if not mine:
            continue
        return r["action"] != "ontology.reopen", _iso(r.get("created_at"))
    return False, None


def company_step(ws, all_scope, entry):
    kg0 = ws.get("kg_0") or {}
    profile = ws.get("client_company_profile") or {}
    summary = amr.company_summary(kg0) if kg0 else {"nodes_added": 0, "edges_added": 0, "groups": {}, "sample": []}
    nodes = [n for n in kg0.get("nodes", []) if amr.is_company_node(n)]
    research = kg0.get("research") or {}
    sources = []
    for url in [research.get("website"), research.get("report"), *(kg0.get("sources") or []), *(research.get("sources") or [])]:
        if url and url not in [s["url"] for s in sources]:
            kind = "Annual report (PDF)" if str(url).lower().split("?")[0].endswith(".pdf") or url == research.get("report") \
                else ("Company website" if url == research.get("website") else "Page read")
            sources.append({"url": url, "kind": kind})
    done = bool(kg0.get("nodes"))
    return {
        "key": "template", "label": "Step 1", "title": "Template & Company Research", "done": done,
        "company": profile.get("name") or profile.get("company_name") or kg0.get("company"),
        "scope": "All Models" if all_scope else (entry.get("domain_name") or "Selected sub-domain"),
        "scope_is_all": bool(all_scope),
        "generated_at": kg0.get("generated_at"),
        "sources": sources[:25],
        "nodes_added": summary["nodes_added"], "edges_added": summary["edges_added"],
        "node_names": [n.get("name") or n.get("n") for n in nodes][:60],
        "groups": summary.get("groups") or {},
        "gaps": kg0.get("gaps") or [],
        "research_summary": {k: len(v) for k, v in (research.items() if isinstance(research, dict) else [])
                             if isinstance(v, list) and v and k not in ("sources", "years")} or None,
    }


def business_step(db, entry, wf_ids):
    asked = answered = skipped = 0
    questions = []
    if wf_ids:
        marks = ", ".join(["%s"] * len(wf_ids))
        rows = db.query(
            f"SELECT cq.question_text, cq.answer_text, cq.status, cq.topic, cq.created_at, cq.answered_at FROM chat_questions cq "
            f"JOIN conversations c ON c.id = cq.conversation_id WHERE c.workflow_id IN ({marks}) ORDER BY cq.created_at, cq.id",
            tuple(wf_ids))
        for r in rows:
            asked += 1
            answered += r["status"] == "answered" or bool((r.get("answer_text") or "").strip())
            skipped += r["status"] == "skipped"
            questions.append({"question": r["question_text"], "answer": (r.get("answer_text") or "").strip() or None,
                              "status": "answered" if (r.get("answer_text") or "").strip() else r["status"], "topic": r.get("topic"),
                              "at": _iso(r.get("answered_at") or r.get("created_at"))})
    proposals = []
    if wf_ids:
        marks = ", ".join(["%s"] * len(wf_ids))
        proposals = [{"title": p["title"], "summary": (p.get("summary") or "")[:300], "status": p["status"], "source": p["source"],
                      "at": _iso(p.get("decided_at") or p.get("created_at"))}
                     for p in db.query(f"SELECT title, summary, status, source, created_at, decided_at FROM change_proposals "
                                       f"WHERE workflow_id IN ({marks}) AND source='chat' ORDER BY id", tuple(wf_ids))]
    if not questions and entry.get("qa_list"):  # older conversations kept only the message text
        questions = [{"question": q.get("question"), "answer": q.get("answer"), "status": "answered", "topic": q.get("topic"),
                      "at": q.get("answered_at")} for q in entry["qa_list"]]
        asked = answered = len(questions)
    return {"key": "business_input", "label": "Step 2", "title": "Business Input", "done": answered > 0 or bool(proposals),
            "asked": asked, "answered": answered, "skipped": skipped, "waiting": max(asked - answered - skipped, 0),
            "questions": questions[-40:], "proposals": proposals[-20:],
            "rules_applied": sum(1 for p in proposals if p["status"] == "approved")}


def step_of_file(f):
    """Which workflow page a file was uploaded from. The upload's stage records it: files added on the Data Input page are
    'business_data'; files added after finalizing (the Finalize / Digital Twin page) are 'telemetry'."""
    return "finalize" if (f.get("stage") or "business_data") == "telemetry" else "data_input"


def _files_by_step(entry, ws):
    mapped = {}
    for n in (ws.get("kg_temp_2") or {}).get("nodes", []):
        for s in n.get("data_sources") or []:
            mapped.setdefault(s.get("file"), []).append(n.get("name") or n.get("n"))
    out = {"data_input": [], "finalize": []}
    for f in entry.get("uploaded_files_list") or []:
        step = step_of_file(f)
        out[step].append({**f, "step": step, "mapped_entities": list(dict.fromkeys(mapped.get(f.get("original_name"), [])))[:12]})
    return out


def data_step(entry, ws):
    files = _files_by_step(entry, ws)["data_input"]  # only what was uploaded on the Data Input page
    return {"key": "data_input", "label": "Step 3", "title": "Data Input", "done": bool(files),
            "files_count": len(files), "files": files,
            "total_bytes": sum(f.get("size_bytes") or 0 for f in files),
            "building": bool(files) and not (ws.get("kg_temp_2") or {}).get("nodes")}


def review_step(ws):
    base = ws.get("kg_0") or {}
    business, data = ws.get("kg_temp_1"), ws.get("kg_temp_2")
    comments = ws.get("review_comments") or {}
    if not base.get("nodes") or not (business or data):
        return {"key": "review", "label": "Step 4", "title": "Review & Conflict Resolution", "done": False, "differences": 0,
                "resolved": 0, "pending": 0, "entities": 0, "relationships": 0, "decisions": [], "pending_items": [],
                "template": ws.get("selected_base_template")}
    out = ontology_compare.compare(base, business, data)
    items = [*out["items"], *out["relationships"]]
    label = {"kg_temp_1": "Accepted Business Input", "kg_temp_2": "Accepted Data Input"}
    decisions, pending = [], []
    for it in items:
        c = comments.get(it["id"]) or {}
        name = it.get("name") or f"{it.get('source_name')} → {it.get('target_name')} ({it.get('label')})"
        if c.get("choice") or c.get("note"):
            decisions.append({"item": name, "kind": "entity" if it["id"].startswith("node:") else "relationship",
                              "decision": label.get(c.get("choice")) or "Note only", "note": c.get("note") or None,
                              "at": c.get("updated_at")})
        else:
            pending.append(name)
    resolved = sum(1 for d in decisions if d["decision"] != "Note only")
    return {"key": "review", "label": "Step 4", "title": "Review & Conflict Resolution", "done": bool(items) and not pending,
            "differences": len(items), "entities": len(out["items"]), "relationships": len(out["relationships"]),
            "resolved": resolved, "pending": len(items) - resolved, "decisions": decisions[-60:], "pending_items": pending[:40],
            "template": ws.get("selected_base_template")}


def finalize_step(finalized, at, ws, entry=None):
    files = _files_by_step(entry or {}, ws)["finalize"]  # only what was uploaded on the Finalize page
    return {"key": "finalize", "label": "Step 5", "title": "Finalize Knowledge Graph", "done": finalized,
            "finalized_at": at if finalized else None, "template": ws.get("selected_base_template") if finalized else None,
            "files_count": len(files), "files": files, "total_bytes": sum(f.get("size_bytes") or 0 for f in files)}


def status_of(steps, finalized):
    """('in_progress'|'finalized', text) from the furthest step the workspace has actually reached."""
    if finalized:
        return "finalized", FINAL_TEXT
    reached = None
    for s in steps[:4]:
        if s["done"] or s.get("asked") or s.get("files_count") or s.get("differences"):
            reached = s
    if reached is None:
        return "in_progress", "In Progress — Currently on Template Step"
    nxt = {"template": "Business Input", "business_input": "Business Input", "data_input": "Data Input", "review": "Review"}
    return "in_progress", f"In Progress — Currently on {nxt[reached['key']]} Step"


def build(db, user_id, ws, entry, wf_ids, slugs, workspace_names, all_scope):
    """The five-step log for one journey entry."""
    ws = ws or {}
    finalized, at = finalize_event(db, user_id, slugs, workspace_names)
    steps = [company_step(ws, all_scope, entry), business_step(db, entry, wf_ids), data_step(entry, ws), review_step(ws),
             finalize_step(finalized, at, ws, entry)]
    key, text = status_of(steps, finalized)
    return {"steps": steps, "status_key": key, "status_text": text, "finalized": finalized, "finalized_at": at if finalized else None}

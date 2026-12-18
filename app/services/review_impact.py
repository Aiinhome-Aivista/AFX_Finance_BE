"""Step 4 "Business impact": executive-grade impact of one difference, generated at request time.

Nothing here is looked up per entity name. The LLM is given the facts of the specific change (the entity or link, what
each input changed, its neighbours in the graph, the sub-domain, and the company profile with its financial drivers)
and writes four short sections. If the LLM is unavailable, the same sections are composed from those same facts.
"""
import hashlib
import json
import logging
import threading
from collections import OrderedDict

from ..llm.base import LLMError
from . import ontology_compare as oc

log = logging.getLogger(__name__)

SECTIONS = ("executive_summary", "financial_impact", "ripple_effect", "governance_recommendation")
LABEL = {"kg_temp_1": "Business Input", "kg_temp_2": "Data Input"}
MAX_TEXT = 700
_CACHE, _LOCK = OrderedDict(), threading.Lock()
_CACHE_SIZE = 200

SYSTEM = (
    "You are a senior finance-transformation advisor writing for a CFO. You are shown one proposed change to a "
    "company's finance knowledge graph and must explain what it means for the business.\n"
    "Rules:\n"
    "- Use ONLY the facts in the JSON you are given. Never invent figures, systems, people or entities. Quote a company "
    "figure only if it appears in the JSON.\n"
    "- Write plain executive English, no jargon lists, no markdown, no bullet characters.\n"
    "- Say whether the change came from the Business Input (what the business told us), the Data Input (what its data "
    "files show) or both, and what that implies for confidence.\n"
    "- Never use the words 'KG Temp'.\n"
    "Return one JSON object with exactly these keys:\n"
    '  "executive_summary": 1-2 sentences, what this change means for the organisation\'s finance operations;\n'
    '  "financial_impact": 2-3 sentences, the concrete effect on revenue recognition, cost allocation, forecasting '
    "accuracy or working capital, based on the entity's role and the company's drivers;\n"
    '  "ripple_effect": 2-3 sentences tracing the connected entities in "graph" and how the change cascades into '
    "other finance models or processes;\n"
    '  "governance_recommendation": 1-2 sentences, a specific action on data ownership, audit trail or reconciliation '
    "to the ERP / source system before finalising."
)


# ---------------------------------------------------------------- context

def _side_summary(side):
    if not side:
        return None
    out = {"status": side.get("status")}
    if side.get("status") == "unchanged":
        return out
    if side.get("renamed_from"):
        out["renamed_from"] = side["renamed_from"]
    if side.get("definition"):
        out["definition_now"] = side["definition"].get("to")
    for key in ("attributes_added", "attributes_removed", "formulas_added", "formulas_removed"):
        if side.get(key):
            out[key] = side[key][:12]
    if side.get("data_sources"):
        out["data_sources"] = [{"file": s.get("file"), "columns": (s.get("columns") or [])[:8]}
                               for s in side["data_sources"][:4]]
    return out


def company_context(profile):
    """The company's own words and numbers (saved company profile), trimmed to what a CFO narrative can use."""
    if not profile:
        return None
    fin = profile.get("financials") or {}
    out = {"name": profile.get("company_name"), "nickname": profile.get("company_nickname"),
           "industry": profile.get("industry")}
    if fin.get("drivers"):
        out["financial_drivers"] = fin["drivers"]
    if fin.get("headline"):
        out["modelled_headline_value"] = fin["headline"]
    return {k: v for k, v in out.items() if v not in (None, "", {})}


def _neighbourhood(key, graphs):
    names, adjacency = {}, {}
    for graph in graphs:
        if not graph:
            continue
        for node in graph.get("nodes") or []:
            names[oc._key(node)] = oc._name(node)
        for e in graph.get("edges") or []:
            adjacency.setdefault(e["source"], set()).add((e["target"], e.get("label") or "relates to", "feeds"))
            adjacency.setdefault(e["target"], set()).add((e["source"], e.get("label") or "relates to", "fed by"))
    direct = sorted(adjacency.get(key, ()), key=lambda t: (names.get(t[0], t[0]).lower(), t[1]))[:8]
    near = {t[0] for t in direct}
    second = sorted({names.get(n, n) for k in near for n, _l, _d in adjacency.get(k, ()) if n != key and n not in near})
    return {"direct_connections": [{"entity": names.get(k, k), "relationship": label, "direction": way}
                                   for k, label, way in direct],
            "second_order_entities": second[:8]}


def build_context(item, graphs, domain, profile, kind="entity"):
    origins = [LABEL[k] for k in oc.CHOICES if (item.get(k) or {}) and (
        item[k].get("status") not in (None, "unchanged") if kind == "entity" else item.get(k))]
    if kind == "entity":
        change = {"type": "entity", "name": item["name"], "group": item.get("group_name"),
                  "baseline_definition": (item.get("base") or {}).get("definition"),
                  "baseline_attributes": ((item.get("base") or {}).get("attributes") or [])[:12],
                  "business_input_change": _side_summary(item.get("kg_temp_1")),
                  "data_input_change": _side_summary(item.get("kg_temp_2")),
                  "changed_by": origins, "changed_by_both": bool(item.get("conflict"))}
        neighbours = _neighbourhood(item["key"], graphs)
    else:
        change = {"type": "relationship", "from": item["source_name"], "to": item["target_name"],
                  "label": item["label"], "business_input_change": item.get("kg_temp_1"),
                  "data_input_change": item.get("kg_temp_2"), "changed_by": origins}
        neighbours = _neighbourhood(item.get("source_key"), graphs) if item.get("source_key") else {}
    return {"sub_domain": domain or None, "change": change, "graph": neighbours,
            "company": company_context(profile)}


# ---------------------------------------------------------------- composed fallback

def _join(values, limit=4):
    values = [str(v) for v in values if v]
    if len(values) > limit:
        return f"{', '.join(values[:limit])} and {len(values) - limit} more"
    return ", ".join(values[:-1]) + (" and " if len(values) > 1 else "") + values[-1] if values else ""


def _facts(ctx):
    """Every phrase below is built from the change itself; a section with no facts to say is simply omitted."""
    c, name = ctx["change"], None
    sides = [(label, c.get(key)) for label, key in (("Business Input", "business_input_change"),
                                                   ("Data Input", "data_input_change"))]
    sides = [(label, s) for label, s in sides if s and (s.get("status") not in (None, "unchanged") if isinstance(s, dict) else s)]
    return c, sides


def compose(ctx):
    """Four sections written from the context alone (used when the LLM is unreachable or returns unusable text)."""
    c, sides = _facts(ctx)
    domain = ctx.get("sub_domain") or "this finance domain"
    company = ctx.get("company") or {}
    who = company.get("nickname") or company.get("name")
    graph = ctx.get("graph") or {}
    direct = graph.get("direct_connections") or []
    second = graph.get("second_order_entities") or []
    origin = _join([label for label, _ in sides]) or "the comparison"

    if c["type"] == "relationship":
        link = f"the “{c['label']}” link from {c['from']} to {c['to']}"
        summary = f"{origin} {'adds' if any(s == 'added' for _l, s in sides) else 'removes'} {link} in {domain}"
        summary += f" for {who}." if who else "."
        financial = (f"Whatever flows from {c['from']} into {c['to']} is routed differently once this link changes, "
                     f"so allocations or roll-ups that rely on it need to be re-checked in {domain}.")
        ripple = (f"Entities connected to {c['to']} ({_join([d['entity'] for d in direct])}) inherit the change."
                  if direct else f"{c['to']} and the models that read it inherit the change.")
        governance = f"Confirm with the owners of {c['from']} and {c['to']} that this link matches the source-system flow before finalising."
        return _clip({"executive_summary": summary, "financial_impact": financial, "ripple_effect": ripple,
                      "governance_recommendation": governance})

    name = c["name"]
    parts = []
    for label, s in sides:
        bits = []
        if s.get("status") == "added":
            bits.append("introduces it")
        if s.get("status") == "removed":
            bits.append("removes it")
        if s.get("renamed_from"):
            bits.append(f"renames it from “{s['renamed_from']}”")
        if s.get("definition_now"):
            bits.append("redefines its scope")
        if s.get("attributes_added"):
            bits.append(f"adds {_join(s['attributes_added'])}")
        if s.get("attributes_removed"):
            bits.append(f"drops {_join(s['attributes_removed'])}")
        if s.get("formulas_added"):
            bits.append(f"adds the calculation {_join(s['formulas_added'], 2)}")
        if s.get("formulas_removed"):
            bits.append(f"drops the calculation {_join(s['formulas_removed'], 2)}")
        if s.get("data_sources"):
            bits.append(f"is backed by {_join([d['file'] for d in s['data_sources']], 3)}")
        if bits:
            parts.append(f"The {label} {_join(bits, 6)}")
    what = "; ".join(parts) or f"{origin} changes how {name} is described"
    summary = f"{what} on {name} in {domain}" + (f" for {who}." if who else ".")
    if c.get("changed_by_both"):
        summary += " Both inputs touched it, so the two versions need a decision."

    changed_attrs = [a for _l, s in sides for a in (s.get("attributes_added") or []) + (s.get("attributes_removed") or [])]
    formulas = [f for _l, s in sides for f in (s.get("formulas_added") or []) + (s.get("formulas_removed") or [])]
    fin = []
    if formulas:
        fin.append(f"The calculation change ({_join(formulas, 2)}) alters the figures {name} produces in {domain}, "
                   "so reported values will not be comparable with earlier periods until restated.")
    if changed_attrs:
        fin.append(f"Tracking {_join(changed_attrs)} changes the level at which {name} can be analysed.")
    drivers = company.get("financial_drivers") or {}
    if drivers.get("revenueM"):
        fin.append(f"At {who or 'the company'}’s ${drivers['revenueM']:,}M revenue scale, a change to {name} moves reported results, not just labels.")
    if not fin:
        fin.append(f"{name} defines how {domain} classifies its figures, so a change here shifts what is reported.")
    ripple = (f"{name} is linked to {_join([f'{d['entity']} ({d['relationship']})' for d in direct], 4)}"
              + (f", which in turn reach {_join(second, 4)}" if second else "") + ", so the change cascades into those models."
              if direct else f"{name} has no recorded connections yet, so its effect stays local until it is linked to other models.")
    sources = [d["file"] for _l, s in sides for d in (s.get("data_sources") or [])]
    governance = (f"Name a data owner for {name}"
                  + (f" and reconcile it to {_join(sources, 2)} and the ERP before finalising." if sources
                     else " and reconcile it to the ERP or source system before finalising."))
    return _clip({"executive_summary": summary, "financial_impact": " ".join(fin), "ripple_effect": ripple,
                  "governance_recommendation": governance})


def _clip(sections):
    return {k: (v or "").strip()[:MAX_TEXT] for k, v in sections.items()}


# ---------------------------------------------------------------- generation

def _from_llm(llm, ctx):
    raw = llm.complete_json(SYSTEM, json.dumps(ctx, default=str)[:12000], 900)
    out = {k: raw.get(k) for k in SECTIONS}
    out = {k: " ".join(v) if isinstance(v, list) else v for k, v in out.items()}
    if not all(isinstance(v, str) and len(v.strip()) > 20 for v in out.values()):
        raise LLMError("The model's impact text was incomplete.")
    if any("kg temp" in v.lower() for v in out.values()):
        out = {k: v.replace("KG Temp 1", "Business Input").replace("KG Temp 2", "Data Input") for k, v in out.items()}
    return _clip(out)


def generate(ctx, llm=None):
    """{sections..., "source": "ai" | "composed"}. AI results are cached by the exact context."""
    key = hashlib.sha256(json.dumps(ctx, sort_keys=True, default=str).encode()).hexdigest()
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return dict(_CACHE[key])
    result = None
    if llm is not None:
        try:
            result = {**_from_llm(llm, ctx), "source": "ai"}
        except Exception as e:  # noqa: BLE001 - any model failure falls back to the composed text
            log.warning("Business impact LLM failed (%s); composing from the change facts.", e)
    if result is None:
        return {**compose(ctx), "source": "composed"}
    with _LOCK:
        _CACHE[key] = result
        while len(_CACHE) > _CACHE_SIZE:
            _CACHE.popitem(last=False)
    return dict(result)

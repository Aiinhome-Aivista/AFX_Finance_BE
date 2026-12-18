"""Benchmarks table of the Business Value Simulation tab, generated from the workspace's own context.

Nothing is hard-coded per company or per entity. The LLM is shown the workspace context (company profile and its
financial drivers, the researched baseline graph KG 0, the Business Input graph, the Data Input graph, the saved graph and
the value lines that drive the headline) and writes the Benchmark / Value / Source rows and the methodology note.
The numeric value of every row that backs a value line is forced to the parameter the calculation really uses, and an
extra row is kept only when its source names an entity that exists in the context. Results are cached per workspace and
context fingerprint on disk; if the LLM is unavailable the same rows are composed from the active value lines and the
entities found in the graphs.
"""
import hashlib
import json
import logging
import re
from pathlib import Path

from ..db import jload
from ..llm.base import LLMError
from . import value_model
from .analyst_dashboard_service import AnalystDashboardService

log = logging.getLogger(__name__)
MAX_ENTITIES = 60
MAX_EXTRA_ROWS = 4
STOP = {"and", "the", "for", "from", "with", "cost", "share", "task", "hours", "team", "agent", "cycle", "reduction"}

SYSTEM = (
    "You are a finance-transformation analyst preparing the 'Benchmarks used' table that sits under a business-value "
    "estimate. The reader is a business specialist or domain expert, not an engineer. You are given the workspace context "
    "as JSON: the company and its financial drivers, entities from its Business Input / Data Input / baseline / saved "
    "graphs, and 'parameters' (the benchmark numbers the estimate really multiplies by).\n"
    "Rules:\n"
    "- Use ONLY the facts in the JSON plus widely accepted finance-operations practice. Never invent a named study, "
    "statistic, company, URL or citation. Do not change any parameter value. Plain text, no markdown.\n"
    "- 'source' is a crisp, business-first reference line, NOT a sentence: a single punchy phrase (max ~110 characters) "
    "naming the concrete KPI or operational outcome, e.g. 'Touchless AP: 3-way match across PO, receipt and invoice' or "
    "'Full-population screening vs. sampled manual review'. Separate facts with ';' or ':'.\n"
    "- Never write phrases like 'is drawn from', 'the ... entity', 'ontology', 'node', 'graph', 'KG', 'agent', "
    "'model parameter', 'Business Input' or 'Data Input' in a source. Do not mention the system or how the data was produced.\n"
    "- Keep only benchmarks relevant to this company's inputs and workflows.\n"
    "Return one JSON object:\n"
    '  "benchmarks": [ {"key": the parameter key it explains (or null for an extra row), "benchmark": short business name, '
    '"value": the metric with its unit, "source": the crisp reference line} ] — one row per parameter, plus at most 4 '
    "extra rows only if the context itself supports them (the row's benchmark name or source must name an entity from the JSON);\n"
    '  "basis_note": 2-3 sentences explaining that every figure combines the drivers the user entered, these benchmarks '
    "and the adoption ramp, that benchmarks are directional rather than a guarantee, and what to validate first for THIS company."
)

JARGON = re.compile(r"\b(ontolog\w*|nodes?|graphs?|KG\s*\d*|entity|entities|agents?|schema|LLM|AI[- ]generated|"
                    r"model'?s? own parameter|business input|data input)\b", re.I)
FILLER = re.compile(r"\b(?:(?:this|it|these|they)\s+)?(?:is|are|was|were)\s+(?:drawn|derived|taken|sourced)\s+from\b.*?(?:[.;]|$)|"
                    r"\b(?:drawn|derived|taken|sourced)\s+from\s+(?:the\s+)?['\"“‘].*?['\"”’]\s*(?:entity|node)?", re.I)


def clean_source(text, limit=130):
    """One scannable business phrase: no system filler, no internal jargon, no markdown, no trailing sentence."""
    t = re.sub(r"[*_`#]+", "", str(text or ""))
    t = FILLER.sub("", sanitize(t))
    parts = [p.strip(" ,;:-–—") for p in re.split(r"(?<=[.!?])\s+", t) if p.strip()]
    parts = [p for p in parts if not JARGON.search(p)] or []
    t = re.sub(r"\s+", " ", " ".join(parts)).strip(" ,;:-–—")
    t = re.sub(r"\.$", "", t)
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"
    return t


def _names(graph, limit=MAX_ENTITIES):
    """Entity names (with their group) of a graph dict; tolerant of the different graph shapes in the workspace."""
    graph = jload(graph)
    nodes = graph.get("nodes") if isinstance(graph, dict) else graph
    out = []
    for n in nodes or []:
        if isinstance(n, dict):
            name = str(n.get("name") or n.get("n") or n.get("label") or "").strip()
            if name:
                group = str(n.get("group_name") or "").strip()
                out.append(f"{name} ({group})" if group else name)
    return out[:limit]


def _pct(v):
    return f"{round(v * 100):g}%" if v < 1 else f"{v:g}"


def _tokens(text):
    return {t for t in re.findall(r"[a-z]{4,}", text.lower()) if t not in STOP}


def sanitize(text):
    return re.sub(r"KG\s*Temp\s*1", "Business Input", re.sub(r"KG\s*Temp\s*2", "Data Input", str(text or ""))).strip()


def build_context(ws, owner_profile, lines):
    profile = (ws.get("client_company_profile") if ws.get("org_type") == "consultant" else owner_profile) or {}
    fin = profile.get("financials") or {}
    return {
        "workspace": ws.get("name"),
        "company": {"name": profile.get("company_name"), "nickname": profile.get("company_nickname"),
                    "industry": profile.get("industry"), "description": profile.get("description"),
                    "financial_drivers": fin.get("drivers"), "adoption_pct": fin.get("adoption_pct")},
        "entities": {
            "researched_baseline_kg0": _names(ws.get("kg_0")),
            "business_input": _names(ws.get("kg_temp_1")),
            "data_input": _names(ws.get("kg_temp_2")),
            "saved_graph": _names(jload(ws.get("nodes_json"))),
        },
        "value_lines": [{"agent": l["agent"], "line": l["line"], "formula": l["formula"], "parameter": l["param"]} for l in lines],
        "parameters": [{"key": l["param"], "label": l["label"], "value": _pct(l["value"]), "unit": l["unit"]} for l in lines],
    }


def compose(ctx, lines):
    """LLM-free rows built from the same context: each active value line's parameter plus the entities that match it."""
    pool = [n for grp in ctx["entities"].values() for n in grp]
    rows = []
    for l in lines:
        want = _tokens(f"{l['label']} {l['agent']} {l['line']}")
        hits = [n for n in dict.fromkeys(pool) if want & _tokens(n)][:4]
        found = f"; covers {', '.join(h.split(' (')[0] for h in hits)}" if hits else ""
        rows.append({"key": l["param"], "benchmark": l["label"], "value": f"{_pct(l['value'])} {l['unit']}",
                     "source": clean_source(f"{l['line']}: {l['formula']}{found}")})
    return {"benchmarks": rows, "basis_note": compose_note(ctx)}


def compose_note(ctx):
    name = (ctx["company"] or {}).get("name") or "this organisation"
    n = sum(len(v) for v in ctx["entities"].values())
    return (f"Every figure above is the drivers entered for {name} × the benchmark parameters listed here × the adoption ramp. "
            f"The benchmarks are directional evidence, not a guarantee; {n} entities from this workspace's graphs were "
            "checked for supporting context. Validate them against your own baselines before using them externally.")


def merge(ai, ctx, lines):
    """Accept the LLM rows only in the shape we can trust; otherwise None (caller falls back to compose)."""
    if not isinstance(ai, dict) or not isinstance(ai.get("benchmarks"), list):
        return None
    by_key = {l["param"]: l for l in lines}
    known = {n.split(" (")[0].lower() for grp in ctx["entities"].values() for n in grp}
    rows, seen, extras = [], set(), 0
    for r in ai["benchmarks"]:
        if not isinstance(r, dict) or not str(r.get("source") or "").strip():
            continue
        key = r.get("key")
        raw = f"{r.get('benchmark') or ''} {r['source']}".lower()
        source = clean_source(r["source"])
        if not source:  # nothing business-readable survived the scrub: use the composed phrase for this parameter
            source = next((c["source"] for c in compose(ctx, lines)["benchmarks"] if c["key"] == key), "")
        if not source:
            continue
        if key in by_key and key not in seen:
            l = by_key[key]
            rows.append({"key": key, "benchmark": sanitize(r.get("benchmark") or l["label"])[:120],
                         "value": f"{_pct(l['value'])} {l['unit']}", "source": source})  # the value is never the model's
            seen.add(key)
        elif key is None and extras < MAX_EXTRA_ROWS and str(r.get("benchmark") or "").strip() and str(r.get("value") or "").strip() \
                and any(k and k in raw for k in known):
            rows.append({"key": None, "benchmark": sanitize(r["benchmark"])[:120], "value": sanitize(r["value"])[:80], "source": source})
            extras += 1
    if seen != set(by_key):  # a parameter is missing: do not show a partial table
        return None
    note = sanitize(ai.get("basis_note"))[:700]
    return {"benchmarks": rows, "basis_note": note or compose_note(ctx)}


class BenchmarkService:
    def __init__(self, db, cfg, llm=None):
        self.db, self.cfg, self.llm = db, cfg, llm
        self.access = AnalystDashboardService(db, cfg, llm)

    def _cache_dir(self):
        d = Path(self.cfg.UPLOAD_DIR) / "_benchmark_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def get(self, user_id, role, workflow_id, refresh=False):
        wf, _domain = self.access.resolve_model(user_id, role, workflow_id)  # same access rules as the dashboard
        ws = self.db.one(
            "SELECT name, user_id, org_type, client_company_profile, kg_0, kg_temp_1, kg_temp_2, nodes_json "
            "FROM custom_finance_models WHERE workflow_id=%s ORDER BY id LIMIT 1", (wf["id"],)) or {}
        ws["client_company_profile"] = jload(ws.get("client_company_profile"))
        try:
            row = self.db.one("SELECT company_profile FROM users WHERE id=%s", (ws.get("user_id") or wf["user_id"],)) or {}
        except Exception:
            row = {}
        lines = value_model.value_lines()
        ctx = build_context(ws, jload(row.get("company_profile")), lines)
        fp = hashlib.sha256(json.dumps(ctx, sort_keys=True, default=str).encode()).hexdigest()[:24]
        path = self._cache_dir() / f"wf{int(wf['id'])}_{fp}.json"
        refresh = refresh and int(wf["user_id"]) == int(user_id)  # only the owner may force a regeneration
        if path.exists() and not refresh:
            try:
                return {**json.loads(path.read_text(encoding="utf-8")), "cached": True}
            except (OSError, ValueError):
                log.warning("benchmark cache unreadable for wf %s", wf["id"])
        result = None
        if self.llm is not None:
            try:
                result = merge(self.llm.complete_json(SYSTEM, json.dumps(ctx, ensure_ascii=False, default=str), max_tokens=1800), ctx, lines)
            except (LLMError, ValueError, TypeError) as e:
                log.warning("benchmark LLM failed for wf %s: %s", wf["id"], e)
        out = {**(result or compose(ctx, lines)), "source": "ai" if result else "composed"}
        if result:  # only a model-written table is persisted; a composed one is retried next time
            try:
                for old in self._cache_dir().glob(f"wf{int(wf['id'])}_*.json"):
                    old.unlink(missing_ok=True)
                path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            except OSError:
                log.warning("could not write benchmark cache for wf %s", wf["id"])
        return {**out, "cached": False}

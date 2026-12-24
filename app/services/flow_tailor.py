"""Company-specific wording for the End-to-End Operational Cycles cards.

The cycles (Record-to-report, Plan-to-perform, ...) keep their keys, titles, step ids and graph paths, so "Click to trace path" is
unchanged. Only the narrative text of each card is rewritten by the LLM from the workspace's researched company context (its KG 0
company nodes). The result is cached on disk per (company context, default narratives), so "Research again" (which changes the
context) produces new wording and an unchanged workspace costs nothing. Without an LLM, without research data, or on any failure the
default template narratives are returned.
"""
import copy
import hashlib
import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)
WAIT_S = 6           # a page request waits only briefly; the page then polls (cycles_status == "pending") until the wording is ready
RETRY_AFTER_S = 120  # after a failed rewrite do not hammer the LLM again for this long
_jobs = {}           # cache key -> Thread
_failed = {}         # cache key -> time of failure
_lock = threading.Lock()

SYSTEM = (
    "You adapt ONE generic finance operating cycle to ONE company. You get the cycle's title and its generic narrative (an arrow-separated chain of "
    "stages). Rewrite the narrative so it reads as that company's own cycle: keep the same stages in the same order and the finance terminology, "
    "but replace generic wording with the company's actual products, segments, channels, plants/geographies, cost drivers, customers and financial "
    "structure, using ONLY the company context provided. Never invent figures, names or facts that are not in the context; when the context says "
    "nothing for a stage keep the generic wording for that stage. One line, stages joined with ' → ', at most 260 characters.\n"
    'Return JSON only: {"narrative":"..."}'
)


def company_context(graph):
    """(company name, summary, [ 'Group: name - definition' ... ]) from a saved KG 0; None when there is no researched company."""
    nodes = [n for n in ((graph or {}).get("nodes") or []) if n.get("role") == "client" or n.get("origin") == "custom"]
    company = next((n for n in nodes if n.get("id") == "client:company"), None)
    if not company:
        return None
    rows = []
    for n in nodes:
        if n is company:
            continue
        d = str(n.get("definition") or n.get("def") or "").split("\n")[0][:160]
        rows.append(f"{n.get('group_name') or n.get('d') or ''}: {n.get('name')}" + (f" - {d}" if d else ""))
    return company.get("name"), str(company.get("definition") or "")[:600], rows[:60]


def _key(ctx, flows):
    raw = json.dumps([ctx, [(f.get("key"), f.get("narrative")) for f in flows]], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _path(cfg, key):
    d = Path(getattr(cfg, "UPLOAD_DIR", "./uploads")) / "_flow_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{key}.json"


def _one(llm, ctx, flow):
    name, summary, rows = ctx
    user = (f"Company: {name}\nSummary: {summary}\nCompany context (from its researched knowledge graph):\n- " + "\n- ".join(rows)
            + f"\n\nCycle: {flow.get('title')}\nGeneric narrative: {(flow.get('narrative') or '')[:400]}")
    text = (llm.complete_json(SYSTEM, user, max_tokens=600) or {}).get("narrative")
    if isinstance(text, str) and 15 <= len(text.strip()) <= 420:
        return " ".join(text.split())
    return None


def _generate(llm, ctx, flows):
    """One short call per cycle, in parallel (a single call for all seven took ~50 s)."""
    from concurrent.futures import ThreadPoolExecutor

    def safe(f):
        for attempt in (1, 2):  # an LLM now and then answers without valid JSON: try once more before keeping the default
            try:
                text = _one(llm, ctx, f)
                if text:
                    return f["key"], text
            except Exception as e:  # noqa: BLE001
                log.warning("cycle %s not tailored (attempt %s): %s", f.get("key"), attempt, e)
        return f["key"], None
    with ThreadPoolExecutor(max_workers=min(7, len(flows) or 1)) as ex:
        got = {k: v for k, v in ex.map(safe, flows) if v}
    return got if len(got) >= max(1, len(flows) // 2) else {}


def _work(cfg, llm, ctx, flows, key):
    try:
        got = _generate(llm, ctx, flows)
        if got:
            _path(cfg, key).write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
        else:
            _failed[key] = time.time()
    except Exception as e:  # noqa: BLE001 - defaults stay on screen
        log.warning("cycle tailoring failed: %s", e)
        _failed[key] = time.time()
    finally:
        with _lock:
            _jobs.pop(key, None)


def start(cfg, llm, graph, flows):
    """Begin (or find) the background rewrite for this company context. Returns the cache key, or None when not applicable."""
    ctx = company_context(graph)
    if not (ctx and llm and flows):
        return None
    key = _key(ctx, flows)
    if _path(cfg, key).exists():
        return key
    with _lock:
        recently_failed = time.time() - _failed.get(key, 0) < RETRY_AFTER_S
        if key not in _jobs and not recently_failed:
            _failed.pop(key, None)
            t = threading.Thread(target=_work, args=(cfg, llm, ctx, copy.deepcopy(flows), key), daemon=True)
            _jobs[key] = t
            t.start()
    return key


def apply(cfg, llm, graph, flows, wait=WAIT_S):
    """(flows, status). status: 'ready' company wording applied | 'pending' being written (poll again) | 'none' defaults, nothing to adapt
    or the rewrite failed. Never raises; on any problem the flows come back untouched."""
    try:
        key = start(cfg, llm, graph, flows)
        if not key:
            return flows, "none"
        p = _path(cfg, key)
        if not p.exists():
            with _lock:
                t = _jobs.get(key)
            if t:
                t.join(wait)
        if not p.exists():
            with _lock:
                running = key in _jobs
            return flows, ("pending" if running else "none")
        text = json.loads(p.read_text(encoding="utf-8"))
        out = []
        for f in flows:
            g = dict(f)
            if text.get(f.get("key")):
                g["narrative"] = text[f["key"]]
                g["tailored"] = True
            out.append(g)
        return out, "ready"
    except Exception as e:  # noqa: BLE001
        log.warning("cycle tailoring skipped: %s", e)
        return flows, "none"

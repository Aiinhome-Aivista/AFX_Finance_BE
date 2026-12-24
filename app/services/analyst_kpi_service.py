"""Daily KPIs + vector index for a published model.

The KPIs are recomputed from the uploaded records the first time they are requested each day (or when the data changes,
or on refresh), cached on disk, and a small per-day history is kept for trends. The vector index is built from the same
data and used by the analyst chat for retrieval.
"""
import datetime as dt
import json
import logging
import threading
from pathlib import Path

from . import analyst_kpis as ak
from . import vector_store as vs
from .analyst_chat_service import AnalystChatService

log = logging.getLogger(__name__)
HISTORY_DAYS = 60
_INDEXES = {}
_BUILDING = set()
_LOCK = threading.Lock()


class AnalystKpiService:
    def __init__(self, db, cfg, llm=None):
        self.chat = AnalystChatService(db, cfg, llm)
        self.dash = self.chat.dash
        self.cfg = cfg

    def _dir(self):
        d = Path(self.cfg.UPLOAD_DIR) / "_analyst_kpi_cache"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def context(self, user_id, role, workflow_id):
        wf, domain = self.dash.resolve_model(user_id, role, workflow_id)
        files, _ = self.dash._files(wf)
        return wf, domain, self.dash._fingerprint(wf, files)

    ENGINE = 2  # bump when the KPI definitions change so cached results are recomputed

    def kpis(self, user_id, role, workflow_id, refresh=False, today=None, as_of=None):
        wf, domain, fp = self.context(user_id, role, workflow_id)
        today = today or dt.date.today()
        suffix = f"_asof{as_of.isoformat()}" if as_of else ""
        cache = self._dir() / f"wf{int(wf['id'])}_{fp}_{today.isoformat()}{suffix}.json"
        if not refresh and cache.exists():
            try:
                cached = json.loads(cache.read_text(encoding="utf8"))
                if cached.get("engine") == self.ENGINE or not cached.get("kpis"):  # older cache files lack the value facts: recompute once
                    return cached
            except (OSError, ValueError):
                pass
        tables = self.chat._tables(wf)
        out = {"workflow_id": wf["id"], "model": domain.get("name"), "as_of": today.isoformat(),
               "computed_at": dt.datetime.now().isoformat(timespec="seconds"), "refreshes": "daily", "kpis": [], "tables": []}
        if not tables:
            out["note"] = "No readable tabular data has been uploaded for this published model yet."
            return out
        kpis, master = ak.compute(tables, today, as_of)
        sim = next(k for k in kpis if k["key"] == "similarity_scores")
        if master:
            vecs = self._dealer_vectors(tables, master)
            if len(vecs):
                ak.similarity_kpi(sim, vecs)
        index = self._start_index(wf, domain, fp, tables, kpis)
        out["kpis"] = kpis
        plain = {n: df for n, (_s, df) in tables.items()}
        out["value_facts"] = ak.value_facts(plain)
        oar = next((k for k in kpis if k["key"] == "oar" and k["status"] != "needs_data" and k["value"] is not None), None)
        if oar and oar.get("snapshot"):  # receivables for the working-capital KPI = the open-item OAR at the reporting date
            out["value_facts"]["total_ar"] = oar["value"]
        out["engine"] = self.ENGINE
        out["as_of_requested"] = as_of.isoformat() if as_of else None
        out["tables"] = [{"name": n, "rows": s["rows"]} for n, (s, _) in tables.items()]
        out["vector_index"] = {"chunks": len(index.chunks) if index else 0, "ready": index is not None, "kind": "hashed TF-IDF, cosine similarity"}
        out["history"] = self._history(wf, today, kpis) if not as_of else []
        try:
            for old in self._dir().glob(f"wf{int(wf['id'])}_*.json") if not as_of else ():
                if old != cache and not old.name.endswith("_history.json"):
                    old.unlink(missing_ok=True)
            cache.write_text(json.dumps(out, default=str), encoding="utf8")
        except OSError:
            log.warning("could not cache analyst KPIs", exc_info=True)
        return out

    def _history(self, wf, today, kpis):
        path = self._dir() / f"wf{int(wf['id'])}_history.json"
        try:
            hist = json.loads(path.read_text(encoding="utf8"))
        except (OSError, ValueError):
            hist = {}
        hist[today.isoformat()] = {k["key"]: k["value"] for k in kpis if k["value"] is not None}
        for day in sorted(hist)[:-HISTORY_DAYS]:
            hist.pop(day)
        try:
            path.write_text(json.dumps(hist), encoding="utf8")
        except OSError:
            pass
        return [{"date": d, **v} for d, v in sorted(hist.items())]

    # ------------------------------------------------------------------ vector index
    @staticmethod
    def _dealer_vectors(tables, master):
        name, ident = master
        df = tables[name][1].drop_duplicates(ident).head(400)
        cols = [c for c in df.columns if c != ident]
        chunks = [{"kind": "dealer", "source": name,
                   "text": f"Dealer {vs._cell(r[ident])} | " + " | ".join(f"{c}: {vs._cell(r[c])}" for c in cols if vs._cell(r[c]))}
                  for _, r in df.iterrows()]
        return vs.VectorIndex.build(chunks).mat if chunks else []

    def _build(self, wf, domain, fp, tables, kpis):
        key = (int(wf["id"]), fp)
        try:
            idx = vs.VectorIndex.build(vs.chunks_from_tables(tables, kpis, domain.get("name", "") if domain else ""))
            try:
                idx.save(vs.index_path(self.cfg.UPLOAD_DIR, wf["id"], fp))
            except OSError:
                log.warning("could not persist vector index", exc_info=True)
            if len(_INDEXES) > 8:
                _INDEXES.clear()
            _INDEXES[key] = idx
            return idx
        finally:
            with _LOCK:
                _BUILDING.discard(key)

    def _start_index(self, wf, domain, fp, tables, kpis):
        """The saved/loaded index if there is one; otherwise build it in the background so the KPIs are not held up."""
        key = (int(wf["id"]), fp)
        if key in _INDEXES:
            return _INDEXES[key]
        idx = vs.VectorIndex.load(vs.index_path(self.cfg.UPLOAD_DIR, wf["id"], fp))
        if idx is not None:
            _INDEXES[key] = idx
            return idx
        with _LOCK:
            if key not in _BUILDING:
                _BUILDING.add(key)
                threading.Thread(target=self._build, args=(wf, domain, fp, tables, kpis), daemon=True).start()
        return None

    def retrieve(self, user_id, role, workflow_id, question, k=6):
        """Top chunks for a question, building the index (and KPIs) if this data has none yet."""
        wf, domain, fp = self.context(user_id, role, workflow_id)
        key = (int(wf["id"]), fp)
        idx = _INDEXES.get(key)
        if idx is None:
            path = vs.index_path(self.cfg.UPLOAD_DIR, wf["id"], fp)
            idx = vs.VectorIndex.load(path)
            if idx is None:
                tables = self.chat._tables(wf)
                if not tables:
                    return []
                kpis, master = ak.compute(tables)
                idx = self._build(wf, domain, fp, tables, kpis)
            _INDEXES[key] = idx
        return idx.search(question, k=k)

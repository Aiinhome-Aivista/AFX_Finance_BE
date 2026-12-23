"""A small local vector store for the Data Analyst's RAG chat (numpy only, no model download, no external service).

Text is embedded with hashed TF-IDF (sublinear term frequency, word and word-pair features, L2-normalised), so retrieval
works offline and is deterministic. Chunks come from the uploaded data itself: a schema chunk per table, a profile chunk per
column, the rows (capped), and the daily KPI summaries. The index is persisted per (model, data fingerprint) and rebuilt
when the data changes.
"""
import functools
import hashlib
import json
import math
import re
from pathlib import Path

import numpy as np

DIM = 2048
MAX_ROW_CHUNKS = 6000
_TOKEN = re.compile(r"[a-z0-9_]+")
_STOP = frozenset("a an the of and or to in on for is are was were be by with what which who how many much show me give list "
                  "tell about from this that these those it its as at do does did can you i".split())


def tokens(text):
    words = [w for w in _TOKEN.findall(str(text).lower()) if w not in _STOP]
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


@functools.lru_cache(maxsize=200000)
def _slot(tok):
    h = int.from_bytes(hashlib.md5(tok.encode("utf8")).digest()[:8], "little")
    return h % DIM, 1.0 if (h >> 40) & 1 else -1.0


def _tf(text):
    v = np.zeros(DIM, dtype=np.float32)
    for t in tokens(text):
        i, s = _slot(t)
        v[i] += s
    return v


def _abs_tf(text):
    v = np.zeros(DIM, dtype=np.float32)
    for t in set(tokens(text)):
        v[_slot(t)[0]] = 1.0
    return v


class VectorIndex:
    def __init__(self, chunks, mat, idf):
        self.chunks, self.mat, self.idf = chunks, mat, idf

    @classmethod
    def build(cls, chunks):
        """chunks: list of {"text", "kind", "source", ...}."""
        n = max(len(chunks), 1)
        df = np.zeros(DIM, dtype=np.float32)
        raw = []
        for c in chunks:
            raw.append(_tf(c["text"]))
            df += _abs_tf(c["text"])
        idf = (np.log((1 + n) / (1 + df)) + 1.0).astype(np.float32)
        return cls(chunks, cls._weigh(np.array(raw, dtype=np.float32).reshape(len(chunks), DIM), idf), idf)

    @staticmethod
    def _weigh(m, idf):
        m = np.sign(m) * np.log1p(np.abs(m)) * idf
        norm = np.linalg.norm(m, axis=1, keepdims=True)
        norm[norm == 0] = 1.0
        return (m / norm).astype(np.float32)

    def embed(self, text):
        return self._weigh(_tf(text).reshape(1, DIM), self.idf)[0]

    def search(self, query, k=6, kinds=None, min_score=0.1):
        if not len(self.chunks):
            return []
        sims = self.mat @ self.embed(query)
        out = []
        for i in np.argsort(-sims)[: k * 4]:
            c = self.chunks[int(i)]
            if sims[i] < min_score:
                break
            if kinds and c.get("kind") not in kinds:
                continue
            out.append({**c, "score": round(float(sims[i]), 4)})
            if len(out) >= k:
                break
        return out

    def vectors_for(self, kind, source=None):
        idx = [i for i, c in enumerate(self.chunks) if c.get("kind") == kind and (source is None or c.get("source") == source)]
        return self.mat[idx] if idx else np.zeros((0, DIM), dtype=np.float32)

    # ---- persistence
    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path.with_suffix(".npz"), mat=self.mat, idf=self.idf)
        path.with_suffix(".json").write_text(json.dumps(self.chunks, default=str), encoding="utf8")

    @classmethod
    def load(cls, path):
        path = Path(path)
        try:
            z = np.load(path.with_suffix(".npz"))
            return cls(json.loads(path.with_suffix(".json").read_text(encoding="utf8")), z["mat"], z["idf"])
        except (OSError, ValueError, KeyError):
            return None


def _cell(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if hasattr(v, "date") and not isinstance(v, str):
        try:
            return str(v.date())
        except (AttributeError, ValueError):
            pass
    s = str(v).strip()
    return s[:80] if s else None


def chunks_from_tables(tables, kpis=None, domain=""):
    """tables: name -> (summary, DataFrame). Returns the chunk list to index."""
    out = []
    if domain:
        out.append({"kind": "domain", "source": "model", "text": f"Business domain: {domain}"})
    per_table = max(MAX_ROW_CHUNKS // max(len(tables), 1), 200)
    for name, (summary, df) in tables.items():
        cols = list(df.columns)
        out.append({"kind": "schema", "source": name,
                    "text": f"Table {name} has {len(df)} rows and columns: {', '.join(map(str, cols))}"})
        for c in cols:
            s = df[c].dropna()
            if not len(s):
                continue
            role = (summary.get("roles") or {}).get(c, "")
            if role == "measure":
                txt = f"Column {c} in {name} (numeric): total {s.sum():,.2f}, average {s.mean():,.2f}, min {s.min():,.2f}, max {s.max():,.2f}"
            elif str(s.dtype).startswith("datetime"):
                txt = f"Column {c} in {name} (dates) runs from {s.min().date()} to {s.max().date()}"
            else:
                vc = s.astype(str).value_counts()
                txt = f"Column {c} in {name} has {s.nunique()} distinct values; most common: " + ", ".join(f"{i} ({n})" for i, n in vc.head(8).items())
            out.append({"kind": "column", "source": name, "text": txt})
        step = max(len(df) // per_table, 1)
        for pos in range(0, len(df), step):
            row = df.iloc[pos]
            parts = [f"{c}: {_cell(row[c])}" for c in cols if _cell(row[c])]
            if parts:
                out.append({"kind": "row", "source": name, "row": int(pos) + 1, "text": f"[{name} row {pos + 1}] " + " | ".join(parts)})
    for k in kpis or []:
        if k.get("status") in ("available", "partial"):
            det = "; ".join(f"{d['label']}: {d.get('share', d.get('count', d.get('value', '')))}" for d in k.get("detail", [])[:10])
            out.append({"kind": "kpi", "source": k["key"], "text": f"KPI {k['name']} = {k['display']}. {k.get('formula', '')}. {det}"})
    return out


def index_path(root, wf_id, fingerprint):
    safe = re.sub(r"[^A-Za-z0-9]", "", str(fingerprint))[:24]
    return Path(root) / "_vector_store" / f"wf{int(wf_id)}_{safe}"

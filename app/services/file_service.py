"""Upload, validate, store and process telemetry files. Gate: only after the ontology is finalized."""
import hashlib
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from werkzeug.utils import secure_filename

from ..db import open_session
from ..errors import ConflictError, NotFoundError, PayloadTooLarge, ValidationError
from ..repositories.files import FileRepository
from ..repositories.reference import ReferenceRepository
from .graph_service import GraphService
from .parsers import ALLOWED_EXT, PARSERS, FileRejected, sniff
from .telemetry_service import map_terms
from .workflow_service import WorkflowService

log = logging.getLogger(__name__)
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="telemetry")


def _public(f, job=None):
    out = {"id": f["id"], "name": f["original_name"], "ext": f["ext"], "size_bytes": f["size_bytes"], "status": f["status"], "error": f["error"],
           "graph_version": f"KG{f['graph_version_number']}", "metadata": f["metadata"], "stage": f.get("stage", "business_data"), "created_at": f["created_at"], "processed_at": f["processed_at"]}
    if job:
        out["job"] = {"status": job["status"], "started_at": job["started_at"], "finished_at": job["finished_at"], "error": job["error"]}
    return out


class FileService:
    def __init__(self, db, cfg):
        self.db, self.cfg = db, cfg
        self.files = FileRepository(db)
        self.wfs = WorkflowService(db)

    def _dir(self, user_id):
        d = Path(self.cfg.UPLOAD_DIR) / str(user_id)
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ------------------------------------------------------------------ upload
    def upload(self, user_id, domain, storage, stage="business_data", wf=None):
        from flask import g
        g_wf = wf or getattr(g, "_active_wf", None)
        wf = g_wf or self.wfs.get_wf(user_id, domain, required=False)
        if not wf:
            self.wfs.start(user_id, domain)
            wf = self.wfs.get_wf(user_id, domain, required=True)
        if not storage or not storage.filename:
            raise ValidationError("No file was provided.")
        original = secure_filename(storage.filename) or "upload"
        ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
        if stage == "telemetry" and ext != "csv":
            raise ValidationError("Only .csv files are supported for live telemetry ingestion.")
        if ext not in ALLOWED_EXT:
            raise ValidationError(f"Unsupported file type '.{ext}'. Allowed: {', '.join(sorted(e.upper() for e in ALLOWED_EXT))}.")
        stored = f"{uuid.uuid4().hex}.{ext}"
        path = self._dir(user_id) / stored
        max_bytes = self.cfg.MAX_UPLOAD_MB * 1024 * 1024
        h, size = hashlib.sha256(), 0
        try:
            with open(path, "wb") as out:
                while True:
                    chunk = storage.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise PayloadTooLarge(f"The file is larger than the {self.cfg.MAX_UPLOAD_MB} MB limit.")
                    h.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise ValidationError("The file is empty.")
            try:
                sniff(path, ext)
            except FileRejected as e:
                raise ValidationError(str(e))
        except Exception:
            path.unlink(missing_ok=True)
            raise
        latest_v = self.db.one("SELECT MAX(version_number) as m FROM user_graph_versions WHERE workflow_id=%s", (wf["id"],))
        ver_num = latest_v["m"] if latest_v and latest_v.get("m") else (wf.get("finalized_version_number") or 0)
        fid = self.files.create(user_id, wf["id"], domain["id"], ver_num, original, stored, ext, size, h.hexdigest(), stage=stage)
        try:
            if path.exists():
                self.files.save_content(fid, path.read_bytes())
        except Exception:
            pass
        self.files.create_job(fid, user_id)
        if self.cfg.PROCESSING_MODE == "sync":
            process_file(self.db, self.cfg, fid)
        else:
            _POOL.submit(_process_in_thread, self.cfg, fid)

        ingest_res = None
        if stage == "telemetry" and ext == "csv":
            try:
                from app.services.workspace_db_service import WorkspaceDbService
                ws_svc = WorkspaceDbService(self.db, self.cfg)
                m_name = wf.get("name") or ""
                ingest_res = ws_svc.ingest_csv(user_id, wf["id"], m_name, path, original)
                log.info("CSV telemetry ingested into workspace database: %s", ingest_res)
            except Exception as ex:
                log.warning("Workspace DB ingestion error for file %s: %s", original, ex)

        out = self.detail(user_id, fid)
        if ingest_res:
            out["ingest_summary"] = ingest_res
        return out

    # ------------------------------------------------------------------ read / delete
    def list(self, user_id, domain, stage=None, wf=None):
        from flask import g
        g_wf = wf or getattr(g, "_active_wf", None)
        wf = g_wf or self.wfs.get_wf(user_id, domain)
        if not wf:
            return []
        return [_public(f, self.files.job_for_file(f["id"])) for f in self.files.list(user_id, wf["id"], stage=stage)]

    def detail(self, user_id, file_id):
        f = self.files.get(user_id, file_id)
        if not f:
            raise NotFoundError("File not found.")
        job = self.files.job_for_file(file_id)
        out = _public(f, job)
        out["preview"] = f["preview"]
        out["mapping"] = (job or {}).get("result", {}) and (job["result"] or {}).get("mapping")
        return out

    def delete(self, user_id, file_id):
        f = self.files.get(user_id, file_id)
        if not f:
            raise NotFoundError("File not found.")
        if f["status"] == "processing":
            raise ConflictError("The file is being processed. Try again in a moment.")
        self.files.delete(user_id, file_id)
        (self._dir(user_id) / f["stored_name"]).unlink(missing_ok=True)
        from .ontology_state_service import schedule_data_rebuild
        schedule_data_rebuild(self.db, self.cfg, user_id, f["workflow_id"])


# ---------------------------------------------------------------------- processing (runs in a worker or inline)
def _process_in_thread(cfg, file_id):
    db = open_session(cfg)
    try:
        process_file(db, cfg, file_id)
    except Exception:  # pragma: no cover
        log.exception("telemetry worker crashed")
    finally:
        db.close()


def process_file(db, cfg, file_id):
    files = FileRepository(db)
    f = files.get_system(file_id)
    job = files.job_for_file(file_id)
    files.update_job(job["id"], "running")
    files.set_status(file_id, "processing")
    path = Path(cfg.UPLOAD_DIR) / str(f["user_id"]) / f["stored_name"]
    if not path.exists():
        blob = files.get_content(file_id)
        if blob:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
    elif path.exists():
        # Backfill MySQL blob if missing
        try:
            if not files.get_content(file_id):
                files.save_content(file_id, path.read_bytes())
        except Exception:
            pass
    conv = db.one("SELECT id FROM conversations WHERE workflow_id=%s", (f["workflow_id"],))
    if conv:
        from ..repositories.conversations import ConversationRepository
        ConversationRepository(db).add_message(
            conv["id"],
            "assistant",
            f"Reading your data and doing a deep dive into \"{f['original_name']}\". Parsing schemas, formulas, and dimensions now.",
            kind="telemetry"
        )
    try:
        parsed = PARSERS[f["ext"]](path)
        # map against the exact finalized graph version this file was uploaded for
        wf = WorkflowRow(db, f["workflow_id"])
        gs = GraphService(db)
        try:
            state = gs.state_of(f["user_id"], wf.row, wf.domain, f.get("graph_version_number") or 0)
        except Exception:
            state = gs.state_of(f["user_id"], wf.row, wf.domain, 0)
        refs = ReferenceRepository(db).nodes_by_keys([k for k, n in state.nodes.items() if n["origin"] == "reference"])
        mapping = map_terms(state, parsed["terms"], parsed["text"], {r["node_key"]: r["canon_attributes"] for r in refs})
        files.set_status(file_id, "processed", None, parsed["metadata"], parsed["preview"])
        files.update_job(job["id"], "succeeded", None, {"mapping": mapping})
        if (f.get("stage") or "business_data") == "business_data":
            from .ontology_state_service import schedule_data_rebuild
            schedule_data_rebuild(db, cfg, f["user_id"], f["workflow_id"])  # kg_temp_2, from KG 0 only

        # Multi-Track Intelligence Pipeline: Trigger JSON DB Store, Guardrails, KPI Selection & RAG
        if f["ext"] in ("csv", "tsv", "xlsx", "xls"):
            try:
                from .telemetry_pipeline_service import TelemetryIngestionService
                from ..llm.providers import build_provider
                try:
                    pipeline_llm = build_provider(cfg)
                except Exception:
                    pipeline_llm = None
                pipeline_svc = TelemetryIngestionService(db, cfg, pipeline_llm)
                slug = wf.domain.get("slug") or "finance"
                pipeline_svc.process_telemetry_upload(
                    user_id=f["user_id"],
                    workflow_id=f["workflow_id"],
                    slug=slug,
                    file_path=path,
                    file_name=f["original_name"],
                    ext=f["ext"]
                )
            except Exception as pe:
                log.warning("Telemetry intelligence pipeline background execution: %s", pe)

        if conv:
            from ..repositories.conversations import ConversationRepository
            matched_n = mapping.get("stats", {}).get("matched_terms", 0)
            total_n = mapping.get("stats", {}).get("terms", 0)
            entities_n = mapping.get("stats", {}).get("entities_touched", 0)
            ConversationRepository(db).add_message(
                conv["id"],
                "assistant",
                f"Deep dive complete for \"{f['original_name']}\". Analyzed {total_n} fields and mapped {matched_n} data points across {entities_n} entities. All set for Gap Analysis.",
                kind="telemetry"
            )
    except FileRejected as e:
        files.set_status(file_id, "failed", str(e))
        files.update_job(job["id"], "failed", str(e))
    except Exception as e:
        log.exception("processing failed for file %s", file_id)
        msg = f"Processing failed ({type(e).__name__}). The file could not be parsed."
        files.set_status(file_id, "failed", msg)
        files.update_job(job["id"], "failed", msg)


class WorkflowRow:
    """Loads the workflow + domain for a background job (no request context available)."""

    def __init__(self, db, workflow_id):
        self.row = db.one("SELECT * FROM workflows WHERE id=%s", (workflow_id,))
        from ..db import jload
        self.row["selected_blocks"] = jload(self.row.get("selected_blocks"))
        self.domain = db.one("SELECT * FROM domains WHERE id=%s", (self.row["domain_id"],))

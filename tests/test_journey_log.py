from app.services import journey_log as jl


class FakeDb:
    def __init__(self, audit=(), questions=(), proposals=()):
        self.audit, self.questions, self.proposals = list(audit), list(questions), list(proposals)

    def query(self, sql, params=()):
        if "audit_logs" in sql:
            return self.audit
        if "chat_questions" in sql:
            return self.questions
        if "change_proposals" in sql:
            return self.proposals
        return []


def kg(extra=None):
    nodes = [{"key": "ar", "name": "Receivables", "definition": "Money owed"},
             {"key": "client:company", "id": "client:company", "name": "JK Tyre", "kind": "client", "group_name": "Company"},
             {"key": "client:seg1", "id": "client:seg1", "name": "Truck Tyres", "kind": "client", "group_name": "Segments"}]
    return {"nodes": nodes, "edges": [{"source": "client:seg1", "target": "ar", "label": "informs"}], "company": "JK Tyre",
            "sources": ["https://www.jktyre.com/investor/"], "generated_at": "2026-12-01T10:00:00",
            "research": {"website": "https://www.jktyre.com", "report": "https://www.jktyre.com/ar.pdf", "sources": ["https://www.jktyre.com/about"]}, **(extra or {})}


def test_not_finalized_until_the_finalize_page_was_used():
    db = FakeDb()  # no finalize event, even though workflows.finalized_version_number may be set by publishing
    out = jl.build(db, 1, {"kg_0": kg(), "selected_base_template": None}, {"qa_list": [], "uploaded_files_list": [{"id": 1, "original_name": "a.csv", "size_bytes": 10}]},
                   [5], ["planning"], ["JK"], False)
    assert out["finalized"] is False and out["status_key"] == "in_progress"
    assert out["status_text"].startswith("In Progress — Currently on Data Input")
    assert out["steps"][4]["done"] is False and out["steps"][4]["finalized_at"] is None


def test_finalized_after_step_five_and_reopen_undoes_it():
    ev = {"action": "ontology.finalize", "entity_id": "planning", "created_at": "2026-12-20T09:00:00"}
    out = jl.build(FakeDb(audit=[ev]), 1, {"kg_0": kg(), "selected_base_template": "kg_temp_2"}, {"qa_list": [], "uploaded_files_list": []},
                   [5], ["planning"], ["JK"], False)
    assert out["finalized"] and out["status_text"] == jl.FINAL_TEXT
    assert out["steps"][4]["template"] == "kg_temp_2" and out["steps"][4]["finalized_at"] == "2026-12-20T09:00:00"
    re = {"action": "ontology.reopen", "entity_id": "planning", "created_at": "2026-12-21T09:00:00"}
    out = jl.build(FakeDb(audit=[re, ev]), 1, {"kg_0": kg()}, {"qa_list": [], "uploaded_files_list": []}, [5], ["planning"], ["JK"], False)
    assert not out["finalized"]


def test_company_step_lists_urls_scope_and_added_nodes():
    s = jl.company_step({"kg_0": kg(), "client_company_profile": {"name": "JK Tyre & Industries"}}, True, {})
    urls = [x["url"] for x in s["sources"]]
    assert "https://www.jktyre.com/ar.pdf" in urls and "https://www.jktyre.com/investor/" in urls
    assert next(x for x in s["sources"] if x["url"].endswith("ar.pdf"))["kind"] == "Annual report (PDF)"
    assert s["scope"] == "All Models" and s["nodes_added"] == 2 and "Truck Tyres" in s["node_names"] and s["edges_added"] == 1
    assert s["company"] == "JK Tyre & Industries"


def test_review_step_counts_resolved_and_pending():
    ws = {"kg_0": {"nodes": [{"key": "ar", "name": "Receivables"}], "edges": []},
          "kg_temp_1": {"nodes": [{"key": "ar", "name": "Receivables", "definition": "Owed by customers"}], "edges": []},
          "kg_temp_2": {"nodes": [{"key": "ar", "name": "Receivables"}, {"key": "x", "name": "Open Items"}], "edges": []},
          "review_comments": {"node:ar": {"choice": "kg_temp_1", "note": "Business wording", "updated_at": "2026-12-22T10:00:00"}}}
    s = jl.review_step(ws)
    assert s["differences"] == 2 and s["resolved"] == 1 and s["pending"] == 1
    assert s["decisions"][0]["decision"] == "Accepted Business Input" and s["decisions"][0]["note"] == "Business wording"
    assert s["pending_items"] == ["Open Items"]


def test_business_step_counts_answered_skipped_waiting():
    qs = [{"question_text": "Q1", "answer_text": "A1", "status": "answered", "topic": "t", "created_at": None, "answered_at": None},
          {"question_text": "Q2", "answer_text": None, "status": "skipped", "topic": "t", "created_at": None, "answered_at": None},
          {"question_text": "Q3", "answer_text": None, "status": "asked", "topic": "t", "created_at": None, "answered_at": None}]
    s = jl.business_step(FakeDb(questions=qs), {}, [5])
    assert (s["asked"], s["answered"], s["skipped"], s["waiting"]) == (3, 1, 1, 1)


def test_data_step_maps_entities_per_file():
    ws = {"kg_temp_2": {"nodes": [{"name": "Receivables", "data_sources": [{"file": "a.csv", "columns": ["DMBTR"]}]}]}}
    s = jl.data_step({"uploaded_files_list": [{"id": 1, "original_name": "a.csv", "size_bytes": 2048}]}, ws)
    assert s["files_count"] == 1 and s["files"][0]["mapped_entities"] == ["Receivables"] and s["total_bytes"] == 2048


def test_uploads_are_split_by_the_page_they_came_from():
    files = [{"id": i, "original_name": f"d{i}.csv", "size_bytes": 10, "stage": "business_data"} for i in range(8)]
    files += [{"id": 100 + i, "original_name": f"t{i}.csv", "size_bytes": 20, "stage": "telemetry"} for i in range(22)]
    entry = {"uploaded_files_list": files}
    d = jl.data_step(entry, {})
    f = jl.finalize_step(False, None, {}, entry)
    assert d["files_count"] == 8 and f["files_count"] == 22 and d["total_bytes"] == 80 and f["total_bytes"] == 440
    assert {x["step"] for x in d["files"]} == {"data_input"} and {x["step"] for x in f["files"]} == {"finalize"}
    assert jl.finalize_step(False, None, {}, {"uploaded_files_list": files[:8]})["files_count"] == 0

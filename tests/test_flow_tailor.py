"""Operational-cycle cards: company wording keeps keys/steps, falls back to defaults, refreshes when the research changes."""
from types import SimpleNamespace

from app.services import flow_tailor as T

import pytest


@pytest.fixture(autouse=True)
def _clean_state():
    T._failed.clear()
    yield
    T._failed.clear()


FLOWS = [{"key": f"f{i}", "title": f"Cycle {i}", "narrative": f"Generic step A → Generic step B → Generic step C {i}", "steps": ["a", "b"], "ids": ["a", "b"], "step_count": 2} for i in range(1, 8)]


def graph(extra=""):
    return {"nodes": [{"id": "client:company", "name": "JK Tyre", "role": "client", "definition": "Tyre maker" + extra},
                      {"id": "client:o1", "name": "Truck-Bus Radials", "role": "client", "group_name": "Products", "definition": "TBR range"},
                      {"id": "base1", "name": "Ledger", "role": "core"}], "edges": []}


class LLM:
    def __init__(self, bad=False, slow=0):
        self.calls, self.bad, self.slow = 0, bad, slow

    def complete_json(self, system, user, max_tokens=0):
        import time
        self.calls += 1
        assert "JK Tyre" in user and "Truck-Bus Radials" in user and "Ledger" not in user   # only company context goes in
        if self.slow:
            time.sleep(self.slow)
        if self.bad:
            raise RuntimeError("llm down")
        title = user.split("Cycle: ")[1].split("\n")[0]
        return {"narrative": f"JK Tyre {title} → TBR radials → dealer channel"}


def cfg(tmp_path):
    return SimpleNamespace(UPLOAD_DIR=str(tmp_path))


def test_tailored_text_keeps_keys_steps_and_is_cached(tmp_path):
    llm = LLM()
    out, status = T.apply(cfg(tmp_path), llm, graph(), FLOWS, wait=10)
    assert status == "ready" and llm.calls == 7                      # one short call per cycle
    assert [f["key"] for f in out] == [f["key"] for f in FLOWS] and [f["steps"] for f in out] == [f["steps"] for f in FLOWS]
    assert all("JK Tyre" in f["narrative"] and f["tailored"] for f in out) and FLOWS[0]["narrative"].startswith("Generic")
    out2, status2 = T.apply(cfg(tmp_path), llm, graph(), FLOWS, wait=10)
    assert status2 == "ready" and llm.calls == 7 and out2 == out      # second view comes from the cache


def test_research_again_refreshes_wording(tmp_path):
    llm = LLM()
    T.apply(cfg(tmp_path), llm, graph(), FLOWS, wait=10)
    T.apply(cfg(tmp_path), llm, graph(" with new facts"), FLOWS, wait=10)
    assert llm.calls == 14


def test_slow_rewrite_reports_pending_then_ready(tmp_path):
    llm = LLM(slow=0.6)
    out, status = T.apply(cfg(tmp_path), llm, graph(), FLOWS, wait=0.05)
    assert status == "pending" and out == FLOWS                        # defaults now, the page polls
    import time
    for _ in range(40):
        time.sleep(0.1)
        out, status = T.apply(cfg(tmp_path), llm, graph(), FLOWS, wait=0.05)
        if status == "ready":
            break
    assert status == "ready" and all(f.get("tailored") for f in out)


def test_falls_back_to_defaults(tmp_path):
    assert T.apply(cfg(tmp_path), None, graph(), FLOWS) == (FLOWS, "none")                      # no LLM
    assert T.apply(cfg(tmp_path), LLM(), {"nodes": []}, FLOWS) == (FLOWS, "none")               # no researched company
    out, status = T.apply(cfg(tmp_path), LLM(bad=True), graph(), FLOWS, wait=10)
    assert (out, status) == (FLOWS, "none")                                                     # LLM failure


def test_a_flaky_answer_is_retried_once(tmp_path):
    class Flaky(LLM):
        def complete_json(self, system, user, max_tokens=0):
            if "Cycle 3" in user and not getattr(self, "failed", False):
                self.failed = True
                raise RuntimeError("The model did not return JSON.")
            return super().complete_json(system, user, max_tokens)
    out, status = T.apply(cfg(tmp_path), Flaky(), graph(), FLOWS, wait=10)
    assert status == "ready" and all(f.get("tailored") for f in out)

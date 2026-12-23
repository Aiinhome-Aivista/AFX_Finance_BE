from app.services import company_search as cs


def fresh():
    cs._CACHE.clear()


def test_short_or_blank_queries_send_nothing():
    fresh()
    def boom(q): raise AssertionError("must not be called")
    assert cs.search("a", [boom]) == [] and cs.search("   ", [boom]) == [] and cs.search(None, [boom]) == []


def test_results_are_merged_by_official_name_and_capped():
    fresh()
    a = lambda q: [{"name": "Tata Motors Ltd", "symbol": "TATAMOTORS", "exchange": "India", "source": "s"}]
    b = lambda q: [{"name": "tata motors ltd", "symbol": "TTM", "exchange": "NYSE", "source": "y"}] + \
                  [{"name": f"Tata {i}", "symbol": "", "exchange": "", "source": "y"} for i in range(20)]
    out = cs.search("tata", [a, b])
    assert out[0] == {"name": "Tata Motors Ltd", "symbol": "TATAMOTORS", "exchange": "India"}
    assert len(out) == cs.LIMIT and len({o["name"].lower() for o in out}) == len(out)


def test_a_failing_source_is_skipped_and_an_outage_is_not_cached():
    fresh()
    def down(q): raise RuntimeError("503")
    ok = lambda q: [{"name": "Infosys Limited", "symbol": "INFY", "exchange": "India", "source": "s"}]
    assert [o["name"] for o in cs.search("infosys", [down, ok])] == ["Infosys Limited"]
    assert cs.search("nothing", [down, down]) == []
    calls = []
    def later(q): calls.append(q); return [{"name": "Nothing Corp", "symbol": "", "exchange": "", "source": "y"}]
    assert cs.search("nothing", [later])[0]["name"] == "Nothing Corp" and calls  # the outage was not remembered


def test_results_are_cached_per_query():
    fresh()
    calls = []
    def src(q): calls.append(q); return [{"name": "Wipro Limited", "symbol": "WIPRO", "exchange": "India", "source": "s"}]
    cs.search("Wipro", [src]); cs.search("  wipro ", [src])
    assert len(calls) == 1

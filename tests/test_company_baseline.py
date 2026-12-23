import json
from types import SimpleNamespace

from lxml import html as lhtml

from app.services import company_baseline as cb

DOCS = [{"id": 0, "url": "https://www.acme.com/investors/ar-2025.pdf", "kind": "annual_report",
         "text": "Highlights. Revenue from operations for FY 2024-25 was Rs 1,04,500 crore, up 9%. Employees: 1,25,000. Our finance team of 310 people. Other text."},
        {"id": 1, "url": "https://www.acme.com/investors", "kind": "page", "text": "Revenue FY 2023-24 USD 11,200 million. Days sales outstanding 41."}]


def metric(**kw):
    return {"value": 104500, "unit": "crore", "doc": 0, "quote": "Revenue from operations for FY 2024-25 was Rs 1,04,500 crore", **kw}


def test_a_figure_is_kept_only_when_its_quote_is_in_the_document_and_has_the_number():
    assert cb.grounded(metric(), DOCS)
    assert not cb.grounded(metric(quote="Revenue from operations was Rs 9,99,999 crore"), DOCS)  # sentence not in the document
    assert not cb.grounded(metric(value=104000), DOCS)                                          # number not in the sentence
    assert not cb.grounded(metric(doc=7), DOCS) and not cb.grounded(metric(value=0), DOCS)
    assert not cb.grounded({"value": 5}, DOCS)


def test_figures_stay_in_the_reporting_currency_and_only_the_unit_is_normalised():
    assert cb.native("revenueM", 16384, "crore", "INR") == 16384            # Rs crore stays crore
    assert cb.native("revenueM", 1.2, "billion", "INR") == 120              # 1.2 bn rupees = 120 crore
    assert cb.native("revenueM", 11200, "million", "USD") == 11200          # other currencies: millions
    assert cb.native("fteCostK", 2400000, "", "INR") == 2400 and cb.native("dso", 41, "", "INR") == 41
    assert cb.native("financeFtes", 2, "thousand", "INR") == 2000 and cb.native("revenueM", 1, "furlong", "INR") is None


def test_grounding_ignores_spacing_commas_and_decimals():
    doc = [{"text": "Revenue from operations  " + chr(10) + " for FY 2025-26 : \u20b9 16,384.5 crore"}]
    assert cb.grounded({"value": 16384.5, "doc": 0, "quote": "Revenue from operations for FY 2025-26: Rs 16,384.5 crore"}, doc) is False  # \u20b9 vs Rs differ
    assert cb.grounded({"value": 16384.5, "doc": 0, "quote": "Revenue from operations for FY 2025-26 : \u20b9 16,384.5 crore"}, doc)
    assert cb.grounded({"value": 16384.5, "doc": 0, "quote": "revenue from operations for fy 2025-26 \u20b9 16,384.5 crore"}, doc)


def test_a_year_is_kept_with_one_verified_figure_and_nothing_is_converted():
    ai = {"years": [
        {"label": "FY 2025-26", "period_end": "2026-03-31", "currency": "INR", "metrics": {
            "revenueM": metric(value=16384, quote="Revenue from operations for FY 2024-25 was Rs 1,04,500 crore"),  # number not in quote -> dropped
            "financeFtes": {"value": 310, "unit": "", "doc": 0, "quote": "Our finance team of 310 people"}}},
        {"label": "FY 2024-25", "period_end": "2025-03-31", "currency": "INR", "metrics": {"revenueM": metric(), "bogus": metric()}},
        {"label": "FY 2023-24", "currency": "INR", "metrics": {"revenueM": metric()}}]}   # no period_end -> derived from the label
    years = cb.build_years(ai, DOCS)
    assert [y["label"] for y in years] == ["FY 2025-26", "FY 2024-25", "FY 2023-24"]
    assert years[0]["period_end"] == "2026-03-31" and set(years[0]["drivers"]) == {"financeFtes"}
    r = years[1]["drivers"]["revenueM"]
    assert r["value"] == 104500 and r["converted"] is False and years[1]["money_unit"] == "\u20b9 Cr"
    assert r["original"] == {"value": 104500.0, "unit": "crore", "currency": "INR"} and "fx" not in years[1]
    assert years[2]["period_end"] == "2024-03-31"


def test_links_stay_on_the_company_domain_and_prefer_investor_pages_and_reports():
    doc = lhtml.fromstring('<a href="/investors">Investor relations</a><a href="https://blog.other.com/acme-revenue">News</a>'
                           '<a href="/files/annual-report-2025.pdf">Annual Report</a><a href="/careers">Careers</a>')
    pages, pdfs = cb.candidate_links("https://www.acme.com/", doc, "https://www.acme.com/")
    assert pages == ["https://www.acme.com/investors"] and pdfs == ["https://www.acme.com/files/annual-report-2025.pdf"]
    assert cb.same_site("https://ir.acme.co.uk/x", "https://www.acme.co.uk") and not cb.same_site("https://acme.evil.com", "https://acme.com")


def test_excerpt_keeps_the_text_around_the_keywords_within_the_limit():
    text = "x " * 5000 + "Total revenue was 500 million. " + "y " * 5000
    e = cb.excerpt(text, 1000)
    assert "Total revenue was 500 million" in e and len(e) <= 1000


class LLM:
    def __init__(self, out): self.out, self.calls = out, 0
    def complete_json(self, system, user, max_tokens):
        self.calls += 1
        assert "excerpts" in user and "ONLY" in system
        return self.out


def test_lookup_end_to_end_with_caching_and_honest_empty_results(tmp_path):
    cfg = SimpleNamespace(UPLOAD_DIR=str(tmp_path))
    ai = {"years": [{"label": "FY 2024-25", "period_end": "2025-03-31", "currency": "INR", "metrics": {"revenueM": metric()}}]}
    llm = LLM(ai)
    kw = dict(collect=lambda site: DOCS, site_of=lambda n: "https://93.184.216.34/")
    out = cb.lookup("Acme Ltd", cfg, llm, **kw)
    assert out["status"] == "found" and out["years"][0]["drivers"]["revenueM"]["value"] == 104500
    assert out["sources"] == ["https://www.acme.com/investors/ar-2025.pdf"]
    calls = llm.calls  # a single model call per lookup
    assert calls == 1 and cb.lookup("acme ltd", cfg, llm, **kw)["cached"] is True and llm.calls == calls
    # nothing verifiable -> no data (and not cached); no site -> says so; no LLM -> unavailable; never a made-up number
    nothing = cb.lookup("Beta Co", cfg, LLM({"years": [{"label": "x", "period_end": "2025-03-31", "currency": "USD", "metrics": {"revenueM": {"value": 5, "doc": 0, "quote": "invented 5", "unit": "million"}}}]}), **kw)
    assert nothing["status"] == "no_data" and nothing["years"] == []
    assert cb.lookup("Gamma", cfg, llm, collect=lambda s: DOCS, site_of=lambda n: None)["status"] == "no_official_site"
    assert cb.lookup("Delta", cfg, None, **kw)["status"] == "unavailable"


def test_brand_is_matched_against_the_domain_but_a_domain_is_never_built_from_the_legal_name():
    assert cb.looks_like("www.jktyre.com", "JK Tyre & Industries Ltd")
    assert cb.looks_like("tatamotors.com", "Tata Motors Limited")
    assert not cb.looks_like("jk.nic.in", "JK Tyre & Industries Ltd") and not cb.looks_like("remove.bg", "JK Tyre & Industries Ltd")


def test_official_site_uses_web_search_and_skips_aggregators(monkeypatch):
    monkeypatch.setattr(cb, "_screener_site", lambda n: None)
    monkeypatch.setattr(cb, "_wikidata_site", lambda n: None)
    monkeypatch.setattr(cb.cr, "is_public_url", lambda u: True)
    hits = [{"url": "https://en.wikipedia.org/wiki/JK_Tyre", "title": ""}, {"url": "https://jk.nic.in/", "title": ""},
            {"url": "https://www.jktyre.com/investors/annual-report", "title": ""}]
    assert cb.official_site("JK Tyre & Industries Ltd", search=lambda q: hits) == "https://www.jktyre.com/"
    assert cb.official_site("JK Tyre & Industries Ltd", search=lambda q: []) is None


def test_a_figure_without_the_models_quote_is_verified_by_finding_it_next_to_the_measure_name():
    docs = [{"id": 0, "kind": "page", "text": "Chairman. Our revenue from operations rose to \u20b9 16,384 crore in FY 2025-26. " + "x " * 120 + "Capacity 210 lakh tyres."}]
    ok = {"value": 16384, "unit": "crore", "doc": 0}
    assert cb.grounded(ok, docs, "revenueM") and "16,384 crore" in ok["quote"]
    assert not cb.grounded({"value": 16385, "unit": "crore", "doc": 0}, docs, "revenueM")      # number not in the document
    assert not cb.grounded({"value": 210, "unit": "", "doc": 0}, docs, "revenueM")             # present, but not next to "revenue"
    assert not cb.grounded({"value": 210, "unit": "", "doc": 0}, docs, "financeFtes")          # no quote, no safe context -> refused


def test_benchmarks_complete_all_fifteen_drivers_scaled_to_revenue_with_a_clean_fte_split():
    b = cb.benchmark_values(16384, "manufacturing")
    assert set(b) == set(cb.METRICS) - {"revenueM"} and all(v > 0 for v in b.values())
    assert b["apFtes"] + b["arFtes"] + b["closeFtes"] + b["planFtes"] == b["financeFtes"]
    assert cb.benchmark_values(16384)["financeFtes"] > cb.benchmark_values(800)["financeFtes"] >= 4
    assert cb.benchmark_values(16384, "manufacturing") == b                       # deterministic
    for total in range(4, 400):
        assert sum(cb._split(total, (0.32, 0.20, 0.30, 0.18))) == total and min(cb._split(total, (0.32, 0.20, 0.30, 0.18))) >= 1


def test_year_mixes_official_figures_calculated_ratios_and_tagged_benchmarks():
    doc = [{"id": 0, "url": "https://www.acme.com/ar.pdf", "kind": "annual_report",
            "text": "Revenue from operations 16,384 crore. Trade receivables 1,500 crore. Allowance for expected credit loss 49 crore."}]
    ai = {"sector": "manufacturing", "years": [{"label": "FY 2025-26", "period_end": "2026-03-31", "currency": "INR", "metrics": {
        "revenueM": {"value": 16384, "unit": "crore", "doc": 0}, "tradeReceivables": {"value": 1500, "unit": "crore", "doc": 0},
        "eclAllowance": {"value": 49, "unit": "crore", "doc": 0}}}]}
    y = cb.build_years(ai, doc)[0]
    d = y["drivers"]
    assert len(d) == 15 and all(d[k]["value"] > 0 for k in d)
    assert d["revenueM"]["sourceType"] == "official" and d["revenueM"]["source_url"].endswith("ar.pdf")
    assert d["dso"]["sourceType"] == "official" and d["dso"]["derived"] and abs(d["dso"]["value"] - 1500 / 16384 * 365) < 0.1
    assert abs(d["badDebtPct"]["value"] - 49 / 16384 * 100) < 0.01
    assert {k for k, v in d.items() if v["sourceType"] == "benchmark"} == set(cb.METRICS) - {"revenueM", "dso", "badDebtPct"}
    assert "source_url" not in d["financeFtes"] and "official revenue" in d["financeFtes"]["basis"]


def test_no_benchmarks_without_an_official_revenue_or_for_non_rupee_reporters():
    ai = {"years": [{"label": "FY 2025-26", "period_end": "2026-03-31", "currency": "USD", "metrics": {"revenueM": metric()}}]}
    assert set(cb.build_years(ai, DOCS)[0]["drivers"]) == {"revenueM"}
    ai = {"years": [{"label": "FY 2025-26", "period_end": "2026-03-31", "currency": "INR", "metrics": {"financeFtes": {"value": 310, "unit": "", "doc": 0, "quote": "Our finance team of 310 people"}}}]}
    assert set(cb.build_years(ai, DOCS)[0]["drivers"]) == {"financeFtes"}


def test_models_that_omit_doc_quote_or_use_day_first_dates_are_still_handled_and_invented_numbers_are_not():
    docs = [{"id": 0, "url": "https://www.acme.com/a", "kind": "page", "text": "intro"},
            {"id": 1, "url": "https://www.acme.com/ar.pdf", "kind": "annual_report", "text": "Consolidated revenues increased by 11% to \u20b916,384 crore in FY 2025-26."}]
    ai = {"years": [{"label": "FY 2025-26", "period_end": "31-03-2026", "currency": "INR", "quote": "x", "metrics": {
        "revenueM": {"value": 16384, "unit": "crore"}, "financeFtes": {"value": 388.31, "unit": "crore"}, "dso": {"value": None, "unit": ""},
        "arFtes": {"value": 3108.83, "unit": "crore"}}}]}
    y = cb.build_years(ai, docs)[0]
    assert y["period_end"] == "2026-03-31" and y["drivers"]["revenueM"]["source_url"].endswith("ar.pdf")
    assert y["drivers"]["financeFtes"]["sourceType"] == "benchmark" and y["drivers"]["arFtes"]["sourceType"] == "benchmark"  # invented -> not official


def test_money_is_never_accepted_as_a_headcount_and_dso_and_bad_debt_are_computed_in_python():
    docs = [{"id": 0, "url": "https://www.acme.com/ar.pdf", "kind": "annual_report", "text":
             "Finance costs 388.31 crore. Trade receivables 3,210.56 crore. Revenue from operations 16,326.65 crore. "
             "Allowance for expected credit loss 84.01 crore. Our finance team of 310 people."}]
    ai = {"years": [{"label": "FY 2025-26", "period_end": "2026-03-31", "currency": "INR", "metrics": {
        "revenueM": {"value": 16326.65, "unit": "crore", "doc": 0}, "financeFtes": {"value": 388.31, "unit": "crore", "doc": 0, "quote": "Finance costs 388.31 crore"},
        "arFtes": {"value": 3210.56, "unit": "crore", "doc": 0, "quote": "Trade receivables 3,210.56 crore"},
        "tradeReceivables": {"value": 3210.56, "unit": "crore", "doc": 0}, "eclAllowance": {"value": 84.01, "unit": "crore", "doc": 0},
        "dso": {"value": 12, "unit": "", "doc": 0, "quote": "made up"}}}]}
    d = cb.build_years(ai, docs)[0]["drivers"]
    assert d["financeFtes"]["sourceType"] == "benchmark" and d["arFtes"]["sourceType"] == "benchmark"   # money refused as headcount
    assert d["dso"]["value"] == 71.8 and d["dso"]["sourceType"] == "official"                        # (3210.56 / 16326.65) x 365
    assert d["badDebtPct"]["value"] == 0.51
    ok = {"value": 310, "unit": "", "doc": 0, "quote": "Our finance team of 310 people"}
    ai["years"][0]["metrics"]["financeFtes"] = ok
    assert cb.build_years(ai, docs)[0]["drivers"]["financeFtes"] == {**cb.build_years(ai, docs)[0]["drivers"]["financeFtes"], "sourceType": "official", "value": 310.0}


def test_collect_fetches_investor_pages_and_the_report_concurrently_and_caps_the_text():
    import time as _t
    from lxml import html as L
    home = SimpleNamespace(content=b'<a href="/investor">Investor</a><a href="/investor/quarterly-results">Results</a><a href="https://cdn.x.com/ar.pdf">Annual Report FY25</a>', final_url="https://www.acme.com/")
    def fetch(url):
        _t.sleep(0.3)
        return home if url.endswith("acme.com/") else SimpleNamespace(content=b"<p>Revenue 1 crore</p>", final_url=url)
    t0 = _t.time()
    docs = cb.collect_documents("https://www.acme.com/", fetch=fetch, allowed=lambda u: True, pdf_text=lambda r, u: "Revenue from operations 5 crore")
    assert _t.time() - t0 < 1.0 and [d["kind"] for d in docs].count("annual_report") == 1 and len(docs) == 4
    assert sum(len(e["text"]) for e in cb.budgeted([{**d, "text": "revenue " * 20000} for d in docs])) <= cb.TOTAL_CHARS + 200


def test_an_empty_unit_on_a_rupee_statement_is_read_from_the_document_and_never_guessed():
    docs = [{"id": 0, "url": "https://www.acme.com/ar.pdf", "kind": "annual_report", "text": "(\u20b9 in crore) Revenue from operations 16,384.28 Trade receivables 3,108.83"},
            {"id": 1, "url": "https://www.acme.com/p", "kind": "page", "text": "Revenue from operations 16,384.28"}]
    ai = lambda doc: {"years": [{"label": "FY 2025-26", "period_end": "31st March 2026", "currency": "INR", "metrics": {
        "revenueM": {"value": 16384.28, "unit": "", "doc": doc}, "tradeReceivables": {"value": 3108.83, "unit": "", "doc": doc}}}]}
    y = cb.build_years(ai(0), docs)[0]
    assert y["drivers"]["revenueM"]["value"] == 16384 and y["drivers"]["revenueM"]["original"]["unit"] == "crore"
    assert y["drivers"]["dso"]["value"] == 69.3 and y["period_end"] == "2026-03-31"
    assert cb.build_years(ai(1), docs) == []          # no unit anywhere in that document -> refused, not guessed

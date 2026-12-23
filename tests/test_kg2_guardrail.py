from app.services.company_intel import is_category_name, _grounded_list


def test_categories_pass_and_raw_values_fail():
    for ok in ("Tyre Manufacturing", "Dealer Network", "Raw Material Costs", "Chennai Plant"):
        assert is_category_name(ok)
    for bad in ("12/03/2024", "₹ 1,200 crore", "Invoice No 4455", "Row 12", "2023 2024 results", "1,234.56"):
        assert not is_category_name(bad)


def test_grounded_list_drops_value_like_names():
    text = "Segments: Tyres and Invoice No 4455 were noted"
    out = _grounded_list([{"name": "Tyres"}, {"name": "Invoice No 4455"}], text)
    assert [x["name"] for x in out] == ["Tyres"]


def test_search_report_only_accepts_own_domain_annual_pdf():
    from app.services.company_intel import search_report
    hits = [{"url": "https://other.com/annual-report.pdf", "title": "Annual report"},
            {"url": "https://www.sail.co.in/docs/Annual_Report_2025.pdf", "title": "SAIL Annual Report"}]
    assert search_report("SAIL", "http://www.sail.co.in/", search=lambda q, n: hits) == "https://www.sail.co.in/docs/Annual_Report_2025.pdf"
    assert search_report("SAIL", "http://www.sail.co.in/", search=lambda q, n: hits[:1]) is None


def test_validate_report_checks_company_year_and_host():
    from app.services.company_intel import validate_report
    front = ["JK Tyre & Industries Ltd\nAnnual Report 2025-26\nBoard of Directors"]
    site = "http://www.jktyre.com/"
    ok = validate_report("JK Tyre & Industries Ltd", site, "https://cdn.x.net/r.pdf", front, linked=True)
    assert ok["ok"] and ok["year"] == "FY 2025-26"
    other = validate_report("JK Tyre & Industries Ltd", site, "https://cdn.x.net/r.pdf", ["Tata Motors Annual Report 2025-26"], linked=True)
    assert not other["ok"] and "name this company" in other["reason"]
    assert not validate_report("JK Tyre & Industries Ltd", site, "https://evil.com/r.pdf", front)["ok"]
    assert not validate_report("JK Tyre & Industries Ltd", site, "https://www.jktyre.com/r.pdf", ["JK Tyre brochure 2025"], linked=False)["ok"]


def test_locations_become_clusters_not_nodes():
    from app.services.kg0_service import cluster_locations
    out = cluster_locations([{"name": "Mysuru", "kind": "plant"}, {"name": "Chennai", "kind": "plant"}, {"name": "Kolkata", "kind": "office"}])
    assert [o["name"] for o in out] == ["Plants", "Offices"]
    assert "Mysuru" in out[0]["detail"] and "Chennai" in out[0]["detail"]


def test_full_chunks_cover_every_page_in_order():
    from app.services.company_intel import full_chunks
    pages = [f"page {i} " + "x" * 3000 for i in range(20)]
    web = [{"url": "https://a.com", "kind": "page", "text": "web", "_cut": 100}]
    chunks = full_chunks(web, pages, "https://a.com/r.pdf", size=10000)
    joined = "\n".join(d["text"] for docs in chunks for d in docs if d["kind"] == "annual_report")
    assert all(f"page {i} " in joined for i in range(20))
    assert len(chunks) > 1 and chunks[0][0]["kind"] == "page" and all(d["kind"] != "page" for d in chunks[1][:1])


def test_leadership_must_be_individual_people():
    from app.services.company_intel import is_person_name
    for ok in ("Dr. Raghupati Singhania", "Smt. Meera Shankar", "V K Misra"):
        assert is_person_name(ok)
    for bad in ("Chairman", "HODs", "Union Representatives", "Senior Manager", "Board of Directors", "Company Secretary"):
        assert not is_person_name(bad)

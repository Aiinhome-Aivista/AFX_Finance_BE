import pytest

from app.errors import ValidationError
from app.services import value_model
from app.services.company_profile import clean_profile
from app.services.kg0_service import financial_baseline_rows

BASE = {"company_name": "Acme", "country": "India"}


def test_headline_at_default_drivers_is_pinned():
    # The frontend test (src/lib/valueModel.test.js) pins the same numbers: the two implementations must agree.
    h = value_model.compute(value_model.default_drivers(), 60)
    assert round(h["total_annual_value"]) == 345_026
    assert round(h["fte_equivalent"], 2) == 5.31
    assert (h["close_days_current"], h["close_days_projected"]) == (12, 8)
    assert round(h["value_vs_finance_cost_pct"], 1) == 13.3
    assert round(h["three_year_value_flat"]) == 1_035_077
    assert sorted(h) == ["adoption_pct", "close_days_current", "close_days_projected", "fte_equivalent",
                         "three_year_value_flat", "total_annual_value", "value_vs_finance_cost_pct"]


def test_matches_the_reference_screenshot_example():
    # 47% adoption: the reference sheet shows $270K / 4.2 FTE / 12d -> 9d / 10% / $811K at its defaults.
    h = value_model.compute(value_model.default_drivers(), 47)
    assert round(h["total_annual_value"], -3) == 270_000
    assert round(h["fte_equivalent"], 1) == 4.2
    assert h["close_days_projected"] == 9
    assert round(h["value_vs_finance_cost_pct"]) == 10
    assert round(h["three_year_value_flat"], -3) == 811_000


def test_there_are_exactly_the_15_reference_drivers_in_order():
    assert list(value_model.DRIVERS) == [
        "revenueM", "financeFtes", "fteCostK", "invoices", "costPerInvoice", "errorRate", "errorCost", "apFtes",
        "arFtes", "closeFtes", "planFtes", "closeDays", "dso", "badDebtPct", "wacc"]
    assert value_model.default_drivers() == {
        "revenueM": 500, "financeFtes": 40, "fteCostK": 65, "invoices": 60000, "costPerInvoice": 8, "errorRate": 3,
        "errorCost": 45, "apFtes": 8, "arFtes": 6, "closeFtes": 8, "planFtes": 5, "closeDays": 12, "dso": 52,
        "badDebtPct": 1, "wacc": 10}


@pytest.mark.parametrize("key", ["invoices", "errorRate", "errorCost", "costPerInvoice", "closeFtes", "closeDays", "fteCostK"])
def test_headline_drivers_move_the_total(key):
    d = value_model.default_drivers()
    assert value_model.compute({**d, key: 0}, 60)["total_annual_value"] != value_model.compute(d, 60)["total_annual_value"]


def test_value_scales_with_adoption_and_drivers():
    d = value_model.default_drivers()
    assert value_model.compute(d, 100)["total_annual_value"] == pytest.approx(
        value_model.compute(d, 50)["total_annual_value"] * 2)
    assert value_model.compute({**d, "invoices": 0}, 60)["total_annual_value"] < \
        value_model.compute(d, 60)["total_annual_value"]
    assert value_model.compute({**d, "financeFtes": 0, "fteCostK": 0}, 60)["value_vs_finance_cost_pct"] == 0


def _fin(**over):
    return {"drivers": {**value_model.default_drivers(), **over}, "adoption_pct": 60}


def test_profile_keeps_nickname_and_recomputes_headline_server_side():
    fin = _fin()
    fin["headline"] = {"total_annual_value": 999999999}  # a forged client headline is ignored
    out = clean_profile({**BASE, "company_nickname": " TML ", "financials": fin})
    assert out["company_nickname"] == "TML"
    assert out["financials"]["headline"]["total_annual_value"] == pytest.approx(345_026, abs=1)
    assert out["financials"]["adoption_pct"] == 60


@pytest.mark.parametrize("bad", [{"wacc": "abc"}, {"invoices": None}, {"financeFtes": ""}])
def test_bad_drivers_are_rejected(bad):
    with pytest.raises(ValidationError):
        clean_profile({**BASE, "financials": _fin(**bad)})


def test_drivers_have_no_range_limits_only_must_be_filled_and_non_zero():
    odd = _fin(wacc=250, errorRate=400, dso=9999, closeDays=5000, invoices=9.5e12, revenueM=0.25)
    out = clean_profile({**BASE, "company_nickname": "AC", "financials": odd}, strict=True)
    assert out["financials"]["drivers"]["wacc"] == 250 and out["financials"]["drivers"]["revenueM"] == 0.25
    for bad in (0, -3):  # the one rule: a number greater than 0
        with pytest.raises(ValidationError):
            clean_profile({**BASE, "company_nickname": "AC", "financials": _fin(wacc=bad)}, strict=True)


def test_adoption_out_of_range_is_rejected():
    with pytest.raises(ValidationError):
        clean_profile({**BASE, "financials": {**_fin(), "adoption_pct": 150}})


def test_profile_without_financials_still_valid():
    assert "financials" not in clean_profile(BASE)


def test_kg0_baseline_rows():
    out = clean_profile({**BASE, "financials": _fin()})
    rows = financial_baseline_rows(out["financials"])
    assert "Annual revenue: $500M" in rows and "DSO: 52 days" in rows
    assert financial_baseline_rows(None) == []

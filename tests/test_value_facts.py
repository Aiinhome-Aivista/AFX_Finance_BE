"""Dataset-derived inputs of the value / working-capital KPIs (analyst_kpis.value_facts)."""
import pandas as pd

from app.services import analyst_kpis as ak


def ledger(rows):
    return {"ledger": pd.DataFrame(rows, columns=["BLART", "DMBTR", "BUDAT"])}


def test_annual_revenue_is_annualised_over_the_actual_window():
    # 2 billing rows on day 1 and day 100 -> W = 100; invoiced 1000 -> 1000 * 365/100
    f = ak.value_facts(ledger([("RV", 400, "20240101"), ("RV", 600, "20240409"), ("SD", 9999, "20240301")]))
    assert f["invoiced"] == 1000 and f["window_days"] == 100
    assert abs(f["annual_revenue"] - 3650) < 1e-9
    assert f["total_ar"] == 1000 and f["period_from"] == "2024-01-01"


def test_short_period_is_flagged_and_zero_data_is_safe():
    f = ak.value_facts(ledger([("RV", 100, "20240101"), ("RV", 100, "20240110")]))
    assert f["window_days"] == 10 and any("rough estimate" in n for n in f["notes"])
    empty = ak.value_facts({"x": pd.DataFrame({"a": [1]})})
    assert empty["annual_revenue"] is None and empty["notes"]
    no_rv = ak.value_facts(ledger([("SD", 5, "20240101")]))
    assert no_rv["invoiced"] is None


def test_no_dates_means_no_annual_revenue_but_invoiced_is_kept():
    t = {"l": pd.DataFrame({"BLART": ["RV"], "DMBTR": [50]})}
    # without a date or a doc-type-with-date column the table is skipped by receivable_rows only if both are missing
    f = ak.value_facts(t)
    assert f["invoiced"] == 50 and f["annual_revenue"] is None


def test_cogs_only_when_quantity_and_unit_cost_exist():
    orders = pd.DataFrame({"OrderDate": ["20240101", "20240131"], "Quantity": [10, 5], "UnitCost": [2, 4]})
    f = ak.value_facts({**ledger([("RV", 100, "20240101")]), "orders": orders})
    # sum = 10*2 + 5*4 = 40 over 31 days
    assert abs(f["annual_cogs"] - 40 * 365 / 31) < 1e-9 and "orders" in f["cogs_source"]
    assert ak.value_facts(ledger([("RV", 100, "20240101")]))["annual_cogs"] is None


def test_works_for_other_companies_with_different_column_names_and_reports_the_mapping():
    # a company that exports friendly names instead of SAP field names, with a GL account column
    t = pd.DataFrame({"Document Type": ["RV", "RV", "SD"], "Amount in Local Currency": ["1,000.50", "2,000", "99"],
                      "Posting Date": ["2023-01-01", "2023-12-31", "2023-06-01"], "GL Account": ["400000"] * 3, "Customer": ["a", "b", "a"]})
    f = ak.value_facts({"fi": t})
    assert abs(f["invoiced"] - 3000.5) < 1e-9 and f["window_days"] == 365
    assert abs(f["annual_revenue"] - 3000.5) < 1e-9
    assert f["mapping"]["amount"] == "Amount in Local Currency" and f["mapping"]["GL account"] == "GL Account"
    assert any("100.0%" in v for v in f["validation"])


def test_unreadable_dates_are_reported_not_hidden():
    t = pd.DataFrame({"BLART": ["RV"] * 4, "DMBTR": [1, 1, 1, 1], "BUDAT": ["20240101", "20240201", "junk", "junk"]})
    f = ak.value_facts({"t": t})
    assert any("50.0%" in v for v in f["validation"]) and any("readable invoice date" in n for n in f["notes"])


def test_revenue_facts_use_deduplicated_customer_items_net_of_credit_memos():
    from tests.test_ar_engine import items_tables
    t = items_tables()
    t["ledger_copy"] = t["open_items"].copy()  # duplicates must not inflate revenue
    f = ak.value_facts(t)
    # invoices 1000+500+3000+2000+800 = 7300 less the 100 credit memo, 2025-01-05 .. 2025-03-20 = 75 days
    assert f["invoiced"] == 7200 and f["window_days"] == 75
    assert abs(f["annual_revenue"] - 7200 * 365 / 75) < 1e-6

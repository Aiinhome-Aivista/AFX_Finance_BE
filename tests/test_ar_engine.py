"""SAP-style receivable KPI engine: open vs cleared items, dedupe, DSO / ART / ageing / concentration / terms, reporting dates."""
import pandas as pd
import pytest

from app.services import analyst_kpis as ak
from app.services import analyst_ar_engine as eng

D = pd.Timestamp


def items_tables(extra=None):
    """Open items (BSID-like) and cleared items (BSAD-like) for two customers, plus the masters. 2025-01-01..2025-03-31."""
    cols = ["KUNNR", "BELNR", "GJAHR", "BUZEI", "BUDAT", "FAEDT", "AUGDT", "BLART", "SHKZB", "DMBTR", "DMBTR_SIGNED", "ZTERM", "ZBD1T"]
    open_rows = [  # still open at the key date 2025-03-31
        ("A", "1", 2025, 1, "2025-02-01", "2025-03-03", None, "RV", "S", 1000, 1000, "Z030", 30),   # 28 days overdue
        ("A", "2", 2025, 1, "2025-03-20", "2025-04-19", None, "RV", "S", 500, 500, "Z030", 30),     # not yet due
        ("B", "3", 2025, 1, "2025-01-05", "2025-01-20", None, "RV", "S", 3000, 3000, "Z015", 15),   # 70 days overdue
        ("B", "4", 2025, 1, "2025-03-25", "2025-03-25", None, "DZ", "H", 200, -200, None, None),    # unapplied payment
    ]
    cleared_rows = [  # invoice and its payment cleared on 2025-02-10
        ("A", "5", 2025, 1, "2025-01-10", "2025-02-09", "2025-02-10", "RV", "S", 2000, 2000, "Z030", 30),
        ("A", "6", 2025, 1, "2025-02-10", "2025-02-10", "2025-02-10", "DZ", "H", 2000, -2000, None, None),
        ("B", "7", 2025, 1, "2025-01-15", "2025-01-30", "2025-03-05", "RV", "S", 800, 800, "Z015", 15),
        ("B", "8", 2025, 1, "2025-03-05", "2025-03-05", "2025-03-05", "DG", "H", 100, -100, None, None),  # credit memo
        ("B", "9", 2025, 1, "2025-03-05", "2025-03-05", "2025-03-05", "DZ", "H", 700, -700, None, None),
    ]
    t = {
        "open_items": pd.DataFrame(open_rows, columns=cols),
        "cleared_items": pd.DataFrame(cleared_rows, columns=cols),
        "doc_types": pd.DataFrame({"BLART": ["RV", "DG", "DZ", "KR"], "LTEXT": ["Billing document", "Customer credit memo", "Customer payment", "Vendor invoice"]}),
        "terms": pd.DataFrame({"ZTERM": ["Z015", "Z030"], "TEXT1": ["Net 15 days", "Net 30 days"], "ZBD1T": [15, 30]}),
        "company": pd.DataFrame({"BUKRS": [1000], "KEY_DATE": ["20250331"]}),
    }
    t.update(extra or {})
    return t


def run(tables, as_of=None):
    kp, _ = ak.compute({n: (None, df) for n, df in tables.items()}, None, as_of)
    return {k["key"]: k for k in kp}


def test_oar_is_the_signed_sum_of_open_items_only_and_uses_the_dataset_key_date():
    k = run(items_tables())
    assert k["oar"]["value"] == 1000 + 500 + 3000 - 200  # cleared items excluded
    assert "2025-03-31" in k["oar"]["snapshot_note"] and k["oar"]["snapshot"] == "dataset"
    assert set(k["oar"]["sources"]) == {"open_items", "cleared_items"}


def test_items_present_in_two_tables_are_counted_once():
    t = items_tables()
    t["ledger_copy"] = t["open_items"].copy()  # the same open items again in another table
    assert run(t)["oar"]["value"] == 4300


def test_dso_and_art_follow_the_formulas():
    k = run(items_tables())
    # period = 2025-01-05 .. 2025-03-25 (first / last posting), invoices 1000+500+3000+2000+800 = 7300, credit memo 100
    p_start, p_end = D("2025-01-05"), D("2025-03-25")
    days = (p_end - p_start).days + 1
    net = 7300 - 100
    avg = (0 + 4300) / 2  # nothing open before the first posting
    assert k["art"]["value"] == pytest.approx(round(net / avg, 2))
    assert k["dso"]["value"] == pytest.approx(round(avg / net * days, 1), abs=0.06)
    assert any("Net credit sales" == c["label"] and c["value"].startswith("7,2") or c["label"] == "Net credit sales" for c in k["dso"]["calc"])


def test_aged_receivables_use_the_due_date_by_amount_and_count():
    k = run(items_tables())["aged_receivables"]
    rows = {r["label"]: r for r in k["detail"]}
    assert rows["Not yet due"]["amount"] == 500 and rows["Not yet due"]["count"] == 1
    assert rows["1-30 days overdue"]["amount"] == 1000 and rows["61-90 days overdue"]["amount"] == 3000  # 28 and 70 days
    assert rows["61-90 days overdue"]["count_share"] == pytest.approx(33.3, abs=0.1)
    assert k["value"] == pytest.approx(round(100 * 3000 / 4500, 1))  # overdue by more than 30 days
    assert "unapplied" not in str(rows)  # credit items are not aged


def test_credit_concentration_uses_positive_net_customer_balances():
    k = run(items_tables())["credit_concentration"]
    # A = 1500, B = 3000 - 200 = 2800  -> 2800 / 4300
    assert k["value"] == pytest.approx(round(100 * 2800 / 4300, 1))
    assert k["detail"][0]["label"] == "B"


def test_payment_terms_use_the_most_frequent_zterm_and_the_master_days():
    k = run(items_tables())["payment_terms"]
    assert k["value"] == 30 and "most common" in k["display"]
    assert k["detail"][0]["label"].startswith("Z030")


def test_historical_snapshot_rebuilds_the_open_items_at_that_date():
    k = run(items_tables(), as_of="2025-02-15")
    # open at 02-15: invoice 3 (3000, posted 01-05), invoice 1 (1000, posted 02-01), invoice 7 (800, cleared 03-05) ; not 2/4/8/9
    assert k["oar"]["value"] == 3000 + 1000 + 800
    assert k["oar"]["snapshot"] == "historical"


def test_future_date_is_a_simulation_and_ages_the_same_items_further():
    k = run(items_tables(), as_of="2025-06-30")
    assert k["oar"]["snapshot"] == "future_simulation" and "SIMULATION" in k["oar"]["snapshot_note"]
    assert k["oar"]["value"] == 4300  # nothing new is invented
    rows = {r["label"]: r for r in k["aged_receivables"]["detail"]}
    assert rows["Not yet due"]["count"] == 0  # every item is now past its due date


def test_missing_inputs_say_insufficient_data_not_zero():
    t = items_tables()
    t["open_items"] = t["open_items"].drop(columns=["FAEDT", "ZBD1T"])
    t["cleared_items"] = t["cleared_items"].drop(columns=["FAEDT", "ZBD1T"])
    k = run(t)
    assert k["aged_receivables"]["display"] == "Insufficient Data" and k["aged_receivables"]["value"] is None
    assert k["aged_receivables"]["missing"]
    # no sales in the period at all -> DSO / ART are insufficient rather than 0
    only_credits = {n: df[df["SHKZB"] == "H"] if "SHKZB" in df else df for n, df in items_tables().items()}
    k2 = run(only_credits)
    assert k2["dso"]["value"] is None and k2["dso"]["display"] == "Insufficient Data"


def test_works_with_other_column_names_and_without_masters():
    df = pd.DataFrame({"Customer Number": ["x", "x", "y"], "Document Number": [1, 2, 3], "Posting Date": ["2024-01-01", "2024-01-10", "2024-01-20"],
                       "Net Due Date": ["2024-01-31", "2024-02-10", "2024-02-19"], "Clearing Date": [None, "2024-02-01", None],
                       "Debit/Credit Indicator": ["S", "S", "S"], "Amount in Local Currency": [100, 50, 300]})
    k = run({"customer_items": df})
    assert k["oar"]["value"] == 400  # item 2 was cleared on 2024-02-01 (before the last posting date)
    assert "No document-type master" in k["dso"]["note"]


def test_generic_data_without_items_keeps_the_old_calculation():
    t = {"ledger": pd.DataFrame({"BLART": ["RV", "RV"], "DMBTR": [10, 20], "BUDAT": ["20240101", "20240201"]})}
    k = run(t)
    assert k["oar"]["value"] == 30 and k["oar"]["snapshot"] == ""


def test_no_data_at_all_is_insufficient():
    k = run({"x": pd.DataFrame({"a": [1]})})
    assert all(k[x]["display"] == "Insufficient Data" for x in ("oar", "dso", "art", "aged_receivables", "credit_concentration", "payment_terms"))

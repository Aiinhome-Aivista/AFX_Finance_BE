"""The Data Analyst's live KPIs: the KPI set of the KG / Vector DB analysis workbook, computed from the transaction data
that was actually uploaded for the published model.

The KPI keys are fixed (they are the workbook's); the VALUES come from the uploaded records every day. Each KPI says which
columns it used and how, and when the data it needs is not there it says exactly what is missing instead of guessing:

  Finance & process (receivables)   oar, dso, art, aged_receivables, credit_concentration, payment_terms
  Dealer network (customer master)  dealer_count, dealer_regions, gst_states, zones, unique_ids, similarity_scores

Columns are found by their SAP field name or a close synonym (BLART, DMBTR, BUDAT, BLDAT/ZFBDT, KUNNR, REGIO, GST State,
P_ZONE, J_1IPANNO ...), so any export of those tables works whatever the file is called.
"""
import datetime as dt
import re

KPI_KEYS = ("oar", "dso", "art", "aged_receivables", "credit_concentration", "payment_terms",
            "dealer_count", "dealer_regions", "gst_states", "zones", "unique_ids", "similarity_scores")

SYN = {
    "doc_type": ("blart", "doctype", "documenttype", "docty"),
    "amount": ("dmbtr", "amountinlocalcurrency", "amountlc", "wrbtr", "debittotal", "amount"),
    "inv_date": ("budat", "postingdate", "invoicedate"),
    "due_date": ("bldat", "zfbdt", "netduedate", "paymentduedate", "duedate", "baselinedate"),
    "customer": ("kunnr", "customernumber", "customerno", "customercode", "customer", "dealercode", "dealer"),
    "region": ("regio", "region", "city"),
    "gst": ("gststate", "gststatecode", "gstcode"),
    "zone": ("pzone", "zone"),
    "ipanno": ("j1ipanno", "ipanno"),
    "gl": ("hkont", "saknr", "glaccount", "glaccountnumber", "generalledger", "accountnumber", "account"),
    "qty": ("quantity", "orderqty", "orderquantity", "qty", "menge", "kwmeng"),
    "unit_cost": ("unitcost", "standardcost", "costperunit", "costprice", "stprs", "cost"),
    "order_date": ("orderdate", "salesorderdate", "budat", "postingdate", "invoicedate", "date"),
}
AGE_BUCKETS = ((0, 30, "0-30 days"), (31, 60, "31-60 days"), (61, 90, "61-90 days"), (91, 180, "91-180 days"), (181, 10**6, "Over 180 days"))
TERM_BUCKETS = ((-10**6, 0, "Same day or earlier"), (1, 15, "1-15 days"), (16, 30, "16-30 days"), (31, 45, "31-45 days"),
                (46, 60, "46-60 days"), (61, 90, "61-90 days"), (91, 10**6, "Over 90 days"))


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def find_col(df, key):
    """The column of `df` for a field (exact synonym first, in priority order), or None."""
    cols = {_norm(c): c for c in df.columns}
    for s in SYN[key]:
        if s in cols:
            return cols[s]
    return None


def _numbers(series):
    import pandas as pd
    t = series.astype(str).str.strip().str.replace(r"[,\s₹$€£]", "", regex=True).str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    t = t.str.replace(r"^(\d[\d.]*)-$", r"-\1", regex=True)  # SAP writes negatives as 123-
    return pd.to_numeric(t, errors="coerce")


def _dates(series):
    import pandas as pd
    if str(series.dtype).startswith("datetime"):
        return series
    s = series.astype(str).str.strip()
    if s.str.fullmatch(r"\d{8}").mean() > 0.5:
        return pd.to_datetime(s, format="%Y%m%d", errors="coerce")
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d"):
        d = pd.to_datetime(s, format=fmt, errors="coerce")
        if d.notna().mean() > 0.5:
            return d
    try:
        return pd.to_datetime(s, errors="coerce", format="mixed")
    except (TypeError, ValueError):
        return pd.Series([pd.NaT] * len(s), index=s.index)


def fmt_num(v):
    a = abs(v)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{v / div:,.2f}{suf}"
    return f"{v:,.2f}" if a < 100 and v != int(v) else f"{v:,.0f}"


def _kpi(key, name, group, formula, **kw):
    out = {"key": key, "name": name, "group": group, "formula": formula, "value": None, "display": "Insufficient Data", "unit": "",
           "status": "needs_data", "missing": [], "columns": [], "rows_used": 0, "detail": [], "note": "",
           "sources": [], "period": "", "snapshot": "", "snapshot_note": "", "calc": []}
    out.update(kw)
    return out


# ---------------------------------------------------------------- receivables
def receivable_rows(tables):
    """One frame of every table that has an amount plus a date or document type: amount, doc_type, inv, due, customer."""
    import pandas as pd
    frames, used = [], {}
    for tname, df in tables.items():
        amt = find_col(df, "amount")
        if not amt:
            continue
        doc, inv, due, cust = (find_col(df, k) for k in ("doc_type", "inv_date", "due_date", "customer"))
        if not (doc or inv):
            continue
        f = pd.DataFrame({"amount": _numbers(df[amt])})
        f["doc_type"] = df[doc].astype(str).str.strip().str.upper() if doc else None
        f["inv"] = _dates(df[inv]) if inv else pd.NaT
        f["due"] = _dates(df[due]) if due else pd.NaT
        f["customer"] = df[cust].astype(str).str.strip() if cust else None
        frames.append(f.dropna(subset=["amount"]))
        used = {"amount": amt, "doc_type": doc, "inv": inv, "due": due, "customer": cust, **used}
    return (pd.concat(frames, ignore_index=True) if frames else None), used


def _bucket(values, buckets):
    out = []
    for lo, hi, label in buckets:
        out.append((label, lo, hi))
    return out


def receivable_kpis(tables, today):
    import pandas as pd
    g = "Finance & Process"
    k = {
        "oar": _kpi("oar", "Outstanding Accounts Receivable (OAR)", g, "Sum of DMBTR where BLART = 'RV' (billing documents)"),
        "dso": _kpi("dso", "Average Days Sales Outstanding (DSO)", g, "Average of (due date - invoice date) in days for BLART = 'RV'"),
        "art": _kpi("art", "Accounts Receivable Turnover (ART)", g, "Sales (BLART = 'SD') / average accounts receivable"),
        "aged_receivables": _kpi("aged_receivables", "Aged Receivables Analysis", g, "Receivable amount by days between invoice date and today"),
        "credit_concentration": _kpi("credit_concentration", "Credit Concentration Ratio", g, "Largest customer's share of total receivables (by KUNNR)"),
        "payment_terms": _kpi("payment_terms", "Payment Terms Analysis", g, "Days between invoice date and due date for BLART = 'RV'"),
    }
    df, cols = receivable_rows(tables)
    if df is None or df.empty:
        for x in k.values():
            x["missing"] = ["An amount column (DMBTR) with a document type (BLART) or invoice date (BUDAT)"]
        return list(k.values())
    has_type = cols.get("doc_type") is not None
    rv = df[df["doc_type"] == "RV"] if has_type else df
    note_all = "" if has_type else "No document type (BLART) column, so every row is treated as a receivable. "
    status = "available" if has_type else "partial"
    cs = [c for c in (cols.get("amount"), cols.get("doc_type")) if c]

    if len(rv):
        total = float(rv["amount"].sum())
        k["oar"].update(value=total, display=fmt_num(total), status=status, columns=cs, rows_used=len(rv), note=note_all.strip(), unit="amount")
    else:
        k["oar"]["missing"] = ["Rows with BLART = 'RV'"]

    terms = (rv["due"] - rv["inv"]).dt.days.dropna() if cols.get("due") and cols.get("inv") else None
    if terms is not None and len(terms):
        k["dso"].update(value=round(float(terms.mean()), 1), display=f"{terms.mean():.1f} days", status=status, unit="days",
                        columns=[c for c in (cols.get("inv"), cols.get("due"), cols.get("doc_type")) if c], rows_used=len(terms),
                        note=(note_all + "Measured exactly as the workbook defines it: invoice date to due date.").strip())
        mode = int(terms.mode().iloc[0])
        det = []
        for lo, hi, label in TERM_BUCKETS:
            n = int(((terms >= lo) & (terms <= hi)).sum())
            if n:
                det.append({"label": label, "count": n, "share": round(100 * n / len(terms), 1)})
        k["payment_terms"].update(value=mode, display=f"{mode} days most common", status=status, unit="days", detail=det,
                                  columns=k["dso"]["columns"], rows_used=len(terms), note=note_all.strip())
    else:
        k["dso"]["missing"] = k["payment_terms"]["missing"] = ["Invoice date (BUDAT) and due date (BLDAT / ZFBDT) columns with dates"]

    sd = df[df["doc_type"] == "SD"] if has_type else df.iloc[0:0]
    if len(sd) and len(rv) and float(rv["amount"].sum()):
        art = float(sd["amount"].sum()) / float(rv["amount"].sum())
        k["art"].update(value=round(art, 2), display=f"{art:.2f}x", status="partial", unit="x", columns=cs, rows_used=len(sd),
                        note="Uses the closing receivable balance as the average receivable.")
    else:
        k["art"]["missing"] = ["Rows with BLART = 'SD' (sales documents)"]

    if cols.get("inv") and rv["inv"].notna().any():
        age = (pd.Timestamp(today) - rv["inv"]).dt.days
        base = rv.assign(age=age).dropna(subset=["age"])
        tot = float(base["amount"].sum()) or 1.0
        det = []
        for lo, hi, label in AGE_BUCKETS:
            part = base[(base["age"] >= lo) & (base["age"] <= hi)]
            det.append({"label": label, "amount": float(part["amount"].sum()), "count": int(len(part)), "share": round(100 * float(part["amount"].sum()) / tot, 1)})
        over30 = round(100 * float(base[base["age"] > 30]["amount"].sum()) / tot, 1)
        k["aged_receivables"].update(value=over30, display=f"{over30}% older than 30 days", status=status, unit="%", detail=det,
                                     columns=[c for c in (cols.get("amount"), cols.get("inv")) if c], rows_used=len(base),
                                     note=f"Age counted from the invoice date to {today.isoformat()}. {note_all}".strip())
    else:
        k["aged_receivables"]["missing"] = ["Invoice date (BUDAT) column with dates"]

    if cols.get("customer") and len(rv):
        by = rv.groupby("customer")["amount"].sum().sort_values(ascending=False)
        tot = float(by.sum()) or 1.0
        top = round(100 * float(by.iloc[0]) / tot, 1)
        k["credit_concentration"].update(
            value=top, display=f"{top}% in the largest customer", status=status, unit="%", columns=[cols["customer"], cols["amount"]],
            rows_used=len(rv), detail=[{"label": str(c), "amount": float(v), "share": round(100 * float(v) / tot, 1)} for c, v in by.head(5).items()],
            note=f"Top 5 customers hold {round(100 * float(by.head(5).sum()) / tot, 1)}% of receivables. {note_all}".strip())
    else:
        k["credit_concentration"]["missing"] = ["Customer number (KUNNR) column"]
    return list(k.values())


# ---------------------------------------------------------------- dealer network
def dealer_kpis(tables):
    g = "Dealer Network"
    k = {
        "dealer_count": _kpi("dealer_count", "Number of Dealers", g, "Distinct customers in the customer master"),
        "dealer_regions": _kpi("dealer_regions", "Geographical Distribution of Dealers", g, "Dealers per region (REGIO)"),
        "gst_states": _kpi("gst_states", "GST State Distribution", g, "Dealers per GST state"),
        "zones": _kpi("zones", "Zone Distribution", g, "Dealers per zone (P_ZONE)"),
        "unique_ids": _kpi("unique_ids", "IPANNO Distribution", g, "Distinct J_1IPANNO identifiers across dealers"),
        "similarity_scores": _kpi("similarity_scores", "Similarity Scores", g, "Cosine similarity between dealer records in the vector index"),
    }
    best, best_n = None, 0
    for tname, df in tables.items():  # the customer master is the table with the most dealer attributes
        n = sum(1 for key in ("region", "gst", "zone", "ipanno") if find_col(df, key))
        if n > best_n and (find_col(df, "customer") or find_col(df, "ipanno")):
            best, best_n, best_name = df, n, tname
    if best is None:
        for x in k.values():
            x["missing"] = ["A customer master with region / GST state / zone / IPANNO columns"]
        return list(k.values())
    ident = find_col(best, "customer") or find_col(best, "ipanno")
    ids = best[ident].astype(str).str.strip()
    master = best.assign(_id=ids).drop_duplicates("_id")
    k["dealer_count"].update(value=int(len(master)), display=f"{len(master):,} dealers", status="available", unit="count", columns=[ident], rows_used=len(master))

    def dist(key, kpi_key, label):
        col = find_col(master, key)
        if not col:
            k[kpi_key]["missing"] = [f"A {label} column"]
            return
        vc = master[col].astype(str).str.strip().replace("", "(blank)").value_counts()
        k[kpi_key].update(value=int(len(vc)), display=f"{len(vc)} {label}{'s' if len(vc) != 1 else ''}", status="available", unit="count",
                          columns=[col], rows_used=len(master), detail=[{"label": str(i), "count": int(n), "share": round(100 * n / len(master), 1)} for i, n in vc.head(12).items()])

    dist("region", "dealer_regions", "region")
    dist("gst", "gst_states", "GST state")
    dist("zone", "zones", "zone")
    ip = find_col(master, "ipanno")
    if ip:
        v = master[ip].astype(str).str.strip()
        uniq = int(v.nunique())
        k["unique_ids"].update(value=uniq, display=f"{uniq} unique of {len(master)} dealers", status="available", unit="count", columns=[ip],
                               rows_used=len(master), note="Every dealer has its own IPANNO." if uniq == len(master) else "Some dealers share an IPANNO.")
    else:
        k["unique_ids"]["missing"] = ["A J_1IPANNO column"]
    k["similarity_scores"]["missing"] = ["Needs the vector index (built from the uploaded records)"]
    k["_master"] = (best_name, ident)
    return [v for key, v in k.items() if key != "_master"], k["_master"]


def _span_days(dates):
    """Days covered by a series of dates, both ends included (max - min + 1), or None when there are no usable dates."""
    d = dates.dropna() if dates is not None else None
    if d is None or not len(d):
        return None
    return int((d.max() - d.min()).days) + 1


def _cogs(tables, facts, w):
    for tname, t in tables.items():
        q, c = find_col(t, "qty"), find_col(t, "unit_cost")
        if not (q and c):
            continue
        qty, cost = _numbers(t[q]), _numbers(t[c])
        dcol = find_col(t, "order_date")
        win = _span_days(_dates(t[dcol])) if dcol else None
        win = win or w
        total = float((qty * cost).dropna().sum())
        if win and total:
            facts["annual_cogs"] = total * 365.0 / win
            facts["cogs_source"] = f"{tname}: {q} x {c}"
            break
    if facts["annual_cogs"] is None:
        facts["notes"].append("No quantity x unit-cost columns in the data, so cost of goods sold is not derived; enter it (or inventory and payables) in the assumptions.")


def value_facts(tables):
    """Dataset-derived inputs for the value / working-capital KPIs (the assumptions are applied in the browser so they
    recalculate instantly). Nothing here is invented: a figure the data cannot support is None with a reason.

      invoiced        net billed amount (sum of DMBTR for BLART = 'RV'; credit notes net off, no HELD flag exists in this data)
      window_days     W = last invoice date - first invoice date + 1
      annual_revenue  invoiced x 365 / W
      total_ar        the existing OAR figure (receivables)
      annual_cogs     sum(quantity x unit cost) x 365 / W, only when a table really has quantity and unit-cost columns
    """
    facts = {"mapping": {}, "validation": [], "invoiced": None, "window_days": None, "period_from": None, "period_to": None, "annual_revenue": None, "total_ar": None,
             "annual_cogs": None, "cogs_source": None, "ecl": None, "notes": []}
    from . import analyst_ar_engine as eng
    ss = eng.sales_summary(tables)
    if ss:  # SAP-style customer items: net invoiced = invoices - credit memos, each item counted once
        w = int((ss["last"] - ss["first"]).days) + 1
        facts.update(invoiced=ss["invoiced"], window_days=w, period_from=str(ss["first"].date()), period_to=str(ss["last"].date()),
                     annual_revenue=ss["invoiced"] * 365.0 / w if w else None)
        facts["mapping"] = {"customer items": ", ".join(ss["sources"])}
        facts["validation"].append("Each item counted once across open and cleared tables; invoices net of credit memos")
        if w < 90:
            facts["notes"].append(f"The data covers only {w} days, so annualising it is a rough estimate.")
        _cogs(tables, facts, w)
        return facts
    df, cols = receivable_rows(tables)
    if df is None or df.empty:
        facts["notes"].append("No amount / date columns found, so revenue and receivables cannot be derived.")
        return facts
    facts["mapping"] = {k: v for k, v in {"amount": cols.get("amount"), "document type": cols.get("doc_type"), "invoice date": cols.get("inv"),
                                          "due date": cols.get("due"), "customer": cols.get("customer")}.items() if v}
    for t in tables.values():  # GL account column (informational: shows which ledger field the amounts sit under)
        g = find_col(t, "gl")
        if g and find_col(t, "amount"):
            facts["mapping"]["GL account"] = g
            break
    if cols.get("doc_type") is not None:
        kinds = sorted(df["doc_type"].dropna().unique().tolist())[:12]
        facts["validation"].append(f"Document types found: {', '.join(kinds)}")
    else:
        facts["validation"].append("No document-type column: every row is treated as a billing row.")
    rv = df[df["doc_type"] == "RV"] if cols.get("doc_type") is not None else df
    if not len(rv):
        facts["notes"].append("No billing rows (BLART = 'RV') found.")
        return facts
    if cols.get("inv"):
        ok = round(100 * float(rv["inv"].notna().mean()), 1)
        facts["validation"].append(f"{ok}% of billing rows have a readable invoice date")
        if ok < 90:
            facts["notes"].append(f"Only {ok}% of billing rows have a readable invoice date; annualisation may be off.")
    invoiced = float(rv["amount"].sum())
    facts["invoiced"] = invoiced
    facts["total_ar"] = invoiced
    inv = rv["inv"].dropna() if cols.get("inv") else None
    w = _span_days(inv)
    if w:
        facts.update(window_days=w, period_from=str(inv.min().date()), period_to=str(inv.max().date()))
        facts["annual_revenue"] = invoiced * 365.0 / w
        if w < 90:
            facts["notes"].append(f"The data covers only {w} days, so annualising it is a rough estimate.")
    else:
        facts["notes"].append("No invoice dates, so revenue cannot be annualised.")
    _cogs(tables, facts, w)
    return facts


def compute(tables, today=None, as_of=None):
    """All KPIs in the workbook's order, as (list, dealer_master) where dealer_master is (table, id column) or None.
    SAP-style customer item data (open + cleared items) goes through analyst_ar_engine (reporting date = the dataset's own
    unless `as_of` is given); any other data keeps the generic receivable calculation."""
    from . import analyst_ar_engine as eng
    today = today or dt.date.today()
    plain = {name: df for name, (_s, df) in tables.items()}
    recv = receivable_kpis(plain, today)
    try:
        if eng.compute(plain, recv, as_of=as_of):
            for x in recv:  # the generic note about missing columns no longer applies once the engine handled the data
                if x["status"] == "needs_data" and not x["missing"]:
                    x["missing"] = ["Required financial inputs are not in the uploaded data"]
    except Exception:  # never let the new engine break the dashboard: fall back to the generic values
        import logging
        logging.getLogger(__name__).exception("AR engine failed; using the generic calculation")
        recv = receivable_kpis(plain, today)
    out = dealer_kpis(plain)
    dealer, master = out if isinstance(out, tuple) else (out, None)
    kpis = recv + dealer
    order = {k: i for i, k in enumerate(KPI_KEYS)}
    return sorted(kpis, key=lambda x: order[x["key"]]), master


def similarity_kpi(kpi, vectors):
    """Fill the similarity KPI from the dealer rows' vectors (numpy matrix of L2-normalised rows)."""
    import numpy as np
    n = len(vectors)
    if n < 2:
        kpi["missing"] = ["At least two dealer records"]
        return
    sims = vectors @ vectors.T
    off = sims[~np.eye(n, dtype=bool)]
    lo, hi, mean = float(off.min()), float(off.max()), float(off.mean())
    kpi.update(value=round(mean, 4), display=f"{lo:.3f} to {hi:.3f} (mean {mean:.3f})", status="available", unit="score", missing=[],
               rows_used=n, detail=[{"label": "Lowest", "value": round(lo, 4)}, {"label": "Highest", "value": round(hi, 4)}, {"label": "Mean", "value": round(mean, 4)}],
               note="Scores are relative to this vector index; they show how alike the dealer records are, not a probability.")

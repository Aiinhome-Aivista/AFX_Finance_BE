"""Accounts-receivable KPI engine for SAP-style customer item data (open items BSID + cleared items BSAD, with the
payment-terms and document-type masters). Everything is found by column meaning, never by file name, company or code:

  Open receivables (OAR)   SUM(signed amount) of the items that are OPEN at the reporting date (cleared items excluded)
  Net credit sales         invoices (debits that are not payments) minus credit memos, posted in the reporting period
  Average receivables      (open balance at period start + open balance at the reporting date) / 2
  DSO                      average receivables / net credit sales x reporting-period days
  ART                      net credit sales / average receivables
  Aged receivables         reporting date - due date (FAEDT) of the open debit items, by amount AND by count
  Credit concentration     largest positive customer net balance / total of the positive customer net balances x 100
  Payment terms            most frequent payment term (ZTERM), its days from the terms master / ZBD1T

An item is open at date D when it was posted on or before D and was not cleared on or before D, so any reporting date can
be reproduced from the same data. The dataset's own reporting date (a KEY_DATE-style column, else the last posting date)
is the default; a later date is a SIMULATION (no postings exist after the dataset date), an earlier one a historical snapshot.
The same item present in several tables is counted once. When an input is missing the KPI says so ("Insufficient Data").
"""
import datetime as dt
import re

import pandas as pd

AGE_BUCKETS = ((-10**6, 0, "Not yet due"), (1, 30, "1-30 days overdue"), (31, 60, "31-60 days overdue"), (61, 90, "61-90 days overdue"),
               (91, 180, "91-180 days overdue"), (181, 10**6, "Over 180 days overdue"))
PAYMENT_WORDS = ("payment", "receipt", "remittance", "clearing", "settlement")
CREDIT_MEMO_WORDS = ("credit memo", "credit note", "return")
SYN = {
    "customer": ("kunnr", "customernumber", "customerno", "customercode", "customer"),
    "amount": ("dmbtr", "amountinlocalcurrency", "amountlc", "debittotal", "amount"),
    "signed": ("dmbtrsigned", "signedamount", "amountsigned"),
    "sign": ("shkzb", "debitcreditindicator", "debitcredit"),
    "inv": ("budat", "postingdate", "invoicedate"),
    "due": ("faedt", "netduedate", "paymentduedate", "duedate"),
    "base": ("zfbdt", "baselinedate"),
    "clear": ("augdt", "clearingdate"),
    "doc": ("blart", "doctype", "documenttype"),
    "term": ("zterm", "paymentterm", "paymentterms", "termscode"),
    "days": ("zbd1t", "netdays", "termdays"),
    "belnr": ("belnr", "documentnumber", "docnumber"),
    "year": ("gjahr", "fiscalyear"),
    "line": ("buzei", "lineitem", "item"),
    "company": ("bukrs", "companycode"),
    "key_date": ("keydate", "reportingdate", "asofdate", "snapshotdate", "balancedate"),
    "text": ("ltext", "text", "description", "text1"),
}


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def col(df, key):
    cols = {_norm(c): c for c in df.columns}
    for s in SYN[key]:
        if s in cols:
            return cols[s]
    return None


def to_dates(series):
    if str(series.dtype).startswith("datetime"):
        return series
    s = series.astype(str).str.strip()
    if s.str.fullmatch(r"\d{8}(\.0)?").mean() > 0.5:
        return pd.to_datetime(s.str.replace(r"\.0$", "", regex=True), format="%Y%m%d", errors="coerce")
    try:
        return pd.to_datetime(series, errors="coerce", format="mixed")
    except (TypeError, ValueError):
        return pd.Series([pd.NaT] * len(series), index=series.index)


def to_numbers(series):
    t = series.astype(str).str.strip().str.replace(r"[,\s₹$€£]", "", regex=True).str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    t = t.str.replace(r"^(\d[\d.]*)-$", r"-\1", regex=True)
    return pd.to_numeric(t, errors="coerce")


def ident(series):
    """Customer / document identifiers compared as text without padding zeros or '.0' (so 1100011 == '0001100011')."""
    return series.astype(str).str.strip().str.replace(r"\.0$", "", regex=True).str.lstrip("0")


def fmt(v):
    a = abs(v)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{v / div:,.2f}{suf}"
    return f"{v:,.2f}"


# ---------------------------------------------------------------- finding the data
def _item_frame(name, df):
    """The normalised item frame of a table, or None when it is not a customer line-item table."""
    cust, inv = col(df, "customer"), col(df, "inv")
    amt, signed, sign = col(df, "amount"), col(df, "signed"), col(df, "sign")
    if not (cust and inv and (signed or (amt and sign))):
        return None
    f = pd.DataFrame(index=df.index)
    if signed:
        f["amount"] = to_numbers(df[signed])
    else:
        f["amount"] = to_numbers(df[amt]).abs() * df[sign].astype(str).str.strip().str.upper().map({"S": 1, "H": -1})
    f["customer"] = ident(df[cust])
    f["inv"] = to_dates(df[inv])
    f["clear"] = to_dates(df[col(df, "clear")]) if col(df, "clear") else pd.NaT
    due, base, days = col(df, "due"), col(df, "base"), col(df, "days")
    f["due"] = to_dates(df[due]) if due else pd.NaT
    if base and days:  # no due date column (or gaps): baseline date + net days
        calc = to_dates(df[base]) + pd.to_timedelta(to_numbers(df[days]).fillna(0), unit="D")
        f["due"] = f["due"].fillna(calc) if due else calc
    f["doc"] = df[col(df, "doc")].astype(str).str.strip().str.upper() if col(df, "doc") else None
    f["term"] = df[col(df, "term")].astype(str).str.strip().str.upper().replace({"NAN": None, "": None}) if col(df, "term") else None
    f["days"] = to_numbers(df[days]) if days else float("nan")
    b, y, ln, co = (col(df, k) for k in ("belnr", "year", "line", "company"))
    if b:
        key = ident(df[b])
        for c in (co, y, ln):
            if c:
                key = ident(df[c]) + "|" + key if c == co else key + "|" + ident(df[c])
        f["key"] = key
    else:
        f["key"] = None
    f["table"] = name
    return f.dropna(subset=["amount", "inv", "customer"])


def doc_classes(tables):
    """{document type: 'payment' | 'credit_memo' | 'invoice'} from a document-type master (type + description), else {}."""
    for df in tables.values():
        d, t = col(df, "doc"), col(df, "text")
        if d and t and len(df) <= 500 and not col(df, "customer"):
            out = {}
            for code, text in zip(df[d].astype(str).str.strip().str.upper(), df[t].astype(str).str.lower()):
                if "vendor" in text:
                    continue  # supplier documents are not customer receivables
                out[code] = ("payment" if any(w in text for w in PAYMENT_WORDS) else
                             "credit_memo" if any(w in text for w in CREDIT_MEMO_WORDS) else "invoice")
            return out
    return {}


def term_master(tables):
    """{term code: (days, description)} from a payment-terms master (term + net days), else {}."""
    for df in tables.values():
        t, d = col(df, "term"), col(df, "days")
        if t and d and len(df) <= 500 and not col(df, "customer") and not col(df, "inv"):
            tx = col(df, "text")
            return {str(c).strip().upper(): (float(n), str(df[tx].iloc[i]) if tx else "") for i, (c, n) in enumerate(zip(df[t], to_numbers(df[d]))) if pd.notna(n)}
    return {}


def dataset_date(tables, items):
    """The dataset's own reporting date: a KEY_DATE-style column (latest value), else the last posting / clearing date."""
    best = None
    for df in tables.values():
        c = col(df, "key_date")
        if c:
            d = to_dates(df[c]).dropna()
            if len(d):
                best = d.max() if best is None else max(best, d.max())
    if best is not None:
        return best.normalize(), "a KEY_DATE column in the data"
    cand = [x for x in (items["inv"].max(), items["clear"].max()) if pd.notna(x)]
    return (max(cand).normalize(), "the last posting / clearing date in the data") if cand else (None, "")


def load(tables):
    frames = [f for n, df in tables.items() if (f := _item_frame(n, df)) is not None and len(f)]
    if not frames:
        return None
    items = pd.concat(frames, ignore_index=True)
    # the same item in several tables is one item: keep the record that carries a clearing date (the most recent state)
    keyed = items[items["key"].notna()].sort_values("clear", na_position="first").drop_duplicates("key", keep="last")
    items = pd.concat([keyed, items[items["key"].isna()]], ignore_index=True)
    return items


def open_at(items, d):
    d = pd.Timestamp(d)
    return items[(items["inv"] <= d) & (items["clear"].isna() | (items["clear"] > d))]


# ---------------------------------------------------------------- the KPIs
def compute(tables, kpis, as_of=None, period_days=365):
    """Fill the six receivable KPIs (dicts from analyst_kpis) in place. Returns True when the engine handled the data."""
    items = load(tables)
    if items is None or len(items) < 2 or not (items["clear"].notna().any() or items["inv"].notna().any()):
        return False
    k = {x["key"]: x for x in kpis}
    ds_date, ds_src = dataset_date(tables, items)
    if ds_date is None:
        return False
    for x in kpis:  # the engine owns these KPIs now: nothing from the generic calculation may survive where inputs are missing
        x.update(value=None, display="Insufficient Data", status="needs_data", detail=[], note="", rows_used=0, columns=[], unit="", missing=[])
    req = pd.Timestamp(as_of) if as_of else None
    when = req if req is not None else ds_date
    if req is None:
        mode, mode_txt = "dataset", f"Reporting date {when.date()} (from {ds_src})"
    elif req > ds_date:
        mode, mode_txt = "future_simulation", f"Reporting date {when.date()} is after the data ({ds_date.date()}): SIMULATION, no postings exist after the dataset date"
    else:
        mode, mode_txt = "historical", f"Historical snapshot at {when.date()} (rebuilt from open and cleared items; dataset date {ds_date.date()})"
    last_post = items["inv"].max()
    first_post = items["inv"].min()
    p_end = min(when, last_post)
    p_start = max(p_end - pd.Timedelta(days=period_days - 1), first_post)
    days = int((p_end - p_start).days) + 1
    period = f"{p_start.date()} to {p_end.date()} ({days} days)"
    sources = sorted(items["table"].unique())

    def put(key, value, display, unit, calc, detail=None, note="", columns=None, rows=0, status="available", formula=None):
        k[key].update(value=value, display=display, unit=unit, status=status, detail=detail or [], note=note, rows_used=int(rows),
                      sources=sources, period=period if key not in ("oar", "aged_receivables", "credit_concentration") else str(when.date()),
                      snapshot=mode, snapshot_note=mode_txt, calc=calc, missing=[], columns=columns or [])
        if formula:
            k[key]["formula"] = formula

    def insufficient(key, what):
        k[key].update(missing=what, sources=sources, snapshot=mode, snapshot_note=mode_txt)

    classes = doc_classes(tables)
    openers = open_at(items, when)
    base_cols = ["amount (signed)", "posting date", "clearing date"]

    # ---- OAR
    if len(openers):
        oar = float(openers["amount"].sum())
        put("oar", round(oar, 2), fmt(oar), "amount", [
            {"label": "Open items counted", "value": f"{len(openers):,}"},
            {"label": "Debit items", "value": f"{fmt(float(openers[openers['amount'] > 0]['amount'].sum()))}"},
            {"label": "Credit items (unapplied credits)", "value": f"{fmt(float(openers[openers['amount'] < 0]['amount'].sum()))}"},
            {"label": "Cleared items excluded", "value": f"{int((~items.index.isin(openers.index)).sum()):,}"}],
            rows=len(openers), columns=base_cols, formula="SUM(signed amount) of customer items open at the reporting date (cleared items excluded)",
            note=mode_txt)
    else:
        insufficient("oar", ["Customer open items (amount, posting date, clearing date)"])

    # ---- net credit sales, average AR, DSO, ART
    inper = items[(items["inv"] >= p_start) & (items["inv"] <= p_end)]
    if classes:
        cls = inper["doc"].map(classes).fillna("invoice")
        sales = float(inper[(inper["amount"] > 0) & (cls == "invoice")]["amount"].sum())
        memos = float(-inper[(inper["amount"] < 0) & (cls == "credit_memo")]["amount"].sum())
        sales_note = "Credit memos identified from the document-type master."
    else:
        sales = float(inper[inper["amount"] > 0]["amount"].sum())
        memos = 0.0
        sales_note = "No document-type master found, so every debit counts as a sale and credit memos could not be netted."
    net_sales = sales - memos
    opening = open_at(items, p_start - pd.Timedelta(days=1))
    ar_open = float(opening["amount"].sum()) if len(opening) else 0.0
    ar_close = float(openers["amount"].sum()) if len(openers) else None
    if ar_close is not None and net_sales > 0:
        avg_ar = (ar_open + ar_close) / 2
        calc = [{"label": "Reporting period", "value": period}, {"label": "Invoices (debits)", "value": fmt(sales)},
                {"label": "Credit memos", "value": f"-{fmt(memos)}"}, {"label": "Net credit sales", "value": fmt(net_sales)},
                {"label": "Receivables at period start", "value": fmt(ar_open)}, {"label": "Receivables at reporting date", "value": fmt(ar_close)},
                {"label": "Average receivables", "value": fmt(avg_ar)}]
        if avg_ar > 0:
            dso = avg_ar / net_sales * days
            put("dso", round(dso, 1), f"{dso:.1f} days", "days", calc, rows=len(inper), columns=base_cols + ["document type"],
                formula=f"(Average receivables / Net credit sales) x period days ({days})", note=f"{sales_note} {mode_txt}".strip())
            art = net_sales / avg_ar
            put("art", round(art, 2), f"{art:.2f}x", "x", calc, rows=len(inper), columns=base_cols + ["document type"],
                formula="Net credit sales / Average receivables", note=f"{sales_note} {mode_txt}".strip())
        else:
            insufficient("dso", ["Average receivables are zero or negative for the period"])
            insufficient("art", ["Average receivables are zero or negative for the period"])
    else:
        why = ["Net credit sales for the reporting period (customer invoices)"] if net_sales <= 0 else ["Customer open items"]
        insufficient("dso", why)
        insufficient("art", why)

    # ---- aged receivables (open debit items, by overdue days from the due date)
    debit = openers[openers["amount"] > 0]
    aged = debit[debit["due"].notna()].copy()
    if len(aged):
        aged["over"] = (when - aged["due"]).dt.days
        tot, cnt = float(aged["amount"].sum()), len(aged)
        det = []
        for lo, hi, label in AGE_BUCKETS:
            part = aged[(aged["over"] >= lo) & (aged["over"] <= hi)]
            amt = float(part["amount"].sum())
            det.append({"label": label, "amount": round(amt, 2), "count": int(len(part)), "share": round(100 * amt / tot, 1),
                        "count_share": round(100 * len(part) / cnt, 1)})
        over30 = round(100 * float(aged[aged["over"] > 30]["amount"].sum()) / tot, 1)
        over30n = round(100 * float((aged["over"] > 30).sum()) / cnt, 1)
        skipped = len(debit) - len(aged)
        put("aged_receivables", over30, f"{over30}% overdue by more than 30 days", "%", [
            {"label": "Open debit items", "value": f"{cnt:,} ({fmt(tot)})"}, {"label": "Overdue > 30 days by amount", "value": f"{over30}%"},
            {"label": "Overdue > 30 days by count", "value": f"{over30n}%"}], detail=det, rows=cnt, columns=["due date (FAEDT)", "amount (signed)", "clearing date"],
            formula="Reporting date - due date (FAEDT) for outstanding debit items; shown by amount and by count",
            note=(f"{skipped} open debit items have no due date and are not aged. " if skipped else "") + mode_txt)
    else:
        insufficient("aged_receivables", ["Due date (FAEDT, or baseline date + net days) on open debit items"])

    # ---- credit concentration (positive customer net balances)
    if len(openers):
        net = openers.groupby("customer")["amount"].sum()
        pos = net[net > 0].sort_values(ascending=False)
        if len(pos):
            tot = float(pos.sum())
            top = round(100 * float(pos.iloc[0]) / tot, 1)
            put("credit_concentration", top, f"{top}% in the largest customer", "%", [
                {"label": "Customers with a positive net balance", "value": f"{len(pos):,} of {len(net):,}"},
                {"label": "Largest customer balance", "value": fmt(float(pos.iloc[0]))}, {"label": "Total positive balances", "value": fmt(tot)}],
                detail=[{"label": str(c), "amount": round(float(v), 2), "share": round(100 * float(v) / tot, 1)} for c, v in pos.head(5).items()],
                rows=len(openers), columns=["customer", "amount (signed)"],
                formula="Largest positive customer net balance / total of positive customer net balances x 100",
                note=f"Top 5 customers hold {round(100 * float(pos.head(5).sum()) / tot, 1)}% of positive balances. {mode_txt}")
        else:
            insufficient("credit_concentration", ["At least one customer with a positive net open balance"])
    else:
        insufficient("credit_concentration", ["Customer open items"])

    # ---- payment terms (most frequent term on the invoices of the period)
    master = term_master(tables)
    inv_items = inper[inper["amount"] > 0]
    if classes:
        inv_items = inv_items[inv_items["doc"].map(classes).fillna("invoice") == "invoice"]
    if inv_items["term"].notna().any():
        counts = inv_items["term"].dropna().value_counts()
        code = str(counts.index[0])
        d_item = inv_items[inv_items["term"] == code]["days"].dropna()
        days_v = master[code][0] if code in master else (float(d_item.mode().iloc[0]) if len(d_item) else None)
        if days_v is not None:
            det = [{"label": f"{c} · {master[c][1]}" if c in master and master[c][1] else str(c), "count": int(n), "share": round(float(100 * n / counts.sum()), 1)} for c, n in counts.items()]
            put("payment_terms", int(days_v), f"{int(days_v)} days most common", "days", [
                {"label": "Most frequent term", "value": f"{code}" + (f" · {master[code][1]}" if code in master and master[code][1] else "")},
                {"label": "Days (terms master / ZBD1T)", "value": f"{int(days_v)}"}, {"label": "Invoices counted", "value": f"{int(counts.sum()):,}"}],
                detail=det, rows=int(counts.sum()), columns=["payment term (ZTERM)", "net days (ZBD1T)"],
                formula="Most frequent payment term (ZTERM) on the period's customer invoices; days from the terms master or ZBD1T",
                note=("Days from the payment-terms master. " if code in master else "Days from the items' ZBD1T. ") + mode_txt)
        else:
            insufficient("payment_terms", ["Net days for the payment term (terms master or ZBD1T)"])
    elif inv_items["days"].notna().any():
        c = inv_items["days"].dropna()
        v = int(c.mode().iloc[0])
        put("payment_terms", v, f"{v} days most common", "days", [{"label": "Invoices counted", "value": f"{len(c):,}"}], rows=len(c),
            columns=["net days (ZBD1T)"], formula="Most frequent net payment days (ZBD1T) on the period's customer invoices", note=mode_txt)
    else:
        insufficient("payment_terms", ["Payment terms (ZTERM) or net days (ZBD1T) on customer invoices"])
    return True


def sales_summary(tables):
    """Net invoiced amount over the whole data (deduplicated customer items; invoices minus credit memos) and its date span,
    for the annual-revenue KPI. None when the data has no customer item tables."""
    items = load(tables)
    if items is None or not len(items):
        return None
    classes = doc_classes(tables)
    cls = items["doc"].map(classes).fillna("invoice") if classes else pd.Series("invoice", index=items.index)
    inv = items[(items["amount"] > 0) & (cls == "invoice")]
    memos = float(-items[(items["amount"] < 0) & (cls == "credit_memo")]["amount"].sum()) if classes else 0.0
    if not len(inv):
        return None
    return {"invoiced": float(inv["amount"].sum()) - memos, "first": inv["inv"].min(), "last": inv["inv"].max(),
            "sources": sorted(items["table"].unique()), "credit_memos": memos}

"""Headline business-value model for the Company Profile.

Mirrors the "Business-value sheet" of Finance_Process_Agentifier.html: every figure is
    user drivers x industry benchmark x adoption ramp.
The benchmarks and per-agent rules below are copied from that file (BENCH + VALUE_RULES).
With no captured process there is no agent roster, so, exactly like the reference, the default roster is used:
Invoice Capture & Matching, Reconciliation, Close Task Orchestrator, Report Compilation.
The same formulas live in the frontend (src/lib/valueModel.js); a parity test pins both to the same numbers.
"""
import math

# key: (label, default) -- no range limits: the only rule on a driver is that it is a number greater than 0. The 15 drivers of the reference "Value drivers" card, in its order
DRIVERS = {
    "revenueM": ("Annual revenue (₹ Cr)", 500),
    "financeFtes": ("Finance FTEs (total)", 40),
    "fteCostK": ("Fully-loaded cost per FTE (₹K/yr)", 65),
    "invoices": ("Vendor invoices per year", 60000),
    "costPerInvoice": ("Cost per invoice processed (₹)", 8),
    "errorRate": ("Invoice/transaction error rate (%)", 3),
    "errorCost": ("Cost per error/exception (₹)", 45),
    "apFtes": ("AP / P2P FTEs", 8),
    "arFtes": ("AR / collections FTEs", 6),
    "closeFtes": ("Close & reporting FTEs", 8),
    "planFtes": ("FP&A / planning FTEs", 5),
    "closeDays": ("Current close duration (working days)", 12),
    "dso": ("Current DSO (days)", 52),
    "badDebtPct": ("Bad debt (% of revenue)", 1),
    "wacc": ("WACC (%)", 10),
}
DEFAULT_ADOPTION = 60
ADOPTION_MIN, ADOPTION_MAX = 10, 100

# Benchmarks copied from the reference BENCH table.
APBOTS_COST_CUT = 0.50      # AP cognitive bots: >50% cost reduction
ERR_CUT = 0.50              # error/exception reduction
RECON_AUTO = 0.70           # reconciliation & journal automation share
CLOSE_CUT = 0.60            # close cycle compression
REPORT_AUTO = 0.60          # report compilation automation share


def default_drivers():
    return {k: v[1] for k, v in DRIVERS.items()}


def _round_half_up(x):
    return math.floor(x + 0.5)  # JS Math.round semantics, so the frontend and backend agree


def compute(drivers, adoption_pct=DEFAULT_ADOPTION):
    """The reference computeValue() with its default roster (no process captured): Invoice Capture & Matching,
    Reconciliation, Close Task Orchestrator and Report Compilation. Only these 5 headline figures are produced."""
    d = {**default_drivers(), **(drivers or {})}
    a = adoption_pct / 100
    fte_cost = d["fteCostK"] * 1000
    total = (
        d["invoices"] * d["costPerInvoice"] * APBOTS_COST_CUT * a                              # invCapture: processing
        + d["invoices"] * (d["errorRate"] / 100) * d["errorCost"] * ERR_CUT * a                 # invCapture: errors
        + RECON_AUTO * 0.35 * d["closeFtes"] * fte_cost * a                                     # reconAgent
        + d["closeFtes"] * fte_cost * (d["closeDays"] / 21) * CLOSE_CUT * a * 0.5               # closeOrch
        + REPORT_AUTO * 0.25 * d["closeFtes"] * fte_cost * a                                    # reportCompiler
    )
    finance_cost = d["financeFtes"] * fte_cost
    new_close = min(d["closeDays"], max(2, _round_half_up(d["closeDays"] * (1 - CLOSE_CUT * a))))
    return {
        "adoption_pct": adoption_pct,
        "total_annual_value": total,
        "fte_equivalent": total / fte_cost if fte_cost else 0,
        "close_days_current": d["closeDays"],
        "close_days_projected": new_close,
        "value_vs_finance_cost_pct": 100 * total / finance_cost if finance_cost else 0,
        "three_year_value_flat": total * 3,
    }


def value_lines():
    """The value lines behind the headline (the reference's default roster) and the benchmark parameter each one uses.
    These are the exact parameters compute() multiplies by, so the benchmarks shown can never drift from the numbers."""
    return [
        {"agent": "Invoice Capture & Matching Agent", "line": "Invoice-processing cost reduction",
         "formula": "invoices × cost/invoice × 50% (AP-bots benchmark) × adoption",
         "param": "apBots", "label": "AP cognitive bots outcome", "value": APBOTS_COST_CUT, "unit": "cost reduction"},
        {"agent": "Invoice Capture & Matching Agent", "line": "Exception/error cost avoided",
         "formula": "invoices × error% × cost/error × 50% error-cut × adoption",
         "param": "errCut", "label": "Error/exception reduction", "value": ERR_CUT, "unit": "of error cost"},
        {"agent": "Reconciliation Agent", "line": "Reconciliation labour",
         "formula": "70% recon-automation share × 35% of close-team cost × adoption",
         "param": "reconAuto", "label": "Reconciliation & journal automation", "value": RECON_AUTO, "unit": "share of task hours"},
        {"agent": "Close Task Orchestrator", "line": "Close compression",
         "formula": "close-team cost × close-days share of month × cycle-cut × adoption",
         "param": "closeCut", "label": "Close cycle compression", "value": CLOSE_CUT, "unit": "cycle-time reduction"},
        {"agent": "Report Compilation Agent", "line": "Report/pack compilation",
         "formula": "60% report-automation share × 25% of close/reporting cost × adoption",
         "param": "reportAuto", "label": "Report compilation automation", "value": REPORT_AUTO, "unit": "share of task hours"},
    ]

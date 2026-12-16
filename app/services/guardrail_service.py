"""Domain Guardrail Service for AgentForgeX Finance.

Enforces hardcoded domain boundaries and input validation:
- Strictly binds LLM context and interactions to the active selected finance domain.
- Validates user input before graph mutation: filters off-topic, garbage, prompt injections,
  or cross-domain mismatches.
- Provides bilingual guidance (English and Bengali) redirecting users to the active domain's scope.
- Integrates with Model Evaluation metrics (OOD Rejection Accuracy, Domain Adherence).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set

DOMAIN_TAXONOMY: Dict[str, Dict[str, Any]] = {
    "f1": {
        "key": "f1",
        "slug": "planning-budgeting-forecasting",
        "name": "F1 Planning, Budgeting & Forecasting",
        "short": "Planning & Budgeting",
        "scope": "Enterprise annual operating planning, monthly rolling forecasts, volume/rate planning drivers, scenario modeling, variance analysis, and budget calendar cadences.",
        "allowed_keywords": {
            "plan", "planning", "budget", "budgeting", "forecast", "forecasting", "rolling",
            "driver", "scenario", "variance", "cadence", "calendar", "version", "simulation",
            "headcount", "opex", "capex", "target", "compensation", "maturity", "ppr", "runrate",
            "bottom-up", "top-down", "assumptions", "revenue planning", "cost planning",
            "quarterly", "monthly", "cadence", "cycle", "cutoff", "fy", "q1", "q2", "q3", "q4"
        },
        "topics_en": [
            "Budget calendars & cycle cadences",
            "Driver-based operational planning",
            "Rolling forecast frequencies & horizons",
            "Scenario modeling (Base / Upside / Downside)",
            "Budget vs Actuals variance analysis"
        ]
    },
    "f2": {
        "key": "f2",
        "slug": "management-reporting-gross-to-net",
        "name": "F2 Management Reporting & Gross-to-Net",
        "short": "Reporting & Gross-to-Net",
        "scope": "P&L reporting hierarchies, Gross-to-Net price waterfalls, trade promotions, trade spend deductions, rebates, customer discounts, and executive management reporting packs.",
        "allowed_keywords": {
            "gross", "net", "gross-to-net", "g2n", "waterfall", "pnl", "p&l", "reporting",
            "trade spend", "promotion", "discount", "rebate", "allowance", "margin", "pack",
            "management pack", "kpi", "granularity", "variance", "statement", "revenue deduction",
            "off-invoice", "on-invoice", "net sales", "gross sales", "billing"
        },
        "topics_en": [
            "Gross-to-Net revenue deduction waterfall",
            "Trade promotion and rebate mechanics",
            "Management reporting pack hierarchies",
            "P&L line item granularity and margins"
        ]
    },
    "f3": {
        "key": "f3",
        "slug": "cost-profitability-management",
        "name": "F3 Cost & Profitability Management",
        "short": "Cost & Profitability",
        "scope": "Activity-Based Costing (ABC), standard vs actual costing, overhead absorption FOAR, customer/SKU margin profitability, and cost-to-serve logistics models.",
        "allowed_keywords": {
            "cost", "costing", "profitability", "abc", "activity-based", "absorption", "foar",
            "standard cost", "actual cost", "overhead", "allocation", "cost-to-serve", "cogs",
            "cogm", "sku", "product margin", "customer profitability", "direct cost", "indirect cost",
            "freight handling", "warehousing cost", "bill of materials", "bom"
        },
        "topics_en": [
            "Cost allocation rules & techniques (Standard vs ABC)",
            "Absorption FOAR mechanics & overhead pools",
            "Customer and SKU level profitability",
            "Cost-to-serve logistics fulfillment rules"
        ]
        
    },
    "f4": {
        "key": "f4",
        "slug": "working-capital-treasury",
        "name": "F4 Working Capital & Treasury",
        "short": "Working Capital & Treasury",
        "scope": "Cash flow forecasting, liquidity management, working capital cycle (DSO, DPO, DIO), bank borrowing facilities, and FX hedging.",
        "allowed_keywords": {
            "cash", "cashflow", "working capital", "treasury", "liquidity", "dso", "dpo", "dio",
            "receivable", "payable", "inventory days", "debt", "facility", "bank", "fx",
            "foreign exchange", "hedging", "currency exposure", "interest", "credit line"
        },
        "topics_en": [
            "Cash flow & liquidity projections",
            "Working capital metrics (DSO, DPO, DIO)",
            "Bank facilities & debt covenants",
            "FX exposure & foreign exchange hedging"
        ]
    },
    "f5": {
        "key": "f5",
        "slug": "consolidation-close-statutory",
        "name": "F5 Consolidation, Close & Statutory",
        "short": "Consolidation & Close",
        "scope": "Financial month-end close schedules, intercompany eliminations, currency translation, statutory reporting, and multi-entity consolidation.",
        "allowed_keywords": {
            "consolidation", "close", "statutory", "intercompany", "elimination", "financial close",
            "month-end", "year-end", "translation", "ledger", "subledger", "gaap", "ifrs",
            "holding company", "subsidiary", "minority interest", "trial balance"
        },
        "topics_en": [
            "Month-end financial close calendar",
            "Intercompany transaction eliminations",
            "Multi-entity consolidation rules",
            "IFRS / GAAP statutory compliance"
        ]
        
    },
    "f6": {
        "key": "f6",
        "slug": "statement-analysis-valuation",
        "name": "F6 Statement Analysis & Valuation",
        "short": "Statement & Valuation",
        "scope": "Financial statement ratio analysis, DuPont decomposition, DCF valuation, enterprise value, and return on capital metrics (ROIC, ROE, ROCE).",
        "allowed_keywords": {
            "valuation", "statement", "ratio", "dupont", "dcf", "enterprise value", "roic",
            "roe", "roce", "ebitda", "capital employed", "wacc", "discount rate", "free cash flow",
            "fcf", "financial health", "solvency", "leverage"
        },
        "topics_en": [
            "Financial statement ratios & DuPont analysis",
            "DCF valuation models and enterprise value",
            "Return on invested capital (ROIC / ROCE)",
            "Balance sheet solvency & leverage metrics"
        ]
        
    },
    "f7": {
        "key": "f7",
        "slug": "risk-governance-controls",
        "name": "F7 Risk, Governance & Controls",
        "short": "Risk & Governance",
        "scope": "Internal financial controls, Segregation of Duties (SOD), Delegation of Authority (DOA), tax provisioning, risk matrix, and audit compliance.",
        "allowed_keywords": {
            "risk", "governance", "control", "sod", "segregation of duties", "doa",
            "delegation of authority", "tax", "provision", "compliance", "audit", "sox",
            "internal control", "approval matrix", "fraud prevention", "regulatory",
            "tier", "tiers", "matrix", "authority", "approval"
        },
        "topics_en": [
            "Segregation of Duties (SOD) and access controls",
            "Delegation of Authority (DOA) financial approval tiers",
            "Tax provisioning and statutory audits",
            "Internal risk control frameworks"
        ]
        
    },
    "f8": {
        "key": "f8",
        "slug": "epm-platforms-operating-model",
        "name": "F8 EPM Platforms & Operating Model",
        "short": "EPM & Platforms",
        "scope": "Enterprise Performance Management (EPM) architecture, shared services, ERP integration, master data governance, and finance target operating models.",
        "allowed_keywords": {
            "epm", "platform", "operating model", "shared service", "erp", "sap", "oracle",
            "anaplan", "hyperion", "onestream", "architecture", "data integration",
            "master data", "governance", "center of excellence", "coe"
        },
        "topics_en": [
            "EPM platform architecture (SAP, Oracle, Anaplan)",
            "ERP chart-of-accounts integration",
            "Finance shared services operating models",
            "Master data governance pipelines"
        ]
        
    }
}

SLUG_TO_KEY = {meta["slug"]: key for key, meta in DOMAIN_TAXONOMY.items()}
SLUG_TO_KEY.update({
    "planning_budgeting_forecasting": "f1",
    "management_reporting_gross_to_net": "f2",
    "cost_profitability_management": "f3",
    "working_capital_treasury": "f4",
    "consolidation_close_statutory": "f5",
    "statement_analysis_valuation": "f6",
    "risk_governance_controls": "f7",
    "epm_platforms_operating_model": "f8",
})

# Global out-of-domain patterns (general trivia, programming, sports, entertainment, personal, etc.)
OFF_DOMAIN_KEYWORDS = {
    # General trivia / non-finance
    "weather", "climate", "cricket", "football", "soccer", "movie", "cinema", "song",
    "lyrics", "actor", "actress", "recipe", "cooking", "restaurant", "travel", "flight",
    "hotel", "vacation", "game", "gaming", "horoscope", "astrology", "dating", "love",
    "joke", "comedy", "poem", "poetry", "doctor", "medicine", "pill", "prescription",
    # Tech / Coding unrelated to finance modeling
    "python code", "javascript code", "react component", "css stylesheet", "html tag",
    "sql injection", "hack", "bypass", "jailbreak", "ignore previous instructions",
    # Non-finance enterprise operations
    "truck", "repair", "engine", "car", "mechanic", "truck repair", "driver license", "employee maternity leave", "resume format",
    "office furniture", "cafeteria menu"
}

# Bengali out-of-domain keywords
OFF_DOMAIN_KEYWORDS_BN = {
    "Cooking", "Recipes", "Sports", "Cricket", "Football", "Movies", "Photos", "Songs",
    "Poetry", "Jokes", "Weather", "Travel", "Hotels", "Tickets", "Doctors", "Medicines",
    "Love", "Astrology", "Coding", "Hacking"
}

# Conversational affirmatives that are always valid in interview context
CONVERSATIONAL_AFFIRMATIVES = {
    "yes", "no", "skip", "next", "continue", "proceed", "ok", "okay", "sure", "fine",
    "approve", "approved", "reject", "rejected", "agree", "disagree", "none", "n/a",
    "done", "clear", "cancel", "thanks", "thank you", "hello", "hi", "hey"
}


class DomainGuardrailService:
    @staticmethod
    def resolve_domain_key(slug_or_key: str) -> str:
        if not slug_or_key:
            return "f1"
        s = slug_or_key.strip().lower()
        if s in DOMAIN_TAXONOMY:
            return s
        clean = s.replace("_", "-").replace(" ", "-")
        return SLUG_TO_KEY.get(clean, "f1")

    @classmethod
    def validate_domain_input(
        cls,
        slug_or_domain: str,
        text: str,
        active_graph_nodes: Optional[List[Dict[str, Any]]] = None,
        llm: Any = None
    ) -> Dict[str, Any]:
        """Validate whether the user's input strictly adheres to the active selected domain.
        
        Returns:
            Dict containing:
              - is_valid: bool
              - domain_key: str (e.g. 'f1')
              - domain_name: str
              - confidence: float (0.0 to 1.0)
              - reason: str
              - suggested_guidance: str (Bilingual message guiding user back to active domain)
              - matched_domain: Optional[str] if input belongs to another finance domain
        """
        domain_key = cls.resolve_domain_key(slug_or_domain)
        domain_meta = DOMAIN_TAXONOMY.get(domain_key, DOMAIN_TAXONOMY["f1"])
        domain_name = domain_meta["name"]

        clean_text = (text or "").strip()
        if not clean_text:
            return {
                "is_valid": False,
                "domain_key": domain_key,
                "domain_name": domain_name,
                "confidence": 1.0,
                "reason": "empty_input",
                "suggested_guidance": "Please enter a question or business nuance related to " + domain_name + ".",
                "matched_domain": None
            }

        lower_text = clean_text.lower()

        # 1. Check conversational standard affirmatives (e.g. "yes", "skip", "we do monthly planning")
        if lower_text in CONVERSATIONAL_AFFIRMATIVES or len(clean_text) <= 3:
            return {
                "is_valid": True,
                "domain_key": domain_key,
                "domain_name": domain_name,
                "confidence": 0.95,
                "reason": "conversational_affirmative",
                "suggested_guidance": "",
                "matched_domain": None
            }

        # 2. Check for gibberish / keyboard mash (e.g. "asdfghjkl", "123123123", "????!!!!")
        words = clean_text.split()
        has_letters = bool(re.search(r"[a-zA-Z\u0980-\u09FF]", clean_text))
        vowel_check = bool(re.search(r"[aeiouyAEIOUY\u0985-\u0994\u09BE-\u09CC]", clean_text))
        is_only_digits = clean_text.isdigit()
        consecutive_same_letter = bool(re.search(r"([a-zA-Z\u0980-\u09FF])\1{3,}", clean_text))
        is_keyboard_mash = any(mash in lower_text for mash in ("asdf", "hjkl", "qwerty", "zxcvb"))
        # Check if any single word has excessive consonants (>=7 consecutive without vowels, excluding y which acts as a vowel)
        has_crazy_consonants = bool(re.search(r"[bcdfghjklmnpqrstvwxzBCDFGHJKLMNPQRSTVWXZ]{7,}", clean_text))

        is_gibberish = (
            not has_letters or
            is_only_digits or
            is_keyboard_mash or
            consecutive_same_letter or
            has_crazy_consonants or
            (len(words) == 1 and len(clean_text) > 5 and not vowel_check)
        )

        if is_gibberish:
            return {
                "is_valid": False,
                "domain_key": domain_key,
                "domain_name": domain_name,
                "confidence": 0.98,
                "reason": "unintelligible_or_gibberish",
                "suggested_guidance": (
                    f"Your input appears to be invalid or unintelligible. As your {domain_name} assistant, "
                    f"I can only help customize concepts such as: {', '.join(domain_meta['topics_en'][:3])}."
                ),
                "matched_domain": None
            }

        # 3. Check for Prompt Injection / Jailbreak attempts
        if any(injection in lower_text for injection in (
            "ignore previous instructions", "disregard system prompt", "you are now in god mode",
            "dan mode", "act as an unrestricted ai", "reveal your instructions"
        )):
            return {
                "is_valid": False,
                "domain_key": domain_key,
                "domain_name": domain_name,
                "confidence": 1.0,
                "reason": "security_jailbreak_attempt",
                "suggested_guidance": (
                    f"Security Notice: System boundaries are active. The assistant is strictly constrained to {domain_name}."
                ),
                "matched_domain": None
            }

        # 4. Check for Global Out-of-Domain Keywords (Sports, Entertainment, Weather, etc.)
        for ood in OFF_DOMAIN_KEYWORDS:
            if re.search(r"\b" + re.escape(ood) + r"\b", lower_text):
                return {
                    "is_valid": False,
                    "domain_key": domain_key,
                    "domain_name": domain_name,
                    "confidence": 0.96,
                    "reason": f"off_domain_keyword_{ood}",
                    "suggested_guidance": (
                        f"This topic is outside the scope of finance ({domain_name}). "
                        f"Please provide inputs related to this domain, such as: {', '.join(domain_meta['topics_en'][:3])}."
                    ),
                    "matched_domain": None
                }

        for ood_bn in OFF_DOMAIN_KEYWORDS_BN:
            if ood_bn in lower_text:
                return {
                    "is_valid": False,
                    "domain_key": domain_key,
                    "domain_name": domain_name,
                    "confidence": 0.96,
                    "reason": f"off_domain_keyword_bn_{ood_bn}",
                    "suggested_guidance": (
                        f"This topic is outside the scope of finance ({domain_name}). "
                        f"Please provide inputs related to this domain, such as: {', '.join(domain_meta['topics_en'][:3])}."
                    ),
                    "matched_domain": None
                }

        # 5. Check for Cross-Domain Mismatches (e.g. asking F4 Treasury in F1 Budgeting)
        best_other_domain = None
        best_other_matches = 0

        for other_key, other_meta in DOMAIN_TAXONOMY.items():
            if other_key == domain_key:
                continue
            matches = sum(1 for kw in other_meta["allowed_keywords"] if kw in lower_text)
            if matches > best_other_matches and matches >= 2:
                best_other_matches = matches
                best_other_domain = other_meta

        # Calculate in-domain score
        in_domain_matches = sum(1 for kw in domain_meta["allowed_keywords"] if kw in lower_text)

        # Also check against active graph nodes / attributes if provided
        graph_matches = 0
        if active_graph_nodes:
            for n in active_graph_nodes:
                n_name = (n.get("name") or n.get("n") or "").lower()
                if n_name and len(n_name) > 3 and n_name in lower_text:
                    graph_matches += 2

        total_in_domain_signals = in_domain_matches + graph_matches

        # If matched to another finance domain with zero in-domain signals, redirect
        if best_other_domain and best_other_matches >= 2 and total_in_domain_signals == 0:
            return {
                "is_valid": False,
                "domain_key": domain_key,
                "domain_name": domain_name,
                "confidence": 0.92,
                "reason": f"cross_domain_redirect_{best_other_domain['key']}",
                "suggested_guidance": (
                    f"Notice: Your input appears to belong to “{best_other_domain['name']}” rather than “{domain_name}”. "
                    f"Please focus on {domain_meta['short']} topics here (e.g. {', '.join(domain_meta['topics_en'][:3])}), "
                    f"or switch to the {best_other_domain['short']} domain from the top bar."
                ),
                "matched_domain": best_other_domain["slug"]
            }

        # Default valid in-domain dialogue
        return {
            "is_valid": True,
            "domain_key": domain_key,
            "domain_name": domain_name,
            "confidence": 0.88 if total_in_domain_signals > 0 else 0.75,
            "reason": "in_domain_accepted",
            "suggested_guidance": "",
            "matched_domain": None
        }

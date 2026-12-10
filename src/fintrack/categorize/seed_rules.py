"""Starter rules for common Indian and French merchants. Inserted once, when the database is
first created; after that the rules are yours to edit (`fintrack rules ...`)."""

from __future__ import annotations

import sqlite3

from fintrack.db import category_id

CREDIT = {"amount_min_minor": 1}   # money in only
DEBIT = {"amount_max_minor": -1}   # money out only

# (category, [patterns], match_type, priority, extra conditions)
SEED_RULES: list[tuple[str, list[str], str, int, dict]] = [
    # More specific merchants first (priority 10) so they win over broader ones.
    ("Dining & Food Delivery", ["UBER EATS", "UBEREATS"], "contains", 10, {}),
    ("Groceries", ["SWIGGY INSTAMART", "INSTAMART"], "contains", 10, {}),
    ("Transfer Between Own Accounts", ["EXCHANGED TO"], "contains", 10, {}),

    ("Salary", ["SALARY", "SALAIRE"], "contains", 50, CREDIT),
    ("Interest & Dividends", [r"\bINT\.?\s*PD\b", "INTEREST", "INTERETS", "DIVIDEND"], "regex", 50, CREDIT),
    ("Refunds & Cashback", ["REFUND", "REVERSAL", "CASHBACK", "REMBOURSEMENT"], "contains", 50, CREDIT),
    ("Other Income", ["AIDE LOGEMENT", "CAF DE"], "contains", 50, CREDIT),

    ("Dining & Food Delivery", ["SWIGGY", "ZOMATO", "DELIVEROO", "DOMINOS", "STARBUCKS", "MCDONALD",
                                "BURGER KING", "BOULANGERIE", "RESTAURANT", "BRASSERIE", "CAFE "], "contains", 100, {}),
    ("Groceries", ["ZEPTO", "BLINKIT", "BIGBASKET", "DMART", "CARREFOUR", "MONOPRIX", "FRANPRIX", "LIDL",
                   "AUCHAN", "PICARD", "INTERMARCHE", "LECLERC", "NATURE BASKET"], "contains", 100, {}),
    ("Transport", [r"\bUBER\b", r"\bOLA\b", "RAPIDO", "RATP", "NAVIGO", r"\bBOLT\b", "TOTALENERGIES",
                   "PETROL", "FASTAG", "INDIAN OIL", "BHARAT PETROLEUM", "HPCL"], "regex", 100, {}),
    ("Travel", ["SNCF", "AIR FRANCE", "INDIGO", "MAKEMYTRIP", "AIRBNB", "BOOKING.COM", "IRCTC", "RYANAIR",
                "EASYJET", "CLEARTRIP"], "contains", 100, {}),
    ("Shopping", ["AMAZON", "FLIPKART", "MYNTRA", "AJIO", "FNAC", "DECATHLON", "ZARA", "IKEA", "NYKAA"],
     "contains", 100, {}),
    ("Bills & Utilities", ["FREE MOBILE", "ORANGE", "BOUYGUES", r"\bSFR\b", r"\bEDF\b", "ENGIE", "AIRTEL",
                           r"\bJIO\b", "BESCOM", "ELECTRICITY", "TATA POWER", "ACT FIBERNET"], "regex", 100, {}),
    ("Rent & Housing", ["LOYER", "FONCIA", r"\bRENT\b", "NOBROKER"], "regex", 100, DEBIT),
    ("Subscriptions", ["NETFLIX", "SPOTIFY", "YOUTUBE", "PRIME VIDEO", "APPLE.COM/BILL", "HOTSTAR",
                       "CANAL+", "DEEZER", "ICLOUD", "GOOGLE ONE", "CHATGPT", "CLAUDE.AI"], "contains", 100, {}),
    ("Health", ["PHARMACIE", "APOLLO", "1MG", "PHARMEASY", "DOCTOLIB", "HOSPITAL", "CLINIC"], "contains", 100, {}),
    ("Insurance", [r"\bLIC\b", "INSURANCE", "ASSURANCE", "MUTUELLE"], "regex", 100, DEBIT),
    ("Loan & EMI", [r"\bEMI\b", r"\bPRET\b", "ECHEANCE"], "regex", 100, DEBIT),
    ("Taxes", ["IMPOTS", "DGFIP", "INCOME TAX", r"\bTDS\b"], "regex", 100, DEBIT),
    ("Fees & Charges", ["FRAIS", "COTISATION", "COMMISSION", r"\bCHGS?\b", "SMS CHARGES", "ANNUAL FEE"],
     "regex", 100, DEBIT),
    ("Cash Withdrawal", ["ATM CASH WITHDRAWAL"], "exact", 100, {"field": "merchant"}),
    ("Investments & Savings", ["ZERODHA", "GROWW", "MUTUAL FUND", r"\bSIP\b", "KUVERA", "COIN BY"],
     "regex", 100, DEBIT),
    ("Education", ["UDEMY", "COURSERA"], "contains", 100, {}),
    ("Entertainment", ["BOOKMYSHOW", r"\bPVR\b", "CINEMA", r"\bUGC\b", "STEAM"], "regex", 100, {}),
    ("Gifts & Donations", ["DONATION", r"\bDON\b"], "regex", 100, DEBIT),
]


def seed_rules(conn: sqlite3.Connection) -> int:
    count = 0
    for category, patterns, match_type, priority, extra in SEED_RULES:
        cat = category_id(conn, category)
        opts = dict(extra)
        field = opts.pop("field", "description")
        for pattern in patterns:
            conn.execute(
                """INSERT INTO rules (priority, field, match_type, pattern, amount_min_minor, amount_max_minor,
                                      category_id) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (priority, field, match_type, pattern, opts.get("amount_min_minor"), opts.get("amount_max_minor"), cat),
            )
            count += 1
    return count

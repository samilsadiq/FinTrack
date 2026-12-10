"""Description normalization (for dedup) and merchant extraction (for rules and correction memory).

The same merchant should come out the same whichever source reported it, e.g. the ICICI alert
"DEBIT CARD ZEPTO MARKETPLACE" and the statement line "UPI/4321.../ZEPTO MARKETPLACE/zepto@ybl/..."
both give "Zepto Marketplace", so a correction made on one applies to the other.
"""

from __future__ import annotations

import re

_IN_PREFIX = re.compile(r"^(UPI|IMPS|NEFT|RTGS|MMT|ACH|INF|NFS|BIL|ECS|NACH|CMS|BBPS)[/\-]", re.I)
_SKIP_TOKENS = {
    "UPI", "IMPS", "NEFT", "RTGS", "MMT", "ACH", "INF", "NFS", "BIL", "ECS", "NACH", "CMS", "BBPS", "PAYMENT", "PAY",
    "SENT", "RECEIVED", "COLLECT", "NA", "MOB", "SUBSCRIPTION", "TRANSFER", "ICICI BANK", "AXIS BANK",
    "HDFC BANK", "YES BANK", "SBI", "KOTAK", "PAYTM",
}
_COMPANY_SUFFIX = re.compile(r"\s+(PVT\.?\s*LTD\.?|PRIVATE\s+LIMITED|LIMITED|LTD\.?|SARL|SAS|SA|INC\.?)$", re.I)

# French bank wording around the payee
_FR_PAYEE = [
    re.compile(r"\bDE:\s*(.+?)\s+(?:MOTIF|REF|ID)\b", re.I),       # VIR RECU ... DE: PAYER MOTIF: ...
    re.compile(r"\bVERS\s+(.+?)(?:\s+(?:MOTIF|REF)\b|$)", re.I),   # VIR SEPA EMIS VERS PAYEE ...
    re.compile(r"\bPOUR:\s*(.+?)\s+(?:MOTIF|REF|ID)\b", re.I),
]
_FR_PREFIXES = re.compile(
    r"^(?:CARTE\s+X?\d{4}\s+(?:\d{2}/\d{2}\s+)?|PRLV\s+SEPA\s+|PRELEVEMENT\s+(?:SEPA\s+)?"
    r"|VIR\s+(?:SEPA\s+)?(?:INST\s+)?(?:RECU\s+|EMIS\s+)?|PAIEMENT\s+(?:PAR\s+)?CB\s+|RETRAIT\s+DAB\s+"
    r"|DEBIT\s+CARD\s+)",
    re.I,
)
_FR_TAIL = re.compile(r"\s+(?:ECH/|ID\s+EMETTEUR|REF\b|MOTIF\b|NUM\b|DATE\b).*$", re.I)
_LONG_NUMBER = re.compile(r"\b\w*\d{5,}\w*\b")


def normalize_description(text: str) -> str:
    return " ".join(text.upper().split())


def merchant_key(merchant: str | None) -> str:
    """Case/spacing-insensitive key used by rules and the correction memory."""
    return " ".join((merchant or "").upper().split())


def _tidy(name: str) -> str:
    name = _LONG_NUMBER.sub("", name)
    name = re.sub(r"\s{2,}", " ", name).strip(" -/*:.")
    name = _COMPANY_SUFFIX.sub("", name).strip(" -/*:.")
    return name.title()[:60]


def extract_merchant(description: str) -> str:
    s = " ".join(description.split())
    if not s:
        return ""
    upper = s.upper()

    if re.search(r"\bCASH\s+WDL\b|\bATM\b|RETRAIT\s+DAB", upper):
        return "ATM Cash Withdrawal"

    # Indian slash/dash remarks: UPI/432112345678/SWIGGY/swiggy@axb/..., NEFT-REF-PAYER-...
    if _IN_PREFIX.match(upper):
        for token in re.split(r"[/\-*]", upper)[1:]:
            token = token.strip()
            if (not token or "@" in token or token in _SKIP_TOKENS or re.search(r"\d{5,}", token)
                    or re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", token)):  # IFSC
                continue
            if re.search(r"[A-Z]{2,}", token):
                return _tidy(token)

    for pattern in _FR_PAYEE:
        m = pattern.search(upper)
        if m:
            return _tidy(m.group(1))

    cleaned = _FR_TAIL.sub("", _FR_PREFIXES.sub("", upper))
    return _tidy(cleaned) or _tidy(upper)

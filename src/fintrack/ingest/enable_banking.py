"""Enable Banking (PSD2) client and transaction parser for the French accounts.

API calls are only made by `fintrack eb-link` and `fintrack sync`; tests use JSON fixtures.
"""

from __future__ import annotations

import time
import uuid
from datetime import date, datetime
from pathlib import Path

import httpx
import jwt

from fintrack.ingest.amounts import parse_date, parse_decimal, to_minor
from fintrack.ingest.models import ParsedTxn, ParseResult

API_URL = "https://api.enablebanking.com"
BALANCE_PREFERENCE = ("CLBD", "ITBD", "XPCD", "CLAV", "ITAV", "OPBD")


class EnableBankingError(RuntimeError):
    pass


def make_jwt(app_id: str, key_path: Path, ttl_seconds: int = 3600) -> str:
    now = int(time.time())
    return jwt.encode(
        {"iss": "enablebanking.com", "aud": "api.enablebanking.com", "iat": now, "exp": now + ttl_seconds},
        Path(key_path).read_bytes(),
        algorithm="RS256",
        headers={"kid": app_id},
    )


class EnableBankingClient:
    def __init__(self, app_id: str, key_path: Path, http: httpx.Client | None = None):
        self.app_id = app_id
        self.key_path = key_path
        self.http = http or httpx.Client(base_url=API_URL, timeout=30)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {make_jwt(self.app_id, self.key_path)}"}

    @staticmethod
    def _check(r: httpx.Response) -> dict:
        if r.is_error:
            try:
                message = r.json().get("message") or r.text
            except ValueError:
                message = r.text
            raise EnableBankingError(f"Enable Banking {r.status_code} on {r.request.url.path}: {message[:300]}")
        return r.json()

    def _get(self, path: str, params: dict | None = None) -> dict:
        return self._check(self.http.get(path, params=params, headers=self._headers()))

    def _post(self, path: str, body: dict) -> dict:
        return self._check(self.http.post(path, json=body, headers=self._headers()))

    def start_auth(self, aspsp_name: str, country: str, redirect_url: str, valid_until: datetime) -> dict:
        return self._post(
            "/auth",
            {
                "access": {"valid_until": valid_until.isoformat()},
                "aspsp": {"name": aspsp_name, "country": country},
                "state": str(uuid.uuid4()),
                "redirect_url": redirect_url,
                "psu_type": "personal",
            },
        )

    def aspsps(self, country: str | None = None) -> list[dict]:
        return self._get("/aspsps", {"country": country} if country else None).get("aspsps", [])

    def create_session(self, code: str) -> dict:
        return self._post("/sessions", {"code": code})

    def get_session(self, session_id: str) -> dict:
        return self._get(f"/sessions/{session_id}")

    def account_details(self, account_uid: str) -> dict:
        return self._get(f"/accounts/{account_uid}/details")

    def wait_for_accounts(self, session: dict, tries: int = 8, pause: float = 4.0) -> tuple[list, str | None]:
        """Some banks (e.g. Société Générale) fill in the account list a few seconds after approval.
        Returns (accounts, last session status)."""
        accounts = session.get("accounts") or []
        status = session.get("status")
        sid = session.get("session_id")
        for _ in range(tries if not accounts and sid else 0):
            time.sleep(pause)
            s = self.get_session(sid)
            status = s.get("status") or status
            uids = list(s.get("accounts") or []) or [d.get("uid") for d in s.get("accounts_data") or [] if d.get("uid")]
            if uids:
                accounts = []
                for uid in uids:
                    try:
                        accounts.append(dict(self.account_details(uid), uid=uid))
                    except EnableBankingError:
                        accounts.append(uid)
                break
        return accounts, status

    def transactions(self, account_uid: str, date_from: date) -> list[dict]:
        items: list[dict] = []
        params: dict = {"date_from": date_from.isoformat()}
        while True:
            page = self._get(f"/accounts/{account_uid}/transactions", params)
            items.extend(page.get("transactions", []))
            key = page.get("continuation_key")
            if not key:
                return items
            # The continuation key is only valid together with the same date_from
            params = {"date_from": date_from.isoformat(), "continuation_key": key}

    def balances(self, account_uid: str) -> list[dict]:
        return self._get(f"/accounts/{account_uid}/balances").get("balances", [])


def find_aspsp(aspsps: list[dict], name: str) -> dict | None:
    """Exact (case/accent-insensitive) name match first, then a unique substring match."""
    import unicodedata

    def norm(s: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).casefold().strip()

    exact = [a for a in aspsps if norm(a.get("name", "")) == norm(name)]
    if exact:
        return exact[0]
    partial = [a for a in aspsps if norm(name) in norm(a.get("name", ""))]
    return partial[0] if len(partial) == 1 else None


def consent_days(aspsp: dict | None, wanted_days: int) -> int:
    """Requested consent length, capped at the bank's maximum_consent_validity (seconds)."""
    max_seconds = (aspsp or {}).get("maximum_consent_validity")
    if not max_seconds:
        return wanted_days
    return max(1, min(wanted_days, int(max_seconds) // 86400))


def _money(obj: dict | None, currency: str) -> int | None:
    if not obj:
        return None
    amount = parse_decimal(obj.get("amount"))
    return to_minor(amount, currency) if amount is not None else None


def parse_transactions(items: list[dict], currency: str) -> ParseResult:
    """Booked transactions go in `transactions`. Pending ones go in `pending` only: they can change id or
    amount when they book, so storing them would create duplicates; they're shown separately instead."""
    result = ParseResult()
    for t in items:
        status = (t.get("status") or "BOOK").upper()
        pending = status != "BOOK"
        if pending:
            result.skipped.append(f"pending ({status})")
        amt = t.get("transaction_amount") or {}
        if (amt.get("currency") or currency).upper() != currency:
            if not pending:
                result.skipped.append(f"currency {amt.get('currency')}")
            continue
        amount = parse_decimal(amt.get("amount"))
        posted = parse_date(t.get("booking_date") or t.get("value_date") or t.get("transaction_date"), ("%Y-%m-%d",))
        if pending and posted is None:
            posted = date.today()
        if amount is None or posted is None:
            if not pending:
                result.skipped.append("missing amount or date")
            continue
        minor = abs(to_minor(amount, currency))
        if (t.get("credit_debit_indicator") or "").upper() == "DBIT":
            minor = -minor
        party = (t.get("creditor") if minor < 0 else t.get("debtor")) or {}
        remittance = " ".join(t.get("remittance_information") or [])
        description = " ".join(x for x in [party.get("name"), remittance] if x).strip() or "Bank transaction"
        bal = (t.get("balance_after_transaction") or {}).get("balance_amount")
        (result.pending if pending else result.transactions).append(
            ParsedTxn(posted, minor, currency, description,
                      t.get("transaction_id") or t.get("entry_reference") or None, _money(bal, currency),
                      merchant_hint=party.get("name") or None)
        )
    return result


def pick_balance(balances: list[dict], currency: str) -> tuple[date, int] | None:
    by_type = {(b.get("balance_type") or "").upper(): b for b in balances}
    chosen = next((by_type[t] for t in BALANCE_PREFERENCE if t in by_type), balances[0] if balances else None)
    if not chosen:
        return None
    minor = _money(chosen.get("balance_amount"), currency)
    as_of = parse_date(chosen.get("reference_date"), ("%Y-%m-%d",)) or date.today()
    return (as_of, minor) if minor is not None else None

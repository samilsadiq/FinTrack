"""Splitwise sync against a fake API: no network, synthetic data only."""

from datetime import date

import httpx

from fintrack import splitwise
from fintrack.db import SETTLED_CATEGORY

ME, ANA = 1, 2


def _expense(id_, day, cost, mine_paid, mine_owed, payment=False, desc="Dinner", deleted=None):
    other_paid = f"{float(cost) - float(mine_paid):.2f}"
    other_owed = f"{float(cost) - float(mine_owed):.2f}"
    return {
        "id": id_, "date": f"{day}T12:00:00Z", "description": desc, "cost": cost, "currency_code": "EUR",
        "payment": payment, "deleted_at": deleted, "group_id": 7, "category": {"name": "Dining out"},
        "updated_at": "2026-11-20T00:00:00Z",
        "users": [{"user_id": ME, "paid_share": mine_paid, "owed_share": mine_owed},
                  {"user_id": ANA, "paid_share": other_paid, "owed_share": other_owed}],
    }


EXPENSES = [
    _expense(10, "2026-11-10", "80.00", "80.00", "20.00"),              # I paid, my share 20
    _expense(11, "2026-11-12", "30.00", "0.00", "15.00", desc="Taxi"),   # Ana paid, I owe 15
    _expense(12, "2026-11-15", "15.00", "15.00", "0.00", payment=True),  # I settled up with Ana
    _expense(13, "2026-11-16", "99.00", "99.00", "33.00", deleted="2026-11-17"),
]


def fake_client():
    def handler(request: httpx.Request):
        assert request.headers["Authorization"] == "Bearer test-key"
        path = request.url.path
        if path.endswith("/get_current_user"):
            return httpx.Response(200, json={"user": {"id": ME}})
        if path.endswith("/get_groups"):
            return httpx.Response(200, json={"groups": [{"id": 7, "name": "Flat"}]})
        if path.endswith("/get_friends"):
            return httpx.Response(200, json={"friends": [
                {"id": ANA, "first_name": "Ana", "last_name": "B", "balance": [{"currency_code": "EUR", "amount": "60.0"}]},
                {"id": 3, "first_name": "Zed", "balance": []},
            ]})
        if path.endswith("/get_expenses"):
            offset = int(request.url.params.get("offset", 0))
            return httpx.Response(200, json={"expenses": EXPENSES if offset == 0 else []})
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://sw.test/api/v3.0")
    return splitwise.SplitwiseClient("test-key", http=http)


def _bank(conn, day, amount_minor, desc):
    acc = conn.execute("SELECT id FROM accounts WHERE key = 'revolut'").fetchone()["id"]
    return conn.execute(
        """INSERT INTO transactions (account_id, posted_date, amount_minor, currency, description_raw, merchant, source)
           VALUES (?, ?, ?, 'EUR', ?, ?, 'enable_banking')""", (acc, day, amount_minor, desc, desc)).lastrowid


def test_sync_sets_share_tags_settle_up_and_stores_balances(conn):
    dinner = _bank(conn, "2026-11-11", -8000, "RESTAURANT X")
    settle = _bank(conn, "2026-11-15", -1500, "TRANSFER TO ANA")
    other = _bank(conn, "2026-11-11", -8000, "SOMETHING ELSE")   # same amount, only one may match
    conn.commit()

    stats = splitwise.sync(conn, "test-key", date(2026, 10, 1), date(2026, 11, 20), client=fake_client())
    assert stats.new == 4

    shares = {r["id"]: r["share_minor"] for r in conn.execute("SELECT id, share_minor FROM transactions")}
    assert shares[dinner] == -2000 and shares[other] is None

    row = conn.execute("SELECT c.name FROM transactions t JOIN categories c ON c.id = t.category_id WHERE t.id = ?",
                       (settle,)).fetchone()
    assert row["name"] == SETTLED_CATEGORY

    bal = splitwise.balances(conn)
    assert [(b["friend_name"], b["amount_minor"]) for b in bal] == [("Ana B", 6000)]

    friend_paid = splitwise.friend_paid_shares(conn, date(2026, 11, 1), date(2026, 11, 30))
    assert [(r["description"], r["my_owed_minor"]) for r in friend_paid] == [("Taxi", 1500)]
    assert all(r["id"] != 13 for r in splitwise.recent_expenses(conn, 90, date(2026, 11, 20)))  # deleted hidden


def test_user_edits_are_never_overridden(conn):
    dinner = _bank(conn, "2026-11-10", -8000, "RESTAURANT X")
    conn.execute("UPDATE transactions SET share_minor = -4000 WHERE id = ?", (dinner,))
    conn.commit()
    splitwise.sync(conn, "test-key", date(2026, 10, 1), date(2026, 11, 20), client=fake_client())
    assert conn.execute("SELECT share_minor FROM transactions WHERE id = ?", (dinner,)).fetchone()[0] == -4000


def test_resync_is_idempotent(conn):
    _bank(conn, "2026-11-10", -8000, "RESTAURANT X")
    conn.commit()
    splitwise.sync(conn, "test-key", date(2026, 10, 1), date(2026, 11, 20), client=fake_client())
    again = splitwise.sync(conn, "test-key", date(2026, 10, 1), date(2026, 11, 20), client=fake_client())
    assert again.new == 0 and again.duplicate == 4

-- fintrack schema v1. Amounts are signed integers in minor units (paise / cents):
-- negative = money out, positive = money in.

CREATE TABLE IF NOT EXISTS accounts (
    id                    INTEGER PRIMARY KEY,
    key                   TEXT NOT NULL UNIQUE,
    name                  TEXT NOT NULL,
    institution           TEXT NOT NULL,
    country               TEXT NOT NULL,
    currency              TEXT NOT NULL,
    external_id           TEXT,                       -- Enable Banking account uid
    opening_balance_minor INTEGER NOT NULL DEFAULT 0,
    created_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS categories (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,
    parent_id INTEGER REFERENCES categories(id),
    kind      TEXT NOT NULL CHECK (kind IN ('income', 'expense', 'investment', 'transfer'))
);

CREATE TABLE IF NOT EXISTS recurring (
    id                    INTEGER PRIMARY KEY,
    account_id            INTEGER NOT NULL REFERENCES accounts(id),
    merchant              TEXT NOT NULL,
    category_id           INTEGER REFERENCES categories(id),
    cadence               TEXT NOT NULL CHECK (cadence IN ('weekly', 'monthly', 'quarterly', 'yearly')),
    expected_amount_minor INTEGER NOT NULL,
    currency              TEXT NOT NULL,
    last_seen             TEXT,
    next_due              TEXT,
    status                TEXT NOT NULL DEFAULT 'detected' CHECK (status IN ('detected', 'confirmed', 'ignored')),
    UNIQUE (account_id, merchant, cadence)
);

CREATE TABLE IF NOT EXISTS transactions (
    id                  INTEGER PRIMARY KEY,
    account_id          INTEGER NOT NULL REFERENCES accounts(id),
    posted_date         TEXT NOT NULL,                -- YYYY-MM-DD
    amount_minor        INTEGER NOT NULL,
    currency            TEXT NOT NULL,
    description_raw     TEXT NOT NULL,
    merchant            TEXT,
    category_id         INTEGER REFERENCES categories(id),
    category_source     TEXT NOT NULL DEFAULT 'none' CHECK (category_source IN ('rule', 'user', 'llm', 'none')),
    is_transfer         INTEGER NOT NULL DEFAULT 0,
    transfer_group      TEXT,
    recurring_id        INTEGER REFERENCES recurring(id),
    balance_after_minor INTEGER,
    source              TEXT NOT NULL CHECK (source IN ('enable_banking', 'statement')),
    reconciled          INTEGER NOT NULL DEFAULT 0,   -- confirmed by a second source
    needs_review        INTEGER NOT NULL DEFAULT 0,
    user_edited         INTEGER NOT NULL DEFAULT 0,   -- category set by hand on this row
    share_minor         INTEGER,                      -- your part when split with others (same sign); NULL = all of it
    notes               TEXT,
    imported_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_txn_account_date ON transactions (account_id, posted_date);
CREATE INDEX IF NOT EXISTS ix_txn_merchant ON transactions (merchant);
CREATE INDEX IF NOT EXISTS ix_txn_date ON transactions (posted_date);

-- Every key a source has produced for a transaction. A transaction can hold keys from
-- several sources (e.g. an ICICI alert email and the matching statement line).
CREATE TABLE IF NOT EXISTS transaction_keys (
    key            TEXT PRIMARY KEY,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    source         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_keys_txn ON transaction_keys (transaction_id, source);

CREATE TABLE IF NOT EXISTS rules (
    id               INTEGER PRIMARY KEY,
    priority         INTEGER NOT NULL DEFAULT 100,    -- lower runs first
    field            TEXT NOT NULL DEFAULT 'description' CHECK (field IN ('description', 'merchant')),
    match_type       TEXT NOT NULL DEFAULT 'contains' CHECK (match_type IN ('contains', 'regex', 'exact')),
    pattern          TEXT NOT NULL,
    amount_min_minor INTEGER,
    amount_max_minor INTEGER,
    account_id       INTEGER REFERENCES accounts(id),
    category_id      INTEGER NOT NULL REFERENCES categories(id),
    active           INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS merchant_overrides (
    merchant    TEXT PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    updated_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS budgets (
    category_id  INTEGER NOT NULL REFERENCES categories(id),
    month        TEXT NOT NULL,                       -- YYYY-MM
    amount_minor INTEGER NOT NULL,
    currency     TEXT NOT NULL,
    PRIMARY KEY (category_id, month, currency)
);

CREATE TABLE IF NOT EXISTS account_balances (
    account_id   INTEGER NOT NULL REFERENCES accounts(id),
    as_of        TEXT NOT NULL,                       -- YYYY-MM-DD
    amount_minor INTEGER NOT NULL,
    source       TEXT NOT NULL,
    PRIMARY KEY (account_id, as_of, source)
);

CREATE TABLE IF NOT EXISTS bank_consents (
    account_id  INTEGER PRIMARY KEY REFERENCES accounts(id),
    session_id  TEXT,
    valid_until TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fx_rates (
    date  TEXT NOT NULL,
    base  TEXT NOT NULL,
    quote TEXT NOT NULL,
    rate  REAL NOT NULL,
    PRIMARY KEY (date, base, quote)
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id              INTEGER PRIMARY KEY,
    source          TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL CHECK (status IN ('running', 'ok', 'error', 'skipped')),
    window_from     TEXT,
    rows_new        INTEGER NOT NULL DEFAULT 0,
    rows_duplicate  INTEGER NOT NULL DEFAULT 0,
    rows_reconciled INTEGER NOT NULL DEFAULT 0,
    rows_skipped    INTEGER NOT NULL DEFAULT 0,
    error           TEXT
);

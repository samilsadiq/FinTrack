# fintrack

A private, local-first personal finance tracker for **macOS and Windows**: read-only bank sync (Enable
Banking) whenever you open it, automatic categorization, bill splitting, recurring items, a 30-day
balance forecast, budgets, and a Streamlit dashboard at http://localhost:8501. All data stays in
`data/` on your computer.

**To install, open Claude Code in this folder and ask it to follow [SETUP_WITH_CLAUDE.md](SETUP_WITH_CLAUDE.md).**
That file covers Mac and Windows step by step and lists every feature.

## Manual quick start

```bash
uv sync
cp .env.example .env                        # Windows: Copy-Item .env.example .env; then set ENABLE_BANKING_APP_ID
uv run fintrack init                        # creates data/ and data/accounts.toml; edit it, then run init again
uv run fintrack eb-link --account <key>     # approve read-only access at your bank, once per account
uv run fintrack sync
uv run streamlit run app/dashboard.py
```

Desktop shortcut (syncs, opens the dashboard, closes itself when you close the tab):
- macOS: `./scripts/install_shortcut.sh`
- Windows: `powershell -ExecutionPolicy Bypass -File scripts\install_shortcut.ps1`

## Commands (same on macOS and Windows)

| Command | What it does |
|---|---|
| `uv run fintrack sync` | Fetch from your banks, import files in `data/inbox/<key>/`, categorize, update exchange rates |
| `uv run fintrack status` | Accounts, balances, recent syncs |
| `uv run fintrack import FILE... --account KEY` | Import a statement (.csv/.xls/.xlsx, ICICI .pdf) or Enable Banking .json |
| `uv run fintrack eb-banks --country FR` | List bank names known to Enable Banking |
| `uv run fintrack eb-link --account KEY` | Link (or renew) a bank account |
| `uv run fintrack txns [--uncategorized] [--search X]` | List transactions |
| `uv run fintrack set-category ID "Category" [--only-this]` | Fix a category (remembered for the merchant unless `--only-this`) |
| `uv run fintrack forget "Merchant"` | Drop a remembered correction |
| `uv run fintrack rules list\|add\|remove` | Manage categorization rules |
| `uv run fintrack categorize` | Re-run categorization |
| `uv run fintrack cashflow [--months N]` | Monthly income / expenses / net |
| `uv run fintrack recurring [list\|add\|remove\|confirm\|ignore\|reset]` | Recurring items |
| `uv run fintrack forecast` | 30-day balance forecast |

## Privacy

`data/` (database, logs, bank key, pending list) and `.env` are git-ignored. Never share them. The
dashboard listens on localhost only and sends no usage statistics. The only outside services are your
bank connection (Enable Banking) and the ECB exchange-rate API (no personal data). The optional AI
categorization is off by default.

## Tests

```bash
uv run pytest
```

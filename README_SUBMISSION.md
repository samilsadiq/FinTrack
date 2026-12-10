# FinTrack: an AI personal-finance dashboard built on open-banking APIs

FinTrack connects **read-only** to your bank accounts and to Splitwise through public APIs. It sorts every
transaction into a category automatically, and shows spending, cash flow, budgets and a 30-day balance
forecast on a local dashboard. Your data never leaves your computer.

> Group: _[group name / members]_ · Course: Advanced AI Algorithms (AAA)

---

## 1. Run it in 3 commands (no bank account needed)

You need Windows, macOS or Linux, and **uv** (https://docs.astral.sh/uv/). uv installs Python 3.12 and every
dependency by itself.

```bash
uv sync                                   # install Python 3.12 + all dependencies into .venv
uv run python scripts/load_demo_data.py   # build ./demo_data from synthetic transactions
```
Start the dashboard on the demo data:
```powershell
$env:FINTRACK_DATA_DIR = "demo_data"; uv run streamlit run app/dashboard.py     # Windows PowerShell
```
```bash
FINTRACK_DATA_DIR=demo_data uv run streamlit run app/dashboard.py                # macOS / Linux
```
Then open http://localhost:8501. To check that everything works, run `uv run pytest` (103 tests, synthetic data only).

**Data used.** All submitted data is synthetic (`tests/synthetic.py`, `tests/fixtures/`): four months of
made-up transactions across an Indian account (INR) and two French accounts (EUR). No real personal data is
included.

---

## 2. Connecting real bank accounts through the API

### 2.1 Banks: Enable Banking (PSD2 open banking, read-only)
Under the EU's PSD2 directive, banks must let licensed services read your account data, with your consent.
**Enable Banking** is one such regulated service, free for personal use, and covers more than 2,500 European
banks (Revolut, Société Générale, BNP, N26, ING, …).

How it works, in `src/fintrack/ingest/enable_banking.py`:

| Step | API call | What happens |
|---|---|---|
| 1. Authenticate the app | (none) | A JWT signed **RS256** with the app's private key (`kid` = application ID) goes in every request |
| 2. Find the bank | `GET /aspsps?country=FR` | Lists banks and their maximum consent length |
| 3. Ask for consent | `POST /auth` | Returns a bank-login URL for the chosen bank, redirect URL and consent end date |
| 4. User approves | (in the bank's own app or website) | The bank redirects to `https://localhost/callback?code=…` |
| 5. Open a session | `POST /sessions {code}` | Returns the account IDs the user shared (some banks fill these in a few seconds later: see `GET /sessions/{id}`) |
| 6. Read data | `GET /accounts/{uid}/transactions` (paged by `continuation_key`), `GET /accounts/{uid}/balances` | Transactions and balances |

Consent lasts up to 180 days. The dashboard warns you 14 days before it expires.

**Set it up for your own accounts:**
1. Sign up at https://enablebanking.com and open the Control Panel. Register an application:
   - Environment: Production (free in "restricted" mode).
   - Key: generated in the browser. A `.pem` file downloads.
   - Redirect URL: `https://localhost/callback`
2. **Link your own accounts in the Control Panel.** In restricted mode the API only returns accounts linked
   there; any other account comes back as "shared no accounts".
3. Copy `.env.example` to `.env` and set `ENABLE_BANKING_APP_ID`. Put the key file at `data/secrets/enablebanking.pem`.
4. Run `uv run fintrack init`, then edit `data/accounts.toml`. Find each bank's exact name with
   `uv run fintrack eb-banks --country FR`.
5. Link each account. You can do it in one step:
   ```bash
   uv run fintrack eb-link --account revolut
   ```
   This prints a URL, then asks for the redirect URL. Or do it in two steps:
   ```bash
   uv run fintrack eb-link --account sg --url-only     # prints the bank approval URL
   uv run fintrack eb-link --account sg --callback -   # asks for the https://localhost/callback?... URL
   uv run fintrack eb-link --account sg --pick 0       # only if the bank shares several accounts
   ```
6. Fetch the data and start the dashboard. After that, the dashboard's **Refresh now** button (or the Desktop
   shortcut) syncs again.
   ```bash
   uv run fintrack sync
   uv run streamlit run app/dashboard.py
   ```

### 2.2 Splitwise (shared expenses with friends)
In `src/fintrack/splitwise.py`:
- **Authentication:** a personal API key from https://secure.splitwise.com/apps, sent as a Bearer token.
  Put it in `.env` as `SPLITWISE_API_KEY`.
- **API calls:** `GET /get_current_user`, `GET /get_groups`, `GET /get_friends` (balances) and `GET /get_expenses`
  (paged with `limit`/`offset`).
- **Linking to bank payments:** a shared bill you paid by card is matched to its bank payment (same amount,
  ±3 days), and "My share" is set to your part. A Splitwise settle-up is matched to its bank transfer and
  tagged "Settled with friends". Manual edits are never overwritten.

### 2.3 Exchange rates
Combined multi-currency views use ECB reference rates from the **Frankfurter API**
(https://api.frankfurter.dev). It's free, needs no key, and receives no personal data.

---

## 3. Reusing the code

The API clients are standalone classes:

```python
from datetime import date
from pathlib import Path
from fintrack.ingest.enable_banking import EnableBankingClient, parse_transactions
from fintrack.splitwise import SplitwiseClient

eb = EnableBankingClient(app_id="<your app id>", key_path=Path("data/secrets/enablebanking.pem"))
banks = eb.aspsps("FR")                                   # list banks
raw = eb.transactions("<account uid>", date(2026, 9, 1))  # raw PSD2 transactions
parsed = parse_transactions(raw, "EUR")                   # normalised, amounts in cents

sw = SplitwiseClient(api_key="<your key>")
friends = sw.friends()                                    # balances per friend
```

Adding another bank or source takes four steps:
1. Write a parser that returns `ParsedTxn` objects (`src/fintrack/ingest/models.py`).
2. Pass them to `ingest()` (`src/fintrack/ingest/pipeline.py`), which removes duplicates and reconciles them
   with the other sources.
3. Add a source step in `src/fintrack/sync.py`.
4. Optionally, add a page in `app/views/`.

---

## 4. Where the AI is

| Component | Technique | File |
|---|---|---|
| Transaction categorisation | Three layers: learned user corrections (each correction is remembered for that merchant), then about 140 rules, then an **LLM fallback** (Anthropic Claude through its API, structured JSON output restricted to the allowed categories). The LLM is off by default and only sends merchant, amount and currency. | `src/fintrack/categorize/` |
| Merchant extraction | Normalising messy bank descriptions (SEPA/UPI/card formats) into clean merchant names | `src/fintrack/ingest/normalize.py` |
| Transfer detection | Pairs equal-and-opposite transactions across accounts within 3 days, plus keywords | `src/fintrack/ingest/transfers.py` |
| Recurring payments | Finds weekly, monthly, quarterly and yearly patterns from date intervals and amount stability | `src/fintrack/cashflow/recurring.py` |
| 30-day balance forecast | Projects recurring items forward, plus a daily discretionary-spending estimate | `src/fintrack/cashflow/forecast.py` |
| Entity matching | Matches Splitwise expenses and settle-ups to bank transactions | `src/fintrack/splitwise.py` |

To turn on the LLM: run `uv sync --extra llm`, then set `LLM_FALLBACK_ENABLED=true` and `ANTHROPIC_API_KEY` in `.env`.

---

## 5. Packages, data and services cited

- **Python packages:** streamlit, plotly, pandas, httpx, PyJWT[crypto], xlrd, openpyxl, python-dotenv,
  pdfplumber, pytest, and optionally anthropic. Exact versions are in `uv.lock`.
- **APIs:** Enable Banking API (https://enablebanking.com/docs/api/reference/), Splitwise API v3.0
  (https://dev.splitwise.com/), Frankfurter / ECB rates (https://www.frankfurter.app/), and optionally the
  Anthropic Claude API.
- **Data:** synthetic only (`tests/synthetic.py`, `tests/fixtures/`).
- **Base code:** _[credit the original fintrack author here]_. Extended by the group with the Splitwise
  integration, two-step bank linking and the demo-data loader.

## 6. AI tools used, and the prompts

The code was set up and extended with **Claude Code** (Anthropic). Main prompts:
1. "This is a file used by my friend to create a personal finances dashboard. Using this, help me build a personal
   finances dashboard for me. Let me know where my input is required for linking my revolut and SG account. And
   also see if it would be possible to link my splitwise account also."
   → Installed and configured the app, and added the Splitwise integration (API client, matching, dashboard page, tests).
2. "Is there another way where i link both accounts to enable banking and then the api can pasted into the code?"
   → Added two-step linking (`--url-only`, `--callback`, `--pick`).
3. Debugging prompts during bank linking ("its linked now", "lets do sg once more")
   → Found that Société Générale returns its accounts only after a delay, and that restricted mode needs
   accounts linked in the Control Panel. Added polling of `GET /sessions/{id}`.
4. "Yes, add rules" → Added categorisation rules for transport and gym merchants.
5. "...give the app as how you can connect your bank accounts with API and is reusable as a code"
   → Produced this package: the demo-data loader and this README.

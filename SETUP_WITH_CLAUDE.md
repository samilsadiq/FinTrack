# fintrack: set up your own personal finance tracker with Claude

A private finance tracker that runs only on your own computer, Mac or Windows. Each time you open it,
it pulls your latest transactions from your bank accounts (read-only), sorts them into categories, and
shows everything on a dashboard in your browser: spending, trends, cash flow, a 30-day balance
forecast, budgets and more. Your data never leaves your computer. There's no account, no cloud and no
telemetry.

---

## Part 1: for you (the human)

### What you need
- A **Mac** or a **Windows PC** (Windows 10 or 11).
- **Claude Code**, in the Claude desktop app's Code tab or the `claude` command in a terminal.
- Bank accounts in a country covered by **Enable Banking**, a free, regulated open-banking service for
  personal use. It covers most banks in Europe (Revolut, Société Générale, BNP, N26, ING, …). You
  can also import CSV statements by hand.
- About 30–45 minutes, mostly spent on the bank-connection steps that only you can do.

### How to start
1. Unzip this folder somewhere permanent. On a Mac, for example `Documents/fintrack`; on Windows,
   for example `C:\Users\<you>\Documents\fintrack`. Don't leave it in Downloads.
2. Open Claude Code **in that folder**.
3. Paste this message to Claude:

   > Read SETUP_WITH_CLAUDE.md in this folder and set up fintrack for me, following Part 2 step by step.
   > Ask me before anything that needs my accounts or changes my system.

4. Claude does the technical work and stops when it needs you: to choose your banks, to register
   with Enable Banking, and to approve bank access in your banking app.

### What only you should do (Claude will hand these to you)
- Create your Enable Banking account and register the app (a web form).
- Log in to your bank and approve read-only access (in your bank's app or website).
- **Never paste passwords, bank logins or one-time codes into the chat.** The tracker doesn't need
  them; banks handle the login on their own pages.

---

## Part 2: for Claude (setup instructions)

You are setting up **fintrack**, a local-first personal finance tracker, for the user on their own
computer. The code in this folder is complete, tested, and works on **macOS and Windows**. Install and
configure it; don't rewrite it.

**First, work out which system you're on** (macOS or Windows) and use the matching commands below.
Every `uv run ...` command is identical on both. On Windows, run commands in **PowerShell**. Where a
step shows two versions, use the one for this computer.

### Ground rules
- **Privacy:** the user's financial data stays on this computer. Don't send transactions, balances,
  account numbers or IBANs to any outside service except the user's own bank connection (Enable
  Banking) and the free ECB exchange-rate API (which receives no personal data).
- **Credentials:** never ask for or type bank passwords, one-time codes or card numbers. Never put
  secrets in chat. Keys and IDs go in `.env` (git-ignored) or `data/secrets/`.
- **Ask first** before: installing software (`uv`), creating the Desktop shortcut, or enabling the
  optional AI categorization (it sends merchant names and amounts to the Anthropic API and needs the
  user's own API key).
- There is **no nightly/background sync**, on purpose. The tracker syncs when the user opens the
  Desktop shortcut or presses **Refresh now** in the dashboard. Don't set up a scheduler.
- If a step fails 3 times in a row, stop and explain to the user what's wrong.
- Keep the user posted in plain language; they may not be technical.

### Step 1: Prerequisites
1. Check for `uv` (`uv --version`). If it's missing, ask the user, then install it:
   - **macOS:** `curl -LsSf https://astral.sh/uv/install.sh | sh`
   - **Windows (PowerShell):** `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`

   It installs into `~/.local/bin` (Windows: `%USERPROFILE%\.local\bin`). Open a new terminal
   afterwards so `uv` is on the PATH.
2. Run `uv sync`. It installs Python 3.12 and every dependency into `.venv/`.
3. Run `uv run pytest -q`. All tests should pass; they use synthetic data only. A few macOS-specific
   checks are written so they pass on Windows too.

### Step 2: Create the data folder and config
1. Copy the settings template:
   - **macOS:** `cp .env.example .env && chmod 600 .env`
   - **Windows:** `Copy-Item .env.example .env`
2. `uv run fintrack init` creates `data/` (owner-only on macOS), the SQLite database and
   `data/accounts.toml`.
3. Ask the user **which bank accounts** they want to track (bank name, country, currency, nickname).
   Edit `data/accounts.toml` to match. The comments in `accounts.example.toml` explain each field:
   - Use `statement_format = "revolut"` or `"societe_generale"` for those banks (enables CSV import as a
     backup), `"icici"` for ICICI Bank (India; CSV/XLS/PDF statements), and `"none"` for any other bank.
   - `enable_banking_aspsp` must be the bank's exact Enable Banking name. After Step 3, list names with
     `uv run fintrack eb-banks --country <CC>`.
   - If they only want to import statement files for an account, leave out the `enable_banking_*` lines.
4. Run `uv run fintrack init` again to load the accounts.
5. Optional: set `REPORTING_CURRENCY` in `.env` (default EUR). It's the currency used for combined
   views when accounts use different currencies.

### Step 3: Register with Enable Banking (the user does this; you guide)
Walk the user through it:
1. Sign up at **https://enablebanking.com** and open the **Control Panel**.
2. **Register a new application**:
   - Environment: **Production**. Personal use with your own accounts is free, in "restricted" mode.
   - Private key: choose to **generate it in the browser**. A `.pem` file named after the application
     ID downloads.
   - Redirect URL: `https://localhost/callback` (must exactly match `ENABLE_BANKING_REDIRECT_URL` in `.env`).
   - Privacy-policy / terms URLs, if asked: placeholders like `https://localhost/privacy` and
     `https://localhost/terms` are fine for a personal app.
3. **Activate the app** by linking the user's own bank accounts in the Control Panel (restricted
   production mode). Until this is done, the API answers 403 "Application is not active".
4. Move the downloaded key into the project:
   - **macOS:** `mkdir -p data/secrets && mv ~/Downloads/<app-id>.pem data/secrets/enablebanking.pem && chmod 600 data/secrets/enablebanking.pem`
   - **Windows:** `New-Item -ItemType Directory -Force data\secrets | Out-Null; Move-Item "$env:USERPROFILE\Downloads\<app-id>.pem" data\secrets\enablebanking.pem`
5. Put the application ID in `.env`: `ENABLE_BANKING_APP_ID=<app-id>`. The ID isn't a password,
   but write it into the file rather than echoing it back in chat.
6. Check: `uv run fintrack eb-banks --country <CC>` should list banks. Copy exact names into
   `data/accounts.toml` if needed, then `uv run fintrack init`.

### Step 4: Link each bank account (the user approves in their bank)
For each account with `enable_banking_aspsp`, the user runs this in **their own terminal** (Terminal on
macOS, PowerShell on Windows, opened in the project folder), because it waits for them to paste a URL:
```bash
uv run fintrack eb-link --account <key>
```
1. It prints a link. The user opens it, logs in to the bank and approves read-only access.
2. The browser then lands on `https://localhost/callback?code=...`. The page won't load, and that's
   expected. The user copies the **whole address-bar URL** and pastes it into the terminal prompt.
3. If the bank shares several accounts, the command lists them (type · last 4 of IBAN · currency) and
   asks which one this is.
4. Access usually lasts 90–180 days, depending on the bank. The dashboard warns 14 days before it
   expires; renew by running the same command again.

Note: in France, savings accounts (Livret A etc.) are usually not available through open banking.
Only current accounts are.

### Step 5: First sync and the dashboard
1. `uv run fintrack sync` fetches the last 90 days (change with `SYNC_BACKFILL_DAYS` in `.env` before
   the first sync). Then run `uv run fintrack status`.
2. Start the dashboard: `uv run streamlit run app/dashboard.py`. It opens at http://localhost:8501
   and is reachable only from this computer. Press Ctrl+C in the terminal to stop it.
3. Show the user around (see "Features" below), especially the **Transactions** page for fixing
   categories.

### Step 6: Desktop shortcut (ask first)
This creates **Finance Dashboard** on the Desktop. Double-clicking it fetches the latest
transactions, opens the dashboard in the browser, and closes everything (including its window) about
15 seconds after the user closes the dashboard tab. A page reload doesn't trigger it.
- **macOS:** `./scripts/install_shortcut.sh`. The first time, macOS may ask whether Terminal can
  control Terminal; clicking **OK** lets the window close itself.
- **Windows:** `powershell -ExecutionPolicy Bypass -File scripts\install_shortcut.ps1`. This creates a
  normal Windows shortcut that runs `scripts\finance_dashboard.ps1`, even when the Desktop is synced
  to OneDrive. If Windows Firewall asks about Python, the user can click **Cancel**, because the
  dashboard only needs access from this computer.

If the folder is moved later, run the same command again.

### Step 7: Optional extras (only if the user wants them)
- **Statement files:** for accounts with a `statement_format`, drop CSV/XLS (or ICICI PDF) files into
  `data/inbox/<key>/`. The next sync imports them, or run `uv run fintrack import FILE --account <key>`.
  Re-importing is safe because duplicates are skipped. For password-protected ICICI PDFs, the user
  stores the password themselves:
  - **macOS:** in the Keychain: `security add-generic-password -s fintrack-icici-statement -a icici -w`
  - **Windows:** in `.env`: `ICICI_STATEMENT_PASSWORD=...` (the user types it into the file; not in chat).
- **AI categorization fallback (off by default):** `uv sync --extra llm`, then set
  `LLM_FALLBACK_ENABLED=true` and the user's own `ANTHROPIC_API_KEY` in `.env`. Only the merchant name,
  amount and currency are sent, and only for transactions no rule or correction covers. Ask first.
- **Budgets:** set them on the Budgets page. A budget carries forward month to month until changed.

### Step 8: Final check
- `uv run pytest -q` passes, and `uv run fintrack status` shows every account with transactions and a balance.
- The Desktop shortcut opens the dashboard and all pages load. Closing the tab closes the window.
- Tell the user where things live: `data/` holds all their data (the database, logs, keys);
  `data/logs/sync.log` holds sync details. Back up `data/` if they care about history. Never share
  `data/` or `.env` with anyone.

---

## Features

**Getting data in**
- **Bank sync** through Enable Banking: read-only, regulated (PSD2), free for personal use. It runs
  every time you open the Desktop shortcut, and whenever you press **Refresh now** in the dashboard
  sidebar. Each sync looks back a few days, so nothing is missed even if you don't open it for weeks.
- **Pending transactions** (already in your bank balance but not booked yet) appear in their own
  section and aren't counted until they book.
- **Statement import as a backup**: Revolut CSV, Société Générale CSV/XLS, ICICI CSV/XLS/PDF. Drop
  files in an inbox folder, or use one command.
- **No duplicates**: re-running any sync or import is safe, and the same payment from two sources is
  linked rather than double-counted.
- **Multi-currency**: ECB exchange rates (free, no personal data sent) for combined views.

**Sorting your money**
- **Automatic categories**: your remembered corrections come first, then built-in rules for common
  French and Indian merchants, then (optional, off by default) AI for the rest.
- **Fix once, remembered**: change a category and every past and future transaction from that
  merchant follows (you can switch that off per edit).
- **Transfers between your own accounts** are detected (matching amounts within 3 days, or keywords)
  and never count as spending or income. Your own choices always win over detection.
- **Splitting shared bills**: on any payment, type **My share** (or the number of people in
  **Split ÷**). Only your share counts as spending; balances still show the full amount.
- **Settled with friends**: a category for money you paid on behalf of friends and for their
  repayments. These stay in your history and balance but don't count as spending or income.
- **Recurring items**: rent, salary and subscriptions are detected automatically. You can add your
  own (for example a fixed monthly income), edit them, or tick **Make recurring** on any transaction.

**Dashboard** (local only, follows your system's light/dark mode)
- **Overview**: balances, this month at a glance, and warnings when a sync fails, bank access is about
  to expire, or transactions need a category.
- **Spending**: by category as % or amount, or as a pie chart, compared with last month. **Leave out**
  categories (rent, for example) to focus on the rest. Click a bar, or a category button, to open its
  transactions. **Trends** is a line chart of each category over 3, 6 or 12 months. **Top merchants**
  shows where the money goes.
- **Category detail**: every transaction behind a category total for a month. Move transactions out,
  add others in, set your share, and the total updates.
- **Cash flow**: 12 months of income, expenses and net. A **30-day balance forecast**, combined or per
  account, warns if an account is heading below zero. Editable recurring items.
- **Budgets**: set monthly budgets per category and track them.
- **Transactions**: search and filter, fix categories, split bills, make payments recurring, and see
  pending payments.

**Convenience and safety**
- **Desktop shortcut** (Mac and Windows): syncs, opens the dashboard, and closes itself when you
  close the tab.
- **Everything stays local**: one SQLite file in `data/`, a dashboard bound to localhost, no usage
  stats, keys kept in git-ignored files.
- **Tested**: run `uv run pytest`. Tests use synthetic data only.

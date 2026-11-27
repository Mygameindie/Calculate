# Account Manager

Accounting and accountability desktop application for Windows 10/11 (x64).
Standalone executable, no Python installation needed. Thai is the default
language; switch to English from the sidebar button or Settings > General.

ภาษาไทย: [README.th.md](README.th.md)

## Customers & orders (1.2.0: one app)

Customers, orders, payments, products, dashboard, reports and the built-in
sync server are part of this app on Windows and Android: see [docs/CUSTOMER_ORDERS.md](docs/CUSTOMER_ORDERS.md).

## Install

1. Download `AccountManager.exe` (and `AccountManagerCLI.exe` for automation) from GitHub Releases.
2. Optionally verify with `SHA256SUMS.txt` (`Get-FileHash AccountManager.exe`).
3. Run `AccountManager.exe`. The executable is not code-signed, so Windows SmartScreen may
   warn: choose "More info" > "Run anyway".

Data lives in `%LOCALAPPDATA%\AccountManager` (created automatically):
`accountmanager.db` (SQLite), `backups\`, `exports\`, `reports\`, `logs\app.log`,
`logs\crash.log`. Override with `--data-dir <folder>` or `ACCOUNTMANAGER_HOME`.

## Features

| Area | What it does |
|---|---|
| Dashboard | Per-currency total balance, revenue, expenses, net profit, net worth; 12-month trend and category charts (hover for values, click to drill into transactions); customizable widgets |
| Accounts | Create, edit, group, tag, archive, search; computed balances; JSON sync with balance reconciliation |
| Income / Expenses / Transactions | Categorized records, transfers (cross-currency transfers require the received amount), search, filters, inline cell editing |
| Budgets | Monthly/yearly per category with spent, remaining and status |
| Subscriptions | Weekly to yearly cycles, renewal dates, reminders, "Record payment" |
| Assets & Liabilities | Values per currency, included in net worth |
| Credentials | Username, URL, API reference; secret values only in Windows Credential Manager |
| Reports | Daily, monthly, yearly; CSV/XLSX/JSON; scheduled reports |
| Audit log | Every change with actor (owner, automation, system), hash-chained and verifiable |
| Automation & approvals | Scoped tokens, human approval for restricted operations |
| Backup & restore | Automatic and manual, verified, restore takes a safety backup first |
| Import & export | CSV, Excel (XLSX), JSON with all-or-nothing imports |
| Settings | Language, light/dark theme, currencies (THB, USD, EUR, GBP, JPY, CNY, SGD and your own), exchange rates, categories, security |

**Money rules.** Amounts are stored as integers in the currency's minor unit; input
with too many decimals is rejected, never rounded. Totals are always per currency.
Conversion to the base currency only uses exchange rates you record, and currencies
without a rate are listed as not included.

## Command-line interface

`AccountManagerCLI.exe` (or `python -m accountmanager.cli` from source) prints JSON.
Exit codes: `0` ok, `1` error, `2` permission denied, `3` human approval required,
`4` not found, `5` validation error.

```powershell
# owner creates a scoped token (confirmed in a Windows dialog), or use the GUI
AccountManagerCLI.exe tokens create --name openbot --scopes accounts:read,transactions:read,transactions:write,reports:read
$env:ACCOUNTMANAGER_TOKEN = "am_..."

AccountManagerCLI.exe record --set kind=expense --set date=2026-01-31 --set account="KBank" `
    --set amount=120.50 --set category="Software" --set external_id=invoice-2026-001
AccountManagerCLI.exe summary --from 2026-01-01 --to 2026-01-31
AccountManagerCLI.exe list transactions --search invoice --filter kind=expense
AccountManagerCLI.exe budgets
AccountManagerCLI.exe renewals --days 14
AccountManagerCLI.exe convert --base THB --metric net_worth
AccountManagerCLI.exe report --period monthly --date 2026-01-15 --format xlsx
AccountManagerCLI.exe schedule run-due
AccountManagerCLI.exe sync --file accounts.json --dry-run
AccountManagerCLI.exe backup create
AccountManagerCLI.exe export --format json --out all.json

# restricted operation
AccountManagerCLI.exe delete transactions 42          # -> exit 3, approval_request_id 7
AccountManagerCLI.exe approvals approve 7             # owner, no token: Windows confirmation dialog
AccountManagerCLI.exe delete transactions 42 --approval 7
```

`record` is idempotent by `external_id`: repeating it returns the existing record; a
different payload with the same `external_id` is rejected.

Sync file format: `[{"external_id": "kbank-1", "name": "KBank", "type": "bank",
"currency": "THB", "reported_balance": "1500.00"}]`.

### Permission model
- **Owner**: the Windows user running the app. Every tokenless CLI command (reads included,
  except `info` and `tokens scopes`) requires a click on a Windows confirmation dialog
  showing the command (setting: Settings > General). Approval decisions always show their
  own dialog with the exact operation.
- **Automation**: a token with scopes (`AccountManagerCLI.exe tokens scopes`). Tokens are
  stored as SHA-256 hashes. Tokens can never manage tokens, decide approvals, or read
  credential secrets.
- **Restricted operations** (deletes, restore, import, settings/currencies/rates,
  credential metadata, transactions at or above a currency's approval threshold) create an
  approval request bound to the token and a SHA-256 of the exact operation (for imports and
  restores, including the file's hash). Approvals are single-use and expire (default 24 h).
- Every change is written to the audit log in the same SQLite transaction, with actor and
  approval id. The log is append-only (database triggers) and hash-chained (Audit Log >
  Verify integrity, or `audit verify`).
- **Restore** replaces business records (accounts, categories, currencies, rates,
  transactions, budgets, subscriptions, assets, credential metadata, report schedules) in
  one write transaction on the live database. Settings (including owner confirmation and
  approval expiry), automation tokens, approval requests, the audit log and internal data
  are always kept from the live database. Live currency approval thresholds are kept;
  a currency that only exists in the backup gets threshold 0 (every automation transaction
  needs approval) until you set one. Automation authority is re-checked, the approval
  consumed and the restore audited inside that same transaction; any failure rolls back.
- Restore and import read the chosen file once into a private staging copy; the SHA-256 the
  approval is bound to and the data applied come from that copy.

## Build from source

```powershell
cd account-manager
powershell -ExecutionPolicy Bypass -File build.ps1 -Smoke
# or manually
py -3.13 -m venv .venv; .\.venv\Scripts\pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest -q
.\.venv\Scripts\python tools\build.py --smoke     # dist\AccountManager.exe, dist\AccountManagerCLI.exe
.\.venv\Scripts\python -m accountmanager          # run the GUI from source
```

Project layout: `accountmanager/` (core: `ledger.py`, `entities.py`, `money.py`, `backup.py`,
`io_formats.py`, `reports.py`, `cli.py`, `i18n_catalog.py`; GUI in `accountmanager/gui/`),
`tests/`, `tools/` (build, icon), `assets/`. Adding a field to a record type in
`entities.py` makes it appear in forms, tables, validation and import/export; add its label
to both languages in `i18n_catalog.py` (a test enforces this).

## GitHub Actions
- `account-manager-ci.yml`: on every push/PR touching the app, runs all tests on Windows,
  builds both executables, launches them in a packaged smoke test and uploads them as
  artifacts.
- `account-manager-release.yml`: manual only, from the default branch. Enter the version
  twice; it must look like `1.2.3`, match exactly, and match `accountmanager/version.py`.
  Inputs are passed as environment variables, never pasted into scripts. Tests, build and
  packaged smoke test run, then the publish job (environment `account-manager-release`)
  creates the release `account-manager-v<version>` with the executables and checksums. The
  owner can add required reviewers to that environment for an extra approval step.

To release a new version: bump `accountmanager/version.py`, update `RELEASE_NOTES.md`,
push, then run the release workflow.

## Known limitations
- Executables are not code-signed.
- Single owner (the Windows user); no multi-user accounts.
- Any program running as the same Windows user can read or modify the database file
  directly. Token and confirmation controls apply to access through this application;
  direct tampering with the audit log is detected by the hash chain.
- Scheduled reports run while the app is open or when `schedule run-due` is called (for
  example from Windows Task Scheduler or an OpenBot routine).
- No online exchange-rate feed or bank connection; account sync reads JSON files.
- Credential secrets are not in backups; after restoring on another PC, set them again.

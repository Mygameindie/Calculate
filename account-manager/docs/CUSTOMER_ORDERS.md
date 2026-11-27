# Customer & Order Management (version 1.2.0 — one app)

Since 1.2.0 everything ships as **one Windows program and one Android app**:

| Deliverable | What it contains |
|---|---|
| `AccountManager.exe` (Windows) | the accounting app (unchanged) **plus** Sales & orders calculator, business dashboard, customers, orders, products, payments, sales reports, synchronization, business settings, customer data backup, and the **sync server** (section *Sync server (this PC)*). The former `AccountManagerCLI.exe` is `AccountManager.exe cli …`, the former `CommerceServer.exe` is `AccountManager.exe server …`. |
| `AccountManager-1.2.0.apk` (Android) | the accounting app (unchanged) plus the *Sales & orders* menu: calculator/orders, customers with history and totals, payments, receipts, business dashboard, products, sales reports, sync. Same package ID and signing key as 1.0.0/1.1.0, so it installs as an update. |

### Launch

* Windows: double-click `AccountManager.exe`. Business sections are in the left sidebar.
* To make this PC the sync server: *Sync server (this PC)* → enter the
  administrator name and password → **Set up and start**. It binds to this
  PC only (127.0.0.1) unless you tick *Allow phones and other PCs on my
  network*; it keeps running in the background after the window closes, and
  *Start the server when I sign in to Windows* (opt-in, per-user) starts it at
  sign-in without opening the app. The page shows the address and the
  certificate fingerprint to enter on phones. The app never changes the
  firewall; Windows may ask once to allow network access when LAN is enabled.
* An existing 1.1.0 server folder (`C:\ProgramData\CommerceServer` or
  `COMMERCE_SERVER_HOME`) is detected and used as is — keys, users and the
  database are never recreated, and a second server is never started on a
  folder or port that is already in use.
* Command line: `AccountManager.exe cli --help`, `AccountManager.exe server --help`.

### Upgrading from 1.1.0

* The Calculate App ledger, its backups and its customer/order cache
  (`%LOCALAPPDATA%\AccountManager\commerce.db`, including unsent changes and
  the sign-in token) are used as they are.
* A Customer Manager 1.1.0 cache (`%LOCALAPPDATA%\CustomerManager\commerce.db`):
  * if the app's cache is still empty, it is adopted automatically after
    verified backups of both files (in `commerce-backups`): records, unsent
    changes with their original operation ids, device id, server, account and
    token move over; the old file itself is not changed;
  * if it has no unsent changes, nothing needs to move (the server has it all);
  * if both have data and the old one still has unsent changes, nothing is
    merged: *Synchronization* shows the old profile with **Sync that profile now**,
    which sends its changes with its own server, account and token.
  Business details and intervals from its `settings.json` are imported once.
  The server ignores operations it has already applied, so running the old
  program again later cannot create duplicates.
* Android: install the 1.2.0 APK over 1.1.0; data, sign-in and unsent work stay.
* Uninstall `CustomerManager.exe`/`CommerceServer.exe` only after the old
  profile shows no unsent changes. Keep the old files until then.

---

Earlier (1.1.0) overview, still valid for the shared system:


Three applications share one customer and order system:

| Application | File | Who uses it |
|---|---|---|
| Customer Manager (Windows) | `CustomerManager.exe` | owner / managers: customers, orders, products, payments, dashboard, reports, sync, settings, backups |
| Calculate App (Windows) | `AccountManager.exe`, new page **ขายและคำสั่งซื้อ / Sales & orders** | sales: pick or register a customer, calculate, save the order, payments, receipts |
| Calculate App (Android) | `AccountManager-1.1.0.apk`, menu **ขายและคำสั่งซื้อ** | sales on the phone, same functions |
| Sync server | `CommerceServer.exe` | runs on one always-on PC (or a server); all apps sync with it |

The existing Account Manager ledger (accounts, income, expenses, budgets,
reports, audit, backups, automation) is unchanged. Customer/order data is kept
in a separate file (`commerce.db`) and never mixed into the ledger database.

## Architecture

```mermaid
flowchart LR
  A[Calculate App Windows] -- HTTPS JSON v1 --> S[CommerceServer]
  B[Calculate App Android] -- HTTPS JSON v1 --> S
  C[Customer Manager] -- HTTPS JSON v1 --> S
  S --> D[(PostgreSQL or SQLite)]
  A --- LA[(commerce.db cache + outbox)]
  B --- LB[(commerce.db cache + outbox)]
  C --- LC[(commerce.db cache + outbox)]
```

* **Shared code** (`commerce/`): pricing on top of the existing exact
  money engine (`accountmanager.money`: integer minor units, no silent
  rounding), record validation, roles, analytics (customer totals, dashboard,
  reports), receipts, CSV/Excel/JSON, the device cache/outbox and the sync
  client. The same code runs on Windows, Android and the server.
* **Server** (`commerce_server/`): stdlib HTTPS server, versioned API
  `/api/v1`, PostgreSQL or SQLite with numbered migrations
  (`commerce_server/migrations/<db>/0001_initial.sql`), hash-chained
  append-only audit log, backups.
* **Offline first**: every change is saved on the device first and queued in
  the outbox with a stable operation UUID; records have stable UUIDs.
  Automatic sync runs every 2 minutes (Customer Manager: configurable), after
  every save, and with **Sync now**.

### Sync rules

| Topic | Rule |
|---|---|
| Duplicates | The server stores every operation id in the same transaction as its effect; a retried operation returns the first result (`duplicate`), it is never applied twice. Saving the same calculation again updates the same order. |
| Order of changes | Changes to the same record are chained (`after_op`), so offline edits replay in order. |
| Conflicts | An update carries the revision it was based on. If someone else changed the record, the change is **not applied**: it appears under *Conflicts* with both versions; choose **Keep my change** (re-applied on the newest version) or **Keep server version**. Nothing is silently overwritten. |
| Change feed | Every committed change gets the next sequence number inside a serialized write transaction, so a pull "after cursor N" never misses a change. |
| Integrity | Each record carries a SHA-256 of its content; clients verify it on download and compare a digest of all records with the server after each sync. A mismatch re-downloads everything (unsent local work is kept). |
| Payments | Payments and refunds are immutable events. Paid amount, balance and payment status are derived from them, never typed in. Overpayment and refunds above the paid amount are refused. |
| Customer totals | Order history, total spent (payments − refunds), outstanding balance and last purchase are derived per currency from orders and payments, so they update automatically when an order is created, edited, cancelled or refunded. |
| Profit | Only for orders where every line has a unit cost: `total − shipping − cost`. Orders with unknown cost are excluded from profit totals and the dashboard says how many were included. |
| Currencies | THB by default; any currency with its own decimals can be added. Totals are never mixed between currencies. |
| Server/account scope | A device cache belongs to one server. Switching server is refused while it holds data (optionally wipe after confirming, only when nothing is unsent). Signing in as another account is refused while the previous account has unsent changes. |
| Restore | Restoring the server gives it a new epoch; devices then download everything again and still send their unsent work. |

### Roles (enforced by the server, unknown = denied)

| Permission | admin | manager | sales | viewer |
|---|---|---|---|---|
| See customers, orders, products | ✓ | ✓ | ✓ | ✓ |
| Create/edit customers and orders | ✓ | ✓ | ✓ | — |
| Record payments | ✓ | ✓ | ✓ | — |
| Refunds, cancel orders, archive customers | ✓ | ✓ | — | — |
| Products, currencies | ✓ | ✓ | — | — |
| Export personal data, audit log, server backup | ✓ | ✓ | — | — |
| Erase personal data, restore server, manage users | ✓ | — | — | — |

## Install and configure (no paid services)

1. **Server PC** (always on, e.g. the shop PC). Copy `CommerceServer.exe`.
   ```powershell
   .\CommerceServer.exe init --host 192.168.1.10 --admin owner
   ```
   It asks for the admin password, creates `C:\ProgramData\CommerceServer`
   (SQLite database, self-signed certificate, `backups\`, `logs\`) and prints
   the **certificate SHA-256 fingerprint** — write it down. Add more `--host`
   values for every name/IP the devices will use (for example a ZeroTier or
   Tailscale address to sync from outside the shop).
   ```powershell
   .\CommerceServer.exe user-add somchai --role sales
   .\CommerceServer.exe serve            # port 8443; leave running
   ```
   To start it automatically, create a Windows Task Scheduler task "At log on"
   running `CommerceServer.exe serve`. Allow TCP 8443 in Windows Firewall for
   the private network only.

   *PostgreSQL instead of SQLite (optional, multi-user hosting)*: start
   `commerce_server/deploy/docker-compose.postgres.yml` (password from
   `COMMERCE_DB_PASSWORD`), then `CommerceServer init --db
   postgresql://commerce@127.0.0.1:5432/commerce` and keep
   `COMMERCE_DB_PASSWORD` set for `serve`.

2. **Every device** (Customer Manager → *Synchronization*; Calculate App →
   *Sales & orders → Synchronization*; Android → *Sales & orders → Connect*):
   enter `https://<server>:8443`, press **Read from server** and accept the
   fingerprint only if it equals the one printed by `init`, then sign in. The
   password is not stored; the sign-in token is kept in Windows Credential
   Manager / the Android Keystore-protected vault.

3. Customer Manager → *Settings*: business name/address/tax ID/receipt
   footer, default currency, sync and backup intervals, currencies, and users
   (administrators).

## Daily use

* Calculate App → *Sales & orders → Calculate & order*: choose or register a
  customer, add lines (or pick products), quantities, prices, discounts,
  shipping and fees; totals and profit update live. **Save as order** (or
  **Save + receipt**). Optional "paid now" records a first payment.
* *Orders*: search, edit, record payment, receipt PDF (Windows) / HTML
  (Android, open and print from any browser).
* Customer Manager: dashboard (customers, new/returning, orders, daily /
  weekly / monthly / yearly sales, revenue, profit, outstanding, average order,
  best products, top customers, sales trend — click a bar to open its orders —
  and status distribution, with date, currency and customer filters),
  customers (search, filters, archive, history, privacy export/erase), orders
  (filters by customer, product, number, date, amount, payment and order
  status), products, payments, reports (sales, profit, outstanding, customer
  purchases, products, payments → CSV, Excel, PDF, print), backup & restore.

## Backups and restore

* Server: automatic JSON snapshot every 24 h (`config.json: backup_hours`),
  30 kept; manual via Customer Manager (*Backup & restore → Back up server
  now*) or `CommerceServer backup`. Each file has a SHA-256 manifest.
  Restore (admin, typed `RESTORE` confirmation) takes a safety backup first and
  keeps users, sign-ins, processed operations and the audit log live.
* Devices: Customer Manager backs up its local copy (including unsent work)
  automatically and on demand; restore verifies the checksum on the exact
  bytes it restores. The Account Manager ledger backups are unchanged.

## Privacy and security

* Only HTTPS (TLS 1.2+); certificate pinning or a trusted CA file; plain HTTP
  is refused by the clients.
* Passwords: PBKDF2-SHA256 (310 000 iterations) on the server; 5 wrong
  passwords lock the account for 10 minutes; tokens are random, stored only as
  SHA-256 on the server, expire after 30 days, and are revoked when a user is
  disabled, changes role or password.
* Audit log of every sign-in, change, rejected operation, export, erase,
  backup and restore (append-only, hash-chained, `CommerceServer status`
  verifies it).
* Accidental deletion: customers are archived, orders cancelled, payments
  refunded — nothing is deleted. *Erase personal data* (admin, typed
  confirmation) removes name, phone, email, address, LINE ID, notes and custom
  fields everywhere, keeping orders for accounting. Older server backups still
  contain the data until they rotate out (30 automatic backups); delete
  manual backups yourself if required.
* *Export personal data* gives a customer's full record, orders and payments
  as JSON (data subject access).
* Never commit `C:\ProgramData\CommerceServer`, `commerce.db`, backups,
  `server.key`, passwords or keystores. `.gitignore` excludes them.

## Development and tests

```powershell
cd account-manager
py -3.13 -m venv .venv; .venv\Scripts\pip install -r requirements-dev.txt
$env:QT_QPA_PLATFORM="offscreen"; .venv\Scripts\python -m pytest -q
# PostgreSQL too (disposable container):
docker run -d --rm --name pg -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_USER=commerce -p 127.0.0.1:55432:5432 postgres:17-alpine
$env:COMMERCE_TEST_PG_URL="postgresql://commerce@127.0.0.1:55432/postgres"; .venv\Scripts\python -m pytest -q tests\test_commerce.py
python tools\build.py --smoke          # builds the 4 Windows executables and runs a packaged sync round trip
cd android; briefcase package android -p apk --adhoc-sign   # see android/README.md for signing
```

Tests use only synthetic data and disposable databases. They cover pricing,
partial payments, the complete client → server → manager → payment → client
workflow (library, desktop GUI and Android screens), retries without
duplicates, offline replay, conflicts and their resolution, role checks with
the local guard bypassed, lockout, TLS pinning, server/account scoping,
backup/restore epochs, privacy export/erase, integrity healing, migrations
and the existing Account Manager behaviour.

## API (v1)

`GET /api/v1/health` · `POST /auth/login|logout` · `GET /me` ·
`POST /sync/push {ops:[{op_id, op: create|update|erase, entity, record_id,
base_revision, after_op, payload}]}` → `applied|duplicate|conflict|rejected|blocked` ·
`GET /sync/pull?since=&limit=` · `GET /integrity` · `GET /customers/{id}/export` ·
`GET /audit` · `GET|POST /users`, `POST /users/{id}` ·
`GET|POST /admin/backups`, `GET /admin/backups/{file}`, `POST /admin/restore`.
Entities: `customers, products, orders, payments, currencies`.

## Known limitations

* The server must be reachable from the devices (same network, or a free VPN
  such as ZeroTier/Tailscale); there is no hosted cloud service.
* Android receipts and reports are HTML files (print from a browser); PDF
  export is on Windows.
* Excel export is available everywhere; CSV/Excel import is for customers and
  products.

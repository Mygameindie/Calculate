# Account Manager 1.1.0 — Customers & orders

New / ใหม่: customer and order management shared by three apps
(ระบบลูกค้าและคำสั่งซื้อที่ใช้ร่วมกันสามแอป).

- `CustomerManager.exe`: dashboard, customers, orders, products, payments, reports
  (CSV/Excel/PDF/print), synchronization, settings, backup and restore.
- Calculate App (`AccountManager.exe` and Android APK): new **Sales & orders / ขายและคำสั่งซื้อ**
  page — select or register customers, calculate orders with the exact money engine, save,
  edit, record payments, receipts, sync status. All ledger features are unchanged.
- `CommerceServer.exe`: free self-hosted HTTPS sync server (SQLite or PostgreSQL), roles,
  audit log, automatic backups. Offline work, duplicate-free retries, visible conflicts.
- The Android APK keeps the application ID and signing key of 1.0.0, so it installs as an
  update.

See `docs/CUSTOMER_ORDERS.md` for setup.

# Account Manager 1.0.0

First release. / รุ่นแรก

- Windows 10/11 x64 standalone executables: `AccountManager.exe` (desktop app) and
  `AccountManagerCLI.exe` (automation command line).
- Accounts, credentials (secrets in Windows Credential Manager), income, expenses,
  transactions, budgets, subscriptions, assets and liabilities, dashboard with charts,
  daily/monthly/yearly and scheduled reports, audit log, backup and restore, CSV/Excel/JSON
  import and export, settings.
- Thai (default) and English, light and dark themes, multi-currency with exact amounts.
- Scoped automation tokens with single-use human approvals for restricted operations.

Verify downloads with `SHA256SUMS.txt`. The executables are not code-signed; Windows
SmartScreen may show a warning. See `account-manager/README.md` (English) and
`account-manager/README.th.md` (ไทย).

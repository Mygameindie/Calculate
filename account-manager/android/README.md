# Account Manager for Android

Android version of Account Manager, built with [BeeWare](https://beeware.org)
(Briefcase + Toga). It uses the **same `accountmanager` package** as the
Windows app (ledger, validation, permissions, audit log, backups, reports,
CSV/XLSX/JSON import and export), so the database and file formats are the
same. Only the screens in `src/accountmanager_mobile` are Android-specific.

| | |
|---|---|
| App ID | `io.github.mygameindie.accountmanager_mobile` |
| Android | 8.0 (API 26) or newer, 64-bit (arm64-v8a, x86_64) |
| Target SDK | 35 |
| Language | Thai by default, English switch in the header |

## Sales & orders (1.1.0)

The menu entry **ขายและคำสั่งซื้อ / Sales & orders** uses the shared `commerce`
package (customers, order calculator, orders, payments, HTML receipts, sync
with CommerceServer over HTTPS with certificate pinning). Data is kept in
`commerce.db` next to the ledger; the sign-in token is stored in the
Keystore-protected vault. See `../docs/CUSTOMER_ORDERS.md`.

## Build

Requirements: Windows/macOS/Linux with Python 3.13. Briefcase downloads a
JDK 17, the Android SDK and Gradle on first use (and asks you to accept the
Android SDK license).

```powershell
cd account-manager\android
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install briefcase
.venv\Scripts\briefcase build android        # debug APK
.venv\Scripts\briefcase package android -p apk --adhoc-sign   # unsigned release APK, see below
```

### Release signing

Sign the release APK with your own key (keep the keystore and its password
private, never commit them). Every later update must be signed with the same
key, otherwise Android refuses to install it over the old version.

```powershell
keytool -genkeypair -keystore accountmanager-release.jks -alias accountmanager `
  -keyalg RSA -keysize 4096 -validity 10000
zipalign -p -f 4 app-release-unsigned.apk aligned.apk
apksigner sign --ks accountmanager-release.jks --ks-key-alias accountmanager `
  --out AccountManager-1.0.0.apk aligned.apk
apksigner verify --verbose --print-certs AccountManager-1.0.0.apk
```

## Tests

The screens run on Toga's dummy backend, so they can be tested on a PC:

```powershell
.venv\Scripts\python -m pip install pytest toga-core==0.5.7 toga-dummy==0.5.7 openpyxl cryptography
.venv\Scripts\python -m pytest
```

## Differences from the Windows app

- Data lives in the app's private storage (`noBackupFilesDir`), which Android
  excludes from cloud backup. Uninstalling the app deletes it, so keep a backup
  file ("บันทึกไฟล์สำรองลงเครื่อง").
- Secrets (passwords, API keys) are encrypted with an AES-256-GCM key held in
  the Android Keystore, stored outside the data folder. Like on Windows they
  never enter the database, backups, exports or the audit log, and they are not
  restored on another device.
- Files are opened and saved through the Android system file screen.
- There is no command-line program on Android, so automation tokens are not
  used there. The "ระบบอัตโนมัติ" page still lists approval requests and tokens
  of the phone's own database (restoring a backup never copies tokens or
  approvals, same as on Windows).
- Charts are shown as bars and lists; tapping a month or category opens the
  matching transactions.
- Scheduled reports and automatic backups run while the app is open.
- The app always uses the light theme.

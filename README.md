# MySQL IDLE 3.5

**An advanced desktop SQL workspace for MySQL and MariaDB, with an optional authenticated Android companion.**

MySQL IDLE provides a lightweight, IDLE-style desktop shell for writing and running SQL, inspecting query results, running `.sql` scripts, and exporting result sets. Its optional mobile companion lets a paired Android device use a responsive SQL workspace through an HTTPS service hosted by the Windows desktop.

![MySQL IDLE logo](assets/mysqlidle-logo.png)

[![Build Windows EXE and Android APK](https://github.com/ram1234598766-dotcom/MySQL-IDLE/actions/workflows/build-exe-apk.yml/badge.svg?branch=main)](https://github.com/ram1234598766-dotcom/MySQL-IDLE/actions/workflows/build-exe-apk.yml)
[![Security checks](https://github.com/ram1234598766-dotcom/MySQL-IDLE/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/ram1234598766-dotcom/MySQL-IDLE/actions/workflows/security.yml)

---

## Contents

- [Features](#features)
- [Latest downloads](#latest-downloads)
- [System requirements](#system-requirements)
- [Install on Windows](#install-on-windows)
- [Run from source](#run-from-source)
- [First launch and master password](#first-launch-and-master-password)
- [Beginner and Developer experience](#beginner-and-developer-experience)
- [Connect to MySQL or MariaDB](#connect-to-mysql-or-mariadb)
- [Using the SQL shell](#using-the-sql-shell)
- [Feature Governance](#feature-governance)
- [Android companion setup](#android-companion-setup)
- [Security and privacy](#security-and-privacy)
- [Configuration and local files](#configuration-and-local-files)
- [Build from source](#build-from-source)
- [Tests and continuous integration](#tests-and-continuous-integration)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)
- [Known limitations](#known-limitations)
- [Contributing and security reports](#contributing-and-security-reports)
- [License](#license)

## Features

The mobile companion binds each bearer session to the LAN client IP that completed pairing. Query-result CSV exports neutralize spreadsheet formula-like text and enforce the configured export-size cap while streaming. Feature Governance also requires explicit approval for nested server-file reads and resource-delay/advisory-lock functions such as LOAD_FILE, SLEEP, BENCHMARK, and GET_LOCK.

The Database Dashboard provides a refreshable, read-only view of the active MySQL/MariaDB database: table and view counts, estimated row totals, data/index storage, largest tables, storage-engine distribution, server uptime, connection utilization, query counters, and read-only status. The same bounded dashboard data is available in the authenticated Android companion. Table row counts are explicitly estimates from information_schema; dashboard queries do not modify database data.

This release adds desktop logical database backup export, read-only schema comparison with additive migration preview, and a bounded Schema Explorer. Query-plan diagnostics remain available to Windows and the paired Android workspace. EXPLAIN is restricted to a single SELECT/SELECT-based CTE and rejects mutation, locking, multi-statement, and SELECT INTO forms.

### Desktop SQL workspace

- Connect to MySQL or MariaDB with a host, port, username, and database.
- Save up to 20 named connection profiles with host, port, username, database, and TLS settings. Profiles contain no account password; after a successful connection, the app stores the selected MySQL login in a separate encrypted vault protected by the master password.
- Enter multi-line SQL in a prompt-driven shell with syntax highlighting and completion for SQL keywords, databases, tables, and columns.
- Open **Tools → SQL Workspace** (or **Ctrl+Shift+N**) for multiple independent SQL editor tabs, syntax-coloured MySQL tokens, a line-number gutter, current-line highlighting, live caret/character metrics, and case-insensitive Find/Replace/Replace All (**Ctrl+F**, **F3**, **Shift+F3**). It also provides tab-aware unsaved-change prompts, explicit SQL file open/save, guarded background execution with per-tab **Queued / Running / Completed / Failed** feedback and statement counts/elapsed time, and **Run Selection** (**Ctrl+Shift+Enter**) to submit only highlighted SQL rather than the entire tab, or **Run Statement** (**Alt+Enter**) to submit only the statement under the caret. While a workspace statement is running, **Cancel Query** sends a request-scoped MySQL **KILL QUERY** through a separate control connection; it cannot cancel a different shell or queued workspace request. It also prevents any remaining statements in that workspace batch from starting. If MySQL cannot interrupt the active statement, that statement may finish normally before the batch stops. Earlier completed statements are not undone, and a manually managed transaction should be reviewed and rolled back when appropriate. The statement locator ignores semicolons inside quoted strings, backtick identifiers, and SQL comments. Tab management now includes **Save All** (**Ctrl+Shift+S**), **Duplicate Tab** (**Ctrl+Shift+D**), and a right-click tab menu for closing the current tab, other tabs, or tabs to the right with unsaved-change protection. Both full-tab and selection execution use the same statement parser and Feature Governance preflight. Tabs stay in memory until you explicitly save a file.
- Save up to 25 named SQL bookmarks locally and load them into an editor tab without executing them. Bookmark text is plain text in settings.json; the UI warns before saving. Do not store credentials or tokens.
- Format the editable SQL input with **Ctrl+Shift+F**; keyword casing and clause layout are normalized while string literals, quoted identifiers, and comments are preserved. The editor also provides smart SQL indentation, Tab/Shift+Tab block indentation, MySQL-safe line comment toggling (**Ctrl+/**), live matching-bracket highlighting for parentheses, square brackets, and braces, schema-aware **Complete** (**Ctrl+Space**) for tables, columns, aliases, keywords and functions from the active database, plus **Validate SQL** (**Ctrl+Shift+V**) for navigable static diagnostics covering delimiter/quote/comment balance, NULL comparisons, and selected style hints. Diagnostics are advisory checks, not a complete MySQL parser or execution gate.
- Inspect estimated execution plans for a single read-only `SELECT` with **Database → Explain Current SELECT** or **Ctrl+Shift+E**. The app reports table access paths, chosen/candidate indexes, estimated rows, full scans, filesort, and temporary-table signals without executing the query.
- Explore the active database's tables, columns, engines, approximate row counts, and indexes in a searchable **Database → Schema Explorer** window. Double-click a table to describe it, or preview up to 100 rows. Open **Database → Visual ER Diagram** to inspect primary/unique/foreign-key columns and in-schema relationships, zoom and pan around the diagram, and export a standalone SVG. The diagram reads bounded `information_schema` metadata only.
- Back up the current database with **Database → Back Up Current Database**. The logical SQL export streams table data to a temporary file, then atomically saves the completed backup. It includes base-table DDL, rows, and views, is limited to 5,000 objects and 2 GiB, and generates no `DROP` statements.
- Compare the active source database with another database using **Database → Compare with Another Database**. The metadata-only report identifies table and column differences plus missing, extra, or changed indexes and foreign keys. Index/constraint differences are review-only; the additive migration preview creates missing tables and adds only columns that can be represented safely.
- The migration preview is never executed automatically and never generates `DROP` or `MODIFY COLUMN` statements. Keyed columns, unsupported generated defaults, and unsafe `NOT NULL` additions are left for manual review.
- Run individual statements, multi-statement input, or a `.sql` script.
- Inspect results in a sortable, filterable result grid with configurable column visibility. Filters search full cell values in the bounded preview even when the matching text is beyond the displayed cell truncation. Double-click a cell (or use its right-click menu) to inspect and copy its full, untruncated value. Multi-select rows and press **Ctrl+C** to copy tab-delimited data for spreadsheets, or export selected/all filtered preview rows to CSV, JSON, or Excel (`.xlsx`) with full values. These grid exports cover only the filtered preview rows (up to 5,000); use the full-result export commands for the complete spooled result. Export the complete spooled result set as CSV, JSON, or an Excel workbook (`.xlsx`) from **File**. JSON and Excel exports preserve the CSV spool's text representation rather than reconstructing database-native types.
- Save a session-only comparison snapshot and compare a later result against it. Select one or more stable key columns to identify one-to-one changed rows, or leave keys blank for an order-independent exact-row comparison. Comparison uses a disk-backed index so complete results do not need to fit in memory. Export the complete list of difference groups to CSV even when the on-screen detail list is capped.
- Stream query results in batches to temporary CSV files so large result sets do not all need to stay in memory.
- Keep the interface responsive while a query runs on a background worker thread.
- Cancel the active query with `Ctrl+Break` when the connected MySQL account has permission to do so.
- Save the shell output to a log file when needed.
- Use guarded SQL execution and read-only policy options through **Tools → Feature Governance**.

### Optional Android companion

- Use a responsive SQL interface in the Android app, linked to the desktop-hosted companion.
- Pair with the Windows master password and a temporary code shown on the desktop. After pairing, the mobile page verifies the authenticated session-state endpoint before enabling the SQL workspace; use desktop and Android packages from the same release.
- Verify the desktop HTTPS certificate by comparing its complete SHA-256 fingerprint before connecting; the native Android app remembers this public fingerprint and address until you explicitly forget the desktop.
- Keep credentials and mobile query history session-only rather than saving them in persistent browser storage.
- Use a dark or light theme, larger touch targets, and a mobile-oriented editor layout.
- Import local .sql or .txt files up to 2 MiB into the editor for review before execution.
- Filter result previews, copy individual cells, copy filtered preview data, or export the complete CSV result.
- Use query history and an expanded template library for server checks, row previews, counts, filters, joins, and starter DDL/DML.
- Explicitly save up to 25 named SQL snippets on the current device, then load or delete them from the editor. Saving never executes a query; snippets are plain local text and should not contain passwords, tokens, or secrets.
- Format SQL from the Android editor using the same desktop-hosted formatter before execution.
- Run an estimated EXPLAIN for a single read-only SELECT and review access paths and index warnings.
- Browse the active database's tables, columns, and indexes from the paired mobile workspace.

### Security-minded defaults

- MySQL account credentials are stored separately from connection preferences in an AES-256-GCM encrypted vault. The encryption key is derived from the master password with PBKDF2-HMAC-SHA256; the vault is authenticated and atomically replaced only after a successful database connection.
- The master password is stored only as a salted PBKDF2-HMAC-SHA256 verifier, not plaintext.
- The mobile companion is started explicitly and binds to a selected private IPv4 interface.
- The Android manifest requests only the `INTERNET` permission.
- The Android app disables cleartext HTTP and restricts connections to the verified desktop endpoint.
- SQL risk checks, resource limits, integration tests, package signature verification, and static security checks are part of the project workflow.

These controls reduce risk but do not replace least-privilege database accounts, sound backups, trusted networks, or review of SQL before execution.

## Latest downloads

Open the [GitHub Releases page](https://github.com/ram1234598766-dotcom/MySQL-IDLE/releases) and select the newest successful **MySQL IDLE 3.5 Build N** release. Release numbers increase as CI runs; don't rely on an older hard-coded build number. Each release includes a `SHA256SUMS` manifest.

| Package | Asset filename | Intended use |
| --- | --- | --- |
| Windows installer | `MySQLIDLE-Setup.exe` | Standard Windows installation |
| Windows portable executable | `MySQLIDLE_Portable.exe` | Run without installing |
| Windows application folder | `MySQLIDLE-Folder.zip` | Extract the entire folder and keep its files together |
| Android APK | `MySQLIDLE-Mobile-release.apk` | Direct Android installation/testing |
| Android App Bundle | `MySQLIDLE-Mobile-release.aab` | Optional package output; not directly installable—use the APK for normal installation |
| SHA-256 manifest | `SHA256SUMS` | Verify downloaded assets |

For Windows, inspect `WINDOWS-SIGNING-STATUS.txt` before distributing the installer. If a release says the Windows files are unsigned, Windows SmartScreen may show an unknown-publisher warning.

### Installation warning note

The APK is signed and the release workflow checks its signature, target API, permissions, and launch behavior. **That does not guarantee Google Play Protect will classify it as safe.** If Android explicitly says the app is harmful, cancel installation rather than overriding the warning. A new build or valid signature does not automatically clear Google's classification. Submit a suspected false positive through Google's [official app-verification appeal process](https://support.google.com/googleplay/android-developer/answer/2992033); do not disable Play Protect.

## System requirements

### To run the packaged Windows app

- A supported Windows installation capable of running the published executable/installer.
- Network access to the MySQL or MariaDB server.
- The application does not require a separate Python installation when using the packaged release.

### To run the desktop app from source

- Python 3.15 is used by the CI build and recommended for development.
- A working Tkinter installation for the desktop GUI.
- Network access to the MySQL or MariaDB server.
- Dependencies listed in [requirements.txt](requirements.txt).

### To build the Android app

- JDK 17.
- Android SDK Platform 36 and Android build tools.
- Android Gradle plugin and Gradle versions defined by `android-app/build.gradle.kts` and the CI workflow.
- A signing keystore and its secrets for a release-signed APK/AAB; debug builds are for development/testing only.

## Install on Windows

1. Download `MySQLIDLE-Setup.exe` from the [latest successful GitHub release](https://github.com/ram1234598766-dotcom/MySQL-IDLE/releases).
2. Run the installer. The default installation is under your Windows user's local application-data programs directory and is designed for per-user installation.
3. Use the Start Menu or desktop shortcut to launch **MySQL IDLE**. The branded **Connect to MySQL** page opens automatically.
4. On first launch, create and confirm your master password, then enter the initial MySQL/MariaDB connection details and select **Connect**.
5. On every later launch, a dedicated **Unlock MySQL IDLE** window asks only for your master password. After successful verification, the main workspace opens immediately without asking for MySQL host, username, or database password.
6. The app reconnects automatically after a successful master-password unlock. Use **File → Connect** (or **Ctrl+N**) only to change the server/login or to enter credentials again when no encrypted vault is available; a successful connection updates the vault.

Alternative packages:

- **Portable EXE:** download `MySQLIDLE_Portable.exe` and run it directly.
- **Folder ZIP:** extract the archive completely and run `mysql_idle.exe` from the extracted folder. Do not move the executable away from its accompanying `_internal` files.

The installer creates desktop and Start Menu shortcuts. Uninstall uses Inno Setup's native file-and-shortcut cleanup and preserves per-user settings and logs so it cannot accidentally delete your local master-password verifier or connection preferences. To remove those files manually after uninstalling, close MySQL IDLE and delete `%LOCALAPPDATA%\MySQL IDLE`. Uninstalling MySQL IDLE never deletes MySQL databases.

## Run from source

The following commands are for PowerShell on Windows, from a clone of this repository:

```powershell
git clone https://github.com/ram1234598766-dotcom/MySQL-IDLE.git
Set-Location MySQL-IDLE

py -3.15 --version
py -3.15 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python mysql_idle.py
```

If PowerShell blocks virtual-environment activation, use the Python interpreter directly instead:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe mysql_idle.py
```

The main dependencies are:

- **PyMySQL** — connection to the MySQL/MariaDB server.
- **cryptography** — used by the desktop-hosted mobile companion for TLS certificate generation and related cryptographic functions.

Tkinter normally comes with the standard Windows Python installer. If your Python distribution was installed without Tkinter, install a distribution that includes it.

## First launch and master password

The desktop app uses a two-stage startup flow.

- **First launch:** create and confirm a master password of at least 10 characters, then enter the initial MySQL host, port, username, database and MySQL account password in the same setup window.
- **After setup:** the MySQL account credentials are saved in a separate AES-256-GCM encrypted vault. The encryption key is derived from the master password using PBKDF2-HMAC-SHA256. The raw master password and raw MySQL password are never written to settings.json.
- **Every later launch:** the dedicated **Unlock MySQL IDLE** window asks only for the master password. After successful verification, the app decrypts the saved credential vault and reconnects to MySQL automatically. It does not ask for the MySQL account password again.
- **Existing installations:** the first launch after upgrading from a version that did not have an encrypted credential vault shows the MySQL account-password field beside the master-password field once. A successful connection creates the vault; subsequent launches ask only for the master password.
- **Change database credentials:** use **File → Connect** or **Ctrl+N**. After the new connection succeeds, the encrypted vault is updated. Named connection profiles continue to store only non-secret server settings.
- **Connection failure:** the app opens the connection form with the saved details so you can correct the MySQL host, username or password. A failed attempt does not create or replace the encrypted vault.
- The master password is also used to authenticate Android pairing. It is never sent to MySQL as a database credential.

Keep both passwords safe. If the master password is lost, the encrypted MySQL credential vault cannot be decrypted with it.

**Forgot the MySQL IDLE master password?** In the existing-master-password dialog, select **Forgot master password? Reset local access** and confirm the warning. The app preserves timestamped backups of the salted verifier and encrypted credential vault, then closes. Reopen MySQL IDLE to create a new master password and configure the MySQL login again. This recovery does not change MySQL accounts or databases. The old master password cannot be recovered from its verifier.

## Beginner and Developer experience

MySQL IDLE supports two persistent layouts. Choose **Experience → Beginner experience** or **Experience → Developer experience** from the menu bar. The selection is saved in your local settings and can be changed at any time.

- **Beginner experience** is the guided starting layout. It replaces the dense action toolbar with five clear actions: connect to MySQL, choose a database, explore tables, insert a safe example query, and open the SQL basics guide. The guide explains connecting, browsing schemas, writing a query, opening the SQL Workspace, and reviewing high-impact changes.
- **Developer experience** restores the full action toolbar for SQL scripts, formatting, EXPLAIN, dashboards, schema tools, Feature Governance and the mobile companion.
- **No capabilities are removed.** The File, Edit, Results, Database, View, Options and Tools menus remain available in both layouts, including advanced controls.
- The tabbed **SQL Workspace** also displays a beginner tip when Beginner experience is selected. Completion, validation, formatting, multi-tab editing and guarded execution remain available.

A safe first query is inserted into the console without being executed automatically:

```sql
SELECT VERSION() AS mysql_version,
       DATABASE() AS current_database,
       CURRENT_USER() AS connected_account;
```

Review the statement and press **Enter** when ready. SQL statements in the interactive console end with a semicolon (`;`). Read queries such as `SELECT` are a good starting point; statements that change data or server configuration may require Feature Governance approval.

## Connect to MySQL or MariaDB

1. Start MySQL IDLE. On first launch, create and confirm the master password and enter the initial MySQL login in the setup form.
2. After first successful connection, the MySQL account credentials are protected in the encrypted vault.
3. On subsequent launches, enter only the master password. MySQL IDLE decrypts the saved login and reconnects automatically.
4. Use **File → Connect** or `Ctrl+N` to change the server/login or enroll a replacement MySQL password. A new vault is saved only after that connection succeeds.


### TLS options

The desktop Windows connection dialog defaults to **certificate-optional TLS** for compatibility with localhost and servers using self-signed certificates. With supported PyMySQL versions, the client attempts encrypted TLS when the server supports it, but this default does **not** verify the server certificate or identity. This is less resistant to man-in-the-middle attacks.

For managed servers and untrusted networks:

- Enable **Verify MySQL server certificate**.
- Provide the path to a trusted CA PEM file when required.
- Check that the server's certificate and hostname configuration are correct.

The CA file path is resolved on the computer running the desktop app. The Android companion uses verified MySQL TLS by default. This MySQL TLS setting is separate from the HTTPS connection between the phone and the Windows companion.

### Connection troubleshooting

- Check the host, port, username, database name and account grants.
- Make sure the database server accepts network connections from the Windows computer.
- Check server firewall rules and MySQL bind-address configuration.
- For a certificate-verification error, verify the CA, certificate hostname and device clock. For local/self-signed servers, understand the security trade-off before changing the verification setting.
- The app cannot grant database privileges the connected account does not have.

## Using the SQL shell

SQL statements normally end with a semicolon. Multi-line statements are supported; the prompt changes to `->` while a statement is incomplete.

| Key or command | Action |
| --- | --- |
| `Enter` | Run a complete statement |
| `Shift+Enter` | Insert a new line in a statement |
| `Up` / `Down` | Browse command history in the current session |
| `Alt+P` / `Alt+N` | Previous / next history entry |
| `Tab` | Autocomplete SQL keywords, databases, tables and columns |
| `Ctrl+Shift+F` | Format the current editable SQL input without changing literal or comment contents |
| `Esc` | Clear the current input line |
| `Ctrl+N` | Open the connection dialog |
| `Ctrl+S` | Save the shell output/log |
| `F5` | Select and run a `.sql` script |
| `F6` | Open the last result in a grid |
| `Ctrl+L` | Clear the shell view |
| `Ctrl++` / `Ctrl+-` | Zoom shell text |
| `Ctrl+Break` | Request cancellation of the active MySQL query; server permissions apply |
| `help` | Show built-in help |
| `clear` / `cls` | Clear the shell |
| `exit` / `quit` | Close MySQL IDLE |
| `\\c` | Cancel the statement currently being typed |

### Query results and export

- The shell retains a preview of up to **1,000 rows** for a query result.
- The result grid loads up to **5,000 rows**.
- Full result sets are streamed in batches to a temporary CSV file; the preview limits do not mean only those rows were fetched.
- Temporary result data is stored locally during processing. The application attempts to remove temporary result files when sessions close or the application stops.
- Review the target database, active schema, and SQL before executing write or administrative statements.

### Scripts

Use **F5** to choose a `.sql` script. A script stops when a statement fails instead of continuing through the remaining statements. The MySQL `DELIMITER` client command is not supported, so scripts that depend on custom delimiters for stored procedures/triggers may need to be run using a database client that supports that command.

## Feature Governance

Open **Tools → Feature Governance** to set the current session's SQL policy and review recent policy decisions.

### Guarded mode

Guarded mode is the default. It can require explicit one-time approval before high-impact SQL runs, including destructive DDL, administrative/file-related operations, and `UPDATE` or `DELETE` statements without a top-level `WHERE` clause.

### Read-only mode

Read-only mode blocks statements classified by the policy engine as mutations or administrative operations. SQL is checked before it is queued and again at the execution boundary. The mobile service checks policy before executing SQL as well.

### Mobile step-up approval and audit events

High-impact mobile statements use a short-lived, random, single-use approval challenge bound to the exact SQL digest and paired session. A declined, expired, replayed or mismatched approval is rejected.

The in-memory audit log is bounded to 256 events. It records the time, decision, risk category, reason and a truncated SHA-256 statement fingerprint, not the full SQL text, literals, passwords or connection credentials.

### Enforce restrictions with environment variables

Set an environment variable before launching the desktop app:

- `MYSQLIDLE_READ_ONLY=1` — force read-only mode.
- `MYSQLIDLE_DISABLE_MOBILE=1` — disable the mobile companion.
- `MYSQLIDLE_SAVE_HISTORY=1` — explicitly opt in to persisting desktop SQL history.

Environment-enforced read-only and mobile-disable restrictions cannot be switched off in the UI. For example, to set read-only mode for a PowerShell session:

```powershell
$env:MYSQLIDLE_READ_ONLY = "1"
py mysql_idle.py
```

The policy engine uses conservative lexical SQL classification, not a complete MySQL parser. Treat it as defense in depth, not as a replacement for least-privilege database accounts, server permissions, backups, transactions, or careful review.

## Android companion setup

The Android app is a companion interface; **the MySQL connection is made by the Windows desktop service**. Keep the phone and desktop on the same trusted private network.

### On Windows

1. Launch and unlock MySQL IDLE.
2. Open **Tools → Android / Mobile Companion**.
3. Explicitly start the companion service and select the appropriate private IPv4 network interface if prompted.
4. Copy the HTTPS address, temporary pairing code and complete SHA-256 certificate fingerprint shown by the desktop.
5. If Windows Firewall prompts you, allow the app on the appropriate **private** network only.

### On Android

1. Install the signed `MySQLIDLE-Mobile-release.apk` from the [GitHub Releases page](https://github.com/ram1234598766-dotcom/MySQL-IDLE/releases).
2. Open MySQL IDLE Mobile.
3. Enter the HTTPS address shown on Windows (for example, `https://192.168.1.20:8765`).
4. Type the full SHA-256 certificate fingerprint shown on the desktop. Compare it carefully; do not accept a mismatch.
5. Tap **Verify and connect**.
6. On the pairing screen, enter the same MySQL IDLE master password and the temporary code from the Windows desktop.
7. After pairing succeeds, enter the MySQL server host, port, username, and password. The host is resolved from the desktop computer's perspective; for a database running on that same PC, `localhost` may be appropriate.

### Mobile connection and session behavior

- HTTPS to the desktop is mandatory. The Android app pins the desktop certificate by its SHA-256 fingerprint and blocks unexpected certificate errors.
- The desktop's companion certificate and temporary pairing code are short-lived. The certificate fingerprint changes when the desktop companion restarts; compare and enter the new fingerprint before reconnecting.
- Pairing uses both the desktop master password and temporary code. The code has rate limits, and sessions expire after 30 minutes of inactivity.
- The app keeps the mobile query history in page memory (up to 50 entries) and clears it on disconnect or session expiry. It does not write this history to persistent browser storage.
- Imported SQL files are read locally by Android and loaded into the editor; they are not uploaded to the desktop until you explicitly execute a statement through the paired session.
- SQL snippets are stored only when you explicitly save them, in the current browser/WebView's local storage (plain text, not encrypted or synced). Loading a snippet only fills the editor; it does not run SQL.
- Result filtering and copying operate on the bounded on-screen preview. The separate CSV export downloads the complete streamed result.
- If the desktop companion is stopped, the phone cannot use it until you start it again.

### Mobile network safety

The companion binds to a selected private IPv4 interface, rejects wildcard/public binds, checks Host/Origin headers, limits concurrent handlers and request sizes, and aborts result exports larger than 512 MiB. These limits are not a reason to expose the service to the public internet.

Do **not** use router port forwarding or expose this service on public Wi-Fi. For remote access, use a trusted VPN or private tunnel, and keep the desktop protected. Stop the companion when it is not needed.

## Security and privacy

Read [SECURITY.md](SECURITY.md) before deploying the app in a sensitive environment.

### Credentials and history

- MySQL account passwords are not written to settings.json or named connection profiles. They are kept only in the separate master-password-encrypted credential vault.
- The desktop master password is represented by a salted PBKDF2-HMAC-SHA256 verifier.
- Desktop SQL history is memory-only by default. Setting `MYSQLIDLE_SAVE_HISTORY=1` opts in to disk persistence.
- Mobile query history exists in page memory and is cleared on disconnect or session expiry.
- Connection preferences may contain non-secret information such as host, port, username, selected database, TLS preference and optional CA path.

### Network and database access

- Only start the mobile companion when you need it.
- Verify the full desktop certificate fingerprint over a trusted channel before pairing.
- Use trusted private networks and keep database server permissions minimal.
- Remember that a paired session can execute SQL under the permissions of the connected MySQL account. Pairing does not make a powerful database account less powerful.
- The desktop's certificate-optional TLS default does not authenticate the MySQL server. Use verified TLS with a trusted CA where server identity matters.
- The Android app does not embed your database password and does not run a database server.

### Android permission and installation status

The Android manifest requests `INTERNET`; cleartext HTTP is disabled. CI builds and verifies a signed APK and signed App Bundle, checks requested permissions, installs/launches the APK on an Android emulator, and runs the repository's security workflow.

Those checks are useful evidence about the package and source but **are not a guarantee of zero vulnerabilities or Google's Play Protect verdict**. Do not bypass a “harmful app” warning. Cancel installation and submit an appeal if you believe Google has misclassified the app; see [Google's official process](https://support.google.com/googleplay/android-developer/answer/2992033).

## Configuration and local files

On Windows, application data is stored under:

```text
%LOCALAPPDATA%\MySQL IDLE\
```

This directory contains app settings, the master-password verifier and diagnostic logs. The exact files present depend on what the application has created.

- `settings.json` — connection preferences, up to 20 connection profiles (without passwords), and explicitly saved SQL bookmarks. Bookmarks are plain text; do not store secrets. The MySQL password is removed before settings are written.
- `master_password.json` — the master-password verifier, not the master password in plaintext.
- `mysql_credentials.enc` — the authenticated AES-256-GCM MySQL credential vault. Its key is derived from the master password; its contents are not stored in plaintext.
- SQL Workspace tabs are held in memory until you explicitly save them as `.sql` files. They are not silently persisted in settings.
- Database backup and migration `.sql` files are saved only to the location you choose. They are plain text and are not encrypted or copied into application settings.
- `logs\` — diagnostic logs.
- Temporary query-result CSV files are stored for result processing and are normally cleaned up when the session/app closes.

Do not upload application logs or configuration files publicly without reviewing them first. The app is designed not to persist database passwords in these settings, but diagnostic files and hostnames can still reveal environment details.

## Build from source

### Build the Windows desktop app

On a Windows development machine, install Python 3.15 and make sure Tkinter is available. If you want the installer, install Inno Setup and make `ISCC.exe` accessible on `PATH`.

From the repository root in PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\build_windows.ps1
```

The build script creates an isolated `.venv` for release dependencies, installs the required Python packages there, generates the branded assets, runs automated tests, and builds both desktop packaging styles. This prevents unrelated packages in the developer's global Python environment from breaking the release build.

Outputs:

- `dist\mysql_idle\mysql_idle.exe` — folder-based application (keep the entire folder).
- `dist\MySQLIDLE_Portable.exe` — single-file portable build.
- `dist\installer\MySQLIDLE-Setup.exe` — installer, if Inno Setup is available to the script.

### Build the Android debug app

Install JDK 17 and Android SDK Platform 36/build tools. The exact logo is already stored in the Android project; no image generator or store artwork is required.

```powershell
Set-Location android-app
gradle --no-daemon assembleDebug bundleDebug
```

Expected debug output:

- `app\build\outputs\apk\debug\app-debug.apk`
- `app\build\outputs\bundle\debug\app-debug.aab`

Debug packages are for development/testing and are not the signed public release artifacts. For a release build, configure the Android signing secrets in GitHub Actions and use the project workflow. Read [SIGNING.md](SIGNING.md) carefully before creating, replacing or migrating signing keys. Losing or rotating the signing identity can prevent installed users from updating in place.

### Android release signing

The workflow produces a release-signed APK and an additional App Bundle only when the required signing secrets are configured and validated. Use the APK for direct installation/testing. Do not commit keystores, private keys, passwords, PFX files or other signing secrets to Git. See [SIGNING.md](SIGNING.md) for exact setup, recovery, signing continuity and Windows code-signing instructions.

## Tests and continuous integration

Run the Python unit and integration tests from the repository root:

```powershell
py -3.15 -m unittest -v `
  test_mysql_idle.py `
  test_mobile_companion.py `
  test_feature_governor.py `
  test_password_auth.py `
  test_packaging_branding.py
```

The GitHub Actions workflows run checks for the source and packaged application, including:

- Python dependency vulnerability auditing with `pip-audit`.
- Bandit static analysis for selected Python modules.
- SQL parsing, settings privacy, password authentication, and Feature Governance tests.
- Mobile HTTPS integration tests for pairing, TLS behavior, request validation and resource limits.
- Windows build and regression tests, including installer launch, desktop shortcut checks, and uninstall cleanup.
- Android package signature verification, permission auditing, and emulator install/launch checks when the appropriate release signing configuration is available.

See the [Build workflow](https://github.com/ram1234598766-dotcom/MySQL-IDLE/actions/workflows/build-exe-apk.yml) and [Security workflow](https://github.com/ram1234598766-dotcom/MySQL-IDLE/actions/workflows/security.yml) for current results.

## Troubleshooting

### Cannot connect to the database

- Verify the hostname and port from the Windows computer.
- Confirm the MySQL/MariaDB service is running and accepts TCP connections.
- Check network/firewall rules, the server bind address, username, default database and account grants.
- Try a known-good client to establish whether the issue is app-specific or server/network configuration.

### TLS or certificate error

- The desktop direct-connection default is certificate-optional TLS, but a server might still reject the connection or require particular TLS settings.
- If certificate verification is enabled, check the trusted CA PEM file, certificate validity, hostname, and device clock.
- Do not disable certificate checks merely to hide a warning on a network where server identity matters.
- For the Android-to-desktop connection, re-copy the HTTPS address and compare the complete SHA-256 fingerprint after restarting the companion.

### Android cannot reach the Windows companion

- Keep both devices on the same trusted private Wi-Fi/network.
- Enter the exact HTTPS URL displayed by the desktop; do not substitute the phone's `localhost`.
- Make sure the companion is still running and Windows Firewall permits private-network traffic.
- Enter the full current certificate fingerprint and temporary pairing code. A restart changes the certificate fingerprint.
- If the Android app blocks a certificate error, do not ignore it; check the URL, fingerprint and device clock.

### Android reports “This app is harmful”

Cancel installation and do not override the warning. The presence of a valid signature, passing build checks, or a new version cannot guarantee Google's classification. Confirm that the APK came from the official [MySQL-IDLE release page](https://github.com/ram1234598766-dotcom/MySQL-IDLE/releases), retain the warning details, and request review using [Google's app-verification appeal process](https://support.google.com/googleplay/android-developer/answer/2992033). Do not disable Play Protect or use repackaging tricks to evade it.

### Script or query behavior is unexpected

- Review the SQL and target database carefully, especially destructive statements.
- Check whether Feature Governance is in guarded or read-only mode.
- Confirm that the database account has the necessary permissions.
- The client-side lexical policy is not a full SQL parser; the database server remains the authority for execution and permissions.
- Custom `DELIMITER` commands are unsupported.

### Need diagnostic information?

Use **Help → Check Environment** to inspect runtime and diagnostic paths. Review log/config contents for sensitive environment information before sharing them in an issue.

## Project structure

```text
MySQL-IDLE/
├── mysql_idle.py                 # Desktop SQL shell and GUI
├── mobile_companion.py           # HTTPS service hosted by the desktop
├── database_backup.py             # Bounded, atomic logical SQL backup exporter
├── database_tools.py              # Read-only schema comparison and additive migration generator
├── feature_governor.py           # SQL risk policy and audit events
├── password_auth.py              # Master-password verifier/authentication
├── requirements.txt              # Python runtime dependencies
├── assets/                       # Shared logo and generated Windows assets
├── android-app/                  # Native Android wrapper and mobile UI
├── tools/                        # Windows asset generation, exact logo sync, and build helpers
├── test_mysql_idle.py            # Desktop parsing, configuration and result tests
├── test_mobile_companion.py      # Mobile HTTPS integration tests
├── test_feature_governor.py      # Policy engine tests
├── test_password_auth.py         # Password authentication tests
├── test_packaging_branding.py    # Packaging/branding tests
├── test_database_backup.py       # Logical backup escaping/limits/atomicity tests
├── test_database_tools.py        # Schema comparison and additive migration tests
├── build_windows.ps1             # Windows packaging script
├── mysql_idle.spec               # PyInstaller folder build
├── mysql_idle_portable.spec      # PyInstaller one-file build
├── MySQLIDLE.iss                 # Inno Setup installer definition
├── SECURITY.md                   # Security notes and disclosure guidance
├── SIGNING.md                    # Android and Windows signing instructions
└── .github/workflows/            # Build and security CI workflows
```

## Known limitations

- The desktop result grid is a read-only preview capped at 5,000 rows. Its client-side filter and sort controls search complete cell text only within that bounded preview, even when a match occurs after the displayed 80-character cell excerpt. Sorting and filtering do not send additional SQL or change database records. Double-clicking a cell or using **View Full Cell** reads that one original row back from the spool, so long values can be inspected and copied without keeping the entire untruncated preview in memory. **Ctrl+C** copies selected rows from visible columns, while selected/all filtered preview rows can be exported to CSV with full, untruncated values in original query order. Full-result CSV, JSON, and Excel exports remain available.
- JSON and Excel exports preserve the CSV spool's text representation and do not reconstruct MySQL column types. The spool represents SQL NULL as an empty string, so those exports and result comparisons cannot distinguish NULL from an empty string. Excel export is subject to the .xlsx limits of 1,048,576 rows, 16,384 columns, and 32,767 UTF-16 code units per cell; values are written as literal text, not formulas.
- Result comparison snapshots are temporary and last only for the current application session. Comparison operates on the complete spooled results using their text representation, not database-native values. The comparison window displays up to 1,000 detail groups; its CSV export contains every difference group without loading them all into memory.
- A stable key must uniquely identify rows for one-to-one changes to be labelled Changed. Non-unique keys are compared conservatively as exact-row additions and removals. Without selected keys, comparison is an order-independent multiset comparison. Result sets with duplicate column labels must be given unique SQL aliases before comparison.
- Query-plan diagnostics require server support for EXPLAIN FORMAT=JSON. Some older or differently configured MySQL/MariaDB servers may reject this syntax; the regular SQL shell remains available for manual EXPLAIN.
- Estimated row counts and optimizer access paths are estimates, not measured execution timings or guaranteed performance outcomes. Review plans against representative data before changing indexes.
- The logical backup is a plain-text export, not an encrypted or point-in-time database snapshot. For the most consistent export, run it while writes to the database are paused. It includes base-table definitions/data and views, but not triggers, stored routines, scheduled events, users, or grants.
- Backup export is limited to 5,000 database objects and 2 GiB per file. An over-limit or failed export is discarded without replacing an existing destination file.
- MySQL IDLE 3.5 does not include an in-app restore wizard. Use a trusted MySQL/MariaDB administration tool to restore a backup into an empty database; protect the SQL file as sensitive data.
- Schema comparison covers base tables, column definitions, indexes, and foreign keys on the connected MySQL server. It does not yet compare views, triggers, routines, or events. Index and foreign-key differences are reported for manual review; migration generation remains intentionally additive-only and does not create or remove indexes or constraints.
- SQL is executed using the connected database account's server-side privileges.
- The desktop TLS compatibility default does not verify server identity unless certificate verification is enabled.
- The Feature Governance classifier is conservative and lexical, not a complete SQL parser.
- The MySQL DELIMITER command is not supported for custom-delimiter scripts.
- The mobile companion should be used only on trusted private networks; it is not designed to be publicly exposed.
- Direct APK distribution may trigger Android/Google Play Protect warnings. Only Google can clear a Google-side classification.
- Windows SmartScreen reputation and code-signing status depend on the published binary and signing configuration.

## Contributing and security reports

Contributions are welcome through GitHub issues and pull requests:

1. Reproduce the issue on the current source or published build.
2. Describe the expected and actual behavior, operating system, relevant versions, and sanitized logs.
3. Run the relevant unit/integration tests before submitting a pull request.
4. Avoid posting passwords, keystores, tokens, private database details, or unsanitized logs.

For suspected vulnerabilities, follow [SECURITY.md](SECURITY.md) and contact the repository owner privately rather than publishing exploit details in a public issue.

## License

MySQL IDLE is distributed under the [MIT License](LICENSE). The license permits use, modification, distribution and private/commercial use, subject to the license's notice and warranty terms.

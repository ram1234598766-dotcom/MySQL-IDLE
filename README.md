# MySQL IDLE 3.0

**A desktop SQL workspace for MySQL and MariaDB, with an optional authenticated Android companion.**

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

### Desktop SQL workspace

- Connect to MySQL or MariaDB with a host, port, username, and database.
- Enter multi-line SQL in a prompt-driven shell with syntax highlighting and completion for SQL keywords, databases, tables, and columns.
- Run individual statements, multi-statement input, or a `.sql` script.
- Inspect results in the shell or in a sortable result grid, and export full result sets to CSV.
- Stream query results in batches to temporary CSV files so large result sets do not all need to stay in memory.
- Keep the interface responsive while a query runs on a background worker thread.
- Cancel the active query with `Ctrl+Break` when the connected MySQL account has permission to do so.
- Save the shell output to a log file when needed.
- Use guarded SQL execution and read-only policy options through **Tools → Feature Governance**.

### Optional Android companion

- Use a responsive SQL interface in the Android app, linked to the desktop-hosted companion.
- Pair with the Windows master password and a temporary code shown on the desktop.
- Verify the desktop HTTPS certificate by comparing its complete SHA-256 fingerprint before connecting.
- Keep credentials and mobile query history session-only rather than saving them in persistent browser storage.
- Use query history and quick templates for common read-only checks, such as server version, current database, database/table lists, and server time.

### Security-minded defaults

- MySQL passwords entered in the connection form are not saved in the app's connection preferences.
- The master password is stored as a salted password verifier, not plaintext.
- The mobile companion is started explicitly and binds to a selected private IPv4 interface.
- The Android manifest requests only the `INTERNET` permission.
- The Android app disables cleartext HTTP and restricts connections to the verified desktop endpoint.
- SQL risk checks, resource limits, integration tests, package signature verification, and static security checks are part of the project workflow.

These controls reduce risk but do not replace least-privilege database accounts, sound backups, trusted networks, or review of SQL before execution.

## Latest downloads

Open the [GitHub Releases page](https://github.com/ram1234598766-dotcom/MySQL-IDLE/releases) and select the newest successful **MySQL IDLE 3.0 Build N** release. Release numbers increase as CI runs; don't rely on an older hard-coded build number. Each release includes a `SHA256SUMS` manifest.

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
4. On first launch, create a master password and re-enter the same password in the confirmation field immediately below it. Then fill in the MySQL/MariaDB connection fields and select **Connect**.
5. On later launches, only the compact **Connect to MySQL** dialog appears initially. Enter the master password there and select **Connect**; the large SQL workspace stays hidden until the database server accepts the connection. If the connection fails, the compact dialog reopens with the connection details so you can correct them without exposing the workspace. There is no separate unlock window.

### Alternative packages:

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

MySQL IDLE opens the **Connect to MySQL** window first. The master-password controls are inside this same window, so there is no separate startup sign-in dialog.

- **First launch:** create a master password of at least 10 characters, then enter the same password again in the confirmation field directly below it.
- **Later launches:** the compact **Connect to MySQL** dialog is the only window shown at startup. Enter the saved master password; the main SQL workspace remains hidden until the database connection succeeds.
- **Connection failure:** the compact dialog returns with the connection fields prefilled so you can fix the host, account password, port, or optional TLS settings and retry.
- The master password is used to unlock MySQL IDLE and to authenticate Android pairing. Only a salted PBKDF2-HMAC-SHA256 verifier is stored, not the password itself.
- The **MySQL account password** field is separate: it must contain the password configured for the MySQL/MariaDB user. The master password is not sent to MySQL as a database credential.

Keep both passwords safe. There is no plaintext master password to recover from the application's settings files.

## Connect to MySQL or MariaDB

1. Start MySQL IDLE. The **Connect to MySQL** window opens automatically.
2. Enter the **MySQL IDLE master password** at the top of that window. On first launch, create and confirm it there; on later launches, enter the existing master password.
3. Enter the MySQL server host, port (usually `3306`), username, the **MySQL account password**, and optional default database.
4. Select **Connect**. The app checks the master password locally, then uses the MySQL account credentials to connect to the database. No separate unlock window is shown.
5. To connect to a different database later, use **File → Connect** or press `Ctrl+N`.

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

## Feature Governance

MySQL IDLE's Feature Governance system helps prevent accidental execution of risky SQL. It works by:

- Classifying SQL statements by risk level (mutation, administrative, read-only).
- Requiring one-time approval for high-impact statements.
- Enforcing read-only policy modes when selected.
- Providing a fingerprint and fingerprint-based approval system.

The governor is local and dependency-free. It lives in `feature_governor.py` and integrates with the database worker in `mysql_idle.py`. When a statement is flagged, the governor provides a clear reason and risk assessment, and the user can approve or deny the statement before execution.

### Governed statement categories

- **Read-only:** `SELECT`, `SHOW`, `DESCRIBE`, `EXPLAIN` — no approval needed in read-only mode.
- **Mutation:** `INSERT`, `UPDATE`, `DELETE`, `REPLACE`, `REPLACE INTO` — always require approval unless policy permits.
- **Administrative:** `CREATE`, `ALTER`, `DROP`, `TRUNCATE`, `RENAME`, `GRANT`, `REVOKE` — require explicit approval.

## Android companion setup

- Start the companion from **Tools → Android / Mobile Companion** in the MySQL IDLE desktop.
- A pairing code will appear on the desktop; enter it in the Android app along with your master password.
- The Android app validates the SHA-256 certificate fingerprint against the one displayed on the desktop before proceeding.
- Keep both devices on the same trusted private Wi-Fi network. Do not expose the companion service to public networks.

## Security and privacy

### Credentials and SQL history

- The desktop and mobile apps do not persist the MySQL password entered in the connection dialog. Connection preferences contain host, port, user, database, TLS choice and optional CA path only.
- Desktop SQL history is memory-only by default. To explicitly opt into disk persistence, set `MYSQLIDLE_SAVE_HISTORY=1` in the environment before launching MySQL IDLE. Upgrading from a version that stored SQL history scrubs the saved history on the next launch when the option is disabled.
- Mobile query history is held in page memory only and is cleared on disconnect or session expiry.
- Prefer a dedicated MySQL account with only the permissions needed for the work. The application intentionally executes arbitrary SQL for authenticated sessions; pairing does not reduce database privileges.

### Mobile companion network security

- The mobile companion is disabled unless the user explicitly starts it. It binds to one selected private IPv4 interface and refuses wildcard/public addresses.
- The service uses HTTPS with a short-lived self-signed TLS certificate. Before connecting, the user must compare the complete SHA-256 certificate fingerprint displayed on the desktop with the fingerprint entered on the Android app. Android only proceeds through the self-signed trust error when the presented certificate fingerprint matches exactly; hostname and certificate-date errors remain blocking errors. The fingerprint changes when the desktop companion restarts, so it must be verified again for the new session.
- The Android app rejects non-private hosts and outbound navigation to origins other than the verified desktop endpoint. Cleartext HTTP is disabled by the Android manifest.
- The companion has temporary pairing codes, constant-time code comparison, rate-limited pairing attempts, ephemeral bearer tokens, session limits, a 30-minute idle expiry, Host/Origin checks, JSON-only POST requests, a 512 KiB request-body limit, a bounded request-worker pool and a 512 MiB result export limit.
- Stop the companion when it is not needed. Do not expose it with router port forwarding or on public Wi-Fi; use a trusted VPN/private tunnel for remote access. TLS certificate pinning secures the desktop-to-phone HTTP service connection, but it does not make an untrusted network or compromised desktop safe.

### MySQL transport security

- Windows direct MySQL connections use certificate-optional TLS by default for localhost/self-signed compatibility; TLS is attempted when supported but the server certificate and hostname are not verified. Users can enable verification and provide the MySQL CA certificate path. The paired Android companion continues to require verified MySQL TLS by default. Its HTTPS session to the desktop separately checks a user-supplied SHA-256 fingerprint.
- Certificate-optional TLS does not authenticate the server identity and is more vulnerable to network interception. For production or networks you do not fully trust, enable certificate/hostname verification and provide a trusted CA; keep the compatibility default limited to localhost or trusted networks.
- The mobile CA path is resolved on the desktop computer, since the desktop process makes the actual MySQL connection.

### Files, packaging and releases

- Query results are streamed to temporary CSV files instead of being retained entirely in memory; the mobile service stops exports above its configured size limit. The application attempts to remove temporary result files when sessions close or the application stops.
- CI tests cover SQL parsing, configuration privacy, result streaming, TLS connection-option wiring, mobile HTTPS headers, certificate fingerprints, Host/Origin validation, oversized request bodies and result-export limits.
- Android release APKs are signed and verified with `apksigner`. The recovery signing identity has an encrypted keystore backup artifact in GitHub Actions; download and securely retain that artifact and its password before its 90-day retention window expires. A new signing identity cannot update an app signed with a different certificate.
- Windows executables and installers are not code-signed unless a trusted Windows code-signing certificate is configured. Unsigned binaries can trigger Windows SmartScreen warnings. A successful build or valid Android APK signature is not a guarantee that all software vulnerabilities have been eliminated.

Report a suspected vulnerability privately to the repository owner rather than publishing exploit details in a public issue.

## Configuration and local files

### Settings directory

Per-user data is stored under the platform-appropriate application data directory:

- **Windows:** `%LOCALAPPDATA%\MySQL IDLE\`
- **macOS/Linux:** `~/.config/mysql-idle/`

The following files are created/used:

- `settings.json` — connection preferences, master-password verifier, optional SQL history.
- `master_password.json` — salted PBKDF2-HMAC-SHA256 password verifier (first-run creation).
- `logs/application.log` — rotating logs (1 MB, 3 backups).
- `.mysql_idle.json` — legacy home-directory config; migrated on first launch of v3.0.

### Environment variables

- `MYSQLIDLE_SAVE_HISTORY` — set to `1` or `true` to persist SQL command history to disk. Default: not persisted.
- `MYSQLIDLE_TLS_VERIFY` — set to `1` or `true` to enable MySQL server certificate verification by default. Default: `0` (off).

## Build from source

### Windows executable (EXE)

```powershell
py -3.15 -m pip install --upgrade pip pyinstaller
py -3.15 -m pip install -r requirements.txt
pyinstaller --clean mysql_idle.spec
-> dist/mysql_idle/mysql_idle.exe
```

### Windows portable executable

```powershell
pyinstaller --clean mysql_idle_portable.spec
-> dist/mysql_idle_portable/mysql_idle_portable.exe
```

### Android APK

Build from Android Studio or the CI workflow. A signing keystore and its secrets are required for release builds.

## Tests and continuous integration

This project uses GitHub Actions for CI. The workflows are defined in `.github/workflows/`:

- **build-exe-apk.yml** — builds Windows executables and Android APK/AAB; runs packaging and branding tests.
- **security.yml** — runs security-focused unit tests.

Unit tests are in the `test_*.py` files. They cover SQL parsing, configuration privacy, result streaming, TLS connection-option wiring, mobile HTTPS headers, certificate fingerprints, Host/Origin validation, oversized request bodies and result-export limits.

Run the test suite from PowerShell:

```powershell
python -m pytest test_*.py -v
```

Or with unittest:

```powershell
python -m unittest discover -p "test_*.py"
```

## Troubleshooting

- **App won't start / Tkinter error:** Ensure Tkinter is installed with your Python distribution.
- **Connection fails:** Verify host, port, username, password, and that the MySQL server accepts network connections.
- **Certificate verification error:** Check the CA certificate, hostname configuration, and device clock. For local/self-signed servers, understand the security trade-off before enabling verification.
- **Android companion won't pair:** Verify the master password matches, the SHA-256 certificate fingerprints compare exactly, and both devices are on the same trusted private network.
- **Results appear truncated:** The shell shows at most 1000 rows; full results are spooled to a temporary CSV file. Use **Result → Export complete CSV** to get everything.

## Project structure

```
MySQL-IDLE/
├── mysql_idle.py          # Desktop SQL shell and GUI
├── mobile_companion.py    # HTTPS mobile companion service
├── feature_governor.py    # SQL risk policy and audit events
├── password_auth.py       # Master-password verifier/authentication
├── requirements.txt       # Python dependencies
├── README.md              # This file
├── SECURITY.md          # Security and privacy notes
├── SIGNING.md           # Code-signing configuration
├── PRIVACY_POLICY.md    # Privacy policy
├── android-app/          # Android client source
├── assets/               # Application artwork and logos
├── tools/                # Brand-asset generation and restoration utilities
├── build_windows.ps1     # Windows build automation script
├── mysql_idle.spec       # PyInstaller spec for directory-based packaging
├── mysql_idle_portable.spec  # PyInstaller spec for single-file packaging
└── MySQLIDLE.iss         # Inno Setup script for Windows installer
```

## Known limitations

- The `DELIMITER` command (stored-procedure scripts) is not supported.
- SQL history is not persisted unless `MYSQLIDLE_SAVE_HISTORY=1` is set.
- The application does not validate SQL against server-specific syntax or reserved words.
- Mobile companion is limited to private IPv4 interfaces and same-network access.
- Certificate-optional TLS default does not authenticate server identity.

## Contributing and security reports

- Bug reports and feature requests are welcome on the [GitHub Issues](https://github.com/ram1234598766-dotcom/MySQL-IDLE/issues) page.
- Report suspected security vulnerabilities privately to the repository owner.
- Pull requests are reviewed following the project's coding standards and test coverage requirements.
- Observe the [code of conduct](https://github.com/ram1234598766-dotcom/MySQL-IDLE/blob/main/CODE_OF_CONDUCT.md) if one exists, or standard professional collaboration guidelines.

## License

MIT License. See the [LICENSE](LICENSE) file for details.
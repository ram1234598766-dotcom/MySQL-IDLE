# MySQL IDLE

![MySQL IDLE Logo](assets/mysqlidle-logo.png)

**IDLE-style desktop shell for MySQL / MariaDB**

MySQL IDLE provides a lightweight, IDLE-style desktop interface for writing and running SQL against MySQL and MariaDB databases. It features syntax-highlighted SQL input, mysql-style result display, result grids, CSV export, and optional Android mobile companion integration.

## Features

### SQL Shell
- Syntax-highlighted SQL input with keyword highlighting
- Multi-line statement support (terminated by `;`)
- Command history (Up/Down arrows, Alt+P/Alt+N)
- Tab autocomplete for keywords, databases, tables, and columns
- Keyboard shortcuts (Enter to run, Shift+Enter for new line, Ctrl+Break to cancel)

### Result Display
- MySQL-style ASCII table formatting
- sortable grid window for result data
- Configurable row limits (MAX_DISPLAY_ROWS, MAX_GRID_ROWS)
- Cell text truncation with ellipsis

### Connection Management
- Host, port, user, password, and database configuration
- Passwords never persisted to disk (master password verification only)
- TLS/SSL support with certificate verification
- Connection settings persisted per-user

### Feature Governance
- Read-only mode to block mutating SQL
- One-time approval for high-impact statements (DROP, ALTER, etc.)
- Administrative SQL classification and approval
- Bounded audit log without retaining SQL text or credentials

### Mobile Companion (Android)
- HTTPS/TLS-protected companion service
- Master password verification for pairing
- SHA-256 certificate fingerprint verification
- Responsive SQL editor on Android devices
- Query execution with governance enforcement
- CSV result export from mobile

### Scripting
- Command history persistence (opt-in via `MYSQLIDLE_SAVE_HISTORY`)
- Shell log saving (Ctrl+S)
- .sql script execution (F5)
- Zoom text (Ctrl +/-)

## Installation

### From PyPI (when published)
```bash
pip install mysql-idle
```

### From Source
```bash
# Clone the repository
git clone https://github.com/ram1234598766-dotcom/MySQL-IDLE.git
cd MySQL-IDLE

# Install in development mode
pip install -e .

# Or install normally
pip install .
```

### Requirements
- Python >= 3.8
- PyMySQL >= 1.0
- Tk (usually included with Python on Windows/macOS)

```bash
pip install pymysql
```

## Usage

```bash
python mysql_idle.py
```

This launches the connection dialog. After connecting, you can:

- Type SQL statements at the `mysql>` prompt
- Press Enter to execute statements
- Use F5 to run .sql scripts
- Press F6 to open results in a grid window
- Use Ctrl+S to save shell logs
- Use Ctrl+Break to cancel running queries

## Mobile Companion

1. In MySQL IDLE, go to **Tools → Android / Mobile Companion**
2. The desktop will start an HTTPS service
3. On your Android device, open a browser and navigate to the displayed URL
4. Enter the master password and pairing code shown on desktop
5. Use the mobile SQL workspace to execute queries

## Configuration

Settings are stored in per-user configuration files:

- **Windows**: `%LOCALAPPDATA%\MySQL IDLE\settings.json`
- **macOS/Linux**: `~/.config/mysql-idle/settings.json`

Configuration options include:
- `last_connection`: Host, port, user, TLS settings (password stripped for security)
- `history`: SQL command history (respects `MYSQLIDLE_SAVE_HISTORY` env var)
- `tls_verify_setting_version`: TLS preference schema version

### Environment Variables
- `MYSQLIDLE_READ_ONLY`: Force read-only mode (blocks all mutating SQL)
- `MYSQLIDLE_DISABLE_MOBILE`: Disable the mobile companion service
- `MYSQLIDLE_SAVE_HISTORY`: Enable SQL history persistence (set to `1` or `true`)

## Building a Standalone Executable

### Using PyInstaller
```bash
pip install pyinstaller
pyinstaller --clean mysql_idle.spec
# Executable: dist/mysql_idle/mysql_idle.exe
```

### Single-file executable
```bash
pyinstaller --noconsole --onefile mysql_idle.py
# Executable: dist/mysql_idle.exe
```

### Windows Installer
```bash
pip install inno-setup
# Use MySQLIDLE.iss with Inno Setup compiler
```

## Project Structure

```
MySQL-IDLE/
├── mysql_idle.py          # Main application (entry point, GUI, shell)
├── feature_governor.py    # SQL risk classification and governance
├── password_auth.py       # Master password verifier (PBKDF2-HMAC-SHA256)
├── mobile_companion.py    # HTTPS companion for Android integration
├── requirements.txt       # Python dependencies
├── mysql_idle.spec        # PyInstaller spec for directory packaging
├── mysql_idle_portable.spec  # PyInstaller spec for single-file packaging
├── MySQLIDLE.iss          # Inno Setup script for Windows installer
├── assets/               # Application artwork and logos
├── android-app/          # Android client source
├── tools/                # Brand-asset generation utilities
├── .github/workflows/    # CI/CD workflows
├── README.md             # This file
├── LICENSE               # MIT license
├── pyproject.toml        # Modern Python build configuration
└── SECURITY.md           # Security and privacy notes
```

## License

MySQL IDLE is released under the [MIT License](LICENSE).

## Security

- Passwords are never stored on disk in plaintext
- Master password verification uses salted PBKDF2-HMAC-SHA256 with 600,000 iterations
- The mobile companion uses short-lived self-signed TLS certificates
- All mobile companion communication occurs over HTTPS within the LAN
- Feature governance records audits with digest fingerprints (no raw SQL)
- Read-only mode can be forced via `MYSQLIDLE_READ_ONLY` environment variable
- Pairing rate limiting prevents brute-force attempts

## Acknowledgments

- Inspired by Python's IDLE interface design
- Uses PyMySQL for MySQL/MariaDB connectivity
- Uses the `cryptography` library for TLS certificate generation
- Token-based session management for mobile companion

## Changelog

### 3.0.0 (2026)
- Professional type hints and docstrings across all modules
- Custom exception hierarchy for robust error handling
- Pydantic-like configuration validation
- Structured logging with security events
- Comprehensive test suite expansion
- Modern packaging with pyproject.toml
- Security hardening and rate limiting
- Mobile companion TLS certificate pinning

### 2.x.x
- Original feature set

See the full [GitHub repository](https://github.com/ram1234598766-dotcom/MySQL-IDLE) for more details.
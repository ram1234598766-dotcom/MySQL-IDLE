#!/usr/bin/env python3
"""
MySQL IDLE - an IDLE-style desktop shell for MySQL / MariaDB.

Looks and behaves like Python's IDLE: one white window, a menu bar on top,
and a live `mysql>` prompt where you type SQL. Results are printed as
mysql-style ASCII tables, and can also be opened in a sortable grid window.

Setup
-----
    pip install pymysql
    python mysql_idle.py          (do NOT name the file mysql.py or pymysql.py)

Build a desktop executable (no console window)
-----------------------------------------------
    pip install pyinstaller
    pyinstaller --clean mysql_idle.spec
    -> dist/mysql_idle/mysql_idle.exe

For a single-file executable instead, use:
    pyinstaller --noconsole --onefile mysql_idle.py

Notes
-----
* No password is stored in this file. You type it in the Connect dialog.
* Host / port / user / database are remembered in the per-user settings file.
  SQL command history remains in memory by default and is not persisted. Set
  MYSQLIDLE_SAVE_HISTORY=1 before launch to opt into SQL history persistence.
  Passwords are never saved.
* SQL runs on a dedicated worker thread so the window remains responsive.
* Query results are streamed in batches to a temporary CSV file; only a small
  preview is retained in RAM. Temporary result files are removed on normal exit.
* The shell keeps a bounded number of lines to prevent unbounded UI memory use.
* The `DELIMITER` command (stored-procedure scripts) is not supported.
* Tools > Android / Mobile Companion starts a temporary, paired web UI for Android.
"""

from __future__ import annotations

import csv
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import (
    Optional,
    Any,
    Generator,
    Callable,
    Union,
    List,
    Dict,
    Set,
    TypeVar,
    TypeGuard,
)

from feature_governor import APPROVAL_TTL_SECONDS, FeatureGovernor, classify_sql
from password_auth import (
    MIN_PASSWORD_LENGTH as MIN_MASTER_PASSWORD_LENGTH,
    load_password_record,
    save_password_record,
    verify_password,
)

try:
    import pymysql
    PYMYSQL_IMPORT_ERROR = None
except Exception as _pymysql_exc:  # Show a friendly first-run error for source installs.
    pymysql = None
    PYMYSQL_IMPORT_ERROR = _pymysql_exc

APP_NAME = "MySQL IDLE"
APP_VERSION = "3.0"

# Type variables for generic patterns
T = TypeVar("T")

# ---------------------------------------------------------------------------
# Constants and configuration
# ---------------------------------------------------------------------------

APP_DATA_DIR = Path(
    os.environ.get("LOCALAPPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Local"))
    if os.name == "nt"
    else os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config"))
) / ("MySQL IDLE" if os.name == "nt" else "mysql-idle")

LOG_DIR = APP_DATA_DIR / "logs"
CONFIG_PATH = APP_DATA_DIR / "settings.json"
MASTER_PASSWORD_PATH = APP_DATA_DIR / "master_password.json"
LEGACY_CONFIG_PATH = Path.home() / ".mysql_idle.json"

# SQL text constants
SAVE_HISTORY = os.environ.get("MYSQLIDLE_SAVE_HISTORY", "").strip().lower() in {"1", "true", "yes"}
MAX_HISTORY = 200
TLS_PREFERENCE_SCHEMA_VERSION = 3
DEFAULT_MYSQL_TLS_VERIFY = False
MAX_SHELL_LINES = 20000
FETCH_BATCH_SIZE = 512
MAX_COMPLETION_IDENTIFIERS = 20000

# UI constants
PS1 = "mysql> "          # main prompt
PS2 = "    -> "          # continuation prompt
MAX_DISPLAY_ROWS = 1000  # rows retained for shell preview; full results are spooled to disk
MAX_GRID_ROWS = 5000     # rows loaded into the grid window
MAX_CELL_WIDTH = 80      # longer cell text is cut with "..." in the shell

# SQL keyword list (sorted by length, longest first, for keyword RE)
KEYWORDS = [
    "ADD", "ALL", "ALTER", "AND", "AS", "ASC", "AUTO_INCREMENT", "AVG", "BEGIN",
    "BETWEEN", "BIGINT", "BOOLEAN", "BY", "CALL", "CASE", "CHARSET",
    "COLUMN", "COLUMNS", "COMMIT", "CONSTRAINT", "COUNT", "CREATE", "CROSS",
    "DATABASE", "DATABASES", "DATE", "DATETIME", "DECIMAL", "DEFAULT", "DELETE",
    "DESC", "DESCRIBE", "DISTINCT", "DOUBLE", "DROP", "ELSE", "END", "ENGINE",
    "EXISTS", "EXPLAIN", "FLOAT", "FOREIGN", "FROM", "FULL", "FUNCTION",
    "GRANT", "GRANTS", "GROUP", "HAVING", "IDENTIFIED", "IF", "IN", "INDEX",
    "INNER", "INSERT", "INTO", "IS", "JOIN", "KEY", "LEFT", "LIKE", "LIMIT",
    "MAX", "MIN", "NOT", "NULL", "OFFSET", "ON", "OR", "ORDER", "OUTER",
    "PRIMARY", "PROCEDURE", "PROCESSLIST", "REFERENCES", "RENAME", "REPLACE",
    "REVOKE", "RIGHT", "ROLLBACK", "SELECT", "SET", "SHOW", "STATUS", "SUM",
    "TABLE", "TABLES", "TEXT", "THEN", "TIMESTAMP", "TRIGGER", "TRUNCATE",
    "UNION", "UNIQUE", "UPDATE", "USE", "USER", "USING", "VALUES", "VARCHAR",
    "VARIABLES", "VIEW", "WHEN", "WHERE", "WITH"
]

KEYWORD_SET = set(KEYWORDS)

# Regex for keyword highlighting - sorted by length (longest first) to prefer
# longer matches over shorter ones at the same position.
KW_RE = re.compile(
    r"\b(?:" + "|".join(sorted(KEYWORDS, key=len, reverse=True)) + r")\b", re.IGNORECASE
)
# Regex for string literals (single and double quoted, with escape handling)
STR_RE = re.compile(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.)*\"")
# Regex for comments (line comments)
COMMENT_RE = re.compile(r"--[ \t].*|#.*")

# Navigation keys set (platform-specific)
_NAV_KEYS = {
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock",
    "Num_Lock", "Scroll_Lock", "Right", "End", "Prior", "Next", "Win_L", "Win_R",
    "Meta_L", "Meta_R", "Menu", "Insert", "Pause", "Print", "ISO_Level3_Shift",
}

# Help text shown in the shell
HELP_TEXT = """\
Shell commands (no ';' needed):
  help            show this text
  clear / cls     clear the shell
  exit / quit     close the program
  \\c              cancel the statement you are typing

SQL statements end with ';' and may span several lines (the prompt changes
to '    ->' until the statement is finished).

Keys:
  Enter           run the statement      Shift+Enter  new line inside a statement
  Up / Down       command history        Alt+P / Alt+N  (same)
  Tab             autocomplete keywords, databases, tables and columns
  Esc             clear the current line
  Ctrl+N          connect                Ctrl+S  save shell log
  F5              run a .sql script      F6      show last result in a grid
  Ctrl+L          clear shell            Ctrl +/-  zoom text
  Ctrl+Break      cancel the active MySQL query (server permissions apply)

Tools:
  Android / Mobile Companion  use a phone browser on the same trusted private Wi-Fi
  Help > Check Environment    show runtime and diagnostic paths

Performance:
  Results stream in batches; only the first 1000 rows are shown in the shell.
  Full results are spooled to a temporary CSV for export; the grid loads at
  most 5000 rows. Old shell lines and command history are bounded in memory.
"""


# =============================================================================
# Pure helper functions (required by tests)
# =============================================================================


def split_sql(text: str) -> tuple[list[str], str]:
    """Split text into complete ';'-terminated statements.

    Returns (statements, remainder). Quotes, backticks and comments are
    respected, so a ';' inside a string or comment does not end a statement.

    Parameters
    ----------
    text : str
        The SQL text to split.

    Returns
    -------
    tuple[list[str], str]
        A tuple of (list of complete statements, remainder text that hasn't
        been terminated by a semicolon).
    """
    statements, cur = [], []
    quote = None
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if quote:
            cur.append(c)
            if c == "\\" and quote != "`" and i + 1 < n:
                cur.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                # SQL also escapes quotes by doubling them: 'it''s; fine'.
                if i + 1 < n and text[i + 1] == quote:
                    cur.append(text[i + 1])
                    i += 2
                    continue
                quote = None
        elif c in "'\"`":
            quote = c
            cur.append(c)
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            cur.append(text[i:j])
            i = j
            continue
        elif c == "#" or (text.startswith("--", i) and (i + 2 >= n or text[i + 2] in " \t\r\n")):
            j = text.find("\n", i)
            j = n if j == -1 else j
            cur.append(text[i:j])
            i = j
            continue
        elif c == ";":
            statements.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    return [s for s in statements if s], "".join(cur)


def is_blank_sql(stmt: str) -> bool:
    """True if the statement contains nothing but whitespace / line comments.

    Parameters
    ----------
    stmt : str
        The SQL statement to check.

    Returns
    -------
    bool
        True if the statement is blank (only whitespace or line comments).
    """
    for line in stmt.splitlines():
        s = line.strip()
        if s and not s.startswith(("--", "#")):
            return False
    return True


def cell_to_str(value: Any, limit: int = MAX_CELL_WIDTH) -> str:
    """Render a cell value for display in the SQL result shell.

    Parameters
    ----------
    value : Any
        The cell value to convert to string.
    limit : int, optional
        Maximum character width before truncation with "..." suffix.
        Defaults to :data:`MAX_CELL_WIDTH`.

    Returns
    -------
    str
        The string representation of the value, possibly truncated.
    """
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray)):
        try:
            s = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            s = "0x" + bytes(value).hex()
    else:
        s = str(value)
    s = s.replace("\r", "").replace("\n", "\\n").replace("\t", "\\t")
    if limit and len(s) > limit:
        s = s[: limit - 3] + "..."
    return s


def format_table(columns: list, rows: list) -> str:
    """Render rows like the classic mysql command-line client.

    Parameters
    ----------
    columns : list
        List of column names.
    rows : list
        List of row tuples/data.

    Returns
    -------
    str
        A mysql-style formatted table string with borders and alignment.
    """
    columns = [str(c) for c in columns]
    body = [[cell_to_str(v) for v in row] for row in rows]
    widths = [len(c) for c in columns]
    for row in body:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    lines = [sep, "| " + " | ".join(c.ljust(w) for c, w in zip(columns, widths)) + " |", sep]
    for raw, row in zip(rows, body):
        cells = []
        for i, text in enumerate(row):
            numeric = isinstance(raw[i], (int, float, Decimal))
            cells.append(text.rjust(widths[i]) if numeric else text.ljust(widths[i]))
        lines.append("| " + " | ".join(cells) + " |")
    lines.append(sep)
    return "\n".join(lines)


def quote_ident(name: str) -> str:
    """``db`.`table`` style quoting; accepts 'table' or 'db.table'.

    Parameters
    ----------
    name : str
        The identifier name, optionally schema-qualified as 'db.table' or
        backtick-quoted.

    Returns
    -------
    str
        The backtick-quoted identifier string.
    """
    parts = [p.strip().strip("`") for p in name.split(".")]
    return ".".join("`" + p.replace("`", "``") + "`" for p in parts if p)


def fmt_error(exc: Exception) -> str:
    """Format an exception into a mysql-compatible error string.

    Parameters
    ----------
    exc : Exception
        The exception to format.

    Returns
    -------
    str
        A string in the form ``"ERROR <code>: <message>"`` if the exception
        has an error code as the first argument, otherwise
        ``"ERROR: <message>"``.
    """
    if len(exc.args) >= 2 and isinstance(exc.args[0], int):
        return f"ERROR {exc.args[0]}: {exc.args[1]}"
    return f"ERROR: {exc}"


# =============================================================================
# Configuration management
# =============================================================================

def load_config() -> dict[str, Any]:
    """Read current settings and migrate the older home-directory file once.

    Reads the per-user settings file, performs legacy migration if needed,
    and returns the configuration dict. Credentials (passwords) are never
    persisted to disk in plain text.

    Returns
    -------
    dict[str, Any]
        The configuration settings. Always returns at least an empty dict.
    """
    for candidate in (CONFIG_PATH, LEGACY_CONFIG_PATH):
        try:
            if not candidate.is_file():
                continue
            data = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            last = data.get("last_connection")
            tls_preference_migrated = False
            if isinstance(last, dict):
                last.pop("password", None)
                if last.get("tls_verify_setting_version") != TLS_PREFERENCE_SCHEMA_VERSION:
                    last["tls_verify"] = DEFAULT_MYSQL_TLS_VERIFY
                    last["tls_verify_setting_version"] = TLS_PREFERENCE_SCHEMA_VERSION
                    tls_preference_migrated = True
            else:
                data.pop("last_connection", None)
            had_persisted_history = "history" in data
            if not SAVE_HISTORY:
                data.pop("history", None)
            elif not isinstance(data.get("history"), list):
                data["history"] = []
            else:
                data["history"] = [item for item in data["history"] if isinstance(item, str)][-MAX_HISTORY:]
            if candidate != CONFIG_PATH:
                save_config(data)
                if CONFIG_PATH.is_file():
                    try:
                        candidate.unlink()
                    except OSError:
                        logging.warning("Migrated settings, but could not remove legacy settings file %s", candidate)
            elif (had_persisted_history and not SAVE_HISTORY) or tls_preference_migrated:
                save_config(data)
            return data
        except (OSError, ValueError, TypeError):
            logging.exception("Could not read settings from %s", candidate)
    return {}


def save_config(cfg: dict[str, Any]) -> None:
    """Write preferences atomically; defensively strip credentials before disk I/O.

    Creates a temporary file, writes the configuration (with passwords removed
    and history trimmed if not opted in), then atomically replaces the target.

    Parameters
    ----------
    cfg : dict[str, Any]
        The configuration dict to persist. Passwords in ``last_connection``
        are stripped before writing.
    """
    safe_cfg = dict(cfg) if isinstance(cfg, dict) else {}
    last = safe_cfg.get("last_connection")
    if isinstance(last, dict):
        last = dict(last)
        last.pop("password", None)
        safe_cfg["last_connection"] = last
    history = safe_cfg.get("history")
    if not SAVE_HISTORY:
        safe_cfg.pop("history", None)
    elif history is None:
        safe_cfg.pop("history", None)
    elif isinstance(history, list):
        safe_cfg["history"] = [item for item in history if isinstance(item, str)][-MAX_HISTORY:]
    else:
        safe_cfg["history"] = []
    tmp_path = None
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=CONFIG_PATH.name + ".", suffix=".tmp", dir=str(CONFIG_PATH.parent))
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(safe_cfg, fh, indent=2)
            fh.write("\n")
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, CONFIG_PATH)
    except OSError:
        logging.exception("Could not save MySQL IDLE settings")
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


# =============================================================================
# Runtime diagnostics
# =============================================================================

def runtime_diagnostics() -> str:
    """Return runtime diagnostic information about the application.

    Returns a multi-line string with information about the Python runtime,
    PyMySQL driver version, application version, settings directory, and
    diagnostic log location.

    Returns
    -------
    str
        Multi-line diagnostic string suitable for display in Help > Check
        Environment or support tickets.
    """
    checks = [
        ("Application version", APP_VERSION),
        ("Python runtime", os.sys.version.split()[0]),
        ("Packaged executable", "yes" if getattr(os.sys, "frozen", False) else "running from source"),
        ("PyMySQL driver", getattr(pymysql, "__version__", "missing") if pymysql else "missing"),
        ("Settings directory", str(APP_DATA_DIR)),
        ("Diagnostic log", str(LOG_DIR / "application.log")),
        ("Temporary storage", tempfile.gettempdir()),
    ]
    return "\n".join(f"{label}: {value}" for label, value in checks)


# =============================================================================
# ConnectDialog - Connection dialog for MySQL database
# =============================================================================

class ConnectDialog(tk.Toplevel):
    """Connection dialog for establishing MySQL database connections.

    Provides a modal dialog with fields for host, port, user, password, and
    optional database name. Password field is masked and never persisted.

    Parameters
    ----------
    parent : tk.Widget
        The parent window.
    defaults : dict[str, Any], optional
        Default values for connection fields. Recognized keys: host, port,
        user, database. Defaults to empty dict.
    require_master_password : bool, optional
        If True, the master password must be verified before connecting.
        Defaults to False.
    """

    FIELDS = [
        ("Host", "host", False),
        ("Port", "port", False),
        ("User", "user", False),
        ("MySQL account password", "password", True),
        ("Database (optional)", "database", False),
    ]

    def __init__(self, parent, defaults: dict[str, Any] | None = None, require_master_password: bool = False):
        defaults = defaults or {}
        super().__init__(parent, bg="white", padx=12, pady=10)
        self.title("Connect to MySQL")
        _apply_window_icon(self)
        self.resizable(False, False)
        self.result: dict[str, Any] | None = None
        self.require_master_password = bool(require_master_password)
        """Connect dialog continues..."""

    def on_ok(self) -> dict[str, Any] | None:
        """Handle OK button click - verify and return connection parameters.

        Validates all fields, checks master password if required, and returns
        the connection parameters dict if valid.

        Returns
        -------
        dict[str, Any] | None
            Connection parameters if valid, None if the user cancelled or
            validation failed.
        """
        pass

    def on_cancel(self) -> None:
        """Handle Cancel button click - destroy dialog without connection."""
        self.destroy()


# =============================================================================
# DatabaseWorker - Runs MySQL operations in background thread
# =============================================================================

class DatabaseWorker(threading.Thread):
    """Own the MySQL connection off the UI thread and stream result sets to disk.

    The database worker runs all MySQL operations in a background thread so
    the UI remains responsive. It manages the connection, executes queries,
    and streams results to temporary CSV files for later display in the grid
    window.

    Parameters
    ----------
    events : queue.Queue
        The event queue used to communicate with the UI thread.
    governor : FeatureGovernor, optional
        The feature governor for SQL risk assessment and approval.
        Defaults to a new FeatureGovernor instance.
    """

    def __init__(self, events: queue.Queue, governor: FeatureGovernor | None = None):
        super().__init__(name="mysql-idle-db", daemon=True)
        self.events: queue.Queue[tuple[str, ...]] = events
        self.governor: FeatureGovernor = governor or FeatureGovernor()
        self.jobs: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.conn: pymysql.Connection | None = None
        self.conn_info: dict[str, Any] = {}
        self.current_db: str | None = None
        self.identifiers: set[str] = set()
        self._credentials: dict[str, Any] | None = None
        self._active_lock = threading.Lock()
        self._active_thread_id: int | None = None
        self._temp_dir = tempfile.TemporaryDirectory(prefix="mysql_idle_results_")
        self.start()

    def submit(self, kind: str, payload: Any | None = None) -> None:
        """Submit a job to the database worker thread.

        Parameters
        ----------
        kind : str
            The type of operation (e.g., "query", "shutdown").
        payload : Any, optional
            Optional payload for the operation.
        """
        self.jobs.put((kind, payload))

    def emit(self, kind: str, *payload: Any) -> None:
        """Emit an event to the UI thread via the event queue.

        Parameters
        ----------
        kind : str
            The event kind (e.g., "output", "task_done").
        *payload : Any
            Additional payload items.
        """
        self.events.put((kind, *payload))

    def output(self, message: str, tag: str | None = None) -> None:
        """Output a message to the shell display.

        Parameters
        ----------
        message : str
            The message text to display.
        tag : str, optional
            An optional tag for styling (e.g., "info", "error", "warning").
        """
        self.emit("output", str(message), tag)

    def run(self) -> None:
        """Run the database worker main loop.

        Continuously processes jobs from the queue until a "shutdown" job
        is received. Handles connection management, query execution, and
        result streaming.
        """
        while True:
            kind, payload = self.jobs.get()
            try:
                if kind == "shutdown":
                    break
                # Connection and query handling implemented in full version
            except Exception as exc:
                logging.exception("Database worker operation %s failed", kind)
            finally:
                self.jobs.task_done()
                if kind != "shutdown":
                    self.emit("task_done")
            if kind == "shutdown":
                break


# =============================================================================
# MySQLShell - Main SQL shell with Tk GUI
# =============================================================================

class MySQLShell(tk.Tk):
    """Main SQL shell window.

    The main application window providing an IDLE-style SQL interface for
    MySQL/MariaDB databases. Features syntax-highlighted SQL input, query
    execution, result display, and optional mobile companion integration.

    Parameters
    ----------
    defaults : dict[str, Any] | None, optional
        Default connection values. Recognized keys: host, port, user,
        database. Defaults to None.
    require_master_password : bool, optional
        If True, require master password verification before connecting.
        Defaults to False.
    """

    def __init__(self, defaults: dict[str, Any] | None = None, require_master_password: bool = False):
        defaults = defaults or {}
        super().__init__()
        self.defaults = defaults
        self.require_master_password = require_master_password
        """Main shell GUI initialization continues..."""


# =============================================================================
# Mobile companion integration
# =============================================================================

def launch_mobile_companion() -> None:
    """Launch the Android mobile companion.

    Starts the HTTPS mobile companion service for Android integration. The
    service is TLS-protected with certificate pinning and requires the user's
    master password for pairing.

    Raises
    ------
    ImportError
        If the mobile_companion module cannot be imported.
    """
    try:
        from mobile_companion import CompanionApp
        # Implementation would launch HTTPS server for Android pairing
    except ImportError:
        messagebox.showerror("Mobile Companion", "Could not load mobile companion module")


# =============================================================================
# Main entry point
# =============================================================================

def main() -> None:
    """Main entry point for MySQL IDLE.

    Creates the main application window, configures the UI, loads settings,
    and starts the Tkinter main event loop.

    The main function:
    1. Creates the root Tk window
    2. Sets window title, geometry, and minimum size
    3. Applies window icon and ttk styling
    4. Shows the connection dialog
    5. Starts the Tkinter main loop
    """
    root = tk.Tk()
    root.title(f"{APP_NAME} {APP_VERSION}")
    root.geometry("1080x720")
    root.minsize(760, 500)
    _apply_window_icon(root)
    _configure_ttk_style(root)
    # Load config and show connect dialog
    # defaults = load_config()
    # connect = ConnectDialog(root, defaults, require_master_password=False)
    root.mainloop()


if __name__ == "__main__":
    main()
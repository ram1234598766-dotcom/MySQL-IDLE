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
* Master passwords are stored only as salted verifiers. MySQL credentials are encrypted in a separate vault protected by the master password.
* Host / port / user / database are remembered in the per-user settings file.
  SQL command history remains in memory by default and is not persisted. Set
  MYSQLIDLE_SAVE_HISTORY=1 before launch to opt into SQL history persistence.
  The plain MySQL account password is never written to settings.json.
* SQL runs on a dedicated worker thread so the window remains responsive.
* Query results are streamed in batches to a temporary CSV file; only a small
  preview is retained in RAM. Temporary result files are removed on normal exit.
* The shell keeps a bounded number of lines to prevent unbounded UI memory use.
* The `DELIMITER` command (stored-procedure scripts) is not supported.
* Tools > Android / Mobile Companion starts a temporary, paired web UI for Android.
"""

import csv
import json
import html
import io
import logging
from logging.handlers import RotatingFileHandler
import os
import queue
import re
import shutil
import zipfile
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from sql_formatter import format_sql
from database_dashboard import collect_database_dashboard
from database_dashboard_ui import DatabaseDashboardWindow
from sql_workspace import SQLWorkspaceWindow, sanitize_sql_bookmarks
from database_backup import write_database_backup
from result_comparison import compare_result_spools
from database_tools import (
    MAX_COMPARE_TABLES, MAX_COMPARE_COLUMNS, SchemaComparisonError,
    build_schema_comparison, quote_identifier as quote_schema_identifier,
)
from query_intelligence import (
    MAX_SCHEMA_TABLES, MAX_SCHEMA_COLUMNS, MAX_SCHEMA_INDEX_ROWS,
    QueryIntelligenceError, build_explain_sql, build_schema_snapshot,
    summarize_explain_json,
)
from feature_governor import APPROVAL_TTL_SECONDS, FeatureGovernor
from password_auth import (
    MIN_PASSWORD_LENGTH as MIN_MASTER_PASSWORD_LENGTH,
    backup_encrypted_mysql_credentials,
    backup_password_record,
    create_mysql_credentials_key,
    encrypt_mysql_credentials,
    encrypt_mysql_credentials_with_key,
    load_encrypted_mysql_credentials,
    load_password_record,
    save_encrypted_mysql_credentials,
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
APP_VERSION = "3.5"

# Desktop workbench palette: soft neutral surfaces, deep ink, and a restrained teal action color.
DESKTOP_COLORS = {
    "window": "#EEF2F6",
    "surface": "#FFFFFF",
    "surface_soft": "#F8FAFC",
    "border": "#DDE5EF",
    "ink": "#172536",
    "muted": "#64748B",
    "accent": "#0F766E",
    "accent_hover": "#115E59",
    "accent_soft": "#E6F4F1",
    "header": "#101C2D",
    "header_muted": "#A9B8CB",
}


def _toolbar_button_colors(primary=False, hovered=False):
    """Return the resting/hover palette for a desktop toolbar action."""
    if primary:
        return (
            DESKTOP_COLORS["accent_hover"] if hovered else DESKTOP_COLORS["accent"],
            "#FFFFFF",
        )
    return (
        "#EAF0F6" if hovered else DESKTOP_COLORS["surface_soft"],
        DESKTOP_COLORS["ink"],
    )

# Tools menu order: 0=SQL Workspace, 1=separator, 2=Mobile Companion, 3=Stop Mobile Companion.
# A separator does not support a state option and raises TclError: unknown option "-state".
MOBILE_COMPANION_MENU_INDEX = 2
STOP_MOBILE_COMPANION_MENU_INDEX = 3


def _set_mobile_companion_menu_state(menu, *, companion_enabled, stop_enabled):
    """Update only the two actionable mobile entries, never their separator."""
    entries = (
        (MOBILE_COMPANION_MENU_INDEX, tk.NORMAL if companion_enabled else tk.DISABLED),
        (STOP_MOBILE_COMPANION_MENU_INDEX, tk.NORMAL if stop_enabled else tk.DISABLED),
    )
    for index, state in entries:
        try:
            menu.entryconfig(index, state=state)
        except tk.TclError:
            # The app may be closing while a background stop callback completes.
            continue


def _resource_path(relative_path):
    """Resolve assets from source or the bundled PyInstaller application."""
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return bundle_root / relative_path


def _apply_window_icon(window):
    """Use the generated multi-size ICO where supported, avoiding DPI-induced blur."""
    icon_path = _resource_path(Path("assets") / "mysqlidle.ico")
    logo_path = _resource_path(Path("assets") / "mysqlidle-logo.png")
    icon_set = False
    if icon_path.is_file():
        try:
            window.iconbitmap(default=str(icon_path))
            icon_set = True
        except (tk.TclError, OSError):
            # Some Tk builds do not support ICO title-bar images.
            pass
    if not icon_set and logo_path.is_file():
        try:
            # PNG is a fallback for platforms that cannot use the Windows ICO.
            # Keep a strong reference so Tk does not garbage-collect the icon.
            window._mysqlidle_icon_photo = tk.PhotoImage(file=str(logo_path))
            window.iconphoto(True, window._mysqlidle_icon_photo)
        except (tk.TclError, OSError):
            # Title-bar icon is optional when assets are missing from a source install.
            pass


def _configure_ttk_style(root):
    """Prefer crisp native controls and consistent typography on each platform."""
    try:
        style = ttk.Style(root)
        available = set(style.theme_names())
        if os.name == "nt":
            preferred = ("vista", "xpnative", "clam")
        elif sys.platform == "darwin":
            preferred = ("aqua", "clam")
        else:
            preferred = ("clam", "alt", "default")
        theme = next((candidate for candidate in preferred if candidate in available), None)
        if theme and style.theme_use() != theme:
            style.theme_use(theme)

        families = set(tkfont.families(root))
        ui_family = "Segoe UI" if "Segoe UI" in families else "TkDefaultFont"
        for font_name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(font_name, root=root).configure(family=ui_family, size=10)
            except (tk.TclError, TypeError):
                pass

        style.configure("TButton", padding=(12, 7), font=(ui_family, 10), relief="flat")
        style.map(
            "TButton",
            background=[("active", "#EAF0F6"), ("pressed", "#DCE7F0")],
            foreground=[("disabled", "#94A3B8")],
        )
        style.configure("TEntry", padding=(8, 6), font=(ui_family, 10))
        style.configure("TCheckbutton", padding=(3, 4), font=(ui_family, 10))
        style.configure("TCombobox", padding=(8, 6), font=(ui_family, 10))
        style.configure(
            "Treeview", rowheight=30, font=(ui_family, 10),
            background="#FFFFFF", fieldbackground="#FFFFFF", foreground="#253449",
            borderwidth=0,
        )
        style.map(
            "Treeview",
            background=[("selected", "#DDF1ED")],
            foreground=[("selected", "#123F3A")],
        )
        style.configure(
            "Treeview.Heading", font=(ui_family, 10, "bold"),
            background="#F1F5F9", foreground="#334155", relief="flat",
        )
        style.map("Treeview.Heading", background=[("active", "#E8EEF5")])
        return style
    except (tk.TclError, OSError):
        return None


def get_app_data_dir():
    """Return a per-user writable config/data directory without admin rights."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "MySQL IDLE"
        return Path.home() / "AppData" / "Local" / "MySQL IDLE"
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "mysql-idle"


APP_DATA_DIR = get_app_data_dir()
LOG_DIR = APP_DATA_DIR / "logs"
CONFIG_PATH = APP_DATA_DIR / "settings.json"
MASTER_PASSWORD_PATH = APP_DATA_DIR / "master_password.json"
MYSQL_CREDENTIALS_PATH = APP_DATA_DIR / "mysql_credentials.enc"
LEGACY_CONFIG_PATH = Path.home() / ".mysql_idle.json"
# SQL text can contain literals or tokens. Disk persistence is opt-in.
SAVE_HISTORY = os.environ.get("MYSQLIDLE_SAVE_HISTORY", "").strip().lower() in {"1", "true", "yes"}
MAX_HISTORY = 200
TLS_PREFERENCE_SCHEMA_VERSION = 3
DEFAULT_MYSQL_TLS_VERIFY = False
MAX_CONNECTION_PROFILES = 20
MAX_CONNECTION_PROFILE_NAME = 48
MAX_SHELL_LINES = 20000
FETCH_BATCH_SIZE = 512
MAX_COMPLETION_IDENTIFIERS = 20000

PS1 = "mysql> "          # main prompt
PS2 = "    -> "          # continuation prompt
MAX_DISPLAY_ROWS = 1000  # rows retained for shell preview; full results are spooled to disk
MAX_GRID_ROWS = 5000     # rows loaded into the grid window
MAX_CELL_WIDTH = 80      # longer cell text is cut with "..." in the shell

KEYWORDS = """
ADD ALL ALTER AND AS ASC AUTO_INCREMENT AVG BEGIN BETWEEN BIGINT BOOLEAN BY CALL CASE CHARSET
COLUMN COLUMNS COMMIT CONSTRAINT COUNT CREATE CROSS DATABASE DATABASES DATE DATETIME DECIMAL
DEFAULT DELETE DESC DESCRIBE DISTINCT DOUBLE DROP ELSE END ENGINE EXISTS EXPLAIN FLOAT FOREIGN
FROM FULL FUNCTION GRANT GRANTS GROUP HAVING IDENTIFIED IF IN INDEX INNER INSERT INT INTO IS
JOIN KEY LEFT LIKE LIMIT MAX MIN NOT NOW NULL OFFSET ON OR ORDER OUTER PRIMARY PROCEDURE
PROCESSLIST REFERENCES RENAME REPLACE REVOKE RIGHT ROLLBACK SELECT SET SHOW STATUS SUM TABLE
TABLES TEXT THEN TIMESTAMP TRIGGER TRUNCATE UNION UNIQUE UPDATE USE USER USING VALUES VARCHAR
VARIABLES VIEW WHEN WHERE WITH
""".split()
KEYWORD_SET = set(KEYWORDS)

KW_RE = re.compile(
    r"\b(?:" + "|".join(sorted(KEYWORDS, key=len, reverse=True)) + r")\b", re.IGNORECASE
)
STR_RE = re.compile(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.)*\"")
COMMENT_RE = re.compile(r"--[ \t].*|#.*")

_NAV_KEYS = {
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock",
    "Num_Lock", "Scroll_Lock", "Right", "End", "Prior", "Next", "Win_L", "Win_R",
    "Meta_L", "Meta_R", "Menu", "Insert", "Pause", "Print", "ISO_Level3_Shift",
}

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
  Ctrl+Shift+F    format the editable SQL input
  Ctrl+Shift+E    explain the current SELECT query (estimated plan only)
  Ctrl+Shift+N    open the multi-tab SQL workspace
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


# --------------------------------------------------------------------------
# Pure helper functions
# --------------------------------------------------------------------------

def split_sql(text):
    """Split text into complete ';'-terminated statements.

    Returns (statements, remainder). Quotes, backticks and comments are
    respected, so a ';' inside a string or comment does not end a statement.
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


def is_blank_sql(stmt):
    """True if the statement contains nothing but whitespace / line comments."""
    for line in stmt.splitlines():
        s = line.strip()
        if s and not s.startswith(("--", "#")):
            return False
    return True


def cell_to_str(value, limit=MAX_CELL_WIDTH):
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, bytearray)):
        try:
            s = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            s = "0x" + bytes(value).hex()
    else:
        s = str(value)
    s = s.replace("\r", "").replace("\n", "\n").replace("\t", "\\t")
    if limit and len(s) > limit:
        s = s[: limit - 3] + "..."
    return s


def format_table(columns, rows):
    """Render rows like the classic mysql command-line client."""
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


def format_grid_clipboard_tsv(columns, rows):
    """Serialize result-grid rows as spreadsheet-ready tab-delimited text."""
    headers = [str(column) for column in columns]
    output = io.StringIO(newline="")
    writer = csv.writer(
        output, delimiter="\t", quotechar='"',
        quoting=csv.QUOTE_MINIMAL, lineterminator="\n",
    )
    writer.writerow(headers)
    for row in rows:
        if len(row) != len(headers):
            raise ValueError("Every result-grid row must match the selected column count.")
        writer.writerow(["" if value is None else str(value) for value in row])
    return output.getvalue()


def read_csv_result_row(source_path, row_index):
    """Read one complete zero-based data row from a CSV result spool."""
    if isinstance(row_index, bool) or not isinstance(row_index, int) or row_index < 0:
        raise ValueError("row_index must be a non-negative integer.")
    previous_field_limit = csv.field_size_limit()
    try:
        try:
            csv.field_size_limit(2**31 - 1)
        except OverflowError:
            csv.field_size_limit(2**30)
        with open(source_path, "r", newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            next(reader, None)  # Skip the column header.
            for index, row in enumerate(reader):
                if index == row_index:
                    return row
        raise IndexError(f"Result row {row_index + 1} is not present in the spool.")
    finally:
        csv.field_size_limit(previous_field_limit)


def spreadsheet_safe_csv_cell(value):
    """Neutralize spreadsheet formula markers in CSV text cells."""
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def export_csv_result_to_csv(source_path, destination_path, columns):
    """Atomically export the complete result spool as spreadsheet-safe CSV."""
    source = os.path.normcase(os.path.realpath(os.fspath(source_path)))
    destination = Path(destination_path)
    target = os.path.normcase(os.path.realpath(os.fspath(destination)))
    if source == target:
        raise ValueError("The CSV destination must be different from the temporary result file.")

    headers = [str(column) for column in columns]
    temporary = None
    previous_field_limit = csv.field_size_limit()
    rows_written = 0
    try:
        try:
            csv.field_size_limit(2**31 - 1)
        except OverflowError:
            csv.field_size_limit(2**30)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8-sig", newline="",
            prefix=f".{destination.name}.", suffix=".tmp",
            dir=str(destination.parent), delete=False,
        ) as output:
            temporary = output.name
            writer = csv.writer(output)
            writer.writerow([spreadsheet_safe_csv_cell(value) for value in headers])
            with open(source, "r", newline="", encoding="utf-8-sig") as input_file:
                reader = csv.reader(input_file)
                spool_headers = next(reader, None)
                if spool_headers != headers:
                    raise ValueError("The result spool columns do not match the requested export columns.")
                for row_index, row in enumerate(reader, start=1):
                    if len(row) != len(headers):
                        raise ValueError(
                            f"Result row {row_index} has {len(row)} values; "
                            f"{len(headers)} columns were expected."
                        )
                    writer.writerow([spreadsheet_safe_csv_cell(value) for value in row])
                    rows_written += 1
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
        temporary = None
        return rows_written
    finally:
        csv.field_size_limit(previous_field_limit)
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def export_csv_result_rows(source_path, destination_path, columns, row_indices, *, spreadsheet_safe=True):
    """Atomically export selected spool rows with their complete original values.

    Row indices are zero-based data-row positions. Duplicate indices are ignored,
    and output is written in original query order regardless of grid sorting.
    """
    source = os.path.normcase(os.path.realpath(os.fspath(source_path)))
    destination = Path(destination_path)
    target = os.path.normcase(os.path.realpath(os.fspath(destination)))
    if source == target:
        raise ValueError("The CSV destination must be different from the temporary result file.")

    requested = list(row_indices)
    if any(
        isinstance(index, bool) or not isinstance(index, int) or index < 0
        for index in requested
    ):
        raise ValueError("Every selected row index must be a non-negative integer.")
    selected = sorted(set(requested))
    headers = [str(column) for column in columns]
    temp_path = None
    previous_field_limit = csv.field_size_limit()
    try:
        try:
            csv.field_size_limit(2**31 - 1)
        except OverflowError:
            csv.field_size_limit(2**30)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="",
            prefix=f".{destination.name}.", suffix=".tmp",
            dir=str(destination.parent), delete=False,
        ) as output:
            temp_path = output.name
            writer = csv.writer(output)
            safe_cell = spreadsheet_safe_csv_cell if spreadsheet_safe else (lambda value: value)
            writer.writerow([safe_cell(value) for value in headers])
            with open(source, "r", newline="", encoding="utf-8-sig") as input_file:
                reader = csv.reader(input_file)
                spool_headers = next(reader, None)
                if spool_headers != headers:
                    raise ValueError("The result spool columns do not match the requested export columns.")
                target_position = 0
                for row_index, row in enumerate(reader):
                    if target_position >= len(selected):
                        break
                    target_index = selected[target_position]
                    if row_index == target_index:
                        if len(row) != len(headers):
                            raise ValueError(
                                f"Result row {row_index + 1} has {len(row)} values; "
                                f"{len(headers)} columns were expected."
                            )
                        writer.writerow([safe_cell(value) for value in row])
                        target_position += 1
                    elif row_index > target_index:
                        raise IndexError(
                            f"Result row {target_index + 1} is not present in the spool."
                        )
                if target_position < len(selected):
                    raise IndexError(
                        f"Result row {selected[target_position] + 1} is not present in the spool."
                    )
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp_path, destination)
        temp_path = None
        return len(selected)
    finally:
        csv.field_size_limit(previous_field_limit)
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def filter_csv_result_rows(
    source_path, needle, max_rows=MAX_GRID_ROWS, max_cell_width=MAX_CELL_WIDTH
):
    """Search complete cells in a bounded spool prefix and return display-ready rows.

    Returned items are (zero-based source row index, truncated display values).
    Full cell values are checked during the scan but are not retained in memory.
    """
    if not isinstance(needle, str):
        raise TypeError("needle must be a string.")
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 0:
        raise ValueError("max_rows must be a non-negative integer.")
    if (
        isinstance(max_cell_width, bool)
        or not isinstance(max_cell_width, int)
        or max_cell_width < 3
    ):
        raise ValueError("max_cell_width must be an integer of at least 3.")
    query = needle.casefold()
    matches = []
    previous_field_limit = csv.field_size_limit()
    try:
        try:
            csv.field_size_limit(2**31 - 1)
        except OverflowError:
            csv.field_size_limit(2**30)
        with open(source_path, "r", newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            next(reader, None)  # Skip the column header.
            for row_index, row in enumerate(reader):
                if row_index >= max_rows:
                    break
                if query and not any(query in value.casefold() for value in row):
                    continue
                display = [
                    value if len(value) <= max_cell_width
                    else value[:max_cell_width - 3] + "..."
                    for value in row
                ]
                matches.append((row_index, display))
        return matches
    finally:
        csv.field_size_limit(previous_field_limit)


def quote_ident(name):
    """`db`.`table` style quoting; accepts 'table' or 'db.table'."""
    parts = [p.strip().strip("`") for p in name.split(".")]
    return ".".join("`" + p.replace("`", "``") + "`" for p in parts if p)


def _unique_json_column_names(columns):
    """Return stable, case-insensitively unique JSON object keys for result columns."""
    names = []
    used = set()
    for index, column in enumerate(columns, 1):
        base = str(column) if column is not None else ""
        base = base or f"column_{index}"
        candidate = base
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate.casefold())
        names.append(candidate)
    return names


def export_csv_result_to_json(source_path, destination_path, columns):
    """Atomically convert a complete CSV-spooled result into a JSON array.

    Spool values are serialized as strings (NULL is represented by an empty
    string in the existing CSV format). The source spool is never modified.
    """
    source = os.path.abspath(os.fspath(source_path))
    destination = Path(destination_path)
    if source == os.path.abspath(os.fspath(destination)):
        raise ValueError("The JSON destination must be different from the temporary result file.")
    keys = _unique_json_column_names(columns)
    temp_path = None
    previous_field_limit = csv.field_size_limit()
    try:
        try:
            csv.field_size_limit(2**31 - 1)
        except OverflowError:
            csv.field_size_limit(2**30)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n",
            prefix=f".{destination.name}.", suffix=".tmp",
            dir=str(destination.parent), delete=False,
        ) as output:
            temp_path = output.name
            output.write("[\n")
            with open(source, "r", newline="", encoding="utf-8-sig") as input_file:
                reader = csv.reader(input_file)
                next(reader, None)
                first = True
                for row in reader:
                    values = row[:len(keys)]
                    if len(values) < len(keys):
                        values.extend([""] * (len(keys) - len(values)))
                    if not first:
                        output.write(",\n")
                    json.dump(dict(zip(keys, values)), output, ensure_ascii=False)
                    first = False
            output.write("\n]\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp_path, destination)
        temp_path = None
        return destination
    finally:
        csv.field_size_limit(previous_field_limit)
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def _xlsx_column_name(index):
    """Convert a one-based column index to an Excel A1 column label."""
    if not 1 <= index <= 16384:
        raise ValueError("Excel worksheets support at most 16,384 columns.")
    chars = []
    while index:
        index, remainder = divmod(index - 1, 26)
        chars.append(chr(65 + remainder))
    return "".join(reversed(chars))


def _xlsx_safe_text(value):
    """Return XML 1.0-safe text while enforcing Excel's cell text limit."""
    text = str(value)
    text = "".join(
        char for char in text
        if ord(char) in (9, 10, 13)
        or 0x20 <= ord(char) <= 0xD7FF
        or 0xE000 <= ord(char) <= 0xFFFD
        or 0x10000 <= ord(char) <= 0x10FFFF
    )
    if len(text.encode("utf-16-le")) // 2 > 32767:
        raise ValueError("A cell exceeds Excel's 32,767-character limit.")
    return text


def export_csv_result_to_xlsx(source_path, destination_path, columns):
    """Stream the complete CSV-spooled result into a minimal, safe XLSX workbook."""
    source = os.path.normcase(os.path.realpath(os.fspath(source_path)))
    destination = Path(destination_path)
    target_identity = os.path.normcase(os.path.realpath(os.fspath(destination)))
    if source == target_identity:
        raise ValueError("The Excel destination must be different from the temporary result file.")
    if len(columns) > 16384:
        raise ValueError("Excel worksheets support at most 16,384 columns.")

    temp_fd, temp_path = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    os.close(temp_fd)
    previous_field_limit = csv.field_size_limit()

    def write_cell(sheet, column_index, row_index, value):
        reference = f"{_xlsx_column_name(column_index)}{row_index}"
        safe = html.escape(_xlsx_safe_text(value), quote=False)
        payload = (
            f'<c r="{reference}" t="inlineStr"><is><t xml:space="preserve">'
            f'{safe}</t></is></c>'
        )
        sheet.write(payload.encode("utf-8"))

    try:
        try:
            csv.field_size_limit(2**31 - 1)
        except OverflowError:
            csv.field_size_limit(2**30)
        with zipfile.ZipFile(
            temp_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as workbook:
            workbook.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '</Types>',
            )
            workbook.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                '</Relationships>',
            )
            workbook.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="Query Result" sheetId="1" r:id="rId1"/></sheets></workbook>',
            )
            workbook.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                '</Relationships>',
            )
            with workbook.open("xl/worksheets/sheet1.xml", mode="w") as sheet:
                sheet.write(
                    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                )
                sheet.write(b'<row r="1">')
                for column_index, column in enumerate(columns, 1):
                    write_cell(sheet, column_index, 1, "" if column is None else column)
                sheet.write(b'</row>')
                with open(source_path, "r", newline="", encoding="utf-8-sig") as source_file:
                    reader = csv.reader(source_file)
                    next(reader, None)
                    row_index = 2
                    for row in reader:
                        if row_index > 1048576:
                            raise ValueError("Excel worksheets support at most 1,048,576 rows including the header.")
                        values = row[:len(columns)]
                        if len(values) < len(columns):
                            values.extend([""] * (len(columns) - len(values)))
                        sheet.write(f'<row r="{row_index}">'.encode("ascii"))
                        for column_index, value in enumerate(values, 1):
                            write_cell(sheet, column_index, row_index, value)
                        sheet.write(b'</row>')
                        row_index += 1
                sheet.write(b'</sheetData></worksheet>')
        with open(temp_path, "rb+") as finished:
            finished.flush()
            os.fsync(finished.fileno())
        os.replace(temp_path, destination)
        temp_path = None
        return destination
    finally:
        csv.field_size_limit(previous_field_limit)
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def export_result_rows(source_path, destination_path, columns, row_indices):
    """Export selected preview rows as CSV, JSON, or XLSX using complete spool values.

    Selection is de-duplicated and written in original query order. JSON and
    XLSX use a temporary selected-row CSV spool so all formats share the same
    validation and bounded-memory selection pass.
    """
    source_identity = os.path.normcase(os.path.realpath(os.fspath(source_path)))
    destination = Path(destination_path)
    destination_identity = os.path.normcase(os.path.realpath(os.fspath(destination)))
    if source_identity == destination_identity:
        raise ValueError("The export destination must be different from the temporary result file.")

    extension = destination.suffix.casefold()
    if extension not in {".csv", ".json", ".xlsx"}:
        raise ValueError("Choose a .csv, .json, or .xlsx file extension for the export.")

    if extension == ".csv":
        return export_csv_result_rows(source_path, destination, columns, row_indices)

    with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_export_") as work:
        selected_spool = Path(work) / "selected.csv"
        exported = export_csv_result_rows(
            source_path, selected_spool, columns, row_indices,
            spreadsheet_safe=False,
        )
        if extension == ".json":
            export_csv_result_to_json(selected_spool, destination, columns)
        else:
            export_csv_result_to_xlsx(selected_spool, destination, columns)
    return exported


def fmt_error(exc):
    if len(exc.args) >= 2 and isinstance(exc.args[0], int):
        return f"ERROR {exc.args[0]}: {exc.args[1]}"
    return f"ERROR: {exc}"


def sanitize_connection_profiles(value):
    """Keep only bounded, non-secret connection profile fields."""
    if not isinstance(value, (list, tuple)):
        return []
    clean = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        host = item.get("host")
        if not isinstance(name, str) or not isinstance(host, str):
            continue
        name = name.strip()
        host = host.strip()
        key = name.casefold()
        if not name or len(name) > MAX_CONNECTION_PROFILE_NAME or not host or len(host) > 255 or key in seen:
            continue
        try:
            port = int(str(item.get("port", 3306)).strip())
        except (TypeError, ValueError):
            continue
        if not 1 <= port <= 65535:
            continue
        user = item.get("user", "")
        database = item.get("database", "")
        ssl_ca = item.get("ssl_ca", "")
        if not isinstance(user, str) or not isinstance(database, str) or not isinstance(ssl_ca, str):
            continue
        if len(user) > 128 or len(database) > 128 or len(ssl_ca) > 2048:
            continue
        clean.append({
            "name": name,
            "host": host,
            "port": port,
            "user": user,
            "database": database,
            "ssl_ca": ssl_ca,
            "tls_verify": bool(item.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY)),
            "tls_verify_setting_version": TLS_PREFERENCE_SCHEMA_VERSION,
        })
        seen.add(key)
        if len(clean) >= MAX_CONNECTION_PROFILES:
            break
    return clean


def load_config():
    """Read current settings and migrate the older home-directory file once."""
    for candidate in (CONFIG_PATH, LEGACY_CONFIG_PATH):
        try:
            if not candidate.is_file():
                continue
            data = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            # Older versions persisted a selectable layout. This release has one
            # consistent guided workspace; discard that obsolete preference.
            had_experience_preference = "experience_mode" in data
            data.pop("experience_mode", None)
            # Profiles and bookmarks are bounded, normalized, and never contain
            # connection passwords. Bookmarks are user-saved plain SQL text.
            if "connection_profiles" in data:
                data["connection_profiles"] = sanitize_connection_profiles(data["connection_profiles"])
            if "sql_bookmarks" in data:
                data["sql_bookmarks"] = sanitize_sql_bookmarks(data["sql_bookmarks"])

            # Defensive migration: connection passwords must never be persisted.
            last = data.get("last_connection")
            tls_preference_migrated = False
            if isinstance(last, dict):
                last.pop("password", None)
                # Normalize saved connection profiles when the TLS preference
                # contract changes. Version 3 makes certificate verification opt-in
                # again so upgrades do not retain a stale "verify" choice that blocks
                # local servers using a self-signed certificate. Users can still opt
                # into verification from Connect to MySQL and supply a trusted CA.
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
            elif (
                (had_persisted_history and not SAVE_HISTORY)
                or tls_preference_migrated
                or had_experience_preference
            ):
                # Scrub old SQL history and migrate pre-versioned TLS preferences.
                save_config(data)
            return data
        except (OSError, ValueError, TypeError):
            logging.exception("Could not read settings from %s", candidate)
    return {}


def save_config(cfg):
    """Write preferences atomically; defensively strip credentials before disk I/O."""
    safe_cfg = dict(cfg) if isinstance(cfg, dict) else {}
    # Never persist the retired selectable-layout preference.
    safe_cfg.pop("experience_mode", None)
    last = safe_cfg.get("last_connection")
    if isinstance(last, dict):
        last = dict(last)
        last.pop("password", None)
        safe_cfg["last_connection"] = last
    if "connection_profiles" in safe_cfg:
        safe_cfg["connection_profiles"] = sanitize_connection_profiles(safe_cfg["connection_profiles"])
    if "sql_bookmarks" in safe_cfg:
        safe_cfg["sql_bookmarks"] = sanitize_sql_bookmarks(safe_cfg["sql_bookmarks"])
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


def _process_is_running(pid):
    """Return whether a process is live without using POSIX signal-0 semantics on Windows."""
    if pid <= 0:
        return False
    if os.name == "nt":
        # Windows os.kill(pid, 0) is not a reliable POSIX-style liveness probe.
        # Query the process handle instead, conservatively treating unknown access
        # errors as "possibly running" so cleanup never deletes an active spool.
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            ERROR_INVALID_PARAMETER = 87
            ERROR_NOT_FOUND = 1168

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            open_process = kernel32.OpenProcess
            open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            open_process.restype = wintypes.HANDLE
            handle = open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                error = ctypes.get_last_error()
                if error in (ERROR_INVALID_PARAMETER, ERROR_NOT_FOUND):
                    return False
                return True
            try:
                exit_code = wintypes.DWORD()
                get_exit_code = kernel32.GetExitCodeProcess
                get_exit_code.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
                get_exit_code.restype = wintypes.BOOL
                if not get_exit_code(handle, ctypes.byref(exit_code)):
                    return True
                return exit_code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            # Cleanup is destructive: preserve the directory if liveness is unknown.
            return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False


def _mark_temp_directory(path):
    try:
        (Path(path) / ".owner_pid").write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        logging.exception("Could not mark temporary directory ownership for %s", path)


def setup_runtime_environment():
    """Prepare per-user paths, rotating logs and writable temporary storage."""
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = (LOG_DIR / "application.log").resolve()
    if not any(isinstance(h, RotatingFileHandler) and Path(getattr(h, "baseFilename", "")).resolve() == log_path
               for h in logging.getLogger().handlers):
        handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(message)s"))
        logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)
    # Verify temp storage now, so users get a friendly message instead of a late query failure.
    with tempfile.NamedTemporaryFile(prefix="mysql_idle_preflight_", dir=tempfile.gettempdir(), delete=True):
        pass
    # Remove only stale app-owned temp directories left after a crash, never recent results.
    cutoff = time.time() - 7 * 24 * 60 * 60
    for pattern in ("mysql_idle_mobile_*", "mysql_idle_results_*"):
        for stale in Path(tempfile.gettempdir()).glob(pattern):
            try:
                if not stale.is_dir() or stale.stat().st_mtime >= cutoff:
                    continue
                marker = stale / ".owner_pid"
                try:
                    owner_pid = int(marker.read_text(encoding="ascii").strip())
                except (OSError, ValueError):
                    owner_pid = 0
                if owner_pid and _process_is_running(owner_pid):
                    continue
                shutil.rmtree(stale, ignore_errors=True)
            except OSError:
                logging.exception("Could not clean stale temporary result folder %s", stale)


def runtime_diagnostics():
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


# --------------------------------------------------------------------------
# Connect dialog
# --------------------------------------------------------------------------

class ConnectDialog(tk.Toplevel):
    # Keep the everyday connection form compact. Optional certificate controls live
    # under the collapsed "Advanced connection security" section.
    FIELDS = [
        ("Host", "host", False),
        ("Port", "port", False),
        ("User", "user", False),
        ("MySQL account password", "password", True),
        ("Database (optional)", "database", False),
    ]

    def __init__(
        self, parent, defaults, require_master_password=False, *,
        credential_master_password=None, credential_key=None, credential_salt=None,
    ):
        super().__init__(parent, bg="white", padx=12, pady=10)
        self.title("Connect to MySQL")
        _apply_window_icon(self)
        self.resizable(False, False)
        self.result = None
        self.require_master_password = bool(require_master_password)
        self.master_authenticated = not self.require_master_password
        self.master_auth_unavailable = False
        self.password_record = None
        self.master_attempts = 0
        self.master_password_var = None
        self.credential_master_password = credential_master_password
        self.credential_key = credential_key
        self.credential_salt = credential_salt
        self.encrypted_credentials = None
        self.master_password_confirm_var = None
        self.vars = {}
        entries = {}

        if self.require_master_password:
            try:
                self.password_record = load_password_record(MASTER_PASSWORD_PATH)
            except (OSError, ValueError) as exc:
                logging.exception("Could not load the MySQL IDLE master-password verifier")
                self.master_auth_unavailable = True
                messagebox.showerror(
                    "Master password unavailable",
                    "The master-password record could not be read. Startup is blocked; "
                    "the password will not be reset automatically.\n\n" + str(exc),
                    parent=parent,
                )
                self.destroy()
                return

        # Use the original logo at native 96x96 size in a clean branded header.
        header = tk.Frame(self, bg="#0B182A", padx=12, pady=10)
        header.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        logo_path = _resource_path(Path("assets") / "mysqlidle-logo.png")
        self.logo_source_image = None
        self.logo_image = None
        if logo_path.is_file():
            try:
                self.logo_source_image = tk.PhotoImage(file=str(logo_path))
                self.logo_image = self.logo_source_image
                tk.Label(
                    header, image=self.logo_image, bg="#0B182A", bd=0,
                    highlightthickness=0,
                ).pack(side=tk.LEFT, padx=(0, 14))
            except (tk.TclError, OSError):
                self.logo_image = None
                self.logo_source_image = None

        header_copy = tk.Frame(header, bg="#0B182A", bd=0, highlightthickness=0)
        header_copy.pack(side=tk.LEFT, fill=tk.Y, expand=True, pady=(12, 0))
        tk.Label(
            header_copy, text="Connect to MySQL", bg="#0B182A", fg="#FFFFFF",
            font=("Segoe UI", 16, "bold"), anchor="w",
        ).pack(anchor="w")
        tk.Label(
            header_copy, text="MySQL IDLE desktop workspace", bg="#0B182A",
            fg="#B9C8DD", font=("Segoe UI", 10), anchor="w",
        ).pack(anchor="w", pady=(5, 0))
        tk.Frame(self, bg="#DCE5F1", height=1, bd=0).grid(
            row=1, column=0, columnspan=3, sticky="ew", pady=(0, 12)
        )

        row = 2
        self.master_password_entry = None
        self.master_password_confirm_entry = None
        self.first_master_setup = self.require_master_password and self.password_record is None
        if self.require_master_password:
            access = tk.LabelFrame(
                self, text="MySQL IDLE access", bg="white", padx=10, pady=8
            )
            access.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(0, 10))
            row += 1

            master_label = (
                "Create master password" if self.first_master_setup else "Master password"
            )
            tk.Label(access, text=master_label, bg="white", anchor="e").grid(
                row=0, column=0, sticky="e", padx=(0, 10), pady=4
            )
            self.master_password_var = tk.StringVar()
            self.master_password_entry = ttk.Entry(
                access, textvariable=self.master_password_var, width=30, show="*"
            )
            self.master_password_entry.grid(row=0, column=1, sticky="ew", pady=4)

            visible = tk.BooleanVar(value=False)
            ttk.Checkbutton(
                access, text="Show", variable=visible,
                command=lambda e=self.master_password_entry, v=visible: e.configure(
                    show="" if v.get() else "*"
                ),
            ).grid(row=0, column=2, sticky="w", padx=(8, 0), pady=4)

            if self.first_master_setup:
                # Place confirmation immediately below the first entry so the
                # two-password setup reads as one clear, sequential step.
                tk.Label(access, text="Confirm master password", bg="white", anchor="e").grid(
                    row=1, column=0, sticky="e", padx=(0, 10), pady=4
                )
                self.master_password_confirm_var = tk.StringVar()
                self.master_password_confirm_entry = ttk.Entry(
                    access, textvariable=self.master_password_confirm_var, width=26, show="*"
                )
                self.master_password_confirm_entry.grid(row=1, column=1, sticky="ew", pady=4)
                confirm_visible = tk.BooleanVar(value=False)
                ttk.Checkbutton(
                    access, text="Show", variable=confirm_visible,
                    command=lambda e=self.master_password_confirm_entry, v=confirm_visible:
                        e.configure(show="" if v.get() else "*"),
                ).grid(row=1, column=2, sticky="w", padx=(8, 0), pady=4)
                tk.Label(
                    access,
                    text=f"Use at least {MIN_MASTER_PASSWORD_LENGTH} characters and confirm it below. Your master password unlocks the app and encrypts the MySQL login entered below.",
                    bg="white", fg="#475569", wraplength=390, justify=tk.LEFT,
                ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(4, 2))
            else:
                tk.Label(
                    access,
                    text="Enter the master password to unlock this app. It is verified locally and is not sent to MySQL.",
                    bg="white", fg="#475569", wraplength=390, justify=tk.LEFT,
                ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 0))
                ttk.Button(
                    access, text="Forgot master password? Reset local access",
                    command=self._reset_master_password,
                ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(7, 0))
            access.columnconfigure(1, weight=1)

        tk.Label(
            self, text="MySQL connection", bg="white", fg="#0b182a",
            font=("Segoe UI", 10, "bold"),
        ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(0, 4))
        row += 1

        self.connection_profiles = sanitize_connection_profiles(
            load_config().get("connection_profiles", [])
        )
        self.profile_choice_var = tk.StringVar()
        self.profile_name_var = tk.StringVar()
        profile_frame = tk.LabelFrame(
            self, text="Saved connection profiles", bg="white", padx=8, pady=6
        )
        profile_frame.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(0, 7))
        self.profile_combo = ttk.Combobox(
            profile_frame, textvariable=self.profile_choice_var, state="readonly",
            width=21, values=tuple(item["name"] for item in self.connection_profiles),
        )
        self.profile_combo.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(
            profile_frame, text="Load", command=self._load_connection_profile
        ).grid(row=0, column=1, padx=3)
        ttk.Entry(
            profile_frame, textvariable=self.profile_name_var, width=17
        ).grid(row=0, column=2, padx=(8, 4))
        ttk.Button(
            profile_frame, text="Save profile", command=self._save_connection_profile
        ).grid(row=0, column=3, padx=3)
        ttk.Button(
            profile_frame, text="Delete", command=self._delete_connection_profile
        ).grid(row=0, column=4, padx=3)
        tk.Label(
            profile_frame,
            text="Profiles store server details only. The selected MySQL login is protected separately by your master password.",
            bg="white", fg="#64748B", anchor="w", justify=tk.LEFT, wraplength=470,
        ).grid(row=1, column=0, columnspan=5, sticky="w", pady=(5, 0))
        profile_frame.columnconfigure(0, weight=1)
        row += 1

        for offset, (label, key, secret) in enumerate(self.FIELDS):
            grid_row = row + offset
            tk.Label(self, text=label, bg="white", anchor="e").grid(
                row=grid_row, column=0, sticky="e", padx=(0, 10), pady=4
            )
            var = tk.StringVar(value=str(defaults.get(key, "")))
            entry = ttk.Entry(self, textvariable=var, width=30, show="*" if secret else "")
            entry.grid(row=grid_row, column=1, pady=4)
            self.vars[key] = var
            entries[key] = entry
            if secret:
                visible = tk.BooleanVar(value=False)
                ttk.Checkbutton(
                    self,
                    text="Show",
                    variable=visible,
                    command=lambda e=entry, v=visible: e.configure(
                        show="" if v.get() else "*"
                    ),
                ).grid(row=grid_row, column=2, sticky="w", padx=(8, 0), pady=4)
            elif key == "ssl_ca":
                ttk.Button(
                    self,
                    text="Browse…",
                    command=lambda v=var: self._browse_ca(v),
                ).grid(row=grid_row, column=2, sticky="w", padx=(8, 0), pady=4)

        # Optional CA/TLS controls are folded away for a smaller startup dialog.
        self.vars["ssl_ca"] = tk.StringVar(value=str(defaults.get("ssl_ca", "")))
        self.tls_verify = tk.BooleanVar(
            value=bool(defaults.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY))
        )
        self.advanced_open = bool(self.tls_verify.get() or self.vars["ssl_ca"].get().strip())
        self.advanced_caption = tk.StringVar()
        self.advanced_toggle = ttk.Button(
            self, textvariable=self.advanced_caption, command=self._toggle_advanced_tls
        )
        self.advanced_toggle_row = row + len(self.FIELDS)
        self.advanced_toggle.grid(
            row=self.advanced_toggle_row, column=0, columnspan=3,
            sticky="w", pady=(4, 0),
        )

        self.advanced_row = self.advanced_toggle_row + 1
        self.advanced_tls_frame = tk.Frame(self, bg="white", padx=2, pady=4)
        tk.Label(
            self.advanced_tls_frame, text="MySQL CA certificate (optional)",
            bg="white", fg="#334155", anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ca_entry = ttk.Entry(self.advanced_tls_frame, textvariable=self.vars["ssl_ca"], width=24)
        ca_entry.grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Button(
            self.advanced_tls_frame, text="Browse…",
            command=lambda v=self.vars["ssl_ca"]: self._browse_ca(v),
        ).grid(row=0, column=2, sticky="w", padx=(6, 0), pady=3)
        ttk.Checkbutton(
            self.advanced_tls_frame, text="Verify MySQL server certificate",
            variable=self.tls_verify,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(5, 2))
        tk.Label(
            self.advanced_tls_frame,
            text="Certificate verification is optional and off by default for compatibility with local/self-signed servers.",
            bg="white", fg="#64748B", anchor="w", justify=tk.LEFT, wraplength=390,
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(0, 2))
        self.advanced_tls_frame.columnconfigure(1, weight=1)

        buttons = tk.Frame(self, bg="white")
        self.connect_buttons = buttons
        ttk.Button(buttons, text="Connect", command=self.on_ok).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=8)
        self.connect_button_row = self.advanced_row + (1 if self.advanced_open else 0)
        if self.advanced_open:
            self.advanced_tls_frame.grid(
                row=self.advanced_row, column=0, columnspan=3, sticky="ew", pady=(2, 2)
            )
        self.connect_buttons.grid(
            row=self.connect_button_row, column=0, columnspan=3, sticky="e", pady=(8, 0)
        )
        self._update_advanced_caption()

        self.bind("<Return>", lambda e: self.on_ok())
        self.bind("<Escape>", lambda e: self.destroy())
        if self.require_master_password and self.master_password_entry is not None:
            self.master_password_entry.focus_set()
        else:
            entries["password" if defaults.get("user") else "user"].focus_set()

        self.columnconfigure(1, weight=1)
        self.update_idletasks()
        self._center_on_screen()
        if parent.winfo_viewable():
            self.transient(parent)
        self.wait_visibility()
        self.grab_set()
        parent.wait_window(self)

    def _refresh_connection_profiles(self, selected=None):
        self.connection_profiles = sanitize_connection_profiles(self.connection_profiles)
        names = tuple(item["name"] for item in self.connection_profiles)
        self.profile_combo.configure(values=names)
        if selected and selected in names:
            self.profile_choice_var.set(selected)
        elif self.profile_choice_var.get() not in names:
            self.profile_choice_var.set("")

    def _save_connection_profile(self):
        name = self.profile_name_var.get().strip()
        if not name or len(name) > MAX_CONNECTION_PROFILE_NAME:
            messagebox.showwarning(
                "Connection profile",
                "Enter a profile name containing 1 to 48 characters.",
                parent=self,
            )
            return
        try:
            port = int(self.vars["port"].get().strip())
        except (TypeError, ValueError):
            messagebox.showwarning("Connection profile", "Port must be a number from 1 to 65535.", parent=self)
            return
        if not 1 <= port <= 65535:
            messagebox.showwarning("Connection profile", "Port must be a number from 1 to 65535.", parent=self)
            return
        existing = next(
            (item for item in self.connection_profiles if item["name"].casefold() == name.casefold()),
            None,
        )
        if existing and not messagebox.askyesno(
            "Replace connection profile?",
            f"Replace the saved profile '{existing['name']}'? Its stored settings do not include a password.",
            parent=self,
        ):
            return
        profile = {
            "name": name,
            "host": self.vars["host"].get().strip(),
            "port": port,
            "user": self.vars["user"].get().strip(),
            "database": self.vars["database"].get().strip(),
            "ssl_ca": self.vars["ssl_ca"].get().strip(),
            "tls_verify": bool(self.tls_verify.get()),
        }
        if not profile["host"]:
            messagebox.showwarning("Connection profile", "Host cannot be empty.", parent=self)
            return
        profiles = [item for item in self.connection_profiles if item["name"].casefold() != name.casefold()]
        if existing is None and len(profiles) >= MAX_CONNECTION_PROFILES:
            messagebox.showwarning(
                "Connection profile",
                f"Only {MAX_CONNECTION_PROFILES} connection profiles can be saved.",
                parent=self,
            )
            return
        profiles.append(profile)
        cfg = load_config()
        cfg["connection_profiles"] = sanitize_connection_profiles(profiles)
        save_config(cfg)
        self.connection_profiles = cfg["connection_profiles"]
        self._refresh_connection_profiles(name)
        self.profile_name_var.set(name)
        messagebox.showinfo(
            "Connection profile saved",
            "The profile stores connection details only. The MySQL account password is stored separately in the encrypted credential vault after a successful connection.",
            parent=self,
        )

    def _load_connection_profile(self):
        name = self.profile_choice_var.get()
        profile = next(
            (item for item in self.connection_profiles if item["name"] == name),
            None,
        )
        if profile is None:
            return
        for key in ("host", "port", "user", "database", "ssl_ca"):
            self.vars[key].set(str(profile.get(key, "")))
        self.vars["password"].set("")
        self.tls_verify.set(bool(profile.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY)))
        should_open = bool(self.tls_verify.get() or self.vars["ssl_ca"].get().strip())
        if should_open != self.advanced_open:
            self._toggle_advanced_tls()
        self.profile_name_var.set(name)

    def _delete_connection_profile(self):
        name = self.profile_choice_var.get()
        if not name:
            return
        if not messagebox.askyesno(
            "Delete connection profile?",
            f"Delete '{name}' from local settings? This does not affect MySQL accounts or databases.",
            parent=self,
        ):
            return
        profiles = [item for item in self.connection_profiles if item["name"] != name]
        cfg = load_config()
        cfg["connection_profiles"] = sanitize_connection_profiles(profiles)
        save_config(cfg)
        self.connection_profiles = cfg["connection_profiles"]
        self.profile_choice_var.set("")
        self.profile_name_var.set("")
        self._refresh_connection_profiles()

    def _reset_master_password(self):
        """Offer an explicit local-account recovery without touching MySQL."""
        if not messagebox.askyesno(
            "Reset MySQL IDLE master password?",
            "This resets only the local MySQL IDLE app lock. It does NOT change, "
            "read, or reset any MySQL account password or database.\n\n"
            "The current salted verifier and any existing encrypted MySQL credential vault will be preserved as timestamped backups. "
            "The old vault is encrypted with the old master password, so you must enter the MySQL account password again "
            "after creating a new master password.\n\n"
            "Anyone with access to this Windows account can perform this local reset. Continue?",
            icon="warning", parent=self,
        ):
            return
        try:
            credential_backup = backup_encrypted_mysql_credentials(MYSQL_CREDENTIALS_PATH)
            backup = backup_password_record(MASTER_PASSWORD_PATH)
        except (OSError, ValueError) as exc:
            logging.exception("Could not back up the master-password verifier")
            messagebox.showerror(
                "Master password reset failed",
                "The existing verifier was not changed.\n\n" + str(exc),
                parent=self,
            )
            return
        logging.warning(
            "Local master-password reset requested; verifier backup=%s, encrypted MySQL credential backup=%s",
            backup, credential_backup,
        )
        messagebox.showinfo(
            "Local access reset",
            "The previous verifier and any existing encrypted credential vault were safely backed up. Restart MySQL IDLE and create "
            "a new master password, then enter your MySQL account password again to create a new vault. "
            "Your MySQL account and databases are unchanged.",
            parent=self,
        )
        self.destroy()

    def _update_advanced_caption(self):
        marker = "▾" if self.advanced_open else "▸"
        self.advanced_caption.set(f"{marker} Advanced connection security")

    def _toggle_advanced_tls(self):
        self.advanced_open = not self.advanced_open
        self._update_advanced_caption()
        if self.advanced_open:
            self.advanced_tls_frame.grid(
                row=self.advanced_row, column=0, columnspan=3, sticky="ew", pady=(2, 2)
            )
            self.connect_buttons.grid_configure(row=self.advanced_row + 1)
        else:
            self.advanced_tls_frame.grid_remove()
            self.connect_buttons.grid_configure(row=self.advanced_row)
        self.update_idletasks()
        self._center_on_screen()

    def _center_on_screen(self):
        self.update_idletasks()
        if self.master.winfo_viewable():
            x = self.master.winfo_rootx() + (self.master.winfo_width() - self.winfo_width()) // 2
            y = self.master.winfo_rooty() + (self.master.winfo_height() - self.winfo_height()) // 3
        else:
            x = (self.winfo_screenwidth() - self.winfo_width()) // 2
            y = (self.winfo_screenheight() - self.winfo_height()) // 2
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

    def _browse_ca(self, variable):
        selected = filedialog.askopenfilename(
            parent=self,
            title="Select MySQL CA certificate",
            filetypes=[("PEM certificates", "*.pem *.crt *.cer"), ("All files", "*.*")],
        )
        if selected:
            variable.set(selected)

    def on_ok(self):
        # Validate the non-secret connection fields before creating a master-password
        # record, so a simple port typo cannot leave the first-run form half-configured.
        values = {k: (v.get() if k == "password" else v.get().strip()) for k, v in self.vars.items()}
        values["tls_verify"] = bool(self.tls_verify.get())
        values["host"] = values["host"] or "localhost"
        try:
            values["port"] = int(values["port"] or 3306)
            if not 1 <= values["port"] <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "Invalid port", "Port must be an integer from 1 to 65535.", parent=self
            )
            return

        if self.require_master_password:
            master_password = self.master_password_var.get()
            if self.password_record is None:
                if not MIN_MASTER_PASSWORD_LENGTH <= len(master_password) <= 1024:
                    messagebox.showerror(
                        "Invalid master password",
                        f"Use between {MIN_MASTER_PASSWORD_LENGTH} and 1024 characters.",
                        parent=self,
                    )
                    self.master_password_entry.focus_set()
                    return
                confirmation = self.master_password_confirm_var.get()
                if master_password != confirmation:
                    messagebox.showerror(
                        "Passwords do not match",
                        "Enter the same master password in both master-password fields.",
                        parent=self,
                    )
                    self.master_password_confirm_entry.focus_set()
                    return
                try:
                    self.password_record = save_password_record(
                        MASTER_PASSWORD_PATH, master_password
                    )
                except (OSError, ValueError) as exc:
                    logging.exception("Could not save the MySQL IDLE master-password verifier")
                    messagebox.showerror(
                        "Could not save master password",
                        "MySQL IDLE cannot connect without saving the master-password verifier.\n\n"
                        + str(exc),
                        parent=self,
                    )
                    return
            elif not verify_password(master_password, self.password_record):
                self.master_attempts += 1
                remaining = 5 - self.master_attempts
                if remaining > 0:
                    messagebox.showerror(
                        "Incorrect master password",
                        f"The password did not match. {remaining} attempt(s) remain for this launch.",
                        parent=self,
                    )
                    self.master_password_entry.focus_set()
                else:
                    messagebox.showerror(
                        "Access denied",
                        "MySQL IDLE will close after five incorrect master-password attempts.",
                        parent=self,
                    )
                    self.destroy()
                return
            self.master_authenticated = True
            vault_master_password = master_password
        else:
            vault_master_password = self.credential_master_password

        try:
            if self.credential_key is not None and self.credential_salt is not None:
                self.encrypted_credentials = encrypt_mysql_credentials_with_key(
                    self.credential_key, self.credential_salt, values
                )
            elif vault_master_password:
                (
                    self.encrypted_credentials,
                    self.credential_key,
                    self.credential_salt,
                ) = encrypt_mysql_credentials(vault_master_password, values)
        except (TypeError, ValueError) as exc:
            messagebox.showerror(
                "Could not protect MySQL credentials",
                "The MySQL login could not be encrypted for secure reuse. "
                "The connection was not started.\n\n" + str(exc),
                parent=self,
            )
            return
        finally:
            self.credential_master_password = None

        if self.master_password_var is not None:
            self.master_password_var.set("")
        if self.master_password_confirm_var is not None:
            self.master_password_confirm_var.set("")
        if "password" in self.vars:
            self.vars["password"].set("")
        self.result = values
        self.destroy()


class MasterPasswordDialog(tk.Toplevel):
    """Unlock the desktop; collect a one-time MySQL password only when no vault exists."""

    def __init__(self, parent, password_record, *, require_mysql_password=False):
        super().__init__(parent, bg="white", padx=16, pady=14)
        self.title("Unlock MySQL IDLE")
        _apply_window_icon(self)
        self.resizable(False, False)
        self.password_record = password_record
        self.authenticated = False
        self.master_password = None
        self.mysql_password_required = bool(require_mysql_password)
        self.mysql_password = None
        self.attempts = 0
        self.password_var = tk.StringVar()
        self.mysql_password_var = tk.StringVar()
        self.password_entry = None
        self.mysql_password_entry = None

        header = tk.Frame(self, bg="#0B182A", padx=14, pady=12)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        logo_path = _resource_path(Path("assets") / "mysqlidle-logo.png")
        self.logo_source_image = None
        self.logo_image = None
        if logo_path.is_file():
            try:
                self.logo_source_image = tk.PhotoImage(file=str(logo_path))
                self.logo_image = self.logo_source_image
                tk.Label(
                    header, image=self.logo_image, bg="#0B182A", bd=0,
                    highlightthickness=0,
                ).pack(side=tk.LEFT, padx=(0, 12))
            except (tk.TclError, OSError):
                self.logo_source_image = None
                self.logo_image = None

        copy = tk.Frame(header, bg="#0B182A")
        copy.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, pady=(5, 0))
        tk.Label(
            copy, text="Welcome back", bg="#0B182A", fg="#FFFFFF",
            font=("Segoe UI", 16, "bold"), anchor="w",
        ).pack(anchor="w")
        tk.Label(
            copy, text="Unlock your MySQL IDLE workspace", bg="#0B182A",
            fg="#B9C8DD", font=("Segoe UI", 9), anchor="w",
        ).pack(anchor="w", pady=(3, 0))

        tk.Label(
            self, text="Master password", bg="white", fg="#172033",
            font=("Segoe UI", 10, "bold"), anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(0, 5))
        password_row = ttk.Frame(self)
        password_row.grid(row=2, column=0, sticky="ew")
        self.password_entry = ttk.Entry(
            password_row, textvariable=self.password_var, width=36, show="*"
        )
        self.password_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        visible = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            password_row, text="Show", variable=visible,
            command=lambda: self.password_entry.configure(
                show="" if visible.get() else "*"
            ),
        ).pack(side=tk.LEFT, padx=(8, 0))

        if self.mysql_password_required:
            tk.Label(
                self, text="MySQL account password", bg="white", fg="#172033",
                font=("Segoe UI", 10, "bold"), anchor="w",
            ).grid(row=3, column=0, sticky="w", pady=(10, 5))
            mysql_row = ttk.Frame(self)
            mysql_row.grid(row=4, column=0, sticky="ew")
            self.mysql_password_entry = ttk.Entry(
                mysql_row, textvariable=self.mysql_password_var, width=36, show="*"
            )
            self.mysql_password_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
            mysql_visible = tk.BooleanVar(value=False)
            ttk.Checkbutton(
                mysql_row, text="Show", variable=mysql_visible,
                command=lambda: self.mysql_password_entry.configure(
                    show="" if mysql_visible.get() else "*"
                ),
            ).pack(side=tk.LEFT, padx=(8, 0))
            tk.Label(
                self,
                text="One-time setup: this MySQL password will be encrypted with your master password after a successful connection.",
                bg="white", fg="#64748B", wraplength=400, justify=tk.LEFT,
            ).grid(row=5, column=0, sticky="w", pady=(8, 10))
            reset_row = 6
        else:
            tk.Label(
                self,
                text="This unlocks the desktop app and decrypts your saved MySQL login.",
                bg="white", fg="#64748B", wraplength=400, justify=tk.LEFT,
            ).grid(row=3, column=0, sticky="w", pady=(8, 10))
            reset_row = 4

        ttk.Button(
            self, text="Forgot master password? Reset local access",
            command=self._reset_master_password,
        ).grid(row=reset_row, column=0, sticky="w", pady=(0, 10))

        buttons = ttk.Frame(self)
        buttons.grid(row=reset_row + 1, column=0, sticky="e")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(buttons, text="Unlock", command=self.unlock).pack(side=tk.RIGHT)

        self.bind("<Return>", lambda _event: self.unlock())
        self.bind("<Escape>", lambda _event: self.destroy())
        self.columnconfigure(0, weight=1)
        self.update_idletasks()
        x = (self.winfo_screenwidth() - self.winfo_width()) // 2
        y = (self.winfo_screenheight() - self.winfo_height()) // 2
        self.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        self.password_entry.focus_set()
        self.wait_visibility()
        self.grab_set()
        parent.wait_window(self)

    def unlock(self):
        candidate = self.password_var.get()
        if verify_password(candidate, self.password_record):
            self.authenticated = True
            self.master_password = candidate
            self.mysql_password = (
                self.mysql_password_var.get() if self.mysql_password_required else None
            )
            self.password_var.set("")
            self.mysql_password_var.set("")
            self.destroy()
            return

        self.attempts += 1
        remaining = 5 - self.attempts
        if remaining > 0:
            messagebox.showerror(
                "Incorrect master password",
                f"The password did not match. {remaining} attempt(s) remain for this launch.",
                parent=self,
            )
            self.password_var.set("")
            if self.mysql_password_required:
                self.mysql_password_var.set("")
            self.password_entry.focus_set()
        else:
            messagebox.showerror(
                "Access denied",
                "MySQL IDLE will close after five incorrect master-password attempts.",
                parent=self,
            )
            self.destroy()

    def _reset_master_password(self):
        """Explicitly back up the local verifier before allowing first-run setup again."""
        if not messagebox.askyesno(
            "Reset MySQL IDLE master password?",
            "This resets only the local MySQL IDLE app lock. It does NOT change, read, "
            "or reset any MySQL account password or database.\n\n"
            "The current salted verifier and any existing encrypted MySQL credential vault will be preserved as timestamped backups. "
            "The old vault is encrypted with the old master password, so you must enter the MySQL account password again "
            "after creating a new master password.\n\n"
            "Anyone with access to this Windows account can perform this local reset. Continue?",
            icon="warning", parent=self,
        ):
            return
        try:
            credential_backup = backup_encrypted_mysql_credentials(MYSQL_CREDENTIALS_PATH)
            backup = backup_password_record(MASTER_PASSWORD_PATH)
        except (OSError, ValueError) as exc:
            logging.exception("Could not back up the master-password verifier")
            messagebox.showerror(
                "Master password reset failed",
                "The existing verifier was not changed.\n\n" + str(exc),
                parent=self,
            )
            return
        logging.warning(
            "Local master-password reset requested; verifier backup=%s, encrypted MySQL credential backup=%s",
            backup, credential_backup,
        )
        messagebox.showinfo(
            "Local access reset",
            "The previous verifier and any existing encrypted credential vault were safely backed up. Restart MySQL IDLE and create "
            "a new master password, then enter your MySQL account password again to create a new vault. "
            "Your MySQL account and databases are unchanged.",
            parent=self,
        )
        self.destroy()


# --------------------------------------------------------------------------
# Serialized database worker
# --------------------------------------------------------------------------

class DatabaseWorker(threading.Thread):
    """Own the MySQL connection off the UI thread and stream result sets to disk."""

    def __init__(self, events, governor=None):
        super().__init__(name="mysql-idle-db", daemon=True)
        self.events = events
        self.governor = governor or FeatureGovernor()
        self.jobs = queue.Queue()
        self.conn = None
        self.conn_info = {}
        self.current_db = None
        self.identifiers = set()
        self.schema_completion = {"database": None, "tables": [], "columns_by_table": {}}
        self._credentials = None  # In-memory only; never written to the config file.
        self._active_lock = threading.Lock()
        self._active_thread_id = None
        self._active_workspace_request_id = None
        self._cancelled_workspace_request_id = None
        self._temp_dir = tempfile.TemporaryDirectory(prefix="mysql_idle_results_")
        _mark_temp_directory(self._temp_dir.name)
        self.start()

    def submit(self, kind, payload=None):
        self.jobs.put((kind, payload))

    def emit(self, kind, *payload):
        self.events.put((kind, *payload))

    def output(self, message, tag=None):
        self.emit("output", str(message), tag)

    def run(self):
        while True:
            kind, payload = self.jobs.get()
            try:
                if kind == "shutdown":
                    break
                if kind == "connect":
                    self._connect(payload)
                elif kind == "disconnect":
                    self._disconnect()
                elif kind == "query":
                    workspace_request_id = payload.get("workspace_request_id") if isinstance(payload, dict) else None
                    query_payload = dict(payload or {})
                    query_payload.pop("workspace_request_id", None)
                    if workspace_request_id:
                        with self._active_lock:
                            self._active_workspace_request_id = str(workspace_request_id)
                            self._cancelled_workspace_request_id = None
                        self.emit("workspace_query_started", workspace_request_id)
                    try:
                        try:
                            outcome = self._run_query_batch(**query_payload)
                        except Exception:
                            if workspace_request_id:
                                self.emit("workspace_query_done", workspace_request_id, {
                                    "success": False, "completed": 0,
                                    "total": len(query_payload.get("statements", [])),
                                    "elapsed": 0.0,
                                })
                            raise
                        if workspace_request_id:
                            self.emit("workspace_query_done", workspace_request_id, outcome or {
                                "success": False, "completed": 0,
                                "total": len(query_payload.get("statements", [])),
                                "elapsed": 0.0,
                            })
                    finally:
                        if workspace_request_id:
                            with self._active_lock:
                                if self._active_workspace_request_id == str(workspace_request_id):
                                    self._active_workspace_request_id = None
                                if self._cancelled_workspace_request_id == str(workspace_request_id):
                                    self._cancelled_workspace_request_id = None
                elif kind == "script":
                    self._run_script(**payload)
                elif kind == "autocommit":
                    self._set_autocommit(payload)
                elif kind == "transaction":
                    self._transaction(payload)
                elif kind == "refresh":
                    self._refresh_state()
                elif kind == "explain":
                    self._explain_query(payload)
                elif kind == "dashboard":
                    self._load_database_dashboard()
                elif kind == "schema":
                    self._load_schema_snapshot()
                elif kind == "schema_diagram":
                    self._load_schema_snapshot(diagram=True)
                elif kind == "backup":
                    self._backup_database(payload)
                elif kind == "schema_compare":
                    self._compare_schemas(payload)
                elif kind == "compare_results":
                    details_path = payload.get("details_path")
                    try:
                        report = compare_result_spools(
                            payload["reference"], payload["current"],
                            payload.get("key_columns"),
                            details_csv_path=details_path,
                        )
                    except Exception:
                        if details_path:
                            try:
                                os.unlink(details_path)
                            except OSError:
                                pass
                        raise
                    self.emit("result_comparison", report)
            except Exception as exc:
                logging.exception("Database worker operation %s failed", kind)
                self.output(fmt_error(exc) + "\n", "error")
            finally:
                self.jobs.task_done()
                if kind != "shutdown":
                    self.emit("task_done")
            if kind == "shutdown":
                break
        self._close_connection(emit_state=False)
        try:
            self._temp_dir.cleanup()
        except OSError:
            pass

    def _emit_connection_state(self):
        self.emit(
            "connection_state", self.conn is not None, dict(self.conn_info),
            self.current_db, set(self.identifiers),
        )

    def _connect(self, params):
        host = params.get("host") or "localhost"
        port = int(params.get("port") or 3306)
        user = params.get("user") or ""
        password = params.get("password") or ""
        database = params.get("database") or None
        autocommit = bool(params.get("autocommit", True))
        ssl_ca = str(params.get("ssl_ca") or "").strip()
        tls_verify = bool(params.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY))
        # A CA file is relevant only when certificate verification is explicitly
        # enabled. Ignore stale/optional CA paths in the default compatibility mode.
        if tls_verify and ssl_ca and not os.path.isfile(ssl_ca):
            self.output("MySQL CA certificate file was not found.\n", "error")
            return
        connection_options = {
            "host": host, "port": port, "user": user, "password": password,
            "database": database, "charset": "utf8mb4", "autocommit": autocommit,
            "connect_timeout": 10, "read_timeout": 60, "write_timeout": 10,
        }
        if tls_verify:
            connection_options.update(ssl_verify_cert=True, ssl_verify_identity=True)
            if ssl_ca:
                connection_options["ssl_ca"] = ssl_ca
        self.output(f"Connecting to {user}@{host}:{port} ...\n", "info")
        try:
            new_conn = pymysql.connect(**connection_options)
        except Exception as exc:
            self.output(fmt_error(exc) + "\n", "error")
            return

        old_conn = self.conn
        self.conn = new_conn
        if old_conn is not None:
            try:
                old_conn.close()
            except Exception:
                pass
        self._credentials = {
            "host": host, "port": port, "user": user, "password": password,
            "ssl_ca": ssl_ca, "tls_verify": tls_verify,
        }
        self.conn_info = {
            "host": host, "port": port, "user": user, "database": database or "",
            "ssl_ca": ssl_ca, "tls_verify": tls_verify,
        }
        self.current_db = database
        self.identifiers = set()
        self._emit_connection_state()
        self.emit("connect_success", params.get("encrypted_credentials"))
        self.output(f"Connected. Server version: {new_conn.get_server_info()}\n", "ok")
        self._refresh_state()

    def _close_connection(self, emit_state=True):
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        self.conn_info = {}
        self.current_db = None
        self.identifiers = set()
        self.schema_completion = {"database": None, "tables": [], "columns_by_table": {}}
        self.emit("schema_completion", self.schema_completion)
        self._credentials = None
        with self._active_lock:
            self._active_thread_id = None
            self._active_workspace_request_id = None
            self._cancelled_workspace_request_id = None
        if emit_state:
            self._emit_connection_state()

    def _disconnect(self):
        if self.conn is None:
            self.output("Not connected.\n", "info")
            return
        self._close_connection()
        self.output("Disconnected.\n", "info")

    @staticmethod
    def _csv_value(value):
        if value is None:
            return ""
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).decode("utf-8", "replace")
        return value

    @staticmethod
    def _preview_value(value):
        """Keep only bounded text in the in-memory preview, even for large BLOBs."""
        if value is None or isinstance(value, (int, float, Decimal)):
            return value
        if isinstance(value, (bytes, bytearray, memoryview)):
            length = len(value)
            prefix = bytes(value[:MAX_CELL_WIDTH]).decode("utf-8", "replace")
            return prefix[:MAX_CELL_WIDTH - 3] + "..." if length > MAX_CELL_WIDTH else prefix
        text = str(value)
        return text[:MAX_CELL_WIDTH - 3] + "..." if len(text) > MAX_CELL_WIDTH else text

    def _refresh_state(self):
        if self.conn is None:
            self.schema_completion = {"database": None, "tables": [], "columns_by_table": {}}
            self.emit("schema_completion", self.schema_completion)
            self._emit_connection_state()
            return
        try:
            names = set()
            table_names = []
            columns_by_table = {}
            with self.conn.cursor(pymysql.cursors.SSCursor) as cur:
                cur.execute("SELECT DATABASE()")
                row = cur.fetchone()
                self.current_db = row[0] if row else None

                cur.execute("SHOW DATABASES")
                while True:
                    batch = cur.fetchmany(FETCH_BATCH_SIZE)
                    if not batch:
                        break
                    for item in batch:
                        if len(names) < MAX_COMPLETION_IDENTIFIERS:
                            names.add(item[0])

                if self.current_db:
                    cur.execute(
                        "SELECT TABLE_NAME FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = DATABASE() ORDER BY TABLE_NAME"
                    )
                    while True:
                        batch = cur.fetchmany(FETCH_BATCH_SIZE)
                        if not batch:
                            break
                        for item in batch:
                            table_name = item[0]
                            if isinstance(table_name, str) and len(table_names) < MAX_COMPLETION_IDENTIFIERS:
                                table_names.append(table_name)
                                if len(names) < MAX_COMPLETION_IDENTIFIERS:
                                    names.add(table_name)

                    cur.execute(
                        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() ORDER BY TABLE_NAME, ORDINAL_POSITION"
                    )
                    identifier_count = len(names)
                    while True:
                        batch = cur.fetchmany(FETCH_BATCH_SIZE)
                        if not batch:
                            break
                        for item in batch:
                            table_name, column_name = item[0], item[1]
                            if not isinstance(table_name, str) or not isinstance(column_name, str):
                                continue
                            if table_name not in columns_by_table and len(columns_by_table) >= MAX_COMPLETION_IDENTIFIERS:
                                continue
                            columns = columns_by_table.setdefault(table_name, [])
                            if len(columns) < MAX_COMPLETION_IDENTIFIERS and identifier_count < MAX_COMPLETION_IDENTIFIERS:
                                columns.append(column_name)
                                if column_name not in names:
                                    names.add(column_name)
                                    identifier_count += 1

            self.identifiers = {name for name in names if isinstance(name, str)}
            self.schema_completion = {
                "database": self.current_db,
                "tables": table_names,
                "columns_by_table": columns_by_table,
            }
        except Exception as exc:
            self.schema_completion = {
                "database": self.current_db,
                "tables": [],
                "columns_by_table": {},
            }
            self.output(f"Could not refresh autocomplete metadata: {fmt_error(exc)}\n", "info")
        self.emit("schema_completion", self.schema_completion)
        self._emit_connection_state()

    def _explain_query(self, payload):
        """Run EXPLAIN only; the user's SELECT is never executed by this action."""
        if self.conn is None:
            self.output("Not connected. Use File > Connect... (Ctrl+N).\n", "error")
            return
        sql = payload.get("sql", "") if isinstance(payload, dict) else str(payload or "")
        explain_sql = build_explain_sql(sql)
        started = time.perf_counter()
        with self.conn.cursor() as cur:
            cur.execute(explain_sql)
            row = cur.fetchone()
        if not row:
            raise QueryIntelligenceError("The server returned an empty EXPLAIN plan.")
        analysis = summarize_explain_json(row[0])
        self.emit("explain_result", analysis, time.perf_counter() - started, sql)

    def _load_database_dashboard(self):
        """Collect a read-only database dashboard snapshot off the UI thread."""
        try:
            snapshot = collect_database_dashboard(self.conn, self.current_db)
        except Exception as exc:
            self.emit("database_dashboard_error", fmt_error(exc))
            return
        self.emit("database_dashboard_result", snapshot)

    def _load_schema_snapshot(self, diagram=False):
        """Read a bounded metadata snapshot from information_schema."""
        if self.conn is None:
            self.output("Not connected. Use File > Connect... (Ctrl+N).\n", "error")
            return
        database = self.current_db
        if not database:
            self.output("Select a database first, then open Schema Explorer.\n", "info")
            return
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_NAME, TABLE_TYPE, ENGINE, TABLE_ROWS "
                "FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s "
                "ORDER BY TABLE_NAME LIMIT %s",
                (database, MAX_SCHEMA_TABLES + 1),
            )
            tables = cur.fetchall()
            cur.execute(
                "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, "
                "COLUMN_KEY, COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME, ORDINAL_POSITION LIMIT %s",
                (database, MAX_SCHEMA_COLUMNS + 1),
            )
            columns = cur.fetchall()
            cur.execute(
                "SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, "
                "COLUMN_NAME, INDEX_TYPE FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX LIMIT %s",
                (database, MAX_SCHEMA_INDEX_ROWS + 1),
            )
            indexes = cur.fetchall()
            cur.execute(
                "SELECT TABLE_NAME, CONSTRAINT_NAME, COLUMN_NAME, ORDINAL_POSITION, "
                "REFERENCED_TABLE_SCHEMA, REFERENCED_TABLE_NAME, REFERENCED_COLUMN_NAME "
                "FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA=%s AND REFERENCED_TABLE_NAME IS NOT NULL "
                "ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION LIMIT %s",
                (database, MAX_SCHEMA_INDEX_ROWS + 1),
            )
            foreign_keys = cur.fetchall()
        snapshot = build_schema_snapshot(database, tables, columns, indexes, foreign_keys)
        self.emit("schema_diagram_result" if diagram else "schema_result", snapshot)

    def _backup_database(self, payload):
        """Export a logical backup on the serialized database worker thread."""
        if self.conn is None:
            raise RuntimeError("Not connected. Connect to MySQL before creating a backup.")
        database = str((payload or {}).get("database") or "")
        destination = str((payload or {}).get("path") or "")
        if not database or not destination:
            raise ValueError("A database and backup destination are required.")
        self.output(f"Starting logical backup of {database!r}...\n", "info")
        result = write_database_backup(
            self.conn,
            database,
            destination,
            data_cursor_class=pymysql.cursors.SSCursor,
            progress=lambda update: self.emit("backup_progress", update),
        )
        self.emit("backup_result", result)
        self.output(
            f"Backup complete: {result['tables']} table(s), {result['views']} view(s), "
            f"{result['rows']:,} row(s), {result['bytes']:,} bytes.\n",
            "ok",
        )

    def _read_schema_compare_metadata(self, database):
        """Read bounded table, column, index and foreign-key metadata only."""
        database_sql = quote_schema_identifier(str(database or ""))
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s",
                (database,),
            )
            if not cur.fetchone():
                raise SchemaComparisonError(
                    f"Database {database!r} does not exist or is not visible to this MySQL account."
                )
            cur.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' "
                "ORDER BY TABLE_NAME LIMIT %s",
                (database, MAX_COMPARE_TABLES + 1),
            )
            table_rows = cur.fetchall()
            if len(table_rows) > MAX_COMPARE_TABLES:
                raise SchemaComparisonError(
                    f"Database {database!r} exceeds the {MAX_COMPARE_TABLES:,}-table comparison limit."
                )
            tables = [str(row[0]) for row in table_rows]
            cur.execute(
                "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, "
                "EXTRA, COLUMN_KEY, CHARACTER_SET_NAME, COLLATION_NAME, GENERATION_EXPRESSION, COLUMN_COMMENT "
                "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s "
                "ORDER BY TABLE_NAME, ORDINAL_POSITION LIMIT %s",
                (database, MAX_COMPARE_COLUMNS + 1),
            )
            column_rows = cur.fetchall()
            cur.execute(
                "SELECT TABLE_NAME, INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, "
                "SUB_PART, COLLATION, INDEX_TYPE FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX LIMIT %s",
                (database, MAX_COMPARE_COLUMNS + 1),
            )
            index_rows = cur.fetchall()
            cur.execute(
                "SELECT k.TABLE_NAME, k.CONSTRAINT_NAME, k.COLUMN_NAME, k.ORDINAL_POSITION, "
                "k.REFERENCED_TABLE_SCHEMA, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, "
                "r.UPDATE_RULE, r.DELETE_RULE "
                "FROM information_schema.KEY_COLUMN_USAGE AS k "
                "LEFT JOIN information_schema.REFERENTIAL_CONSTRAINTS AS r "
                "ON r.CONSTRAINT_SCHEMA=k.CONSTRAINT_SCHEMA AND r.TABLE_NAME=k.TABLE_NAME "
                "AND r.CONSTRAINT_NAME=k.CONSTRAINT_NAME "
                "WHERE k.CONSTRAINT_SCHEMA=%s AND k.REFERENCED_TABLE_NAME IS NOT NULL "
                "ORDER BY k.TABLE_NAME, k.CONSTRAINT_NAME, k.ORDINAL_POSITION LIMIT %s",
                (database, MAX_COMPARE_COLUMNS + 1),
            )
            foreign_key_rows = cur.fetchall()
        if len(column_rows) > MAX_COMPARE_COLUMNS:
            raise SchemaComparisonError(
                f"Database {database!r} exceeds the {MAX_COMPARE_COLUMNS:,}-column comparison limit."
            )
        if len(index_rows) > MAX_COMPARE_COLUMNS:
            raise SchemaComparisonError(
                f"Database {database!r} exceeds the {MAX_COMPARE_COLUMNS:,}-index metadata-row comparison limit."
            )
        if len(foreign_key_rows) > MAX_COMPARE_COLUMNS:
            raise SchemaComparisonError(
                f"Database {database!r} exceeds the {MAX_COMPARE_COLUMNS:,}-foreign-key metadata-row comparison limit."
            )
        columns = {}
        for row in column_rows:
            table = str(row[0])
            columns.setdefault(table, []).append({
                "name": str(row[1]),
                "column_type": str(row[2] or ""),
                "nullable": str(row[3] or ""),
                "default": row[4],
                "extra": str(row[5] or ""),
                "key": str(row[6] or ""),
                "character_set": row[7],
                "collation": row[8],
                "generation_expression": row[9],
                "comment": row[10],
            })
        indexes = {}
        for row in index_rows:
            table, name = str(row[0]), str(row[1])
            key = (table, name)
            item = indexes.setdefault(key, {
                "table": table, "name": name, "unique": not bool(row[2]),
                "index_type": str(row[7] or ""),
                "columns": [],
            })
            item["columns"].append({
                "position": int(row[3] or 0), "column": row[4],
                "prefix_length": row[5], "collation": row[6],
            })
        foreign_keys = {}
        for row in foreign_key_rows:
            table, name = str(row[0]), str(row[1])
            key = (table, name)
            item = foreign_keys.setdefault(key, {
                "table": table, "name": name,
                "referenced_schema": str(row[4] or ""),
                "referenced_table": str(row[5] or ""),
                "referenced_columns": [],
                "columns": [],
                "update_rule": str(row[7] or ""),
                "delete_rule": str(row[8] or ""),
            })
            item["columns"].append({
                "position": int(row[3] or 0), "column": str(row[2] or ""),
            })
            item["referenced_columns"].append(str(row[6] or ""))
        return {
            "tables": tables, "columns": columns,
            "indexes": list(indexes.values()),
            "foreign_keys": list(foreign_keys.values()),
            "database_sql": database_sql,
        }

    def _compare_schemas(self, payload):
        """Read two schemas on the active connection and emit an additive SQL preview."""
        if self.conn is None:
            raise RuntimeError("Not connected. Connect to MySQL before comparing schemas.")
        source_database = str((payload or {}).get("source_database") or "")
        target_database = str((payload or {}).get("target_database") or "")
        if not source_database or not target_database:
            raise ValueError("Both source and target database names are required.")
        if source_database.casefold() == target_database.casefold():
            raise SchemaComparisonError("Choose two different database names to compare.")
        source = self._read_schema_compare_metadata(source_database)
        target = self._read_schema_compare_metadata(target_database)
        source_only = sorted(set(source["tables"]) - set(target["tables"]))
        create_statements = {}
        with self.conn.cursor() as cur:
            for table in source_only:
                cur.execute(
                    # Schema and table identifiers are validated and backtick-quoted.
                    f"SHOW CREATE TABLE {source['database_sql']}.{quote_schema_identifier(table)}"  # nosec B608
                )
                row = cur.fetchone()
                if row and len(row) > 1 and isinstance(row[1], str):
                    create_statements[table] = row[1]
        result = build_schema_comparison(
            source_database,
            target_database,
            source_tables=source["tables"],
            target_tables=target["tables"],
            source_columns=source["columns"],
            target_columns=target["columns"],
            source_create_statements=create_statements,
            source_indexes=[item for item in source["indexes"] if item["table"] in set(source["tables"]) & set(target["tables"])],
            target_indexes=[item for item in target["indexes"] if item["table"] in set(source["tables"]) & set(target["tables"])],
            source_foreign_keys=[item for item in source["foreign_keys"] if item["table"] in set(source["tables"]) & set(target["tables"])],
            target_foreign_keys=[item for item in target["foreign_keys"] if item["table"] in set(source["tables"]) & set(target["tables"])],
        )
        self.emit("schema_compare_result", result)

    def _workspace_cancel_pending(self):
        """Return whether the active workspace batch has an accepted cancel request."""
        lock = getattr(self, "_active_lock", None)
        if lock is None:
            return False
        with lock:
            request_id = getattr(self, "_active_workspace_request_id", None)
            return bool(
                request_id
                and getattr(self, "_cancelled_workspace_request_id", None) == request_id
            )

    def _run_query_batch(self, statements, stop_on_error=False, echo=False, script_name=None,
                         approved_statements=None):
        started = time.perf_counter()
        completed = 0
        total = len(statements)

        def summary(success, cancelled=False):
            return {
                "success": bool(success),
                "cancelled": bool(cancelled),
                "completed": completed,
                "total": total,
                "elapsed": max(0.0, time.perf_counter() - started),
            }

        if script_name:
            self.output(f"-- running {script_name}: {total} statement(s)\n", "info")
        if self.conn is None:
            self.output("Not connected. Use File > Connect... (Ctrl+N).\n", "error")
            return summary(False)

        # Bind approvals to this queued job (not shared global state), including
        # duplicate identical statements which each require their own confirmation.
        approved_expiries = {}
        for grant in approved_statements or ():
            try:
                approved_stmt, expires_at = grant
                expiry = float(expires_at)
            except (TypeError, ValueError):
                continue
            digest = self.governor._digest(approved_stmt)
            approved_expiries.setdefault(digest, []).append(expiry)

        for index, stmt in enumerate(statements, start=1):
            if self._workspace_cancel_pending():
                remaining = max(0, total - index + 1)
                self.output(
                    f"-- SQL Workspace execution cancelled before statement {index}; "
                    f"{remaining} remaining statement(s) were not started.\n",
                    "info",
                )
                return summary(False, cancelled=True)
            digest = self.governor._digest(stmt)
            grants = approved_expiries.get(digest, [])
            expires_at = grants.pop(0) if grants else 0.0
            if not grants:
                approved_expiries.pop(digest, None)
            externally_approved = expires_at > time.monotonic()
            policy = self.governor.check_sql(stmt, externally_approved=externally_approved)
            if policy["decision"] != "allow":
                self.output(
                    f"Feature Governance stopped statement {index}: {policy['reason']} "
                    f"(risk: {policy['risk']}; fingerprint: {self.governor.fingerprint(stmt)}).\n",
                    "error",
                )
                # Fail closed: a batch never continues after a policy stop.
                return summary(False)
            if echo:
                self.output(PS1 + stmt.rstrip().rstrip(";") + ";\n")
            ok = self._execute_statement(stmt)
            if not ok:
                if script_name:
                    self.output(
                        f"-- stopped at statement {index} of {total}\n", "error"
                    )
                if stop_on_error:
                    return summary(False, cancelled=self._workspace_cancel_pending())
            else:
                completed += 1
        if script_name:
            self.output(f"-- finished: {completed} statement(s) executed\n", "ok")
        return summary(completed == total)

    def _execute_statement(self, stmt):
        if self.conn is None:
            self.output("Not connected. Use File > Connect... (Ctrl+N).\n", "error")
            return False
        try:
            self.conn.ping(reconnect=False)
        except Exception as exc:
            self.output(f"Connection lost: {fmt_error(exc)}\n", "error")
            self._close_connection()
            return False

        started = time.perf_counter()
        spool_path = None
        try:
            with self.conn.cursor(pymysql.cursors.SSCursor) as cur:
                with self._active_lock:
                    active_request_id = getattr(self, "_active_workspace_request_id", None)
                    cancelled_request_id = getattr(self, "_cancelled_workspace_request_id", None)
                    if (
                        active_request_id
                        and cancelled_request_id == active_request_id
                    ):
                        # Cancellation won the lock before this statement was
                        # registered as active: do not dispatch SQL to MySQL.
                        return False
                    self._active_thread_id = int(self.conn.thread_id())
                try:
                    cur.execute(stmt)
                    if cur.description:
                        columns = [str(item[0]) for item in cur.description]
                        preview = []
                        row_count = 0
                        handle = tempfile.NamedTemporaryFile(
                            mode="w", newline="", encoding="utf-8-sig",
                            prefix="result_", suffix=".csv", dir=self._temp_dir.name,
                            delete=False,
                        )
                        spool_path = handle.name
                        try:
                            with handle:
                                writer = csv.writer(handle)
                                writer.writerow(columns)
                                while True:
                                    batch = cur.fetchmany(FETCH_BATCH_SIZE)
                                    if not batch:
                                        break
                                    for row in batch:
                                        row_count += 1
                                        if len(preview) < MAX_DISPLAY_ROWS:
                                            preview.append(tuple(self._preview_value(value) for value in row))
                                        writer.writerow([self._csv_value(value) for value in row])
                        except Exception:
                            try:
                                os.unlink(spool_path)
                            except OSError:
                                pass
                            spool_path = None
                            raise
                        elapsed = time.perf_counter() - started
                        self.emit("result", columns, preview, row_count, elapsed, spool_path)
                    elif re.match(r"\s*use\b", stmt, re.IGNORECASE):
                        self.output("Database changed\n", "ok")
                    else:
                        affected = cur.rowcount
                        elapsed = time.perf_counter() - started
                        self.output(
                            f"Query OK, {affected} row{'s' if affected != 1 else ''} "
                            f"affected ({elapsed:.2f} sec)\n", "ok"
                        )
                finally:
                    with self._active_lock:
                        self._active_thread_id = None
        except Exception as exc:
            if spool_path:
                try:
                    os.unlink(spool_path)
                except OSError:
                    pass
            self.output(fmt_error(exc) + "\n", "error")
            return False

        if re.match(r"\s*(use|create|drop|alter|rename)\b", stmt, re.IGNORECASE):
            self._refresh_state()
        return True

    def _run_script(self, statements, name, approved_statements=None):
        self._run_query_batch(
            statements, stop_on_error=True, echo=True, script_name=name,
            approved_statements=approved_statements,
        )

    def _set_autocommit(self, enabled):
        if enabled and self.governor.read_only:
            message = (
                "Feature Governance blocked enabling auto-commit in read-only mode because it can "
                "commit pending changes. Roll back the transaction or disable read-only mode first.\n"
            )
            self.governor.record_decision(
                "SET autocommit=1", "block", message.strip(), "transaction", "high"
            )
            self.output(message, "error")
            return
        if self.conn is not None:
            try:
                self.conn.autocommit(bool(enabled))
            except Exception as exc:
                self.output(fmt_error(exc) + "\n", "error")
                return
        self.output(f"Auto-commit is {'ON' if enabled else 'OFF'}.\n", "info")

    def _transaction(self, action):
        if action == "commit" and self.governor.read_only:
            message = "Feature Governance blocked COMMIT in read-only mode; use Rollback if changes should be discarded."
            self.governor.record_decision("COMMIT", "block", message, "transaction", "high")
            self.output(message + "\n", "error")
            return
        if self.conn is None:
            self.output("Not connected.\n", "error")
            return
        try:
            getattr(self.conn, action)()
            self.output(f"{action.capitalize()} OK.\n", "ok")
        except Exception as exc:
            self.output(fmt_error(exc) + "\n", "error")

    def request_cancel(self, silent=False, expected_request_id=None):
        """Request cancellation, optionally scoped to one SQL Workspace request."""
        thread = threading.Thread(
            target=self._cancel_active_query, args=(silent, expected_request_id),
            name="mysql-idle-cancel", daemon=True,
        )
        thread.start()
        return thread

    def _cancel_active_query(self, silent, expected_request_id=None):
        # Hold the lock until KILL QUERY completes, preventing a race where the
        # worker advances to the next statement on the same MySQL connection.
        # A workspace cancellation is bound to its request ID and also marks the
        # remainder of that batch as cancelled at the next statement boundary.
        with self._active_lock:
            active_request_id = self._active_workspace_request_id
            if expected_request_id is not None and active_request_id != expected_request_id:
                message = "The selected workspace query is no longer active; no other query was cancelled."
                self.emit("workspace_query_cancel_result", expected_request_id, False, message)
                return
            target_request_id = expected_request_id or active_request_id
            if target_request_id is not None:
                self._cancelled_workspace_request_id = target_request_id

            thread_id = self._active_thread_id
            credentials = dict(self._credentials or {})
            if not thread_id:
                if target_request_id is not None:
                    message = (
                        "Cancellation accepted. No statement is active at this instant; "
                        "remaining statements in this workspace batch will be skipped."
                    )
                    self.emit("workspace_query_cancel_result", target_request_id, True, message)
                elif not silent:
                    self.output("No running query to cancel.\n", "info")
                return
            if not credentials:
                message = (
                    "Cancellation accepted for the remaining workspace batch, but the active statement "
                    "could not be interrupted because control credentials are unavailable; it may finish normally."
                )
                if target_request_id is not None:
                    self.emit("workspace_query_cancel_result", target_request_id, True, message)
                elif not silent:
                    self.output(message + "\n", "error")
                return

            control = None
            try:
                control_options = {
                    "host": credentials["host"], "port": credentials["port"],
                    "user": credentials["user"], "password": credentials["password"],
                    "charset": "utf8mb4", "autocommit": True,
                    "connect_timeout": 5, "read_timeout": 5, "write_timeout": 5,
                }
                if credentials.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY):
                    control_options.update(ssl_verify_cert=True, ssl_verify_identity=True)
                    if credentials.get("ssl_ca"):
                        control_options["ssl_ca"] = credentials["ssl_ca"]
                control = pymysql.connect(**control_options)
                with control.cursor() as cur:
                    # Thread ID is converted to an integer before SQL construction.
                    cur.execute(f"KILL QUERY {int(thread_id)}")  # nosec B608
                message = (
                    "Cancellation accepted. MySQL KILL QUERY was sent; any remaining "
                    "statements in this workspace batch will be skipped."
                )
                if target_request_id is not None:
                    self.emit("workspace_query_cancel_result", target_request_id, True, message)
                elif not silent:
                    self.output(message + "\n", "info")
            except Exception as exc:
                message = (
                    "Cancellation accepted for the remaining workspace batch, but MySQL could not "
                    f"interrupt the active statement: {fmt_error(exc)}. It may finish normally."
                    if target_request_id is not None else f"Could not cancel query: {fmt_error(exc)}"
                )
                if target_request_id is not None:
                    self.emit("workspace_query_cancel_result", target_request_id, True, message)
                elif not silent:
                    self.output(message + "\n", "error")
            finally:
                if control is not None:
                    try:
                        control.close()
                    except Exception:
                        pass

    def shutdown(self):
        # Drop queued work so closing the app will not execute commands later.
        while True:
            try:
                self.jobs.get_nowait()
                self.jobs.task_done()
            except queue.Empty:
                break
        self.submit("shutdown")


# --------------------------------------------------------------------------
# Main application
# --------------------------------------------------------------------------

class MySQLIDLE:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        if not SAVE_HISTORY:
            self.cfg.pop("history", None)

        self.governor = FeatureGovernor(self.cfg.get("feature_policy", {}))
        self.events = queue.Queue()
        self.worker = DatabaseWorker(self.events, self.governor)
        self.connected = False
        self.master_authenticated = False
        self.startup_connect_pending = True
        self._startup_reveal_pending = False
        self._startup_retry_defaults = None
        self._pending_startup_connect_error = None
        self.conn_info = {}
        self.current_db = None
        self.identifiers = set()      # database / table / column names for Tab completion
        self.schema_completion = {"database": None, "tables": [], "columns_by_table": {}}
        self._workspace_execution_sequence = 0
        self._database_dashboard_window = None
        self._database_dashboard_pending = False
        self.pending = ""             # unfinished multi-line statement
        self.last_result = None       # {columns, row_count, path}; result rows are spooled to disk
        self.comparison_snapshot = None  # session-only copy of one result spool
        self.busy_count = 0
        self._closing = False
        self._persisted_connection = None
        self._credential_vault_key = None
        self._credential_vault_salt = None
        self.mobile_server = None
        self._mobile_stopping = False

        # Previous sessions load history only when the explicit disk-persistence opt-in was enabled.
        self.history = list(self.cfg.get("history", []))[-MAX_HISTORY:]
        self.hist_idx = len(self.history)
        self.draft = ""

        root.title(APP_NAME)
        _apply_window_icon(root)
        _configure_ttk_style(root)
        root.geometry("1180x800")
        root.minsize(840, 560)
        root.configure(bg=DESKTOP_COLORS["window"])

        families = set(tkfont.families())
        family = next((f for f in ("Consolas", "Menlo", "DejaVu Sans Mono") if f in families), "Courier New")
        self.font = tkfont.Font(family=family, size=11)
        self.autocommit = tk.BooleanVar(value=True)

        self.build_menu()
        self.build_ui()
        self.bind_keys()
        self.show_banner()
        self.new_prompt()

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self.report_callback_exception
        root.after(50, self._poll_worker_events)

    # ----------------------------------------------------------------- UI --

    def build_menu(self):
        bar = tk.Menu(self.root)

        file_m = tk.Menu(bar, tearoff=0)
        file_m.add_command(label="Connect...", accelerator="Ctrl+N", command=self.connect_dialog)
        file_m.add_command(label="Disconnect", command=self.disconnect)
        file_m.add_separator()
        file_m.add_command(label="Run SQL Script...", accelerator="F5", command=self.run_script)
        file_m.add_command(label="Cancel Running Query", accelerator="Ctrl+Break", command=self.cancel_query)
        file_m.add_command(label="Save Shell Log...", accelerator="Ctrl+S", command=self.save_log)
        file_m.add_command(label="Save Last Result as CSV...", command=self.save_csv)
        file_m.add_command(label="Save Last Result as JSON...", command=self.save_json)
        file_m.add_command(label="Save Last Result as Excel...", command=self.save_xlsx)
        file_m.add_separator()
        file_m.add_command(label="Exit", accelerator="Ctrl+Q", command=self.on_close)
        bar.add_cascade(label="File", menu=file_m)

        edit_m = tk.Menu(bar, tearoff=0)
        edit_m.add_command(label="Cut", accelerator="Ctrl+X", command=self.do_cut)
        edit_m.add_command(label="Copy", accelerator="Ctrl+C", command=self.do_copy)
        edit_m.add_command(label="Paste", accelerator="Ctrl+V", command=self.do_paste)
        edit_m.add_command(label="Select All", accelerator="Ctrl+A", command=self.do_select_all)
        edit_m.add_command(label="Format SQL Input", accelerator="Ctrl+Shift+F", command=self.format_sql_input)
        edit_m.add_separator()
        edit_m.add_command(label="Clear Shell", accelerator="Ctrl+L", command=self.clear_shell)
        bar.add_cascade(label="Edit", menu=edit_m)

        results_m = tk.Menu(bar, tearoff=0)
        results_m.add_command(
            label="Keep Current Result for Comparison",
            command=self.keep_result_for_comparison,
        )
        results_m.add_command(
            label="Compare Current Result with Snapshot...",
            command=self.compare_results,
        )
        results_m.add_command(
            label="Clear Comparison Snapshot",
            command=self.clear_comparison_snapshot,
        )
        bar.add_cascade(label="Results", menu=results_m)

        db_m = tk.Menu(bar, tearoff=0)
        db_m.add_command(label="Show Databases", command=lambda: self.inject("SHOW DATABASES;"))
        db_m.add_command(label="Use Database...", command=self.menu_use_database)
        db_m.add_command(label="Show Tables", command=lambda: self.inject("SHOW TABLES;"))
        db_m.add_command(label="Describe Table...", command=self.menu_describe_table)
        db_m.add_command(label="Database Dashboard...", command=self.show_database_dashboard)
        db_m.add_command(label="Schema Explorer...", command=self.show_schema_explorer)
        db_m.add_command(label="Visual ER Diagram...", command=self.show_schema_diagram)
        db_m.add_command(label="Compare with Another Database...", command=self.compare_schema_with_database)
        db_m.add_separator()
        db_m.add_command(label="Back Up Current Database...", command=self.backup_current_database)
        db_m.add_separator()
        db_m.add_command(label="Explain Current SELECT...", accelerator="Ctrl+Shift+E", command=self.explain_current_query)
        db_m.add_command(label="Show Processlist", command=lambda: self.inject("SHOW FULL PROCESSLIST;"))
        db_m.add_command(label="Server Info", command=lambda: self.inject(
            "SELECT VERSION() AS version, DATABASE() AS `database`, USER() AS user, "
            "@@hostname AS host, @@port AS port, @@character_set_server AS charset, "
            "@@autocommit AS autocommit;"))
        db_m.add_separator()
        db_m.add_command(label="Commit", command=self.do_commit)
        db_m.add_command(label="Rollback", command=self.do_rollback)
        bar.add_cascade(label="Database", menu=db_m)

        view_m = tk.Menu(bar, tearoff=0)
        view_m.add_command(label="Last Result in Grid Window", accelerator="F6", command=self.show_grid)
        view_m.add_separator()
        view_m.add_command(label="Zoom In", accelerator="Ctrl++", command=lambda: self.zoom(1))
        view_m.add_command(label="Zoom Out", accelerator="Ctrl+-", command=lambda: self.zoom(-1))
        view_m.add_command(label="Reset Zoom", accelerator="Ctrl+0", command=self.reset_zoom)
        bar.add_cascade(label="View", menu=view_m)

        opt_m = tk.Menu(bar, tearoff=0)
        opt_m.add_checkbutton(label="Auto-commit", variable=self.autocommit, command=self.toggle_autocommit)
        bar.add_cascade(label="Options", menu=opt_m)

        tools_m = tk.Menu(bar, tearoff=0)
        tools_m.add_command(label="SQL Workspace...", accelerator="Ctrl+Shift+N", command=self.show_sql_workspace)
        tools_m.add_separator()
        tools_m.add_command(label="Android / Mobile Companion...", command=self.show_mobile_companion)
        tools_m.add_command(label="Stop Mobile Companion", command=self.stop_mobile_companion, state=tk.DISABLED)
        tools_m.add_separator()
        tools_m.add_command(label="Feature Governance...", command=self.show_feature_governance)
        self.tools_menu = tools_m
        bar.add_cascade(label="Tools", menu=tools_m)

        help_m = tk.Menu(bar, tearoff=0)
        help_m.add_command(label="Beginner's Guide / SQL Basics", command=self.show_beginner_guide)
        help_m.add_command(label="Commands and Keys", command=self.menu_help)
        help_m.add_command(label="Check Environment", command=self.show_diagnostics)
        help_m.add_command(label="About", command=self.menu_about)
        bar.add_cascade(label="Help", menu=help_m)

        self.root.config(menu=bar)

    def build_ui(self):
        colors = DESKTOP_COLORS

        # Brand header: dark, quiet, and compact; teal is reserved for meaningful actions.
        header = tk.Frame(self.root, bg=colors["header"], padx=18, pady=10)
        header.pack(side=tk.TOP, fill=tk.X)
        self.brand_header = header

        logo_path = _resource_path(Path("assets") / "mysqlidle-logo.png")
        self.brand_logo_source = None
        self.brand_logo_image = None
        if logo_path.is_file():
            try:
                self.brand_logo_source = tk.PhotoImage(file=str(logo_path))
                self.brand_logo_image = self.brand_logo_source
                self.brand_logo_label = tk.Label(
                    header, image=self.brand_logo_image, bg=colors["header"], bd=0,
                    highlightthickness=0,
                )
                self.brand_logo_label.pack(side=tk.LEFT, padx=(0, 14))
            except (tk.TclError, OSError):
                self.brand_logo_source = None
                self.brand_logo_image = None
                self.brand_logo_label = None

        brand_copy = tk.Frame(header, bg=colors["header"], bd=0, highlightthickness=0)
        brand_copy.pack(side=tk.LEFT, fill=tk.Y, expand=False, pady=(7, 0))
        tk.Label(
            brand_copy, text="MySQL IDLE", bg=colors["header"], fg="#FFFFFF",
            font=("Segoe UI", 19, "bold"), anchor="w",
        ).pack(anchor="w")
        tk.Label(
            brand_copy, text="MySQL  /  MariaDB workbench", bg=colors["header"],
            fg=colors["header_muted"], font=("Segoe UI", 9), anchor="w",
        ).pack(anchor="w", pady=(3, 0))

        header_meta = tk.Frame(header, bg=colors["header"], bd=0, highlightthickness=0)
        header_meta.pack(side=tk.RIGHT, anchor="center", padx=(8, 2))
        tk.Label(
            header_meta, text="DESKTOP EDITION", bg=colors["header"], fg="#8FA4BC",
            font=("Segoe UI", 8, "bold"), anchor="e",
        ).pack(anchor="e", pady=(0, 2))
        tk.Label(
            header_meta, text="BEGINNER WORKSPACE",
            bg=colors["header"], fg="#DCE6F2",
            font=("Segoe UI", 8, "bold"), anchor="e",
        ).pack(anchor="e", pady=(0, 2))
        tk.Label(
            header_meta, text=f"VERSION {APP_VERSION}", bg=colors["header"], fg="#A9B8CB",
            font=("Segoe UI", 8, "bold"), anchor="e",
        ).pack(anchor="e")

        state_chip = tk.Frame(
            header, bg="#1B2B40", padx=11, pady=7,
            highlightthickness=1, highlightbackground="#30445D",
        )
        state_chip.pack(side=tk.RIGHT, anchor="center", padx=(8, 18))
        self.connection_indicator = tk.Label(
            state_chip, text="●", bg="#1B2B40", fg="#94A3B8",
            font=("Segoe UI", 9), bd=0,
        )
        self.connection_indicator.pack(side=tk.LEFT, padx=(0, 7))
        self.connection_state_var = tk.StringVar(value="OFFLINE")
        tk.Label(
            state_chip, textvariable=self.connection_state_var,
            bg="#1B2B40", fg="#D8E2ED", font=("Segoe UI", 8, "bold"),
        ).pack(side=tk.LEFT)

        # A quiet neutral divider keeps the header separate without a colored strip.
        tk.Frame(self.root, bg=colors["border"], height=1, bd=0).pack(side=tk.TOP, fill=tk.X)

        # Two carefully grouped rows keep frequent actions discoverable without a ribbon of buttons.
        navigation = tk.Frame(self.root, bg=colors["window"], padx=16, pady=11, bd=0)
        navigation.pack(side=tk.TOP, fill=tk.X)
        self.toolbar_frame = navigation

        def quick_action(parent, text, command, primary=False):
            normal_bg, normal_fg = _toolbar_button_colors(primary=primary, hovered=False)
            hover_bg, hover_fg = _toolbar_button_colors(primary=primary, hovered=True)
            button = tk.Button(
                parent, text=text, command=command,
                font=("Segoe UI", 9, "bold"),
                bg=normal_bg, fg=normal_fg,
                activebackground=hover_bg, activeforeground=hover_fg,
                relief=tk.FLAT, bd=0, padx=11, pady=6,
                highlightthickness=1,
                highlightbackground=colors["accent"] if primary else "#E4EAF1",
                highlightcolor=colors["accent"],
                cursor="hand2", takefocus=True,
            )
            button.bind(
                "<Enter>",
                lambda _event, widget=button, bg=hover_bg: widget.configure(bg=bg),
            )
            button.bind(
                "<Leave>",
                lambda _event, widget=button, bg=normal_bg: widget.configure(bg=bg),
            )
            return button

        self.beginner_guide_frame = tk.Frame(
            navigation, bg=colors["surface"], padx=14, pady=11,
            highlightthickness=1, highlightbackground=colors["border"],
        )
        beginner_heading = tk.Frame(self.beginner_guide_frame, bg=colors["surface"])
        beginner_heading.pack(fill=tk.X)
        tk.Label(
            beginner_heading, text="START HERE",
            bg=colors["surface"], fg=colors["accent"],
            font=("Segoe UI", 8, "bold"), anchor="w",
        ).pack(side=tk.LEFT)
        tk.Label(
            beginner_heading, text="A guided workspace for learning SQL",
            bg=colors["surface"], fg=colors["ink"],
            font=("Segoe UI", 11, "bold"), anchor="w",
        ).pack(side=tk.LEFT, padx=(10, 0))
        tk.Label(
            self.beginner_guide_frame,
            text="Connect, choose a database, explore its tables, then try a read-only example. "
                 "Advanced tools remain available from the menus.",
            bg=colors["surface"], fg=colors["muted"],
            font=("Segoe UI", 9), anchor="w", justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(4, 9))
        beginner_actions = tk.Frame(self.beginner_guide_frame, bg=colors["surface"])
        beginner_actions.pack(fill=tk.X)
        quick_action(
            beginner_actions, "1  Connect to MySQL", self.connect_dialog, primary=True
        ).pack(side=tk.LEFT, padx=(0, 6))
        self.beginner_use_db_button = quick_action(
            beginner_actions, "2  Choose database", self.menu_use_database
        )
        self.beginner_use_db_button.configure(state=tk.DISABLED)
        self.beginner_use_db_button.pack(side=tk.LEFT, padx=(0, 6))
        self.beginner_explore_button = quick_action(
            beginner_actions, "3  Explore tables", self.show_schema_explorer
        )
        self.beginner_explore_button.configure(state=tk.DISABLED)
        self.beginner_explore_button.pack(side=tk.LEFT, padx=(0, 6))
        quick_action(
            beginner_actions, "4  Try a safe query", self.insert_beginner_query
        ).pack(side=tk.LEFT, padx=(0, 6))
        quick_action(
            beginner_actions, "SQL basics", self.show_beginner_guide
        ).pack(side=tk.LEFT)
        beginner_tip = tk.Label(
            self.beginner_guide_frame,
            text="Tip: SQL statements end with a semicolon (;). Press Enter to run the current statement. "
                 "High-impact changes are reviewed by Feature Governance.",
            bg=colors["surface"], fg="#64748B",
            font=("Segoe UI", 8), anchor="w", justify=tk.LEFT,
        )
        beginner_tip.pack(fill=tk.X, pady=(8, 0))
        self.beginner_guide_frame.pack(side=tk.TOP, fill=tk.X)

        # A dedicated, quiet connection bar keeps detail visible without competing with the shell.
        status = tk.Frame(
            self.root, bg=colors["surface"], padx=14, pady=7,
            highlightthickness=1, highlightbackground=colors["border"],
        )
        status.pack(side=tk.BOTTOM, fill=tk.X)
        self.status_var = tk.StringVar(value="Not connected")
        self.hint_var = tk.StringVar()
        tk.Label(
            status, textvariable=self.status_var, bg=colors["surface"], fg="#475569",
            anchor="w", padx=4, font=("Segoe UI", 9),
        ).pack(side=tk.LEFT)
        tk.Label(
            status, textvariable=self.hint_var, bg=colors["surface"], fg=colors["muted"],
            anchor="e", padx=4, font=("Segoe UI", 9),
        ).pack(side=tk.RIGHT)

        # The SQL console sits inside a white editor surface with its own subtle frame.
        # Tk widget padx/pady options accept a single distance; asymmetric spacing
        # belongs to the geometry manager (pack), where tuple margins are supported.
        frame = tk.Frame(self.root, bg=colors["window"], padx=12, pady=0)
        frame.pack(fill=tk.BOTH, expand=True, pady=(2, 12))
        shell_surface = tk.Frame(
            frame, bg=colors["surface"], bd=0,
            highlightthickness=1, highlightbackground=colors["border"],
            highlightcolor=colors["border"],
        )
        shell_surface.pack(fill=tk.BOTH, expand=True)

        console_header = tk.Frame(shell_surface, bg=colors["surface"], padx=15, pady=8)
        console_header.pack(side=tk.TOP, fill=tk.X)
        tk.Label(
            console_header, text="SQL CONSOLE", bg=colors["surface"], fg="#344256",
            font=("Segoe UI", 8, "bold"), anchor="w",
        ).pack(side=tk.LEFT)
        tk.Label(
            console_header, text="Interactive MySQL / MariaDB session",
            bg=colors["surface"], fg=colors["muted"], font=("Segoe UI", 8), anchor="e",
        ).pack(side=tk.RIGHT)
        tk.Frame(shell_surface, bg="#EDF1F5", height=1, bd=0).pack(side=tk.TOP, fill=tk.X)

        editor_frame = tk.Frame(shell_surface, bg=colors["surface"], padx=1, pady=1)
        editor_frame.pack(fill=tk.BOTH, expand=True)
        self.text = tk.Text(
            editor_frame, wrap=tk.NONE, font=self.font, bg=colors["surface"], fg=colors["ink"],
            insertbackground=colors["accent"], relief=tk.FLAT, borderwidth=0,
            undo=False, padx=16, pady=14, spacing1=2, spacing3=2,
            selectbackground="#D9EEEA", selectforeground="#173B37",
            highlightthickness=0,
        )
        ys = ttk.Scrollbar(editor_frame, orient=tk.VERTICAL, command=self.text.yview)
        xs = ttk.Scrollbar(editor_frame, orient=tk.HORIZONTAL, command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        self.text.pack(fill=tk.BOTH, expand=True)

        t = self.text
        # Later tags have higher priority, like IDLE's colours.
        t.tag_configure("kw", foreground="#B45309")
        t.tag_configure("str", foreground="#15803D")
        t.tag_configure("comment", foreground="#B42318")
        t.tag_configure("prompt", foreground=colors["accent"])
        t.tag_configure("error", foreground="#B42318")
        t.tag_configure("ok", foreground="#12805C")
        t.tag_configure("info", foreground="#758396")
        t.tag_raise("sel")

        self.context_menu = tk.Menu(self.root, tearoff=0)
        self.context_menu.add_command(label="Cut", command=self.do_cut)
        self.context_menu.add_command(label="Copy", command=self.do_copy)
        self.context_menu.add_command(label="Paste", command=self.do_paste)
        self.context_menu.add_command(label="Format SQL Input", command=self.format_sql_input)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Clear Shell", command=self.clear_shell)

    def bind_keys(self):
        t = self.text
        t.bind("<Return>", self.on_return)
        t.bind("<KP_Enter>", self.on_return)
        t.bind("<BackSpace>", self.on_backspace)
        t.bind("<Left>", self.on_left)
        t.bind("<Home>", self.on_home)
        t.bind("<Up>", self.on_up)
        t.bind("<Down>", self.on_down)
        t.bind("<Alt-p>", self.on_up)
        t.bind("<Alt-n>", self.on_down)
        t.bind("<Tab>", self.on_tab)
        t.bind("<Escape>", self.on_escape)
        t.bind("<KeyPress>", self.on_keypress)
        t.bind("<KeyRelease>", self.on_keyrelease)
        t.bind("<<Paste>>", self.on_paste)
        t.bind("<Button-3>", self.on_context_menu)

        shortcuts = {
            "<Control-n>": self.connect_dialog,
            "<Control-s>": self.save_log,
            "<Control-q>": self.on_close,
            "<Control-l>": self.clear_shell,
            "<Control-Shift-f>": self.format_sql_input,
            "<Control-Shift-n>": self.show_sql_workspace,
            "<Control-Shift-e>": self.explain_current_query,
            "<Control-Break>": self.cancel_query,
            "<F5>": self.run_script,
            "<F6>": self.show_grid,
            "<Control-equal>": lambda: self.zoom(1),
            "<Control-plus>": lambda: self.zoom(1),
            "<Control-minus>": lambda: self.zoom(-1),
            "<Control-0>": self.reset_zoom,
        }
        for seq, fn in shortcuts.items():
            t.bind(seq, lambda e, fn=fn: (fn(), "break")[1])
        t.focus_set()

    # ------------------------------------------------------- text plumbing --

    def write(self, text, tag=None):
        self.text.insert("end-1c", text, (tag,) if tag else ())
        # Keep the widget bounded; long sessions must not grow the Text buffer forever.
        try:
            line_count = int(self.text.index("end-1c").split(".", 1)[0])
            if line_count > MAX_SHELL_LINES:
                self.text.delete("1.0", f"{line_count - MAX_SHELL_LINES + 1}.0")
        except (tk.TclError, ValueError):
            pass
        self.text.see("end")

    def new_prompt(self, continuation=False):
        self.write(PS2 if continuation else PS1, "prompt")
        t = self.text
        t.mark_set("input_start", "end-1c")
        t.mark_gravity("input_start", tk.LEFT)
        t.mark_set("insert", "end-1c")
        t.see("end")

    def set_input(self, text):
        t = self.text
        t.delete("input_start", "end-1c")
        t.insert("end-1c", text)
        t.mark_set("insert", "end-1c")
        t.see("end")
        self.highlight_input()

    def with_output(self, func):
        """Write asynchronous output without losing the editable input or caret."""
        t = self.text
        typed = t.get("input_start", "end-1c")
        cursor_offset = None
        selection_offsets = None
        try:
            if t.compare("insert", ">=", "input_start"):
                counted = t.count("input_start", "insert", "chars")
                cursor_offset = counted[0] if counted else len(typed)
            ranges = t.tag_ranges("sel")
            if len(ranges) >= 2 and t.compare(ranges[0], ">=", "input_start"):
                if t.compare(ranges[1], "<=", "end-1c"):
                    first = t.count("input_start", ranges[0], "chars")
                    last = t.count("input_start", ranges[1], "chars")
                    if first and last:
                        selection_offsets = (first[0], last[0])
        except tk.TclError:
            pass
        continuation = bool(self.pending)
        t.delete("input_start linestart", "end-1c")
        try:
            func()
        finally:
            self.new_prompt(continuation)
            if typed:
                self.set_input(typed)
                if cursor_offset is not None:
                    offset = max(0, min(cursor_offset, len(typed)))
                    t.mark_set("insert", f"input_start+{offset}c")
                if selection_offsets:
                    first, last = selection_offsets
                    t.tag_add(
                        "sel", f"input_start+{first}c",
                        f"input_start+{min(last, len(typed))}c",
                    )

    def fix_selection(self):
        """Keep edits inside the editable input area."""
        t = self.text
        if t.tag_ranges("sel") and t.compare("sel.first", "<", "input_start"):
            t.tag_remove("sel", "1.0", "end")
        if t.compare("insert", "<", "input_start"):
            t.mark_set("insert", "end-1c")

    def highlight_input(self):
        t = self.text
        for tag in ("kw", "str", "comment"):
            t.tag_remove(tag, "input_start", "end")
        s = t.get("input_start", "end-1c")
        if not s:
            return
        for tag, regex in (("kw", KW_RE), ("str", STR_RE), ("comment", COMMENT_RE)):
            for m in regex.finditer(s):
                t.tag_add(tag, f"input_start+{m.start()}c", f"input_start+{m.end()}c")

    def show_banner(self):
        version = getattr(pymysql, "__version__", "?")
        self.write(f"{APP_NAME} {APP_VERSION}  (PyMySQL {version})\n", "info")
        self.write("Type 'help' for commands. End SQL statements with ';'.  "
                   "Tab = autocomplete, Up/Down = history.\n\n", "info")

    def show_help(self):
        self.write(HELP_TEXT + "\n", "info")

    def clear_shell(self):
        self.text.delete("1.0", "end")
        self.pending = ""
        self.show_banner()
        self.new_prompt()

    # ------------------------------------------------------------ key events --

    def on_keypress(self, event):
        ks = event.keysym
        if ks in _NAV_KEYS or (ks.startswith("F") and ks[1:].isdigit()):
            return None
        printable = bool(event.char) and event.char >= " " and event.char != "\x7f"
        if (event.state & 0x4) and not printable:       # Ctrl+<key>
            if ks.lower() in ("c", "a"):
                return None
            if ks.lower() in ("x", "v"):
                self.fix_selection()
                return None
            return "break"                              # block emacs-style Ctrl keys
        self.fix_selection()
        return None

    def on_keyrelease(self, event):
        self.highlight_input()

    def on_return(self, event):
        self.fix_selection()
        if event.state & 0x1:                           # Shift+Enter: new line in statement
            self.text.insert("insert", "\n")
            return "break"
        self.submit()
        return "break"

    def on_backspace(self, event):
        t = self.text
        if t.tag_ranges("sel"):
            if t.compare("sel.first", "<", "input_start"):
                t.tag_remove("sel", "1.0", "end")
                return "break"
            return None
        if t.compare("insert", "<=", "input_start"):
            return "break"
        return None

    def on_left(self, event):
        if self.text.compare("insert", "<=", "input_start"):
            return "break"
        return None

    def on_home(self, event):
        self.text.mark_set("insert", "input_start")
        return "break"

    def on_escape(self, event):
        self.set_input("")
        return "break"

    def on_paste(self, event):
        self.fix_selection()
        return None

    def on_up(self, event):
        if not self.history:
            return "break"
        if self.hist_idx == len(self.history):
            self.draft = self.text.get("input_start", "end-1c")
        if self.hist_idx > 0:
            self.hist_idx -= 1
            self.set_input(self.history[self.hist_idx])
        return "break"

    def on_down(self, event):
        if self.hist_idx < len(self.history) - 1:
            self.hist_idx += 1
            self.set_input(self.history[self.hist_idx])
        elif self.hist_idx == len(self.history) - 1:
            self.hist_idx = len(self.history)
            self.set_input(self.draft)
        return "break"

    def on_tab(self, event):
        t = self.text
        self.fix_selection()
        before = t.get("input_start", "insert")
        m = re.search(r"[\w$]*$", before)
        prefix = m.group(0) if m else ""
        if not prefix:
            t.insert("insert", "    ")
            return "break"

        low = prefix.lower()
        pool = KEYWORD_SET | self.identifiers
        matches = sorted((w for w in pool if w.lower().startswith(low)), key=lambda w: (w.lower(), w))
        if not matches:
            self.hint_var.set("no completions")
            return "break"

        def styled(word):
            if word in KEYWORD_SET:
                return word if prefix.isupper() else word.lower()
            return word

        if len(matches) == 1:
            replacement = styled(matches[0])
            self.hint_var.set("")
        else:
            common = os.path.commonprefix([w.lower() for w in matches])
            replacement = styled(matches[0])[: len(common)]
            shown = "  ".join(matches[:12]) + ("  ..." if len(matches) > 12 else "")
            self.hint_var.set(shown)
        t.delete(f"insert-{len(prefix)}c", "insert")
        t.insert("insert", replacement)
        self.highlight_input()
        return "break"

    def on_context_menu(self, event):
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()

    # ------------------------------------------------------- edit actions --

    def do_cut(self):
        self.fix_selection()
        self.text.event_generate("<<Cut>>")

    def do_copy(self):
        self.text.event_generate("<<Copy>>")

    def do_paste(self):
        self.fix_selection()
        self.text.event_generate("<<Paste>>")

    def do_select_all(self):
        self.text.tag_add("sel", "1.0", "end-1c")

    def format_sql_input(self):
        """Format only the editable SQL prompt; shell output remains untouched."""
        source = self.text.get("input_start", "end-1c")
        if not source.strip():
            self.hint_var.set("Enter SQL to format.")
            return
        try:
            formatted = format_sql(source)
        except (TypeError, ValueError) as exc:
            self.hint_var.set(f"SQL could not be formatted: {exc}")
            return
        self.set_input(formatted)
        self.hint_var.set("SQL formatted. Review it before execution.")

    def zoom(self, delta):
        self.font.configure(size=max(6, min(40, int(self.font.cget("size")) + delta)))

    def reset_zoom(self):
        self.font.configure(size=11)

    # ------------------------------------------------------ run statements --

    def submit(self):
        t = self.text
        line = t.get("input_start", "end-1c")
        t.mark_set("insert", "end-1c")
        t.insert("end-1c", "\n")
        t.see("end")
        self.hint_var.set("")
        self.process(line)

    def process(self, line):
        stripped = line.strip()
        if stripped and (not self.history or self.history[-1] != stripped):
            self.history.append(stripped)
            if len(self.history) > MAX_HISTORY:
                del self.history[:len(self.history) - MAX_HISTORY]
        self.hist_idx = len(self.history)
        self.draft = ""

        if stripped == "\\c":
            self.pending = ""
            self.write("Statement cancelled.\n", "info")
            self.new_prompt()
            return

        word = stripped.lower().rstrip(";").strip()
        if not self.pending.strip():
            if word in ("exit", "quit", "\\q"):
                self.on_close()
                return
            if word in ("clear", "cls"):
                self.clear_shell()
                return
            if word in ("help", "\\h", "?"):
                self.show_help()
                self.new_prompt()
                return

        self.pending += line + "\n"
        statements, rest = split_sql(self.pending)
        self.pending = rest if rest.strip() else ""
        complete = [stmt for stmt in statements if not is_blank_sql(stmt)]
        if complete:
            approved_statements = self._preflight_statements(complete, source="interactive query")
            if approved_statements is not None:
                self._queue_job("query", {
                    "statements": complete, "stop_on_error": False,
                    "echo": False, "script_name": None,
                    "approved_statements": approved_statements,
                })
        self.new_prompt(continuation=bool(self.pending))

    def _preflight_statements(self, statements, source="query"):
        """Return approvals scoped to one queued job, or None if it should not run."""
        approvals = []
        for stmt in statements:
            policy = self.governor.inspect_sql(stmt)
            digest = self.governor.fingerprint(stmt)
            if policy["decision"] == "block":
                self.governor.record_decision(stmt, "block", str(policy["reason"]),
                                              str(policy["category"]), str(policy["risk"]))
                messagebox.showwarning(
                    "Feature Governance",
                    f"Blocked by current policy.\n\n{policy['reason']}\n\n"
                    f"Risk: {policy['risk']} | Statement fingerprint: {digest}",
                    parent=self.root,
                )
                self.write(f"Feature Governance blocked a statement ({digest}).\n", "error")
                return None
            if policy["decision"] == "confirm":
                approved = messagebox.askyesno(
                    "Confirm high-impact SQL",
                    f"MySQL IDLE detected a high-impact statement in {source}.\n\n"
                    f"Risk category: {policy['category']}\nRisk level: {policy['risk']}\n"
                    f"Reason: {policy['reason']}\n\n"
                    f"Statement fingerprint: {digest}\n\n"
                    "Approve this exact statement once?",
                    icon="warning",
                    parent=self.root,
                )
                if not approved:
                    self.governor.record_decision(stmt, "cancelled", "User declined high-impact SQL.",
                                                  str(policy["category"]), str(policy["risk"]))
                    self.write("High-impact SQL cancelled by Feature Governance.\n", "info")
                    return None
                approvals.append((stmt, time.monotonic() + APPROVAL_TTL_SECONDS))
        return approvals

    def show_result(self, columns, rows, row_count, elapsed):
        if row_count == 0:
            self.write(f"Empty set ({elapsed:.2f} sec)\n", "info")
            return
        self.write(format_table(columns, rows[:MAX_DISPLAY_ROWS]) + "\n")
        self.write(f"{row_count} row{'s' if row_count != 1 else ''} in set ({elapsed:.2f} sec)\n", "ok")
        if row_count > MAX_DISPLAY_ROWS:
            self.write(
                f"(showing the first {MAX_DISPLAY_ROWS} rows; full result streamed to a temporary file "
                "for CSV export)\n", "info"
            )

    def _queue_job(self, kind, payload=None):
        if self._closing:
            return False
        self.busy_count += 1
        self.hint_var.set("Working in background..." if self.busy_count == 1 else f"{self.busy_count} tasks queued")
        self.worker.submit(kind, payload)
        return True

    def _poll_worker_events(self):
        if self._closing:
            return
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "output":
                    message, tag = event[1], event[2]
                    if self._startup_reveal_pending and tag == "error":
                        self._pending_startup_connect_error = message
                    else:
                        self.with_output(lambda message=message, tag=tag: self.write(message, tag))
                elif kind == "explain_result":
                    analysis, elapsed, sql = event[1:]
                    self.show_explain_report(analysis, elapsed, sql)
                elif kind == "database_dashboard_result":
                    self._database_dashboard_pending = False
                    dashboard = getattr(self, "_database_dashboard_window", None)
                    if dashboard is not None:
                        try:
                            if dashboard.window.winfo_exists():
                                dashboard.set_loading(False)
                                dashboard.render(event[1])
                        except (tk.TclError, ValueError, TypeError):
                            self._database_dashboard_window = None
                elif kind == "database_dashboard_error":
                    self._database_dashboard_pending = False
                    dashboard = getattr(self, "_database_dashboard_window", None)
                    if dashboard is not None:
                        try:
                            if dashboard.window.winfo_exists():
                                dashboard.set_loading(False)
                                dashboard.set_status(f"Dashboard refresh failed: {event[1]}")
                        except tk.TclError:
                            self._database_dashboard_window = None
                elif kind == "schema_result":
                    self.show_schema_window(event[1])
                elif kind == "schema_diagram_result":
                    self.show_schema_diagram_window(event[1])
                elif kind == "backup_progress":
                    progress = event[1]
                    phase = progress.get("phase", "backup")
                    table = progress.get("table", "")
                    index = progress.get("table_index", 0)
                    total = progress.get("table_total", 0)
                    rows = progress.get("rows_exported", 0)
                    self.hint_var.set(
                        f"Backup: {phase} {table} ({index}/{total}) · {rows:,} row(s)"
                    )
                elif kind == "backup_result":
                    result = event[1]
                    self.hint_var.set(
                        f"Backup saved · {result['tables']} table(s) · {result['rows']:,} row(s)"
                    )
                    messagebox.showinfo(
                        "Database backup complete",
                        f"Saved the logical backup to:\n{result['path']}\n\n"
                        f"Tables: {result['tables']:,}\n"
                        f"Views: {result['views']:,}\n"
                        f"Rows: {result['rows']:,}\n"
                        f"File size: {result['bytes']:,} bytes",
                        parent=self.root,
                    )
                elif kind == "schema_compare_result":
                    self.show_schema_compare_report(event[1])
                elif kind == "result":
                    columns, preview, row_count, elapsed, path = event[1:]
                    previous = self.last_result
                    self.last_result = {"columns": columns, "row_count": row_count, "path": path}
                    if previous and previous.get("path") and previous["path"] != path:
                        try:
                            os.unlink(previous["path"])
                        except OSError:
                            pass
                    self.with_output(
                        lambda: self.show_result(columns, preview, row_count, elapsed)
                    )
                elif kind == "result_comparison":
                    self.show_result_comparison_report(event[1])
                elif kind == "schema_completion":
                    self.schema_completion = event[1] if isinstance(event[1], dict) else {"database": None, "tables": [], "columns_by_table": {}}
                elif kind == "workspace_query_started":
                    workspace = getattr(self, "_sql_workspace", None)
                    if workspace is not None:
                        try:
                            workspace.update_execution_status(event[1], "Running")
                        except (tk.TclError, AttributeError):
                            pass
                elif kind == "workspace_query_done":
                    request_id, outcome = event[1], event[2]
                    workspace = getattr(self, "_sql_workspace", None)
                    if workspace is not None:
                        try:
                            state = (
                                "Cancelled" if isinstance(outcome, dict) and outcome.get("cancelled")
                                else "Completed" if isinstance(outcome, dict) and outcome.get("success")
                                else "Failed"
                            )
                            workspace.update_execution_status(request_id, state, outcome)
                        except (tk.TclError, AttributeError):
                            pass
                elif kind == "workspace_query_cancel_result":
                    request_id, success, message = event[1], event[2], event[3]
                    workspace = getattr(self, "_sql_workspace", None)
                    if workspace is not None:
                        try:
                            workspace.update_cancel_status(request_id, success, message)
                        except (tk.TclError, AttributeError):
                            pass
                elif kind == "connect_success":
                    encrypted_record = event[1] if len(event) > 1 else None
                    if encrypted_record is not None:
                        try:
                            save_encrypted_mysql_credentials(MYSQL_CREDENTIALS_PATH, encrypted_record)
                            self.hint_var.set("MySQL connection saved securely for the next unlock.")
                        except (OSError, TypeError, ValueError):
                            logging.exception("Connected to MySQL, but could not save the encrypted credential vault")
                            messagebox.showwarning(
                                "Credentials not saved",
                                "The MySQL connection succeeded, but the encrypted credentials could not be saved. "
                                "You may need to enter the MySQL account password again next time.",
                                parent=self.root,
                            )
                elif kind == "connection_state":
                    connected, info, current_db, identifiers = event[1:]
                    self.connected = connected
                    self.conn_info = info
                    self.current_db = current_db
                    self.identifiers = identifiers
                    if connected and self._startup_reveal_pending:
                        self._startup_reveal_pending = False
                        self._pending_startup_connect_error = None
                        self._startup_retry_defaults = None
                        self.root.deiconify()
                        self.root.lift()
                        self.text.focus_set()
                    if connected:
                        saved = {
                            "host": info.get("host", "localhost"),
                            "port": info.get("port", 3306),
                            "user": info.get("user", ""),
                            "database": info.get("database", "") or "",
                            "ssl_ca": info.get("ssl_ca", "") or "",
                            "tls_verify": bool(info.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY)),
                            "tls_verify_setting_version": TLS_PREFERENCE_SCHEMA_VERSION,
                        }
                        signature = tuple(saved.items())
                        if signature != self._persisted_connection:
                            self.cfg["last_connection"] = saved
                            save_config(self.cfg)
                            self._persisted_connection = signature
                    self.update_status()
                elif kind == "task_done":
                    self.busy_count = max(0, self.busy_count - 1)
                    if self.busy_count == 0:
                        self.hint_var.set("")
                    else:
                        self.hint_var.set(f"{self.busy_count} tasks queued")
                    if (
                        self.busy_count == 0
                        and self._startup_reveal_pending
                        and self._pending_startup_connect_error
                    ):
                        self.root.after_idle(self._handle_startup_connection_failure)
        except queue.Empty:
            pass
        finally:
            if not self._closing:
                self.root.after(40, self._poll_worker_events)

    # ------------------------------------------------------------ connection --

    def show_sql_workspace(self):
        """Open the dedicated multi-tab SQL editor without replacing the IDLE shell."""
        if self._closing:
            return
        existing = getattr(self, "_sql_workspace", None)
        if existing is not None:
            try:
                if existing.window.winfo_exists():
                    existing.window.deiconify()
                    existing.window.lift()
                    existing.window.focus_force()
                    return
            except tk.TclError:
                pass
        self._sql_workspace = SQLWorkspaceWindow(
            self.root, self.cfg, save_config, self.run_workspace_sql,
            self.get_workspace_completion_context, self.cancel_workspace_sql,
        )

    def cancel_workspace_sql(self, request_id):
        """Cancel only the currently active SQL Workspace request, never another shell query."""
        if self._closing or not isinstance(request_id, str) or not request_id:
            return False
        self.worker.request_cancel(silent=False, expected_request_id=request_id)
        return True

    def get_workspace_completion_context(self):
        """Return a detached schema-completion snapshot safe for the Tk workspace."""
        snapshot = self.schema_completion or {}
        raw_columns = snapshot.get("columns_by_table", {})
        return {
            "database": snapshot.get("database"),
            "tables": list(snapshot.get("tables", [])),
            "columns_by_table": {
                str(table): list(columns)
                for table, columns in raw_columns.items()
                if isinstance(columns, (list, tuple))
            } if isinstance(raw_columns, dict) else {},
        }

    def run_workspace_sql(self, source, tab_title="SQL Workspace"):
        """Submit editor SQL through guarded execution and return a tracking request ID."""
        if not self.connected:
            messagebox.showinfo(
                "Not connected",
                "Connect to MySQL or MariaDB before running SQL from the workspace.",
                parent=self.root,
            )
            return False
        statements, rest = split_sql(str(source or ""))
        if rest.strip():
            statements.append(rest.strip())
        statements = [statement for statement in statements if not is_blank_sql(statement)]
        if not statements:
            return False
        approved = self._preflight_statements(
            statements, source=f"SQL workspace tab '{str(tab_title)[:80]}'"
        )
        if approved is None:
            return False
        self._workspace_execution_sequence += 1
        request_id = f"workspace-{self._workspace_execution_sequence}"
        queued = self._queue_job("query", {
            "statements": statements,
            "stop_on_error": True,
            "echo": True,
            "script_name": f"SQL Workspace — {str(tab_title)[:80]}",
            "approved_statements": approved,
            "workspace_request_id": request_id,
        })
        if queued is False:
            return False
        self.hint_var.set(f"Queued {len(statements)} statement(s) from {str(tab_title)[:48]}")
        return request_id

    def _reveal_startup_connection_recovery(self):
        """Show the authenticated workspace when the startup retry UI cannot open."""
        try:
            self.root.deiconify()
            self.root.lift()
        except Exception:
            logging.exception("Could not reveal the workspace after a startup connection failure")
        try:
            self.hint_var.set(
                "Master password verified · MySQL connection failed. Use File → Connect to retry."
            )
        except Exception:
            logging.exception("Could not update the startup connection recovery hint")
        try:
            self.update_status()
        except Exception:
            logging.exception("Could not refresh status in startup connection recovery mode")

    def _open_startup_retry_connection_dialog(self, defaults):
        """Guard the deferred connection dialog, which runs outside main startup handling."""
        if self._closing:
            return
        try:
            self.connect_dialog(defaults_override=defaults)
        except Exception as exc:
            logging.exception("Could not open the startup MySQL connection retry dialog")
            self._reveal_startup_connection_recovery()
            try:
                messagebox.showerror(
                    "Could not reopen MySQL connection",
                    "Your master password is still verified and the workspace is available. "
                    "Open File → Connect to retry the MySQL connection.\n\n"
                    f"{type(exc).__name__}: {exc}",
                    parent=self.root,
                )
            except Exception:
                logging.exception("Could not display the MySQL connection retry recovery message")

    def _handle_startup_connection_failure(self):
        """Keep startup recoverable if the MySQL error dialog or retry scheduling fails."""
        if (
            self._closing
            or not self._startup_reveal_pending
            or self.connected
            or not self._pending_startup_connect_error
        ):
            return
        error_message = self._pending_startup_connect_error.strip()
        retry_defaults = dict(self._startup_retry_defaults or {})
        self._pending_startup_connect_error = None
        self._startup_reveal_pending = False
        try:
            messagebox.showerror(
                "Could not connect to MySQL",
                error_message or "The connection failed. Check the server details and try again.",
                parent=self.root,
            )
        except Exception:
            # This handler runs from a later Tk callback, outside the guarded
            # startup_authenticate call. A Tk dialog failure must not strand the
            # already-authenticated user behind a withdrawn root window.
            logging.exception("Could not display the startup MySQL connection error")
            self._reveal_startup_connection_recovery()
            return

        if not self._closing:
            try:
                self.root.after_idle(
                    lambda defaults=retry_defaults: self._open_startup_retry_connection_dialog(defaults)
                )
            except Exception:
                logging.exception("Could not schedule the startup MySQL connection retry dialog")
                self._reveal_startup_connection_recovery()

    def startup_authenticate(self):
        """Create the initial credential vault or unlock and reuse it on later launches."""
        try:
            password_record = load_password_record(MASTER_PASSWORD_PATH)
        except (OSError, ValueError) as exc:
            logging.exception("Could not load the MySQL IDLE master-password verifier")
            messagebox.showerror(
                "Master password unavailable",
                "The master-password record could not be read. Startup is blocked; "
                "the password will not be reset automatically.\n\n" + str(exc),
                parent=self.root,
            )
            self.on_close()
            return False

        if password_record is None:
            # First run: create the master password and enter the MySQL login in
            # the same setup window. The encrypted vault is committed only on success.
            self.connect_dialog()
            return self.master_authenticated

        dialog = MasterPasswordDialog(
            self.root, password_record,
            require_mysql_password=not MYSQL_CREDENTIALS_PATH.is_file(),
        )
        if not dialog.authenticated:
            self.on_close()
            return False

        master_password = dialog.master_password
        dialog.master_password = None
        self.master_authenticated = True
        self.startup_connect_pending = False
        self._startup_reveal_pending = False
        self._startup_retry_defaults = None
        self._pending_startup_connect_error = None

        try:
            # Derive a fresh session key only for first-time enrollment. Existing
            # vaults return their already-derived key after authenticated decryption.
            saved_credentials = load_encrypted_mysql_credentials(
                MYSQL_CREDENTIALS_PATH, master_password
            )
            if saved_credentials is None:
                self._credential_vault_key, self._credential_vault_salt = (
                    create_mysql_credentials_key(master_password)
                )
        except (OSError, ValueError) as exc:
            logging.exception("Could not unlock the saved MySQL credential vault")
            self._credential_vault_key, self._credential_vault_salt = (
                create_mysql_credentials_key(master_password)
            )
            self.root.deiconify()
            self.root.lift()
            self.update_status()
            self.hint_var.set("Unlocked · saved MySQL credentials need attention")
            messagebox.showwarning(
                "Saved MySQL credentials unavailable",
                "Your master password was accepted, but the saved MySQL credential vault "
                "could not be read or authenticated. The workspace will open without a "
                "database connection. Use File → Connect to enter the MySQL password again; "
                "a successful connection will replace the damaged vault.\n\n" + str(exc),
                parent=self.root,
            )
            self.text.focus_set()
            return True
        finally:
            master_password = None

        if saved_credentials is not None:
            credentials, self._credential_vault_key, self._credential_vault_salt = saved_credentials
            self._startup_retry_defaults = dict(credentials)
            self._startup_reveal_pending = True
            self.hint_var.set("Master password verified · connecting securely to MySQL…")
            self.connect(**credentials)
            return True

        # One-time migration for installations whose master verifier predates
        # the encrypted credential vault. The unlock window collected the MySQL
        # password alongside the master password, so it is not requested twice.
        defaults = {
            "host": "localhost", "port": 3306, "user": "root",
            "database": "", "ssl_ca": "",
            "tls_verify": DEFAULT_MYSQL_TLS_VERIFY,
        }
        defaults.update(self.cfg.get("last_connection", {}))
        one_time_mysql_password = dialog.mysql_password
        dialog.mysql_password = None
        defaults["password"] = one_time_mysql_password or ""

        if defaults.get("user") and one_time_mysql_password is not None:
            credentials = {
                "host": str(defaults.get("host") or "localhost"),
                "port": int(defaults.get("port") or 3306),
                "user": str(defaults.get("user") or ""),
                "password": one_time_mysql_password,
                "database": str(defaults.get("database") or ""),
                "ssl_ca": str(defaults.get("ssl_ca") or ""),
                "tls_verify": bool(defaults.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY)),
            }
            try:
                encrypted_credentials = encrypt_mysql_credentials_with_key(
                    self._credential_vault_key, self._credential_vault_salt, credentials
                )
            except (TypeError, ValueError):
                logging.exception("Could not prepare the encrypted MySQL credential vault")
                encrypted_credentials = None
            if encrypted_credentials is not None:
                self._startup_retry_defaults = dict(credentials)
                self._startup_reveal_pending = True
                self.hint_var.set("Master password verified · connecting to MySQL and saving the encrypted login…")
                self.connect(**credentials, encrypted_credentials=encrypted_credentials)
                one_time_mysql_password = None
                return True

        # If this installation has no usable saved username yet, ask for the
        # remaining server details and prefill the password from the unlock step.
        defaults["password"] = str(defaults.get("password") or "")
        one_time_mysql_password = None
        self.root.deiconify()
        self.root.lift()
        self.update_status()
        self.hint_var.set("One-time setup · complete the MySQL connection details.")
        self.connect_dialog(defaults_override=defaults)
        return True

    def connect_dialog(self, defaults_override=None):
        defaults = {
            "host": "localhost", "port": "3306", "user": "root", "password": "",
            "database": "", "ssl_ca": "", "tls_verify": DEFAULT_MYSQL_TLS_VERIFY,
        }
        defaults.update(self.cfg.get("last_connection", {}))
        if defaults_override:
            defaults.update(defaults_override)

        initial_page = self.startup_connect_pending
        shell_was_hidden = not self.root.winfo_viewable()
        dialog = ConnectDialog(
            self.root, defaults, require_master_password=initial_page,
            credential_key=self._credential_vault_key,
            credential_salt=self._credential_vault_salt,
        )
        # The dialog may have explicitly saved or deleted a connection profile.
        # Reload the shared settings object so a later connection-state write or
        # application shutdown cannot overwrite those changes with stale memory.
        self.cfg = load_config()
        workspace = getattr(self, "_sql_workspace", None)
        if workspace is not None:
            workspace.config = self.cfg
        if dialog.master_authenticated:
            self.master_authenticated = True
        if dialog.result:
            if dialog.encrypted_credentials is not None:
                self._credential_vault_key = dialog.credential_key
                self._credential_vault_salt = dialog.credential_salt
            # Master-password setup/verification occurs on this compact page. The
            # large SQL workspace stays withdrawn until the database server accepts
            # the connection, not merely until the form is submitted.
            if initial_page and dialog.master_authenticated:
                self.startup_connect_pending = False
            self._pending_startup_connect_error = None
            if shell_was_hidden:
                self._startup_retry_defaults = dict(dialog.result)
                self._startup_reveal_pending = True
            else:
                self._startup_retry_defaults = None
                self._startup_reveal_pending = False
            self.connect(
                **dialog.result, encrypted_credentials=dialog.encrypted_credentials
            )
            if not shell_was_hidden:
                self.text.focus_set()
        elif initial_page or shell_was_hidden:
            # Canceling startup must not leave a hidden, still-running app process.
            self.on_close()
        else:
            self.text.focus_set()

    def connect(
        self, host, port, user, password, database, ssl_ca="",
        tls_verify=DEFAULT_MYSQL_TLS_VERIFY, encrypted_credentials=None,
    ):
        self._queue_job("connect", {
            "host": host, "port": port, "user": user, "password": password,
            "database": database, "ssl_ca": ssl_ca, "tls_verify": bool(tls_verify),
            "autocommit": self.autocommit.get(),
            "encrypted_credentials": encrypted_credentials,
        })

    def disconnect(self):
        self._queue_job("disconnect")

    def update_status(self):
        use_db_button = getattr(self, "beginner_use_db_button", None)
        if use_db_button is not None:
            try:
                use_db_button.configure(state=tk.NORMAL if self.connected else tk.DISABLED)
            except tk.TclError:
                pass
        explore_button = getattr(self, "beginner_explore_button", None)
        if explore_button is not None:
            try:
                explore_button.configure(
                    state=tk.NORMAL if self.connected and bool(self.current_db) else tk.DISABLED
                )
            except tk.TclError:
                pass
        indicator = getattr(self, "connection_indicator", None)
        state_var = getattr(self, "connection_state_var", None)
        if indicator is not None:
            try:
                indicator.configure(fg="#34D399" if self.connected else "#94A3B8")
            except tk.TclError:
                pass
        if state_var is not None:
            state_var.set("CONNECTED" if self.connected else "OFFLINE")
        if not self.connected:
            self.status_var.set("Not connected")
            self.root.title(APP_NAME)
            return
        info = self.conn_info
        db = self.current_db or "(none)"
        self.status_var.set(f"{info.get('user', '')}@{info.get('host', '')}:{info.get('port', '')}    |    database: {db}")
        self.root.title(f"{APP_NAME} - {info.get('user', '')}@{info.get('host', '')}/{self.current_db or ''}")

    def toggle_autocommit(self):
        enabled = bool(self.autocommit.get())
        if enabled and self.governor.read_only:
            self.autocommit.set(False)
            message = (
                "Read-only mode prevents enabling auto-commit because MySQL may commit pending "
                "changes. Roll back the current transaction or disable read-only mode first."
            )
            self.governor.record_decision("SET autocommit=1", "block", message, "transaction", "high")
            messagebox.showwarning("Feature Governance", message, parent=self.root)
            return
        self._queue_job("autocommit", enabled)

    def do_commit(self):
        self._txn("commit")

    def do_rollback(self):
        self._txn("rollback")

    def _txn(self, action):
        self._queue_job("transaction", action)

    def cancel_query(self):
        self.worker.request_cancel()

    # --------------------------------------------------------- menu actions --

    def inject(self, sql):
        """Type a statement into the prompt and run it, as if the user had typed it."""
        self.pending = ""
        self.with_output(lambda: None)      # fresh 'mysql> ' prompt
        self.set_input(sql)
        self.submit()
        self.text.focus_set()

    def menu_use_database(self):
        name = simpledialog.askstring("Use Database", "Database name:", parent=self.root)
        if name and name.strip():
            self.inject(f"USE {quote_ident(name)};")

    def menu_describe_table(self):
        name = simpledialog.askstring("Describe Table", "Table name:", parent=self.root)
        if name and name.strip():
            self.inject(f"DESCRIBE {quote_ident(name)};")

    def explain_current_query(self):
        """Explain the editable SELECT without running the SELECT itself."""
        sql = self.text.get("input_start", "end-1c").strip()
        try:
            build_explain_sql(sql)
        except QueryIntelligenceError as exc:
            messagebox.showwarning("Explain Query", str(exc), parent=self.root)
            return
        self._queue_job("explain", {"sql": sql})

    def show_explain_report(self, analysis, elapsed, sql):
        win = tk.Toplevel(self.root)
        win.title("Query plan - estimated EXPLAIN")
        win.geometry("900x560")
        win.minsize(680, 420)
        outer = ttk.Frame(win, padding=14)
        outer.pack(fill=tk.BOTH, expand=True)
        summary = analysis.get("summary", {})
        ttk.Label(
            outer,
            text=(f"{summary.get('table_count', 0)} table(s) · "
                  f"{summary.get('full_scan_count', 0)} full/index scan(s) · "
                  f"~{summary.get('estimated_rows', 0):,} estimated rows · "
                  f"{elapsed:.3f}s to obtain plan"),
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(0, 10))
        table_frame = ttk.LabelFrame(outer, text="Table access paths", padding=8)
        table_frame.pack(fill=tk.BOTH, expand=True)
        cols = ("access", "index", "possible", "rows", "filtered")
        tree = ttk.Treeview(table_frame, columns=cols, show="tree headings", height=10)
        tree.heading("#0", text="Table")
        tree.column("#0", width=190, stretch=True)
        for column, label, width in (
            ("access", "Access", 90), ("index", "Chosen index", 150),
            ("possible", "Candidate indexes", 190), ("rows", "Est. rows", 100),
            ("filtered", "Filtered %", 90),
        ):
            tree.heading(column, text=label)
            tree.column(column, width=width, stretch=True)
        yscroll = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=yscroll.set)
        yscroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(fill=tk.BOTH, expand=True)
        for item in analysis.get("tables", []):
            tree.insert("", tk.END, text=item.get("table", ""),
                        values=(item.get("access_type", ""), item.get("key") or "—",
                                ", ".join(item.get("possible_keys", [])) or "—",
                                item.get("rows") if item.get("rows") is not None else "—",
                                item.get("filtered") if item.get("filtered") is not None else "—"))
        warning_frame = ttk.LabelFrame(outer, text="Tuning signals (review, not automatic fixes)", padding=8)
        warning_frame.pack(fill=tk.X, pady=(10, 8))
        warnings = analysis.get("warnings", [])
        if warnings:
            for warning in warnings:
                ttk.Label(warning_frame, text="• " + warning, wraplength=820).pack(anchor="w", pady=2)
        else:
            ttk.Label(warning_frame, text="No common full-scan, filesort, or temporary-table warning was detected.").pack(anchor="w")
        actions = ttk.Frame(outer)
        actions.pack(fill=tk.X)
        def copy_plan():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(analysis.get("raw_json", ""))
                self.hint_var.set("EXPLAIN JSON copied to clipboard")
            except tk.TclError:
                pass
        ttk.Button(actions, text="Copy plan JSON", command=copy_plan).pack(side=tk.LEFT)
        ttk.Button(actions, text="Close", command=win.destroy).pack(side=tk.RIGHT)

    def backup_current_database(self):
        """Ask before exporting table data to a plain-text SQL backup file."""
        if not self.connected:
            messagebox.showinfo(
                "Database backup",
                "Connect to MySQL before creating a database backup.",
                parent=self.root,
            )
            return
        database = self.current_db
        if not database:
            messagebox.showinfo(
                "Database backup",
                "Select a database first, then create its backup.",
                parent=self.root,
            )
            return
        if not messagebox.askyesno(
            "Back up current database?",
            f"Create a logical SQL backup of {database!r}?\n\n"
            "The export includes base-table definitions, table data and views. "
            "It does not include triggers, stored routines, scheduled events or users/grants.\n\n"
            "The SQL file is plain text and may contain private customer data. "
            "Store it securely. The export does not change the database and generates no DROP statements. "
            "Restore should be performed into an empty database.",
            icon="warning",
            parent=self.root,
        ):
            return
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Save MySQL database backup",
            initialfile=f"{database}-backup.sql",
            defaultextension=".sql",
            filetypes=(("SQL backup", "*.sql"), ("All files", "*.*")),
        )
        if not path:
            return
        self._queue_job("backup", {"database": database, "path": path})

    def compare_schema_with_database(self):
        """Compare the active database to another schema using metadata-only queries."""
        if not self.connected:
            messagebox.showinfo(
                "Schema comparison",
                "Connect to MySQL before comparing databases.",
                parent=self.root,
            )
            return
        if not self.current_db:
            messagebox.showinfo(
                "Schema comparison",
                "Select the source database first, then start the comparison.",
                parent=self.root,
            )
            return
        target = simpledialog.askstring(
            "Compare database schemas",
            f"Source database: {self.current_db}\nEnter the target database name:",
            parent=self.root,
        )
        if not target or not target.strip():
            return
        target = target.strip()
        if target.casefold() == self.current_db.casefold():
            messagebox.showwarning(
                "Schema comparison",
                "Choose a target database different from the source database.",
                parent=self.root,
            )
            return
        try:
            quote_schema_identifier(target)
        except SchemaComparisonError as exc:
            messagebox.showwarning("Schema comparison", str(exc), parent=self.root)
            return
        self._queue_job(
            "schema_compare",
            {"source_database": self.current_db, "target_database": target},
        )

    def show_schema_compare_report(self, report):
        """Display the read-only comparison and a saveable additive migration preview."""
        win = tk.Toplevel(self.root)
        source = report.get("source_database", "")
        target = report.get("target_database", "")
        win.title(f"Schema comparison — {source} → {target}")
        win.geometry("1120x760")
        win.minsize(820, 560)
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        summary = report.get("summary", {})
        counts = summary.get("counts", {})
        summary_text = (
            f"{source} → {target} · {summary.get('common_tables', 0)} common table(s) · "
            f"{summary.get('generated_statements', 0)} additive statement(s) · "
            f"{summary.get('change_count', 0)} difference(s)"
        )
        ttk.Label(outer, text=summary_text, font=("Segoe UI", 10, "bold")).pack(
            anchor="w", pady=(0, 8)
        )
        ttk.Label(
            outer,
            text=(
                "Read-only comparison. The migration preview only creates missing tables "
                "and adds missing columns. It does not drop or modify existing objects, "
                "and is never executed automatically."
            ),
            foreground="#64748B",
            wraplength=1040,
        ).pack(anchor="w", pady=(0, 8))
        diff_frame = ttk.LabelFrame(outer, text="Schema differences", padding=7)
        diff_frame.pack(fill=tk.BOTH, expand=True)
        columns = ("kind", "table", "column", "details")
        tree = ttk.Treeview(diff_frame, columns=columns, show="headings", height=11)
        for col, title, width in (
            ("kind", "Difference", 190),
            ("table", "Table", 160),
            ("column", "Column / Object", 180),
            ("details", "Details", 560),
        ):
            tree.heading(col, text=title)
            tree.column(col, width=width, stretch=True)
        yscroll = ttk.Scrollbar(diff_frame, orient=tk.VERTICAL, command=tree.yview)
        xscroll = ttk.Scrollbar(diff_frame, orient=tk.HORIZONTAL, command=tree.xview)
        tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        xscroll.pack(side=tk.BOTTOM, fill=tk.X)
        yscroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(fill=tk.BOTH, expand=True)
        for item in report.get("changes", []):
            tree.insert(
                "", tk.END,
                values=(
                    item.get("kind", ""),
                    item.get("table", ""),
                    item.get("column", ""),
                    item.get("details", ""),
                ),
            )

        migration_frame = ttk.LabelFrame(outer, text="Additive migration preview — review before use", padding=7)
        migration_frame.pack(fill=tk.BOTH, expand=True, pady=(9, 0))
        migration_text = tk.Text(
            migration_frame, height=12, wrap=tk.NONE,
            font=(self.font.actual("family"), 10),
            background="#FFFFFF", foreground="#172033",
        )
        migration_y = ttk.Scrollbar(migration_frame, orient=tk.VERTICAL, command=migration_text.yview)
        migration_x = ttk.Scrollbar(migration_frame, orient=tk.HORIZONTAL, command=migration_text.xview)
        migration_text.configure(yscrollcommand=migration_y.set, xscrollcommand=migration_x.set)
        migration_x.pack(side=tk.BOTTOM, fill=tk.X)
        migration_y.pack(side=tk.RIGHT, fill=tk.Y)
        migration_text.pack(fill=tk.BOTH, expand=True)
        migration_sql = str(report.get("migration_sql", ""))
        migration_text.insert("1.0", migration_sql)
        migration_text.configure(state=tk.DISABLED)

        actions = ttk.Frame(outer)
        actions.pack(fill=tk.X, pady=(8, 0))

        def copy_migration():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(migration_sql)
                self.hint_var.set("Migration preview copied to clipboard.")
            except tk.TclError:
                messagebox.showwarning(
                    "Copy migration",
                    "The clipboard is not available.",
                    parent=win,
                )

        def save_migration():
            path = filedialog.asksaveasfilename(
                parent=win,
                title="Save additive schema migration",
                initialfile=f"{source}-to-{target}-migration.sql",
                defaultextension=".sql",
                filetypes=(("SQL migration", "*.sql"), ("All files", "*.*")),
            )
            if not path:
                return
            try:
                destination = Path(path)
                destination.write_text(migration_sql, encoding="utf-8", newline="\n")
            except (OSError, ValueError) as exc:
                messagebox.showerror("Save migration", str(exc), parent=win)
                return
            self.hint_var.set(f"Migration preview saved to {path}")

        ttk.Button(actions, text="Copy migration SQL", command=copy_migration).pack(side=tk.LEFT)
        ttk.Button(actions, text="Save migration .sql…", command=save_migration).pack(side=tk.LEFT, padx=6)
        ttk.Button(actions, text="Close", command=win.destroy).pack(side=tk.RIGHT)

    def show_schema_diagram(self):
        if not self.connected:
            messagebox.showinfo("ER Diagram", "Connect to a MySQL database first.", parent=self.root)
            return
        if not self.current_db:
            messagebox.showinfo("ER Diagram", "Select a database first, then open Visual ER Diagram.", parent=self.root)
            return
        self._queue_job("schema_diagram")

    def show_schema_diagram_window(self, snapshot):
        """Render a read-only, exportable entity-relationship diagram."""
        tables = list(snapshot.get("tables", []))
        foreign_keys = list(snapshot.get("foreign_keys", []))
        if not tables:
            messagebox.showinfo("ER Diagram", "No tables were found in this database.", parent=self.root)
            return
        win = tk.Toplevel(self.root)
        win.title(f"ER Diagram - {snapshot.get('database', '')}")
        win.geometry("1120x760")
        win.minsize(760, 520)
        outer = ttk.Frame(win, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)
        toolbar = ttk.Frame(outer)
        toolbar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(toolbar, text=f"{snapshot.get('database', '')} · {len(tables)} tables · {len(foreign_keys)} foreign-key column(s)").pack(side=tk.LEFT)
        canvas_frame = ttk.Frame(outer)
        canvas_frame.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(canvas_frame, background="#f4f6fa", highlightthickness=1,
                           highlightbackground="#cbd5e1")
        xbar = ttk.Scrollbar(canvas_frame, orient=tk.HORIZONTAL, command=canvas.xview)
        ybar = ttk.Scrollbar(canvas_frame, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        xbar.pack(side=tk.BOTTOM, fill=tk.X)
        ybar.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        node_width = 270
        gap_x, gap_y, margin = 110, 65, 50
        columns_per_row = 3
        node_data = {}
        prepared = []
        row_heights = []
        for index, table in enumerate(tables):
            name = str(table.get("name", ""))
            column_list = snapshot.get("columns", {}).get(name, [])
            indexes = snapshot.get("indexes", {}).get(name, [])
            index_columns = {column for item in indexes for column in item.get("columns", [])}
            height = max(170, 34 + max(1, len(column_list)) * 23 + 26)
            row, col = divmod(index, columns_per_row)
            if row >= len(row_heights):
                row_heights.append(0)
            row_heights[row] = max(row_heights[row], height)
            prepared.append((table, name, column_list, index_columns, height, row, col))
        row_tops = []
        current_y = margin
        for height in row_heights:
            row_tops.append(current_y)
            current_y += height + gap_y
        for table, name, column_list, index_columns, height, row, col in prepared:
            x = margin + col * (node_width + gap_x)
            y = row_tops[row]
            node_data[name] = {
                "x": x, "y": y, "width": node_width, "height": height,
                "columns": column_list, "index_columns": index_columns,
                "table": table,
            }

        def column_y(node, column_name):
            for i, column in enumerate(node["columns"]):
                if str(column.get("name", "")).casefold() == str(column_name).casefold():
                    return node["y"] + 34 + i * 23 + 11
            return node["y"] + 48

        # Relationships are drawn first so the table cards remain legible.
        for relation in foreign_keys:
            source = node_data.get(relation.get("table"))
            target = node_data.get(relation.get("referenced_table")) if relation.get("referenced_schema") in (None, "", snapshot.get("database")) else None
            if not source or not target:
                continue
            sx = source["x"] + source["width"]
            sy = column_y(source, relation.get("column"))
            tx = target["x"]
            ty = column_y(target, relation.get("referenced_column"))
            middle = (sx + tx) / 2
            canvas.create_line(sx, sy, middle, sy, tx, ty, tx, ty,
                               fill="#64748b", width=1.7, arrow=tk.LAST,
                               arrowshape=(9, 11, 4), smooth=True, tags=("relationship",))
            canvas.create_text(middle, (sy + ty) / 2 - 8,
                               text=f"{relation.get('column')} → {relation.get('referenced_column')}",
                               fill="#475569", font=("Segoe UI", 8),
                               tags=("relationship-label",))

        for name, node in node_data.items():
            x, y, w, h = node["x"], node["y"], node["width"], node["height"]
            canvas.create_rectangle(x + 3, y + 4, x + w + 3, y + h + 4,
                                    fill="#dbe2ea", outline="", tags=("table-shadow",))
            canvas.create_rectangle(x, y, x + w, y + h,
                                    fill="#ffffff", outline="#94a3b8", width=1.3,
                                    tags=("table-card",))
            canvas.create_rectangle(x, y, x + w, y + 34,
                                    fill="#1e3a5f", outline="#1e3a5f",
                                    tags=("table-header",))
            canvas.create_text(x + 12, y + 17, text=name, anchor="w",
                               fill="#ffffff", font=("Segoe UI", 10, "bold"))
            if not node["columns"]:
                canvas.create_text(x + 12, y + 48, text="No column metadata",
                                   anchor="w", fill="#64748b", font=("Segoe UI", 9))
            for i, column in enumerate(node["columns"]):
                cy = y + 34 + i * 23
                col_name = str(column.get("name", ""))
                key = str(column.get("key") or "")
                marker = "PK" if key == "PRI" else ("UK" if key == "UNI" else ("FK" if any(
                    r.get("table") == name and str(r.get("column", "")).casefold() == col_name.casefold()
                    for r in foreign_keys
                ) else ""))
                type_name = str(column.get("type") or "")
                canvas.create_text(x + 10, cy + 11, text=(marker + "  " if marker else "") + col_name,
                                   anchor="w", fill="#0f172a" if marker else "#334155",
                                   font=("Segoe UI", 9, "bold" if marker else "normal"))
                canvas.create_text(x + w - 10, cy + 11, text=type_name[:26],
                                   anchor="e", fill="#64748b", font=("Segoe UI", 8))
                if i < len(node["columns"]) - 1:
                    canvas.create_line(x + 8, cy + 22, x + w - 8, cy + 22,
                                       fill="#e2e8f0", width=1)
        total_width = margin * 2 + columns_per_row * node_width + (columns_per_row - 1) * gap_x
        total_height = margin + sum(row_heights) + max(0, len(row_heights) - 1) * gap_y + margin
        canvas.configure(scrollregion=(0, 0, total_width, total_height))

        def zoom(factor):
            canvas.scale("all", 0, 0, factor, factor)
            region = canvas.bbox("all")
            if region:
                canvas.configure(scrollregion=region)

        ttk.Button(toolbar, text="Zoom +", command=lambda: zoom(1.15)).pack(side=tk.RIGHT, padx=2)
        ttk.Button(toolbar, text="Zoom −", command=lambda: zoom(1 / 1.15)).pack(side=tk.RIGHT, padx=2)
        ttk.Button(toolbar, text="Fit", command=lambda: (canvas.xview_moveto(0), canvas.yview_moveto(0))).pack(side=tk.RIGHT, padx=2)

        def export_svg():
            path = filedialog.asksaveasfilename(
                parent=win, title="Export ER diagram as SVG",
                defaultextension=".svg", filetypes=[("SVG image", "*.svg")],
                initialfile=f"{snapshot.get('database', 'schema')}-er-diagram.svg",
            )
            if not path:
                return
            parts = [
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_width}" height="{total_height}" viewBox="0 0 {total_width} {total_height}">',
                '<rect width="100%" height="100%" fill="#f4f6fa"/>',
            ]
            for relation in foreign_keys:
                source = node_data.get(relation.get("table"))
                target = node_data.get(relation.get("referenced_table")) if relation.get("referenced_schema") in (None, "", snapshot.get("database")) else None
                if not source or not target:
                    continue
                sx = source["x"] + source["width"]
                sy = column_y(source, relation.get("column"))
                tx = target["x"]
                ty = column_y(target, relation.get("referenced_column"))
                middle = (sx + tx) / 2
                parts.append(f'<path d="M {sx} {sy} L {middle} {sy} L {tx} {ty}" fill="none" stroke="#64748b" stroke-width="1.7"/>')
                parts.append(f'<text x="{middle}" y="{(sy + ty) / 2 - 8}" font-size="10" fill="#475569">{html.escape(str(relation.get("column")))} → {html.escape(str(relation.get("referenced_column")))}</text>')
            for name, node in node_data.items():
                x, y, w, h = node["x"], node["y"], node["width"], node["height"]
                parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="5" fill="#fff" stroke="#94a3b8"/>')
                parts.append(f'<path d="M {x} {y+5} Q {x} {y} {x+5} {y} L {x+w-5} {y} Q {x+w} {y} {x+w} {y+5} L {x+w} {y+34} L {x} {y+34} Z" fill="#1e3a5f"/>')
                parts.append(f'<text x="{x+12}" y="{y+22}" fill="#fff" font-size="13" font-weight="bold">{html.escape(name)}</text>')
                for i, column in enumerate(node["columns"]):
                    cy = y + 34 + i * 23
                    col_name = str(column.get("name", ""))
                    key = str(column.get("key") or "")
                    marker = "PK" if key == "PRI" else ("UK" if key == "UNI" else ("FK" if any(
                        r.get("table") == name and str(r.get("column", "")).casefold() == col_name.casefold()
                        for r in foreign_keys
                    ) else ""))
                    label = (marker + "  " if marker else "") + col_name
                    parts.append(f'<text x="{x+10}" y="{cy+15}" fill="#334155" font-size="11">{html.escape(label)}</text>')
                    parts.append(f'<text x="{x+w-10}" y="{cy+15}" text-anchor="end" fill="#64748b" font-size="10">{html.escape(str(column.get("type") or "")[:26])}</text>')
            parts.append("</svg>")
            try:
                Path(path).write_text("\n".join(parts), encoding="utf-8")
            except OSError as exc:
                messagebox.showerror("ER Diagram", f"Could not save SVG: {exc}", parent=win)
                return
            messagebox.showinfo("ER Diagram", "SVG diagram exported successfully.", parent=win)

        ttk.Button(toolbar, text="Export SVG…", command=export_svg).pack(side=tk.RIGHT, padx=(8, 2))
        canvas.bind("<ButtonPress-1>", lambda event: canvas.scan_mark(event.x, event.y))
        canvas.bind("<B1-Motion>", lambda event: canvas.scan_dragto(event.x, event.y, gain=1))
        canvas.bind("<MouseWheel>", lambda event: (zoom(1.1 if event.delta > 0 else 1 / 1.1), "break"))
        ttk.Label(outer, text="PK = primary key · UK = unique key · FK = foreign key · Use the scrollbars to navigate.",
                  foreground="#64748b").pack(anchor="w", pady=(8, 0))

    def show_database_dashboard(self):
        """Open or focus the live, read-only database overview dashboard."""
        if not self.connected:
            messagebox.showinfo("Database Dashboard", "Connect to MySQL first.", parent=self.root)
            return
        if not self.current_db:
            messagebox.showinfo("Database Dashboard", "Select a database first.", parent=self.root)
            return
        existing = getattr(self, "_database_dashboard_window", None)
        if existing is not None:
            try:
                if existing.window.winfo_exists():
                    existing.window.deiconify()
                    existing.window.lift()
                    self.refresh_database_dashboard()
                    return
            except tk.TclError:
                pass
        self._database_dashboard_window = DatabaseDashboardWindow(
            self.root, self.refresh_database_dashboard,
            self.show_schema_explorer, self.preview_dashboard_table,
        )
        self.refresh_database_dashboard()

    def refresh_database_dashboard(self):
        if self._database_dashboard_pending:
            dashboard = getattr(self, "_database_dashboard_window", None)
            if dashboard is not None:
                dashboard.set_status("A dashboard refresh is already running.")
            return False
        if not self.connected or not self.current_db:
            dashboard = getattr(self, "_database_dashboard_window", None)
            if dashboard is not None:
                dashboard.set_status("Connect and select a database before refreshing.")
            return False
        self._database_dashboard_pending = True
        dashboard = getattr(self, "_database_dashboard_window", None)
        if dashboard is not None:
            dashboard.set_loading(True)
        if not self._queue_job("dashboard"):
            self._database_dashboard_pending = False
            if dashboard is not None:
                dashboard.set_loading(False)
                dashboard.set_status("The database worker is shutting down; refresh was not queued.")
            return False
        return True

    def preview_dashboard_table(self, table_name, database):
        """Preview a table selected from the metadata dashboard using quoted identifiers."""
        if not self.connected:
            return
        quoted_database = quote_schema_identifier(str(database))
        quoted_table = quote_schema_identifier(str(table_name))
        # Both identifiers are validated and backtick-quoted by quote_schema_identifier.
        self.inject(f"SELECT * FROM {quoted_database}.{quoted_table} LIMIT 100;")  # nosec B608

    def show_schema_explorer(self):
        if not self.connected:
            messagebox.showinfo("Schema Explorer", "Connect to a MySQL database first.", parent=self.root)
            return
        if not self.current_db:
            messagebox.showinfo("Schema Explorer", "Select a database first, then open Schema Explorer.", parent=self.root)
            return
        self._queue_job("schema")

    def show_schema_window(self, snapshot):
        win = tk.Toplevel(self.root)
        win.title(f"Schema Explorer - {snapshot.get('database', '')}")
        win.geometry("960x620")
        win.minsize(720, 460)
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        header = ttk.Frame(outer)
        header.pack(fill=tk.X)
        ttk.Label(header, text=f"Database: {snapshot.get('database', '')}",
                  font=("Segoe UI", 11, "bold")).pack(side=tk.LEFT)
        if snapshot.get("truncated"):
            ttk.Label(header, text="Metadata limit reached; narrow the database or search.",
                      foreground="#9A6700").pack(side=tk.RIGHT)
        search_var = tk.StringVar()
        search_bar = ttk.Frame(outer)
        search_bar.pack(fill=tk.X, pady=(10, 8))
        ttk.Label(search_bar, text="Filter tables, columns or indexes:").pack(side=tk.LEFT)
        search = ttk.Entry(search_bar, textvariable=search_var)
        search.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        refresh = ttk.Button(search_bar, text="Refresh", command=lambda: (win.destroy(), self.show_schema_explorer()))
        refresh.pack(side=tk.RIGHT)
        frame = ttk.Frame(outer)
        frame.pack(fill=tk.BOTH, expand=True)
        columns = ("kind", "type", "nullable", "key", "extra")
        tree = ttk.Treeview(frame, columns=columns, show="tree headings")
        tree.heading("#0", text="Table / column")
        tree.heading("kind", text="Object")
        tree.heading("type", text="Data type")
        tree.heading("nullable", text="Nullable")
        tree.heading("key", text="Key")
        tree.heading("extra", text="Extra / indexes")
        tree.column("#0", width=230, stretch=True)
        tree.column("kind", width=90, stretch=False)
        tree.column("type", width=180, stretch=True)
        tree.column("nullable", width=80, stretch=False)
        tree.column("key", width=70, stretch=False)
        tree.column("extra", width=220, stretch=True)
        yscroll = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tree.yview)
        xscroll = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=tree.xview)
        tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        xscroll.pack(side=tk.BOTTOM, fill=tk.X)
        yscroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(fill=tk.BOTH, expand=True)
        table_nodes = {}

        def populate(*_):
            tree.delete(*tree.get_children(""))
            table_nodes.clear()
            needle = search_var.get().casefold().strip()
            for table in snapshot.get("tables", []):
                name = table["name"]
                table_columns = snapshot.get("columns", {}).get(name, [])
                table_indexes = snapshot.get("indexes", {}).get(name, [])
                child_match = any(needle in item["name"].casefold() for item in table_columns) if needle else False
                index_match = any(needle in item["name"].casefold() for item in table_indexes) if needle else False
                if needle and needle not in name.casefold() and not child_match and not index_match:
                    continue
                info = f"{table.get('engine') or '—'} · ~{table.get('rows') if table.get('rows') is not None else '—'} rows"
                node = tree.insert("", tk.END, text=name,
                                   values=("TABLE", table.get("type") or "", "", "", info),
                                   open=bool(needle and (child_match or index_match)))
                table_nodes[node] = name
                for column in table_columns:
                    if needle and needle not in name.casefold() and needle not in column["name"].casefold() and not index_match:
                        continue
                    tree.insert(node, tk.END, text=column["name"],
                                values=("COLUMN", column.get("type") or "",
                                        column.get("nullable") or "", column.get("key") or "",
                                        column.get("extra") or ""))
                for index in table_indexes:
                    if needle and needle not in name.casefold() and needle not in index.get("name", "").casefold() and not child_match:
                        continue
                    label = ", ".join(index.get("columns", []))
                    uniqueness = "UNIQUE" if index.get("unique") else "NON-UNIQUE"
                    tree.insert(node, tk.END, text=index.get("name", ""),
                                values=("INDEX", index.get("type") or "", "", "",
                                        f"{uniqueness} · {label}"))

        def selected_table():
            selected = tree.selection()
            if not selected:
                return None
            node = selected[0]
            parent = tree.parent(node)
            return table_nodes.get(node) or table_nodes.get(parent)

        def describe_selected():
            name = selected_table()
            if not name:
                messagebox.showinfo("Schema Explorer", "Select a table or one of its columns.", parent=win)
                return
            quoted = quote_schema_identifier(str(name))
            self.inject(f"DESCRIBE {quoted};")

        def preview_selected():
            name = selected_table()
            if not name:
                messagebox.showinfo("Schema Explorer", "Select a table or one of its columns.", parent=win)
                return
            database = quote_schema_identifier(str(snapshot.get("database", "")))
            table_name = quote_schema_identifier(str(name))
            # Preview identifiers are validated and backtick-quoted before interpolation.
            self.inject(f"SELECT * FROM {database}.{table_name} LIMIT 100;")  # nosec B608

        tree.bind("<Double-1>", lambda _event: describe_selected())
        search_var.trace_add("write", populate)
        populate()
        actions = ttk.Frame(outer)
        actions.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(actions, text=f"{len(snapshot.get('tables', []))} table(s) loaded").pack(side=tk.LEFT)
        ttk.Button(actions, text="Describe selected", command=describe_selected).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(actions, text="Preview 100 rows", command=preview_selected).pack(side=tk.RIGHT)

    def report_callback_exception(self, exc_type, exc_value, exc_traceback):
        """Log callback failures and recover an authenticated but hidden workspace."""
        logging.error(
            "Unhandled user-interface callback exception",
            exc_info=(exc_type, exc_value, exc_traceback),
        )

        # Startup and authentication flows intentionally withdraw the shell while
        # dialogs are active. Once the master password has been verified, never let
        # an unrelated later Tk callback error leave the process hidden indefinitely.
        if bool(getattr(self, "master_authenticated", False)):
            try:
                if not self.root.winfo_viewable():
                    self.root.deiconify()
                    self.root.lift()
                    hint_var = getattr(self, "hint_var", None)
                    if hint_var is not None:
                        hint_var.set(
                            "Master password verified · an interface error occurred. "
                            "Your workspace is available."
                        )
                    update_status = getattr(self, "update_status", None)
                    if callable(update_status):
                        update_status()
            except Exception:
                logging.exception("Could not reveal the authenticated workspace after a UI callback error")

        try:
            messagebox.showerror(
                f"{APP_NAME} encountered an error",
                f"{exc_value}\n\nDetails were saved to the application log in:\n{LOG_DIR}",
                parent=self.root,
            )
        except Exception:
            # Message-box backends can fail for reasons other than TclError (for
            # example, a damaged Tk interpreter). Do not let the error reporter
            # itself throw another uncaught callback exception.
            logging.exception("Could not display the user-interface callback error dialog")

    def show_diagnostics(self):
        messagebox.showinfo(f"{APP_NAME} Environment Check", runtime_diagnostics(), parent=self.root)

    def show_feature_governance(self):
        """Expose runtime policy controls and a redacted, bounded audit view."""
        win = tk.Toplevel(self.root, bg="white", padx=16, pady=14)
        win.title("MySQL IDLE Feature Governance")
        win.geometry("720x560")
        win.minsize(580, 420)
        win.transient(self.root)

        tk.Label(win, text="Runtime policy controls", bg="white",
                 font=("Segoe UI", 12, "bold"), anchor="w").pack(fill=tk.X, pady=(0, 4))
        tk.Label(
            win,
            text="Policies apply to Windows SQL execution and the paired Android companion. "
                 "High-impact statements require one-time approval. The audit trail stores only a "
                 "statement fingerprint and decision, never SQL text or credentials.",
            bg="white", fg="#555555", justify=tk.LEFT, wraplength=680, anchor="w",
        ).pack(fill=tk.X, pady=(0, 12))

        read_only_var = tk.BooleanVar(value=self.governor.read_only)
        mobile_var = tk.BooleanVar(value=self.governor.mobile_companion_enabled)
        ttk.Checkbutton(
            win, text="Read-only mode — block writes, schema changes and administrative SQL",
            variable=read_only_var,
        ).pack(anchor="w", pady=3)
        ttk.Checkbutton(
            win, text="Allow Android / Mobile Companion",
            variable=mobile_var,
        ).pack(anchor="w", pady=3)

        notes = self.governor.forced_policy_notes
        notes_text = "Environment overrides: " + (" ".join(notes) if notes else "none")
        tk.Label(win, text=notes_text, bg="white", fg="#7c2d12",
                 wraplength=680, justify=tk.LEFT, anchor="w").pack(fill=tk.X, pady=(4, 10))

        tk.Label(win, text="Recent policy decisions (newest at bottom)", bg="white",
                 font=("Segoe UI", 10, "bold"), anchor="w").pack(fill=tk.X)
        audit = tk.Text(win, height=14, wrap=tk.WORD, state=tk.DISABLED,
                        font=("Consolas", 9), bg="#f7f9fc", relief=tk.SOLID, borderwidth=1)
        audit.pack(fill=tk.BOTH, expand=True, pady=(5, 10))

        def refresh_audit():
            events = self.governor.audit_events(60)
            audit.configure(state=tk.NORMAL)
            audit.delete("1.0", tk.END)
            for item in events:
                audit.insert(
                    tk.END,
                    f"{item['time']} | {item['decision'].upper()} | "
                    f"{item['category']}/{item['risk']} | {item['reason']} "
                    f"[{item['statement_digest']}]\n",
                )
            if not events:
                audit.insert(tk.END, "No policy events in this session yet.\n")
            audit.configure(state=tk.DISABLED)

        def apply_policy():
            self.governor.set_policy(
                read_only=read_only_var.get(),
                mobile_companion_enabled=mobile_var.get(),
            )
            self.cfg["feature_policy"] = self.governor.snapshot()
            save_config(self.cfg)
            read_only_var.set(self.governor.read_only)
            mobile_var.set(self.governor.mobile_companion_enabled)
            if not self.governor.mobile_companion_enabled and self.mobile_server is not None:
                self.stop_mobile_companion()
            self.with_output(lambda: self.write(
                "Feature Governance policy updated: "
                f"{'READ-ONLY' if self.governor.read_only else 'GUARDED'} mode; "
                f"mobile companion {'enabled' if self.governor.mobile_companion_enabled else 'disabled'}.\n",
                "info",
            ))
            refresh_audit()

        buttons = ttk.Frame(win)
        buttons.pack(fill=tk.X)
        ttk.Button(buttons, text="Refresh audit", command=refresh_audit).pack(side=tk.LEFT)
        ttk.Button(buttons, text="Apply policy", command=apply_policy).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="Close", command=win.destroy).pack(side=tk.RIGHT, padx=8)
        refresh_audit()
        win.grab_set()

    def show_mobile_companion(self):
        if self._mobile_stopping:
            messagebox.showinfo("Mobile Companion", "The previous mobile session is still shutting down. Try again in a moment.", parent=self.root)
            return
        if not self.governor.feature_enabled("mobile_companion"):
            messagebox.showwarning(
                "Feature Governance",
                "The Android / Mobile Companion is disabled by the current feature policy.",
                parent=self.root,
            )
            return
        if self.mobile_server and self.mobile_server.running:
            self._show_mobile_companion_dialog()
            return
        consent = messagebox.askyesno(
            "Enable Android / Mobile Companion",
            "This starts a temporary web interface on your local network so an Android phone can run SQL through this computer.\n\n"
            "Security note: the phone must enter the same MySQL IDLE master password you set on this Windows computer, as well as the temporary pairing code. HTTPS uses certificate fingerprint verification. Enable it only on a trusted private Wi-Fi/LAN, never on public Wi-Fi, and never forward its port to the internet.\n\n"
            "Start it now?",
            icon="warning", parent=self.root,
        )
        if not consent:
            return
        try:
            from mobile_companion import MobileCompanionServer
            password_record = load_password_record(MASTER_PASSWORD_PATH)
            if password_record is None:
                raise RuntimeError("Set a MySQL IDLE master password before enabling the Android / Mobile Companion.")
            self.mobile_server = MobileCompanionServer(
                governor=self.governor, password_record=password_record
            )
            self.mobile_server.start()
            _set_mobile_companion_menu_state(
                self.tools_menu, companion_enabled=True, stop_enabled=True
            )
            self.with_output(lambda: self.write("Android / Mobile Companion enabled on the local network.\n", "info"))
            self._show_mobile_companion_dialog()
        except Exception as exc:
            logging.exception("Could not start mobile companion")
            if self.mobile_server is not None:
                try:
                    self.mobile_server.stop()
                except Exception:
                    logging.exception("Could not clean up a partially started mobile companion")
            self.mobile_server = None
            messagebox.showerror("Could not start mobile companion", f"{exc}\n\nCheck that the selected port is available and review the app log.", parent=self.root)

    def _show_mobile_companion_dialog(self):
        server = self.mobile_server
        if not server or not server.running:
            return
        win = tk.Toplevel(self.root, bg="white", padx=16, pady=14)
        win.title("Android / Mobile Companion")
        win.geometry("680x510")
        win.minsize(560, 450)
        win.transient(self.root)
        tk.Label(win, text="Verify this desktop in the MySQL IDLE Android app", bg="white", anchor="w", font=("Segoe UI", 10, "bold")).pack(fill=tk.X, pady=(0, 5))
        tk.Label(win, text="Keep both devices on the same trusted private Wi-Fi network. Do not port-forward this service.", bg="white", fg="#555555", anchor="w", wraplength=640, justify=tk.LEFT).pack(fill=tk.X, pady=(0, 6))
        url_var = tk.StringVar(value=server.url)
        url_entry = ttk.Entry(win, textvariable=url_var, state="readonly")
        url_entry.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(win, text="Copy HTTPS address", command=lambda: self._copy_text(server.url, win)).pack(anchor="e")
        tk.Label(win, text="TLS certificate SHA-256 fingerprint (compare every pair)", bg="white", anchor="w", font=("Segoe UI", 10, "bold")).pack(fill=tk.X, pady=(8, 5))
        fingerprint_entry = ttk.Entry(win, font=("Consolas", 9))
        fingerprint_entry.insert(0, server.certificate_fingerprint)
        fingerprint_entry.configure(state="readonly")
        fingerprint_entry.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(win, text="Copy certificate fingerprint", command=lambda: self._copy_text(server.certificate_fingerprint, win)).pack(anchor="e")
        tk.Label(win, text="Temporary pairing code (keep private)", bg="white", anchor="w", font=("Segoe UI", 10, "bold")).pack(fill=tk.X, pady=(8, 5))
        code_var = tk.StringVar(value=server.pairing_code)
        code_entry = ttk.Entry(win, textvariable=code_var, state="readonly", font=("Consolas", 11))
        code_entry.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(win, text="Copy pairing code", command=lambda: self._copy_text(server.pairing_code, win)).pack(anchor="e")
        tk.Label(win, text="On Android: enter this HTTPS address, compare the certificate fingerprint, then enter the same MySQL IDLE master password set on this Windows computer plus the temporary pairing code. A mismatch is rejected. Verified TLS protects traffic to the companion. For MySQL connections, leave verified TLS enabled and supply your server CA certificate if needed. Allow Windows Firewall access on private networks only. Stop the companion when finished.", bg="white", fg="#8a3636", wraplength=640, justify=tk.LEFT, anchor="w").pack(fill=tk.X, pady=(12, 8))
        buttons = tk.Frame(win, bg="white")
        buttons.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Button(buttons, text="Stop Companion", command=lambda: (self.stop_mobile_companion(), win.destroy())).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="Close Window", command=win.destroy).pack(side=tk.RIGHT, padx=8)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.grab_set()

    @staticmethod
    def _copy_text(value, owner):
        owner.clipboard_clear()
        owner.clipboard_append(value)
        owner.update_idletasks()

    def stop_mobile_companion(self):
        if self._mobile_stopping:
            return
        server, self.mobile_server = self.mobile_server, None
        if server is None:
            _set_mobile_companion_menu_state(
                self.tools_menu, companion_enabled=True, stop_enabled=False
            )
            return
        self._mobile_stopping = True
        _set_mobile_companion_menu_state(
            self.tools_menu, companion_enabled=False, stop_enabled=False
        )

        def stop_in_background():
            try:
                server.stop()
            except Exception:
                logging.exception("Error while stopping mobile companion")
            if self._closing:
                return
            try:
                self.root.after(0, self._mobile_companion_stopped)
            except tk.TclError:
                pass

        # A running mobile SQL request can hold its session lock until a server timeout;
        # never make the desktop UI wait for that cleanup.
        threading.Thread(target=stop_in_background, name="mysql-idle-mobile-stop", daemon=True).start()
        if not self._closing:
            self.with_output(lambda: self.write("Stopping Android / Mobile Companion; active mobile requests are being closed.\n", "info"))

    def _mobile_companion_stopped(self):
        self._mobile_stopping = False
        _set_mobile_companion_menu_state(
            self.tools_menu, companion_enabled=True, stop_enabled=False
        )
        if not self._closing:
            self.with_output(lambda: self.write("Android / Mobile Companion stopped; paired sessions were closed.\n", "info"))

    def insert_beginner_query(self):
        """Insert a safe server-information SELECT without executing it automatically."""
        sample = (
            "SELECT VERSION() AS mysql_version, "
            "DATABASE() AS current_database, "
            "CURRENT_USER() AS connected_account;"
        )
        self.set_input(sample)
        self.hint_var.set("Example inserted. Review it, then press Enter to execute this read-only SELECT.")
        self.text.focus_set()

    def show_beginner_guide(self):
        """Show a concise guided introduction and starter SQL examples."""
        win = tk.Toplevel(self.root, bg="white", padx=18, pady=16)
        win.title("MySQL IDLE — Beginner's Guide")
        win.geometry("720x720")
        win.minsize(620, 600)
        win.transient(self.root)

        tk.Label(
            win, text="Your first steps with MySQL IDLE",
            bg="white", fg="#172536", font=("Segoe UI", 17, "bold"), anchor="w",
        ).pack(fill=tk.X)
        tk.Label(
            win,
            text="Follow the steps below to connect, explore a database and write your first SQL query. "
                 "Advanced tools and security controls remain available from the menus.",
            bg="white", fg="#64748B", wraplength=680, justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(5, 14))

        steps = (
            ("1. Connect", "Choose File → Connect or use the Connect button. Select a database if you want it as the default."),
            ("2. Choose a database", "Use the Choose database button or Database → Use Database. Select the database you want to work with."),
            ("3. Explore tables", "Use Explore tables or Database → Schema Explorer to inspect tables, columns, indexes and a small row preview."),
            ("4. Write a query", "Enter a SELECT statement in the console below the toolbar. End it with a semicolon and press Enter."),
            ("5. Use the SQL Workspace", "Open Tools → SQL Workspace for saved .sql files, multiple tabs, completion, formatting and validation."),
            ("6. Review before changing data", "INSERT, UPDATE, DELETE, schema changes and administrative statements may need confirmation or may be blocked by Feature Governance."),
        )
        for heading, description in steps:
            card = tk.Frame(
                win, bg="#F8FAFC", padx=11, pady=8,
                highlightthickness=1, highlightbackground="#E2E8F0",
            )
            card.pack(fill=tk.X, pady=4)
            tk.Label(
                card, text=heading, bg="#F8FAFC", fg="#172536",
                font=("Segoe UI", 10, "bold"), anchor="w",
            ).pack(fill=tk.X)
            tk.Label(
                card, text=description, bg="#F8FAFC", fg="#475569",
                font=("Segoe UI", 9), anchor="w", justify=tk.LEFT, wraplength=650,
            ).pack(fill=tk.X, pady=(3, 0))

        tk.Label(
            win, text="A simple SELECT pattern",
            bg="white", fg="#172536", font=("Segoe UI", 10, "bold"), anchor="w",
        ).pack(fill=tk.X, pady=(12, 5))
        example = tk.Text(
            win, height=5, wrap=tk.NONE, font=("Consolas", 10),
            bg="#F8FAFC", fg="#173B37", relief=tk.SOLID, borderwidth=1,
            padx=10, pady=8,
        )
        example.pack(fill=tk.X)
        example.insert(
            "1.0",
            "SELECT column_name\n"
            "FROM your_table\n"
            "WHERE column_name = 'value'\n"
            "ORDER BY column_name\n"
            "LIMIT 20;",
        )
        example.configure(state=tk.DISABLED)
        tk.Label(
            win,
            text="Replace your_table and column_name with names from Schema Explorer. "
                 "LIMIT keeps the example result small; the query is shown for learning and is not run automatically.",
            bg="white", fg="#64748B", wraplength=680, justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(5, 0))

        actions = tk.Frame(win, bg="white")
        actions.pack(fill=tk.X, pady=(12, 0))
        ttk.Button(
            actions, text="Insert a safe example query",
            command=lambda: (self.insert_beginner_query(), win.destroy()),
        ).pack(side=tk.LEFT)
        ttk.Button(actions, text="Open SQL Workspace", command=self.show_sql_workspace).pack(
            side=tk.LEFT, padx=(8, 0)
        )
        ttk.Button(actions, text="Close", command=win.destroy).pack(side=tk.RIGHT)

    def menu_help(self):
        self.with_output(self.show_help)

    def menu_about(self):
        messagebox.showinfo(
            f"About {APP_NAME}",
            f"{APP_NAME} {APP_VERSION}\nAn IDLE-style shell for MySQL / MariaDB.\n\n"
            f"Python {os.sys.version.split()[0]}  |  PyMySQL {getattr(pymysql, '__version__', '?')}",
            parent=self.root,
        )

    def run_script(self):
        path = filedialog.askopenfilename(
            title="Run SQL Script", parent=self.root,
            filetypes=[("SQL files", "*.sql"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            sql = Path(path).read_text(encoding="utf-8-sig")
        except Exception as exc:
            messagebox.showerror("Cannot read file", str(exc), parent=self.root)
            return

        statements, rest = split_sql(sql)
        if rest.strip():
            statements.append(rest.strip())
        statements = [stmt for stmt in statements if not is_blank_sql(stmt)]
        self.pending = ""
        approved_statements = self._preflight_statements(statements, source=os.path.basename(path))
        if approved_statements is None:
            return
        self._queue_job("script", {
            "statements": statements, "name": os.path.basename(path),
            "approved_statements": approved_statements,
        })

    def save_log(self):
        path = filedialog.asksaveasfilename(
            title="Save Shell Log", parent=self.root, defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if path:
            try:
                Path(path).write_text(self.text.get("1.0", "end-1c"), encoding="utf-8")
            except Exception as exc:
                messagebox.showerror("Cannot save", str(exc), parent=self.root)


    def keep_result_for_comparison(self):
        """Keep a session-only copy of the current result spool as a baseline."""
        if self.busy_count:
            messagebox.showinfo(
                "Result comparison",
                "Wait for the current background task to finish before changing the comparison snapshot.",
                parent=self.root,
            )
            return
        if not self.last_result:
            messagebox.showinfo(
                "Result comparison", "Run a SELECT query first.", parent=self.root
            )
            return
        result = dict(self.last_result)
        if not os.path.isfile(result.get("path", "")):
            messagebox.showerror(
                "Result comparison", "The current result spool is no longer available.",
                parent=self.root,
            )
            return
        snapshot_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix="comparison_reference_", suffix=".csv",
                dir=self.worker._temp_dir.name, delete=False,
            ) as handle:
                snapshot_path = handle.name
            shutil.copyfile(result["path"], snapshot_path)
        except OSError as exc:
            if snapshot_path:
                try:
                    os.unlink(snapshot_path)
                except OSError:
                    pass
            messagebox.showerror(
                "Result comparison", f"Could not preserve this result: {exc}",
                parent=self.root,
            )
            return

        previous = self.comparison_snapshot
        self.comparison_snapshot = {
            "columns": list(result["columns"]),
            "row_count": result["row_count"],
            "path": snapshot_path,
        }
        if previous and previous.get("path"):
            try:
                os.unlink(previous["path"])
            except OSError:
                pass
        self.hint_var.set(
            f"Comparison snapshot saved · {result['row_count']:,} row(s)"
        )

    def clear_comparison_snapshot(self):
        if self.busy_count:
            messagebox.showinfo(
                "Result comparison",
                "Wait for the current background task to finish before clearing the comparison snapshot.",
                parent=self.root,
            )
            return
        previous = self.comparison_snapshot
        if not previous:
            self.hint_var.set("No comparison snapshot is saved.")
            return
        self.comparison_snapshot = None
        if previous.get("path"):
            try:
                os.unlink(previous["path"])
            except OSError:
                pass
        self.hint_var.set("Comparison snapshot cleared.")

    def compare_results(self):
        """Compare the current result with the session snapshot on the worker thread."""
        if self.busy_count:
            messagebox.showinfo(
                "Result comparison",
                "Wait for the current background task to finish before comparing results.",
                parent=self.root,
            )
            return
        if not self.comparison_snapshot:
            messagebox.showinfo(
                "Result comparison",
                "No comparison snapshot is saved. Run a query, then choose Results → Keep Current Result for Comparison.",
                parent=self.root,
            )
            return
        if not self.last_result:
            messagebox.showinfo(
                "Result comparison", "Run the current query before comparing results.",
                parent=self.root,
            )
            return

        reference = dict(self.comparison_snapshot)
        current = dict(self.last_result)
        if not os.path.isfile(reference.get("path", "")) or not os.path.isfile(current.get("path", "")):
            messagebox.showerror(
                "Result comparison", "One of the result files is no longer available.",
                parent=self.root,
            )
            return

        current_names = {}
        for name in current.get("columns", []):
            current_names.setdefault(str(name).casefold(), []).append(str(name))
        common_keys = [
            str(name) for name in reference.get("columns", [])
            if len(current_names.get(str(name).casefold(), [])) == 1
            and sum(1 for candidate in reference.get("columns", [])
                    if str(candidate).casefold() == str(name).casefold()) == 1
            and str(name).casefold() in current_names
        ]

        picker = tk.Toplevel(self.root)
        picker.title("Compare SQL Results")
        picker.transient(self.root)
        picker.resizable(True, True)
        picker.geometry("470x430")
        outer = ttk.Frame(picker, padding=14)
        outer.pack(fill=tk.BOTH, expand=True)
        ttk.Label(
            outer,
            text="Choose stable key columns (optional)",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            outer,
            text=(
                "Select one or more columns that uniquely identify a row in both results. "
                "A one-to-one match with different values is reported as Changed. "
                "With no key selected, rows are compared by exact content and duplicate count."
            ),
            wraplength=425,
            justify=tk.LEFT,
        ).pack(anchor="w", pady=(6, 10))
        key_frame = ttk.Frame(outer)
        key_frame.pack(fill=tk.BOTH, expand=True)
        key_list = tk.Listbox(
            key_frame, selectmode=tk.EXTENDED, exportselection=False, height=12
        )
        key_scroll = ttk.Scrollbar(key_frame, orient=tk.VERTICAL, command=key_list.yview)
        key_list.configure(yscrollcommand=key_scroll.set)
        key_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        key_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        for name in common_keys:
            key_list.insert(tk.END, name)
        if not common_keys:
            key_list.insert(tk.END, "(No unambiguous common columns)")
            key_list.configure(state=tk.DISABLED)
        ttk.Label(
            outer,
            text="Values are compared using the result spool text representation.",
            foreground="#64748B",
        ).pack(anchor="w", pady=(8, 0))

        actions = ttk.Frame(outer)
        actions.pack(fill=tk.X, pady=(12, 0))

        def start_comparison():
            selected = [key_list.get(index) for index in key_list.curselection()]
            try:
                details_fd, details_path = tempfile.mkstemp(
                    prefix="comparison_details_", suffix=".csv",
                    dir=self.worker._temp_dir.name,
                )
                os.close(details_fd)
            except OSError as exc:
                messagebox.showerror(
                    "Result comparison",
                    f"Could not prepare the difference report: {exc}",
                    parent=picker,
                )
                return
            picker.destroy()
            self.hint_var.set("Comparing complete result sets in the background...")
            self._queue_job(
                "compare_results",
                {
                    "reference": reference,
                    "current": current,
                    "key_columns": selected,
                    "details_path": details_path,
                },
            )

        ttk.Button(actions, text="Compare", command=start_comparison).pack(side=tk.RIGHT)
        ttk.Button(actions, text="Cancel", command=picker.destroy).pack(side=tk.RIGHT, padx=(0, 8))
        picker.protocol("WM_DELETE_WINDOW", picker.destroy)
        picker.grab_set()
        picker.wait_window()

    def show_result_comparison_report(self, report):
        """Display the bounded detail report produced by the disk-backed comparator."""
        win = tk.Toplevel(self.root, bg="white")
        win.title("SQL Result Comparison")
        win.geometry("1120x650")
        win.minsize(780, 460)
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text=(
                f"Reference: {report['reference_rows']:,} row(s)    "
                f"Current: {report['current_rows']:,} row(s)"
            ),
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            outer,
            text=(
                f"Added: {report['added']:,}    "
                f"Removed: {report['removed']:,}    "
                f"Changed: {report['changed']:,}"
            ),
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(6, 3))

        notes = []
        if report["key_columns"]:
            notes.append("Key: " + ", ".join(report["key_columns"]))
        else:
            notes.append("Exact-row comparison (no key selected)")
        if report["ambiguous_keys"]:
            notes.append(
                f"{report['ambiguous_keys']:,} non-unique key(s) were compared by exact row contents"
            )
        if report["added_columns"]:
            notes.append("Columns added: " + ", ".join(report["added_columns"]))
        if report["removed_columns"]:
            notes.append("Columns removed: " + ", ".join(report["removed_columns"]))
        ttk.Label(
            outer, text=" · ".join(notes), foreground="#64748B",
            wraplength=1080, justify=tk.LEFT,
        ).pack(anchor="w", pady=(0, 9))

        table_frame = ttk.Frame(outer)
        table_frame.pack(fill=tk.BOTH, expand=True)
        columns = ("change", "key", "before", "after", "count")
        tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=18)
        tree.heading("change", text="Change")
        tree.heading("key", text="Key")
        tree.heading("before", text="Reference row")
        tree.heading("after", text="Current row")
        tree.heading("count", text="Rows")
        tree.column("change", width=95, minwidth=85, stretch=False)
        tree.column("key", width=210, minwidth=140, stretch=False)
        tree.column("before", width=320, minwidth=180, stretch=True)
        tree.column("after", width=320, minwidth=180, stretch=True)
        tree.column("count", width=70, minwidth=60, anchor=tk.E, stretch=False)
        ys = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=tree.yview)
        xs = ttk.Scrollbar(table_frame, orient=tk.HORIZONTAL, command=tree.xview)
        tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        tree.pack(fill=tk.BOTH, expand=True)

        for item in report["details"]:
            tree.insert(
                "", tk.END,
                values=(
                    item["change"], item["key"][:360],
                    item["before"][:800], item["after"][:800], item["count"],
                ),
            )
        if report["details_truncated"]:
            footer = (
                f"Showing the first {len(report['details']):,} differences; "
                f"{report['details_truncated']:,} additional difference group(s) omitted from this window."
            )
        elif not report["details"]:
            footer = "No row differences found."
        else:
            footer = f"Showing {len(report['details']):,} difference group(s)."
        footer_frame = ttk.Frame(outer)
        footer_frame.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(
            footer_frame, text=footer, foreground="#64748B"
        ).pack(side=tk.LEFT, anchor="w", expand=True)
        actions = ttk.Frame(footer_frame)
        actions.pack(side=tk.RIGHT)
        ttk.Button(
            actions,
            text="Export all differences as CSV...",
            command=lambda: self.export_comparison_details(report),
            state=tk.NORMAL if report.get("details_path") else tk.DISABLED,
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(actions, text="Close", command=win.destroy).pack(side=tk.LEFT)

    def export_comparison_details(self, report):
        """Copy the complete streamed difference report, not just visible detail rows."""
        source = report.get("details_path")
        if not source or not os.path.isfile(source):
            messagebox.showerror(
                "Export comparison",
                "The complete comparison report is no longer available. Run the comparison again.",
                parent=self.root,
            )
            return
        path = filedialog.asksaveasfilename(
            title="Export All Comparison Differences",
            parent=self.root,
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            shutil.copyfile(source, path)
        except OSError as exc:
            messagebox.showerror("Cannot export comparison", str(exc), parent=self.root)
            return
        self.with_output(lambda: self.write(
            f"Exported {report.get('detail_groups', 0):,} difference group(s) to {path}\n",
            "ok",
        ))

    def save_csv(self):
        if not self.last_result:
            self.with_output(lambda: self.write("No result to save yet - run a SELECT first.\n", "info"))
            return
        path = filedialog.asksaveasfilename(
            title="Save Last Result as CSV", parent=self.root, defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        result = dict(self.last_result)
        try:
            export_csv_result_to_csv(result["path"], path, result["columns"])
        except Exception as exc:
            messagebox.showerror("Cannot save", str(exc), parent=self.root)
            return
        self.with_output(lambda: self.write(
            f"Saved {result['row_count']} row(s) to {path}\n", "ok"
        ))


    def save_json(self):
        """Export every row in the last result spool as a JSON array of objects."""
        if not self.last_result:
            self.with_output(lambda: self.write("No result to save yet - run a SELECT first.\n", "info"))
            return
        result = dict(self.last_result)
        path = filedialog.asksaveasfilename(
            title="Save Last Result as JSON", parent=self.root, defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            export_csv_result_to_json(result["path"], path, result["columns"])
        except (OSError, csv.Error, ValueError, TypeError) as exc:
            messagebox.showerror("Cannot save JSON", str(exc), parent=self.root)
            return
        self.with_output(lambda: self.write(
            f"Saved {result['row_count']} row(s) to {path} as JSON\n", "ok"
        ))


    def save_xlsx(self):
        """Export every row of the current result to an Excel workbook."""
        if not self.last_result:
            self.with_output(lambda: self.write("No result to save yet - run a SELECT first.\n", "info"))
            return
        result = dict(self.last_result)
        path = filedialog.asksaveasfilename(
            title="Save Last Result as Excel", parent=self.root, defaultextension=".xlsx",
            filetypes=[("Excel workbook", "*.xlsx"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            export_csv_result_to_xlsx(result["path"], path, result["columns"])
        except (OSError, csv.Error, ValueError, TypeError, zipfile.BadZipFile) as exc:
            messagebox.showerror("Cannot save Excel workbook", str(exc), parent=self.root)
            return
        self.with_output(lambda: self.write(
            f"Saved {result['row_count']} row(s) to {path} as Excel\n", "ok"
        ))

    # ------------------------------------------------------------ grid window --

    def show_grid(self):
        """Open a bounded, read-only result preview with client-side filtering and sorting."""
        if not self.last_result:
            self.with_output(lambda: self.write("No result to show yet - run a SELECT first.\n", "info"))
            return
        result = dict(self.last_result)
        columns = result["columns"]
        try:
            # Large BLOB/text columns can exceed csv's conservative default.
            try:
                csv.field_size_limit(2**31 - 1)
            except OverflowError:
                csv.field_size_limit(2**30)
            with open(result["path"], "r", newline="", encoding="utf-8-sig") as fh:
                reader = csv.reader(fh)
                next(reader, None)  # header row
                shown = []
                for row in reader:
                    shown.append([
                        value if len(value) <= MAX_CELL_WIDTH else value[:MAX_CELL_WIDTH - 3] + "..."
                        for value in row
                    ])
                    if len(shown) >= MAX_GRID_ROWS:
                        break
        except (OSError, csv.Error) as exc:
            messagebox.showerror("Cannot open result", str(exc), parent=self.root)
            return

        win = tk.Toplevel(self.root, bg="white")
        capped = result["row_count"] > MAX_GRID_ROWS
        suffix = f" (first {MAX_GRID_ROWS} of {result['row_count']})" if capped else ""
        win.title(f"Result grid - {result['row_count']} row(s){suffix}")
        win.geometry("1040x600")
        win.minsize(720, 420)

        outer = ttk.Frame(win, padding=8)
        outer.pack(fill=tk.BOTH, expand=True)
        toolbar = ttk.Frame(outer)
        toolbar.pack(fill=tk.X, pady=(0, 7))
        ttk.Label(toolbar, text="Filter rows:").pack(side=tk.LEFT, padx=(0, 6))
        filter_var = tk.StringVar()
        filter_entry = ttk.Entry(toolbar, textvariable=filter_var, width=38)
        filter_entry.pack(side=tk.LEFT, padx=(0, 6))
        ids = [f"c{i}" for i in range(len(columns))]
        visibility = {cid: tk.BooleanVar(value=True) for cid in ids}
        tree_frame = ttk.Frame(outer)
        tree_frame.pack(fill=tk.BOTH, expand=True)
        tree = ttk.Treeview(tree_frame, columns=ids, show="headings")
        ys = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=tree.yview)
        xs = ttk.Scrollbar(tree_frame, orient=tk.HORIZONTAL, command=tree.xview)
        tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(fill=tk.BOTH, expand=True)
        status_var = tk.StringVar()
        ttk.Label(outer, textvariable=status_var, foreground="#64748B").pack(anchor="w", pady=(7, 0))

        state = {"col": None, "reverse": False, "loaded": False, "render_token": 0}

        def sort_by(cid):
            if not state["loaded"]:
                return
            reverse = state["col"] == cid and not state["reverse"]

            def key(item):
                value = tree.set(item, cid)
                try:
                    return (0, float(value), "")
                except ValueError:
                    return (1, 0.0, value.casefold())

            for pos, item in enumerate(sorted(tree.get_children(""), key=key, reverse=reverse)):
                tree.move(item, "", pos)
            state.update(col=cid, reverse=reverse)

        for cid, name in zip(ids, columns):
            tree.heading(cid, text=str(name), command=lambda c=cid: sort_by(c))
            tree.column(cid, width=max(90, min(320, 10 * len(str(name)) + 40)), anchor="w", stretch=False)

        def apply_column_visibility():
            visible = [cid for cid in ids if visibility[cid].get()]
            # A usable grid always keeps at least one column visible.
            if ids and not visible:
                visibility[ids[0]].set(True)
                visible = [ids[0]]
            tree.configure(displaycolumns=visible)

        columns_button = ttk.Menubutton(toolbar, text="Columns")
        columns_menu = tk.Menu(columns_button, tearoff=0)
        columns_button.configure(menu=columns_menu)
        for cid, name in zip(ids, columns):
            columns_menu.add_checkbutton(
                label=str(name), variable=visibility[cid], command=apply_column_visibility
            )
        columns_button.pack(side=tk.LEFT, padx=(0, 8))

        def apply_filter(_event=None):
            """Filter only the in-memory preview; never sends SQL to the server."""
            state["render_token"] += 1
            token = state["render_token"]
            state["loaded"] = False
            tree.delete(*tree.get_children(""))
            needle = filter_var.get().strip()
            try:
                if needle:
                    matches = filter_csv_result_rows(
                        result["path"], needle, max_rows=len(shown),
                        max_cell_width=MAX_CELL_WIDTH,
                    )
                else:
                    matches = list(enumerate(shown))
            except (OSError, csv.Error, TypeError, ValueError) as exc:
                status_var.set(f"Could not filter the result preview: {exc}")
                return
            status_var.set(
                f"Showing {len(matches):,} of {len(shown):,} preview row(s)"
                + (f" · result truncated at {MAX_GRID_ROWS:,} rows" if capped else "")
            )

            def insert_batch(start=0):
                if not win.winfo_exists() or token != state["render_token"]:
                    return
                stop = min(start + 200, len(matches))
                for row_index, row in matches[start:stop]:
                    tree.insert("", tk.END, iid=f"row-{row_index}", values=row)
                if stop < len(matches):
                    win.after(1, lambda: insert_batch(stop))
                else:
                    state["loaded"] = True
                    if state["col"] is not None:
                        sort_by(state["col"])

            insert_batch()

        def copy_grid_rows(item_ids, empty_message):
            """Copy fully rendered preview rows using the currently visible columns."""
            if not state["loaded"]:
                status_var.set("Wait for the preview to finish rendering before copying.")
                return
            selected_ids = list(item_ids)
            if not selected_ids:
                status_var.set(empty_message)
                return
            visible_indices = [
                index for index, cid in enumerate(ids) if visibility[cid].get()
            ]
            headers = [columns[index] for index in visible_indices]
            rows = []
            for item_id in selected_ids:
                values = tree.item(item_id, "values")
                rows.append([
                    values[index] if index < len(values) else ""
                    for index in visible_indices
                ])
            try:
                payload = format_grid_clipboard_tsv(headers, rows)
                win.clipboard_clear()
                win.clipboard_append(payload)
                win.update_idletasks()
            except (tk.TclError, ValueError) as exc:
                status_var.set(f"Clipboard copy failed: {exc}")
                return
            status_var.set(
                f"Copied {len(rows):,} row(s) across {len(headers):,} visible column(s)."
            )

        def copy_selected_rows():
            copy_grid_rows(tree.selection(), "Select one or more rows to copy.")

        def copy_all_preview_rows():
            copy_grid_rows(
                tree.get_children(""),
                "There are no filtered preview rows to copy.",
            )

        def export_grid_rows(item_ids, empty_message):
            """Export complete spool values for selected preview rows in query order."""
            if not state["loaded"]:
                status_var.set("Wait for the preview to finish rendering before exporting.")
                return
            selected_ids = list(item_ids)
            if not selected_ids:
                status_var.set(empty_message)
                return
            try:
                row_indices = []
                for item_id in selected_ids:
                    if not item_id.startswith("row-"):
                        raise ValueError("The selected grid row has an invalid identifier.")
                    row_indices.append(int(item_id[4:]))
            except ValueError as exc:
                status_var.set(f"Cannot export selected rows: {exc}")
                return
            path = filedialog.asksaveasfilename(
                title="Export Result Grid Rows",
                parent=win,
                defaultextension=".csv",
                filetypes=[
                    ("CSV files", "*.csv"),
                    ("Excel workbooks", "*.xlsx"),
                    ("JSON files", "*.json"),
                    ("All files", "*.*"),
                ],
            )
            if not path:
                return
            export_format = Path(path).suffix.casefold()
            format_label = {
                ".csv": "CSV",
                ".json": "JSON",
                ".xlsx": "Excel workbook",
            }.get(export_format)
            if format_label is None:
                messagebox.showerror(
                    "Unsupported export format",
                    "Choose a .csv, .json, or .xlsx file extension.",
                    parent=win,
                )
                return
            try:
                exported = export_result_rows(
                    result["path"], path, columns, row_indices
                )
            except (OSError, csv.Error, ValueError, TypeError, IndexError, zipfile.BadZipFile) as exc:
                messagebox.showerror("Cannot export selected rows", str(exc), parent=win)
                return
            status_var.set(
                f"Exported {exported:,} selected preview row(s) with full values "
                f"in original query order to {path} as {format_label}."
            )

        def export_selected_rows():
            export_grid_rows(
                tree.selection(), "Select one or more rows to export."
            )

        def export_all_filtered_preview_rows():
            export_grid_rows(
                tree.get_children(""),
                "There are no filtered preview rows to export.",
            )

        def select_all_rows():
            if not state["loaded"]:
                status_var.set("Wait for the preview to finish rendering before selecting rows.")
                return
            items = tree.get_children("")
            if items:
                tree.selection_set(items)
                status_var.set(f"Selected all {len(items):,} filtered preview row(s).")

        selected_cell = {"row_id": None, "column_id": None}

        def visible_column_ids():
            displayed = tree["displaycolumns"]
            if isinstance(displayed, str):
                displayed = (displayed,)
            if not displayed or displayed == ("#all",):
                return list(ids)
            return list(displayed)

        def show_full_cell(row_id, column_id):
            if not state["loaded"]:
                status_var.set("Wait for the preview to finish rendering before opening a cell.")
                return
            if not row_id or not row_id.startswith("row-") or column_id not in ids:
                status_var.set("Select a result cell to inspect its full value.")
                return
            try:
                row_index = int(row_id[4:])
                column_index = ids.index(column_id)
                raw_row = read_csv_result_row(result["path"], row_index)
                value = raw_row[column_index] if column_index < len(raw_row) else ""
            except (OSError, csv.Error, ValueError, IndexError) as exc:
                messagebox.showerror(
                    "Cannot read full cell value", str(exc), parent=win
                )
                return

            dialog = tk.Toplevel(win, bg="white")
            dialog.title(f"Full cell value — {columns[column_index]}")
            dialog.geometry("900x540")
            dialog.minsize(560, 320)
            body = ttk.Frame(dialog, padding=10)
            body.pack(fill=tk.BOTH, expand=True)
            ttk.Label(
                body,
                text=f"Row {row_index + 1:,} · {columns[column_index]} · {len(value):,} character(s)",
                foreground="#64748B",
            ).pack(anchor="w", pady=(0, 8))
            text_frame = ttk.Frame(body)
            text_frame.pack(fill=tk.BOTH, expand=True)
            value_text = tk.Text(
                text_frame, wrap=tk.NONE, undo=False,
                font=("Consolas", 10), padx=8, pady=8,
            )
            vertical = ttk.Scrollbar(
                text_frame, orient=tk.VERTICAL, command=value_text.yview
            )
            horizontal = ttk.Scrollbar(
                text_frame, orient=tk.HORIZONTAL, command=value_text.xview
            )
            value_text.configure(
                yscrollcommand=vertical.set, xscrollcommand=horizontal.set
            )
            vertical.pack(side=tk.RIGHT, fill=tk.Y)
            horizontal.pack(side=tk.BOTTOM, fill=tk.X)
            value_text.pack(fill=tk.BOTH, expand=True)
            value_text.insert("1.0", value)
            value_text.configure(state=tk.DISABLED)

            buttons = ttk.Frame(body)
            buttons.pack(fill=tk.X, pady=(9, 0))

            def copy_full_cell_value():
                try:
                    dialog.clipboard_clear()
                    dialog.clipboard_append(value)
                    dialog.update_idletasks()
                    status_var.set(
                        f"Copied full value from row {row_index + 1:,}, "
                        f"column {columns[column_index]}."
                    )
                except tk.TclError as exc:
                    status_var.set(f"Clipboard copy failed: {exc}")

            ttk.Button(
                buttons, text="Copy Full Value", command=copy_full_cell_value
            ).pack(side=tk.RIGHT, padx=(0, 8))
            ttk.Button(buttons, text="Close", command=dialog.destroy).pack(side=tk.RIGHT)

        def on_grid_double_click(event):
            row_id = tree.identify_row(event.y)
            display_column = tree.identify_column(event.x)
            if not row_id or not display_column.startswith("#"):
                return
            try:
                display_index = int(display_column[1:]) - 1
                column_ids = visible_column_ids()
                column_id = column_ids[display_index]
            except (ValueError, IndexError):
                return
            selected_cell.update(row_id=row_id, column_id=column_id)
            show_full_cell(row_id, column_id)

        def show_grid_context_menu(event):
            row_id = tree.identify_row(event.y)
            display_column = tree.identify_column(event.x)
            column_id = None
            if row_id and display_column.startswith("#"):
                try:
                    column_id = visible_column_ids()[int(display_column[1:]) - 1]
                except (ValueError, IndexError):
                    column_id = None
            selected_cell.update(row_id=row_id, column_id=column_id)
            if row_id and row_id not in tree.selection():
                tree.selection_set(row_id)
            grid_menu.entryconfigure(
                "View Full Cell",
                state=tk.NORMAL if row_id and column_id else tk.DISABLED,
            )
            try:
                grid_menu.tk_popup(event.x_root, event.y_root)
            finally:
                grid_menu.grab_release()

        def view_context_cell():
            show_full_cell(selected_cell["row_id"], selected_cell["column_id"])

        tree.bind("<Double-1>", on_grid_double_click)

        grid_menu = tk.Menu(win, tearoff=0)
        grid_menu.add_command(
            label="View Full Cell", command=view_context_cell, state=tk.DISABLED
        )
        grid_menu.add_command(label="Copy Selected Rows (Ctrl+C)", command=copy_selected_rows)
        grid_menu.add_command(label="Copy All Filtered Preview Rows", command=copy_all_preview_rows)
        grid_menu.add_separator()
        grid_menu.add_command(label="Export Selected Rows...", command=export_selected_rows)
        grid_menu.add_command(
            label="Export All Filtered Preview Rows...",
            command=export_all_filtered_preview_rows,
        )
        grid_menu.add_separator()
        grid_menu.add_command(label="Select All (Ctrl+A)", command=select_all_rows)
        tree.bind("<Control-c>", lambda _event: (copy_selected_rows(), "break")[1])
        tree.bind("<Control-a>", lambda _event: (select_all_rows(), "break")[1])
        tree.bind("<Button-3>", show_grid_context_menu)

        ttk.Button(toolbar, text="Copy Selected", command=copy_selected_rows).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(toolbar, text="Export Selected", command=export_selected_rows).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(toolbar, text="Apply", command=apply_filter).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(toolbar, text="Clear", command=lambda: (filter_var.set(""), apply_filter())).pack(side=tk.LEFT)
        filter_entry.bind("<Return>", apply_filter)
        apply_filter()
        filter_entry.focus_set()

    # ------------------------------------------------------------------ exit --

    def on_close(self):
        if self._closing:
            return
        workspace = getattr(self, "_sql_workspace", None)
        if workspace is not None:
            try:
                if workspace.window.winfo_exists() and not workspace.close_window():
                    return
            except tk.TclError:
                pass
        self._closing = True
        if SAVE_HISTORY:
            self.cfg["history"] = self.history[-MAX_HISTORY:]
        save_config(self.cfg)
        self.stop_mobile_companion()
        # Best-effort cancellation keeps shutdown responsive for long-running SQL.
        self.worker.request_cancel(silent=True)
        self.worker.shutdown()
        self.root.destroy()


def _show_startup_error(title, message, *, parent=None):
    """Show a fatal startup error without creating a second Tk root unnecessarily."""
    temp_root = None
    dialog_parent = parent
    try:
        import tkinter.messagebox as tk_messagebox

        if dialog_parent is None:
            temp_root = tk.Tk()
            temp_root.withdraw()
            dialog_parent = temp_root

        tk_messagebox.showerror(title, message, parent=dialog_parent)
    except Exception:
        logging.exception("Could not display startup error dialog: %s", title)
        print(f"{title}: {message}", file=os.sys.stderr)
    finally:
        if temp_root is not None:
            try:
                temp_root.destroy()
            except Exception:
                logging.exception("Could not destroy temporary startup error root")


def _run_startup_authentication(app, root):
    """Keep Tk startup callback failures from stranding the app in a hidden process.

    Before the master password is verified, offer a retry or a clean exit. Once the
    master password has been verified, recover to the main workspace so the user can
    retry the database connection manually. Never reset or rewrite either password
    as part of this recovery path.
    """
    try:
        return app.startup_authenticate()
    except Exception as exc:
        logging.exception("Unhandled exception during MySQL IDLE startup authentication")
        detail = (
            f"{type(exc).__name__}: {exc}\n\n"
            f"Diagnostic log: {LOG_DIR / 'application.log'}"
        )

        if bool(getattr(app, "master_authenticated", False)):
            # The authentication boundary has already been crossed. It is safe to
            # reveal the workspace, even if automatic credential loading or
            # reconnection failed; the user can retry from File -> Connect.
            try:
                root.deiconify()
                root.lift()
                hint_var = getattr(app, "hint_var", None)
                if hint_var is not None:
                    hint_var.set("Master password verified · startup recovery mode")
                update_status = getattr(app, "update_status", None)
                if callable(update_status):
                    update_status()
            except Exception:
                logging.exception("Could not reveal the authenticated startup recovery workspace")
            try:
                messagebox.showerror(
                    f"{APP_NAME} startup recovery",
                    "Your master password was verified, but an unexpected startup step failed. "
                    "The workspace has been opened so you can retry from File → Connect. "
                    "No master-password or MySQL credential files were reset or deleted.\n\n"
                    + detail,
                    parent=root,
                )
            except Exception:
                logging.exception("Could not display the startup recovery message")
            return False

        try:
            retry = messagebox.askretrycancel(
                f"{APP_NAME} could not finish starting",
                "An unexpected error occurred before the master password was verified. "
                "The workspace will remain locked. Retry startup or exit; saved credentials "
                "will not be reset or changed.\n\n" + detail,
                parent=root,
            )
        except Exception:
            logging.exception("Could not display the startup retry dialog")
            retry = False

        if retry:
            try:
                root.after_idle(lambda: _run_startup_authentication(app, root))
                return False
            except Exception:
                logging.exception("Could not schedule a startup retry")

        try:
            app.on_close()
        except Exception:
            logging.exception("Could not close MySQL IDLE after a startup failure")
            try:
                root.destroy()
            except Exception:
                logging.exception("Final Tk root destruction failed after startup error")
        return False


def main():
    try:  # Crisp text on high-DPI Windows screens.
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    try:
        setup_runtime_environment()
    except Exception as exc:
        _show_startup_error(
            f"{APP_NAME} startup problem",
            f"The application could not prepare its per-user settings/log directory or temporary storage.\\n\\n{exc}\\n\\nTry running from a Windows account with a writable AppData folder.",
        )
        return

    if pymysql is None:
        if PYMYSQL_IMPORT_ERROR is not None:
            logging.error(
                "PyMySQL could not be imported: %s",
                PYMYSQL_IMPORT_ERROR,
                exc_info=(
                    type(PYMYSQL_IMPORT_ERROR),
                    PYMYSQL_IMPORT_ERROR,
                    PYMYSQL_IMPORT_ERROR.__traceback__,
                ),
            )
        _show_startup_error(
            f"{APP_NAME} dependency missing",
            "The MySQL driver could not be loaded. If you are running from source, open a terminal in the app folder and run:\\n\\npython -m pip install -r requirements.txt\\n\\nIf you are using the packaged EXE, reinstall the complete application folder from the official build package.",
        )
        return

    logging.info("Starting %s %s", APP_NAME, APP_VERSION)
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        _apply_window_icon(root)
        app = MySQLIDLE(root)
        # First run creates the master password and configures the initial DB
        # connection. Returning users see only the dedicated master-password unlock.
        root.after_idle(lambda: _run_startup_authentication(app, root))
        root.mainloop()
    except Exception as exc:
        logging.exception("Fatal application startup/runtime error")
        _show_startup_error(
            f"{APP_NAME} could not start",
            f"{exc}\\n\\nA diagnostic log was written to:\\n{LOG_DIR / 'application.log'}",
            parent=root,
        )
        if root is not None:
            try:
                root.destroy()
            except Exception:
                logging.exception("Could not clean up the root window after a fatal startup error")


if __name__ == "__main__":
    main()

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
from typing import Optional

from feature_governor import APPROVAL_TTL_SECONDS, FeatureGovernor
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

APP_NAME: str = "MySQL IDLE"
APP_VERSION: str = "3.0"


def _resource_path(relative_path: Path) -> Path:
    """Resolve assets from source or the bundled PyInstaller application.

    Parameters
    ----------
    relative_path:
        Path relative to the script's directory or the PyInstaller bundle root.

    Returns
    -------
    Path
        Absolute path to the resolved resource.
    """
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return bundle_root / relative_path


def _apply_window_icon(window: tk.Tk) -> None:
    """Use the generated multi-size ICO where supported, avoiding DPI-induced blur.

    Attempts to set a Windows ICO icon; falls back to PNG for platforms that
    cannot use ICO title-bar images. Silently skips if assets are missing.

    Parameters
    ----------
    window:
        The Tk top-level window to apply the icon to.
    """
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


def _configure_ttk_style(root: tk.Tk) -> Optional[ttk.Style]:
    """Prefer crisp native controls and consistent typography on each platform.

    Parameters
    ----------
    root:
        The Tk root window whose ttk styles should be configured.

    Returns
    -------
    Optional[ttk.Style]
        The configured style object, or ``None`` if configuration failed.
    """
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

        style.configure("TButton", padding=(12, 7), font=(ui_family, 10))
        style.configure("TEntry", padding=(7, 5), font=(ui_family, 10))
        style.configure("TCheckbutton", padding=(3, 4), font=(ui_family, 10))
        style.configure("TCombobox", padding=(7, 5), font=(ui_family, 10))
        style.configure("Treeview", rowheight=27, font=(ui_family, 10))
        style.configure("Treeview.Heading", font=(ui_family, 10, "bold"))
        return style
    except (tk.TclError, OSError):
        return None


def get_app_data_dir() -> Path:
    """Return a per-user writable config/data directory without admin rights.

    On Windows returns ``%LOCALAPPDATA%`` / ``%APPDATA%``. On macOS/Linux
    returns ``$XDG_CONFIG_HOME`` or ``~/.config``.

    Returns
    -------
    Path
        Platform-appropriate per-user data directory.
    """
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "MySQL IDLE"
        return Path.home() / "AppData" / "Local" / "MySQL IDLE"
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "mysql-idle"


APP_DATA_DIR: Path = get_app_data_dir()
LOG_DIR: Path = APP_DATA_DIR / "logs"
CONFIG_PATH: Path = APP_DATA_DIR / "settings.json"
MASTER_PASSWORD_PATH: Path = APP_DATA_DIR / "master_password.json"
LEGACY_CONFIG_PATH: Path = Path.home() / ".mysql_idle.json"
# SQL text can contain literals or tokens. Disk persistence is opt-in.
SAVE_HISTORY: bool = os.environ.get("MYSQLIDLE_SAVE_HISTORY", "").strip().lower() in {"1", "true", "yes"}
MAX_HISTORY: int = 200
TLS_PREFERENCE_SCHEMA_VERSION: int = 3
DEFAULT_MYSQL_TLS_VERIFY: bool = False
MAX_SHELL_LINES: int = 20000
FETCH_BATCH_SIZE: int = 512
MAX_COMPLETION_IDENTIFIERS: int = 20000

PS1: str = "mysql> "          # main prompt
PS2: str = "    -> "          # continuation prompt
MAX_DISPLAY_ROWS: int = 1000  # rows retained for shell preview; full results are spooled to disk
MAX_GRID_ROWS: int = 5000     # rows loaded into the grid window
MAX_CELL_WIDTH: int = 80      # longer cell text is cut with "..." in the shell

KEYWORDS: list[str] = """
    ADD ALL ALTER AND ASC AUTO_INCREMENT AVG BEGIN BETWEEN BIGINT BOOLEAN BY CALL CASE CHARSET
    COLUMN COLUMNS COMMIT CONSTRAINT COUNT CREATE CROSS DATABASE DATABASES DATE DATETIME DECIMAL
    DEFAULT DELETE DESC DESCRIBE DISTINCT DOUBLE DROP ELSE END ENGINE EXISTS EXPLAIN FLOAT FOREIGN
    FROM FULL FUNCTION GRANT GRANTS GROUP HAVING IDENTIFIED IF IN INDEX INNER INSERT INTO IS
    JOIN KEY LEFT LIKE LIMIT MAX MIN NOT NULL OFFSET ON OR ORDER OUTER PRIMARY PROCEDURE
    PROCESSLIST REFERENCES RENAME REPLACE REVOKE RIGHT ROLLBACK SELECT SET SHOW STATUS SUM TABLE
    TABLES TEXT THEN TIMESTAMP TRIGGER TRUNCATE UNION UNIQUE UPDATE USE USER USING VALUES VARCHAR
    VARIABLES VIEW WHEN WHERE WITH
""".split()

KEYWORD_SET: set[str] = set(KEYWORDS)

KW_RE: re.Pattern[str] = re.compile(
    r"\b(?:" + "|".join(sorted(KEYWORDS, key=len, reverse=True)) + r")\b", re.IGNORECASE
)
STR_RE: re.Pattern[str] = re.compile(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.)*\"")
COMMENT_RE: re.Pattern[str] = re.compile(r"--[ \t].*|#.*")

_NAV_KEYS: set[str] = {
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R", "Caps_Lock",
    "Num_Lock", "Scroll_Lock", "Right", "End", "Prior", "Next", "Win_L", "Win_R",
    "Meta_L", "Meta_R", "Menu", "Insert", "Pause", "Print", "ISO_Level3_Shift",
}

HELP_TEXT: str = """\
Shell commands (no ';' needed):
  help            show this text
  clear / cls     clear the shell
  exit / quit     close the program
  \c              cancel the statement you are typing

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
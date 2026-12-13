"""Multi-tab desktop SQL workspace with explicitly saved, local bookmarks.

SQL tab contents are memory-only until the user explicitly saves a .sql file.
Bookmarks are persisted as plain text in the user's settings file, so the UI
warns before saving and never auto-executes a loaded bookmark.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from sql_formatter import format_sql

SQL_KEYWORDS = frozenset("""
    ADD ALL ALTER ANALYZE AND AS ASC BEGIN BETWEEN BY CALL CASCADE CASE CHANGE
    CHARSET CHECK COLLATE COLUMN COMMIT CONSTRAINT CREATE CROSS CTE CURRENT_DATE
    CURRENT_TIME CURRENT_TIMESTAMP DATABASE DATABASES DEFAULT DELETE DESC DESCRIBE
    DISTINCT DROP ELSE END ESCAPE EXCEPT EXISTS EXPLAIN FALSE FETCH FOR FORCE FOREIGN
    FROM FULLTEXT FUNCTION GRANT GROUP HAVING IF IGNORE IN INDEX INNER INSERT INTERSECT
    INTO IS JOIN KEY LEFT LIKE LIMIT LOCK MATCH NATURAL NOT NULL OFFSET ON OR ORDER
    OUTER PARTITION PREPARE PRIMARY PROCEDURE RECURSIVE REFERENCES RELEASE RENAME
    REPLACE RESTRICT RIGHT ROLLBACK ROW SAVEPOINT SELECT SET SHOW START TABLE TABLES
    TEMPORARY THEN TO TRANSACTION TRIGGER TRUNCATE UNION UNIQUE UNLOCK UPDATE USE USING
    VALUES VIEW WHEN WHERE WITH WORK XOR
""".split())

SQL_TYPES = frozenset("""
    BIGINT BINARY BIT BLOB BOOL BOOLEAN CHAR DATE DATETIME DECIMAL DOUBLE ENUM FLOAT
    INT INTEGER JSON LONGBLOB LONGTEXT MEDIUMBLOB MEDIUMINT MEDIUMTEXT NCHAR NUMERIC
    NVARCHAR REAL SERIAL SET SMALLINT TEXT TIME TIMESTAMP TINYBLOB TINYINT TINYTEXT
    VARBINARY VARCHAR YEAR
""".split())

SQL_FUNCTIONS = frozenset("""
    ABS AVG CAST CEIL CEILING COALESCE CONCAT CONCAT_WS COUNT CURDATE CURRENT_USER
    DATE DATE_ADD DATE_FORMAT DATEDIFF DAY DEGREES FLOOR FORMAT GROUP_CONCAT IFNULL
    JSON_ARRAY JSON_OBJECT LENGTH LOWER LTRIM MAX MIN NOW NULLIF POWER RAND ROUND
    RTRIM SUM SUBSTRING SUBSTRING_INDEX TIME_TO_SEC TRIM UPPER UUID VERSION YEAR
""".split())

SQL_CONSTANTS = frozenset({"NULL", "TRUE", "FALSE", "UNKNOWN", "CURRENT_USER"})


def sql_highlight_spans(source):
    """Return non-overlapping syntax spans for MySQL SQL text."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")
    spans = []
    length = len(source)
    index = 0

    def identifier_start(char):
        return char.isalpha() or char in "_$"

    def identifier_part(char):
        return char.isalnum() or char in "_$"

    while index < length:
        char = source[index]
        if char == "#" or (
            source.startswith("--", index)
            and (index + 2 == length or source[index + 2].isspace())
        ):
            end = index
            while end < length and source[end] not in "\r\n":
                end += 1
            spans.append(("comment", index, end))
            index = end
            continue
        if source.startswith("/*", index):
            close = source.find("*/", index + 2)
            end = length if close < 0 else close + 2
            spans.append(("comment", index, end))
            index = end
            continue
        if char in ("'", '"'):
            quote = char
            end = index + 1
            while end < length:
                if source[end] == "\\":
                    end = min(length, end + 2)
                    continue
                if source[end] == quote:
                    if end + 1 < length and source[end + 1] == quote:
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
            spans.append(("string", index, end))
            index = end
            continue
        if char == chr(96):
            end = index + 1
            while end < length:
                if source[end] == chr(96):
                    if end + 1 < length and source[end + 1] == chr(96):
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
            spans.append(("identifier", index, end))
            index = end
            continue
        if char.isdigit() and (index == 0 or not identifier_part(source[index - 1])):
            end = index + 1
            while end < length:
                current = source[end]
                if current.isalnum() or current in "._":
                    end += 1
                    continue
                if current in "+-" and end > index and source[end - 1] in "eE":
                    end += 1
                    continue
                break
            spans.append(("number", index, end))
            index = end
            continue
        if identifier_start(char):
            end = index + 1
            while end < length and identifier_part(source[end]):
                end += 1
            token = source[index:end].upper()
            next_index = end
            while next_index < length and source[next_index].isspace():
                next_index += 1
            if token in SQL_CONSTANTS:
                tag = "constant"
            elif token in SQL_TYPES:
                tag = "type"
            elif token in SQL_FUNCTIONS and next_index < length and source[next_index] == "(":
                tag = "function"
            elif token in SQL_KEYWORDS:
                tag = "keyword"
            else:
                tag = None
            if tag:
                spans.append((tag, index, end))
            index = end
            continue
        index += 1
    return spans




MAX_SQL_BOOKMARKS = 25
MAX_SQL_BOOKMARK_NAME = 48
MAX_SQL_BOOKMARK_CHARS = 50_000
MAX_SQL_FILE_BYTES = 5 * 1024 * 1024


def sanitize_sql_bookmarks(value):
    """Return bounded, de-duplicated bookmarks containing only name and SQL text."""
    if not isinstance(value, (list, tuple)):
        return []
    clean = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        sql = item.get("sql")
        if not isinstance(name, str) or not isinstance(sql, str):
            continue
        name = name.strip()
        key = name.casefold()
        if (
            not name
            or len(name) > MAX_SQL_BOOKMARK_NAME
            or not sql.strip()
            or len(sql) > MAX_SQL_BOOKMARK_CHARS
            or key in seen
        ):
            continue
        clean.append({"name": name, "sql": sql})
        seen.add(key)
        if len(clean) >= MAX_SQL_BOOKMARKS:
            break
    return clean


def upsert_sql_bookmark(bookmarks, name, sql, replace=False):
    """Return a new bookmark list; reject accidental replacement and oversized data."""
    if not isinstance(name, str) or not isinstance(sql, str):
        raise ValueError("Bookmark name and SQL must be text.")
    name = name.strip()
    if not name or len(name) > MAX_SQL_BOOKMARK_NAME:
        raise ValueError("Bookmark names must contain 1 to 48 characters.")
    if not sql.strip() or len(sql) > MAX_SQL_BOOKMARK_CHARS:
        raise ValueError("Bookmark SQL must contain 1 to 50,000 characters.")
    clean = sanitize_sql_bookmarks(bookmarks)
    existing = next((i for i, item in enumerate(clean) if item["name"].casefold() == name.casefold()), None)
    if existing is not None:
        if not replace:
            raise ValueError("A bookmark with this name already exists.")
        clean[existing] = {"name": name, "sql": sql}
        return clean
    if len(clean) >= MAX_SQL_BOOKMARKS:
        raise ValueError("The 25-bookmark limit has been reached.")
    clean.append({"name": name, "sql": sql})
    return clean


def delete_sql_bookmark(bookmarks, name):
    """Delete an exact case-insensitive bookmark name without mutating the input."""
    key = str(name or "").strip().casefold()
    return [item for item in sanitize_sql_bookmarks(bookmarks) if item["name"].casefold() != key]


class SQLWorkspaceWindow:
    """A separate tabbed SQL editor that submits through the app's guarded DB worker."""

    def __init__(self, parent, config, save_config, run_sql):
        self.parent = parent
        self.config = config
        self.save_config = save_config
        self.run_sql = run_sql
        self.tabs = []
        self._tab_sequence = 0
        self.bookmarks = sanitize_sql_bookmarks(config.get("sql_bookmarks", []))

        self.window = tk.Toplevel(parent, bg="#F5F8FC")
        self.window.title("MySQL IDLE — SQL Workspace")
        self.window.geometry("1120x760")
        self.window.minsize(760, 500)
        try:
            self.window.transient(parent)
        except tk.TclError:
            pass

        shell = ttk.Frame(self.window, padding=(10, 10, 10, 8))
        shell.pack(fill=tk.BOTH, expand=True)

        toolbar = ttk.Frame(shell)
        toolbar.pack(fill=tk.X, pady=(0, 8))
        for label, command, attribute in (
            ("New Tab", self.new_tab, None),
            ("Open SQL…", self.open_file, None),
            ("Save", self.save_current, "save_button"),
            ("Save As…", self.save_current_as, "save_as_button"),
            ("Run SQL  (Ctrl+Enter)", self.run_current, "run_button"),
            ("Format", self.format_current, "format_button"),
            ("Close Tab", self.close_current_tab, "close_button"),
        ):
            button = ttk.Button(toolbar, text=label, command=command)
            button.pack(side=tk.LEFT, padx=(0, 6))
            if attribute:
                setattr(self, attribute, button)

        bookmark_bar = ttk.LabelFrame(shell, text="Saved SQL bookmarks", padding=(8, 6))
        bookmark_bar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(bookmark_bar, text="Bookmark").pack(side=tk.LEFT, padx=(0, 6))
        self.bookmark_name = tk.StringVar()
        ttk.Entry(bookmark_bar, textvariable=self.bookmark_name, width=23).pack(side=tk.LEFT, padx=(0, 6))
        self.bookmark_select = ttk.Combobox(
            bookmark_bar, state="readonly", width=27,
            values=tuple(item["name"] for item in self.bookmarks),
        )
        self.bookmark_select.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(bookmark_bar, text="Save current SQL…", command=self.save_bookmark).pack(side=tk.LEFT, padx=3)
        ttk.Button(bookmark_bar, text="Load into tab", command=self.load_bookmark).pack(side=tk.LEFT, padx=3)
        ttk.Button(bookmark_bar, text="Delete", command=self.remove_bookmark).pack(side=tk.LEFT, padx=3)

        note = ttk.Label(
            shell,
            text="Bookmarks are saved as plain text in local settings. Do not store passwords or tokens. "
                 "Loading a bookmark only fills the editor; it never runs SQL.",
            foreground="#64748B",
        )
        note.pack(fill=tk.X, pady=(0, 7))

        self.notebook = ttk.Notebook(shell)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        self.notebook.bind("<<NotebookTabChanged>>", lambda _event: self._refresh_controls())
        self.status = tk.StringVar(value="SQL tabs remain in memory until you explicitly save a .sql file.")
        ttk.Label(shell, textvariable=self.status, anchor="w").pack(fill=tk.X, pady=(7, 0))

        self.new_tab()
        self.window.protocol("WM_DELETE_WINDOW", self.close_window)
        self.window.bind("<Control-Return>", lambda _event: (self.run_current(), "break")[1])
        self.window.bind("<Control-KP_Enter>", lambda _event: (self.run_current(), "break")[1])
        self.window.bind("<Control-Shift-f>", lambda _event: (self.format_current(), "break")[1])
        self.window.bind("<Control-n>", lambda _event: (self.new_tab(), "break")[1])
        self.window.bind("<Control-o>", lambda _event: (self.open_file(), "break")[1])
        self.window.bind("<Control-s>", lambda _event: (self.save_current(), "break")[1])

    def _current_tab(self):
        selected = self.notebook.select()
        return next((tab for tab in self.tabs if str(tab["frame"]) == selected), None)

    def _sync_tab_caption(self, tab):
        if tab not in self.tabs:
            return
        caption = tab["title"] + (" •" if tab["dirty"] else "")
        try:
            self.notebook.tab(tab["frame"], text=caption)
        except tk.TclError:
            pass

    def _set_tab_content(self, tab, content, path=None, title=None):
        editor = tab["editor"]
        editor.delete("1.0", "end")
        editor.insert("1.0", content)
        editor.edit_modified(False)
        tab["dirty"] = False
        tab["path"] = Path(path) if path else None
        if title:
            tab["title"] = title
        elif tab["path"]:
            tab["title"] = tab["path"].name
        self._sync_tab_caption(tab)
        self._refresh_controls()

    def _on_editor_modified(self, tab):
        editor = tab["editor"]
        if editor.edit_modified():
            editor.edit_modified(False)
            tab["dirty"] = True
            self._sync_tab_caption(tab)
            self.status.set("Unsaved SQL changes are held in memory only.")

    def new_tab(self, content="", title=None, path=None):
        self._tab_sequence += 1
        frame = ttk.Frame(self.notebook)
        editor_frame = ttk.Frame(frame)
        editor_frame.pack(fill=tk.BOTH, expand=True)
        editor = tk.Text(
            editor_frame, wrap=tk.NONE, undo=True,
            font=("Consolas", 11), padx=12, pady=10,
            background="#FFFFFF", foreground="#172033", insertbackground="#2563EB",
            selectbackground="#C9DDFB", relief=tk.FLAT,
        )
        ys = ttk.Scrollbar(editor_frame, orient=tk.VERTICAL, command=editor.yview)
        xs = ttk.Scrollbar(editor_frame, orient=tk.HORIZONTAL, command=editor.xview)
        editor.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        editor.pack(fill=tk.BOTH, expand=True)

        tab = {
            "frame": frame,
            "editor": editor,
            "title": title or f"Query {self._tab_sequence}",
            "path": Path(path) if path else None,
            "dirty": False,
        }
        self.tabs.append(tab)
        self.notebook.add(frame, text=tab["title"])
        self.notebook.select(frame)
        editor.bind("<<Modified>>", lambda _event, item=tab: self._on_editor_modified(item))
        editor.bind("<Control-Return>", lambda _event: (self.run_current(), "break")[1])
        editor.bind("<Control-KP_Enter>", lambda _event: (self.run_current(), "break")[1])
        if content:
            self._set_tab_content(tab, content, path=path, title=title)
        else:
            editor.edit_modified(False)
        editor.focus_set()
        self._refresh_controls()
        return tab

    def _refresh_controls(self):
        tab = self._current_tab()
        enabled = tab is not None
        for widget_name in ("save", "save_as", "run", "format", "close"):
            widget = getattr(self, widget_name + "_button", None)
            if widget is not None:
                widget.configure(state=tk.NORMAL if enabled else tk.DISABLED)

    def _button(self, parent, label, command):
        button = ttk.Button(parent, text=label, command=command)
        return button

    def open_file(self):
        path = filedialog.askopenfilename(
            parent=self.window,
            title="Open SQL script",
            filetypes=(("SQL scripts", "*.sql"), ("Text files", "*.txt"), ("All files", "*.*")),
        )
        if not path:
            return
        source = Path(path)
        try:
            size = source.stat().st_size
            if size > MAX_SQL_FILE_BYTES:
                raise ValueError("SQL files are limited to 5 MiB.")
            content = source.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("Cannot open SQL file", str(exc), parent=self.window)
            return
        current = self._current_tab()
        if current and not current["dirty"] and not current["path"] and not current["editor"].get("1.0", "end-1c").strip():
            self._set_tab_content(current, content, path=source, title=source.name)
        else:
            self.new_tab(content, title=source.name, path=source)
        self.status.set(f"Opened {source.name}. Review the SQL before execution.")

    def _save_tab(self, tab, choose_path=False):
        path = tab["path"]
        if choose_path or path is None:
            selected = filedialog.asksaveasfilename(
                parent=self.window,
                title="Save SQL script",
                initialfile=path.name if path else tab["title"] + ".sql",
                defaultextension=".sql",
                filetypes=(("SQL scripts", "*.sql"), ("Text files", "*.txt"), ("All files", "*.*")),
            )
            if not selected:
                return False
            path = Path(selected)
        content = tab["editor"].get("1.0", "end-1c")
        tmp_path = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
            os.replace(tmp_path, path)
        except OSError as exc:
            messagebox.showerror("Cannot save SQL file", str(exc), parent=self.window)
            return False
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        tab["path"] = path
        tab["title"] = path.name
        tab["dirty"] = False
        tab["editor"].edit_modified(False)
        self._sync_tab_caption(tab)
        self.status.set(f"Saved {path}.")
        return True

    def save_current(self):
        tab = self._current_tab()
        return self._save_tab(tab) if tab else False

    def save_current_as(self):
        tab = self._current_tab()
        return self._save_tab(tab, choose_path=True) if tab else False

    def format_current(self):
        tab = self._current_tab()
        if not tab:
            return
        source = tab["editor"].get("1.0", "end-1c")
        if not source.strip():
            self.status.set("Enter SQL before formatting.")
            return
        try:
            formatted = format_sql(source)
        except (TypeError, ValueError) as exc:
            messagebox.showwarning("SQL formatting", str(exc), parent=self.window)
            return
        tab["editor"].delete("1.0", "end")
        tab["editor"].insert("1.0", formatted)
        tab["editor"].edit_modified(False)
        tab["dirty"] = True
        self._sync_tab_caption(tab)
        self.status.set("SQL formatted. Review the result before running.")

    def run_current(self):
        tab = self._current_tab()
        if not tab:
            return
        sql = tab["editor"].get("1.0", "end-1c")
        if not sql.strip():
            self.status.set("Enter SQL before running.")
            return
        submitted = self.run_sql(sql, tab["title"])
        if submitted:
            self.status.set(f"Submitted SQL from {tab['title']} to the guarded database worker.")
        else:
            self.status.set("SQL was not submitted. Check the MySQL IDLE shell for the connection or policy message.")

    def _save_bookmarks(self):
        self.config["sql_bookmarks"] = sanitize_sql_bookmarks(self.bookmarks)
        self.save_config(self.config)
        self.bookmarks = sanitize_sql_bookmarks(self.config["sql_bookmarks"])
        self.bookmark_select.configure(values=tuple(item["name"] for item in self.bookmarks))

    def save_bookmark(self):
        tab = self._current_tab()
        if not tab:
            return
        name = self.bookmark_name.get().strip()
        sql = tab["editor"].get("1.0", "end-1c")
        selected = self.bookmark_select.get()
        if not name and selected:
            name = selected
        existing = next((item for item in self.bookmarks if item["name"].casefold() == name.casefold()), None)
        if existing and not messagebox.askyesno(
            "Replace SQL bookmark?",
            f"A bookmark named '{existing['name']}' already exists. Replace it?",
            parent=self.window,
        ):
            return
        if not messagebox.askyesno(
            "Save plain-text SQL bookmark?",
            "Bookmarks are saved as plain text in the local MySQL IDLE settings file. "
            "They are not encrypted or synced. Do not save passwords, tokens, or other secrets. "
            "Continue saving this SQL text?",
            icon="warning", parent=self.window,
        ):
            return
        try:
            self.bookmarks = upsert_sql_bookmark(self.bookmarks, name, sql, replace=existing is not None)
        except ValueError as exc:
            messagebox.showwarning("Cannot save bookmark", str(exc), parent=self.window)
            return
        self._save_bookmarks()
        self.bookmark_name.set(name)
        self.bookmark_select.set(name)
        self.status.set("Bookmark saved locally. Loading it will not execute the SQL.")

    def load_bookmark(self):
        tab = self._current_tab()
        name = self.bookmark_select.get().strip()
        bookmark = next((item for item in self.bookmarks if item["name"] == name), None)
        if not tab or not bookmark:
            self.status.set("Choose a saved SQL bookmark.")
            return
        current = tab["editor"].get("1.0", "end-1c")
        if current.strip() and current != bookmark["sql"] and not messagebox.askyesno(
            "Replace editor contents?",
            "Replace the current tab's SQL text with this bookmark? The bookmark will not execute.",
            parent=self.window,
        ):
            return
        tab["editor"].delete("1.0", "end")
        tab["editor"].insert("1.0", bookmark["sql"])
        tab["editor"].edit_modified(False)
        tab["dirty"] = True
        self._sync_tab_caption(tab)
        self.bookmark_name.set(bookmark["name"])
        self.status.set("Bookmark loaded into the editor only. Review it before running.")

    def remove_bookmark(self):
        name = self.bookmark_select.get().strip()
        if not name:
            return
        if not messagebox.askyesno("Delete SQL bookmark?", f"Delete '{name}' from local settings?", parent=self.window):
            return
        self.bookmarks = delete_sql_bookmark(self.bookmarks, name)
        self._save_bookmarks()
        self.bookmark_name.set("")
        self.bookmark_select.set("")
        self.status.set("SQL bookmark deleted.")

    def close_current_tab(self):
        tab = self._current_tab()
        if not tab:
            return
        if tab["dirty"]:
            choice = messagebox.askyesnocancel(
                "Unsaved SQL changes",
                f"Save changes to '{tab['title']}' before closing?",
                parent=self.window,
            )
            if choice is None:
                return
            if choice and not self._save_tab(tab):
                return
        self.notebook.forget(tab["frame"])
        self.tabs.remove(tab)
        tab["frame"].destroy()
        if not self.tabs:
            self.new_tab()
        else:
            self._refresh_controls()

    def close_window(self):
        while self.tabs:
            tab = self._current_tab() or self.tabs[-1]
            if tab["dirty"]:
                choice = messagebox.askyesnocancel(
                    "Unsaved SQL changes",
                    f"Save changes to '{tab['title']}' before closing the SQL workspace?",
                    parent=self.window,
                )
                if choice is None:
                    return False
                if choice and not self._save_tab(tab):
                    return False
            self.notebook.forget(tab["frame"])
            self.tabs.remove(tab)
            tab["frame"].destroy()
        self.window.destroy()
        return True

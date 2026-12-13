"""Read-only database overview snapshots and a native desktop dashboard."""
from __future__ import annotations

import datetime as _dt
import tkinter as tk
from tkinter import ttk


def _number(value, default=0):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return default


def _text(value, limit=255, fallback="—"):
    if value is None:
        return fallback
    result = str(value).strip()
    return result[:limit] if result else fallback


def _boolean(value):
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "on", "yes"}
    return bool(value)


def normalize_dashboard_snapshot(payload):
    """Validate and bound a dashboard snapshot before rendering or returning it."""
    if not isinstance(payload, dict):
        raise ValueError("The database dashboard returned an invalid snapshot.")
    server = payload.get("server") if isinstance(payload.get("server"), dict) else {}
    status = payload.get("status") if isinstance(payload.get("status"), dict) else {}
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    engines = payload.get("engines") if isinstance(payload.get("engines"), (list, tuple)) else []
    tables = payload.get("largest_tables") if isinstance(payload.get("largest_tables"), (list, tuple)) else []

    clean_engines = []
    for item in engines[:20]:
        if not isinstance(item, dict):
            continue
        clean_engines.append({
            "engine": _text(item.get("engine"), 64, "Unknown"),
            "tables": _number(item.get("tables")),
            "estimated_rows": _number(item.get("estimated_rows")),
            "data_bytes": _number(item.get("data_bytes")),
            "index_bytes": _number(item.get("index_bytes")),
        })

    clean_tables = []
    for item in tables[:10]:
        if not isinstance(item, dict):
            continue
        data_bytes = _number(item.get("data_bytes"))
        index_bytes = _number(item.get("index_bytes"))
        clean_tables.append({
            "name": _text(item.get("name"), 128, "Unknown"),
            "engine": _text(item.get("engine"), 64, "—"),
            "estimated_rows": _number(item.get("estimated_rows")),
            "data_bytes": data_bytes,
            "index_bytes": index_bytes,
            "total_bytes": _number(item.get("total_bytes"), data_bytes + index_bytes),
            "created_at": _text(item.get("created_at"), 40, "—"),
            "updated_at": _text(item.get("updated_at"), 40, "—"),
        })

    max_connections = _number(server.get("max_connections"))
    threads_connected = _number(status.get("threads_connected"))
    questions = _number(status.get("questions"))
    uptime = _number(status.get("uptime_seconds"))
    return {
        "database": _text(payload.get("database"), 128, ""),
        "captured_at": _text(payload.get("captured_at"), 40, ""),
        "server": {
            "version": _text(server.get("version"), 128),
            "host": _text(server.get("host"), 255),
            "port": _number(server.get("port")),
            "character_set": _text(server.get("character_set"), 64),
            "collation": _text(server.get("collation"), 128),
            "max_connections": max_connections,
            "read_only": _boolean(server.get("read_only")),
        },
        "status": {
            "uptime_seconds": uptime,
            "threads_connected": threads_connected,
            "questions": questions,
            "slow_queries": _number(status.get("slow_queries")),
            "connection_utilization_pct": (
                min(100.0, threads_connected * 100.0 / max_connections)
                if max_connections else 0.0
            ),
            "average_questions_per_second": questions / max(1, uptime),
        },
        "summary": {
            "tables": _number(summary.get("tables")),
            "views": _number(summary.get("views")),
            "estimated_rows": _number(summary.get("estimated_rows")),
            "data_bytes": _number(summary.get("data_bytes")),
            "index_bytes": _number(summary.get("index_bytes")),
            "total_bytes": _number(summary.get("total_bytes")),
        },
        "engines": clean_engines,
        "largest_tables": clean_tables,
    }


def collect_database_dashboard(connection, database=None):
    """Collect a small, read-only dashboard snapshot from MySQL/MariaDB metadata."""
    if connection is None:
        raise RuntimeError("Connect to MySQL before opening the database dashboard.")

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT VERSION(), DATABASE(), @@hostname, @@port, "
            "@@character_set_server, @@collation_server, @@max_connections, @@read_only"
        )
        server_row = cursor.fetchone()
        if not server_row:
            raise RuntimeError("The server did not return its dashboard identity.")

        selected_database = str(database or server_row[1] or "").strip()
        if not selected_database:
            raise ValueError("Select a database before opening the dashboard.")

        cursor.execute(
            "SHOW GLOBAL STATUS WHERE Variable_name IN "
            "('Uptime','Threads_connected','Questions','Slow_queries')"
        )
        status_rows = cursor.fetchall() or []
        status_values = {
            str(row[0]).casefold(): row[1]
            for row in status_rows if isinstance(row, (list, tuple)) and len(row) >= 2
        }

        cursor.execute(
            "SELECT TABLE_TYPE, COUNT(*), COALESCE(SUM(TABLE_ROWS),0), "
            "COALESCE(SUM(DATA_LENGTH),0), COALESCE(SUM(INDEX_LENGTH),0) "
            "FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s GROUP BY TABLE_TYPE",
            (selected_database,),
        )
        summary_rows = cursor.fetchall() or []

        cursor.execute(
            "SELECT ENGINE, COUNT(*), COALESCE(SUM(TABLE_ROWS),0), "
            "COALESCE(SUM(DATA_LENGTH),0), COALESCE(SUM(INDEX_LENGTH),0) "
            "FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s "
            "AND TABLE_TYPE='BASE TABLE' GROUP BY ENGINE ORDER BY COUNT(*) DESC, ENGINE",
            (selected_database,),
        )
        engine_rows = cursor.fetchall() or []

        cursor.execute(
            "SELECT TABLE_NAME, ENGINE, COALESCE(TABLE_ROWS,0), "
            "COALESCE(DATA_LENGTH,0), COALESCE(INDEX_LENGTH,0), CREATE_TIME, UPDATE_TIME "
            "FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' "
            "ORDER BY (COALESCE(DATA_LENGTH,0) + COALESCE(INDEX_LENGTH,0)) DESC, TABLE_NAME LIMIT 10",
            (selected_database,),
        )
        table_rows = cursor.fetchall() or []

    summary = {
        "tables": 0, "views": 0, "estimated_rows": 0,
        "data_bytes": 0, "index_bytes": 0,
    }
    for row in summary_rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        kind = str(row[0] or "").upper()
        if kind == "BASE TABLE":
            summary["tables"] += _number(row[1])
            summary["estimated_rows"] += _number(row[2])
            summary["data_bytes"] += _number(row[3])
            summary["index_bytes"] += _number(row[4])
        elif kind == "VIEW":
            summary["views"] += _number(row[1])
    summary["total_bytes"] = summary["data_bytes"] + summary["index_bytes"]

    engines = [{
        "engine": row[0] or "Unknown",
        "tables": row[1],
        "estimated_rows": row[2],
        "data_bytes": row[3],
        "index_bytes": row[4],
    } for row in engine_rows if isinstance(row, (list, tuple)) and len(row) >= 5]

    largest_tables = []
    for row in table_rows:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        data_bytes, index_bytes = _number(row[3]), _number(row[4])
        largest_tables.append({
            "name": row[0],
            "engine": row[1],
            "estimated_rows": row[2],
            "data_bytes": data_bytes,
            "index_bytes": index_bytes,
            "total_bytes": data_bytes + index_bytes,
            "created_at": row[5],
            "updated_at": row[6],
        })

    captured_at = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    return normalize_dashboard_snapshot({
        "database": selected_database,
        "captured_at": captured_at,
        "server": {
            "version": server_row[0], "host": server_row[2], "port": server_row[3],
            "character_set": server_row[4], "collation": server_row[5],
            "max_connections": server_row[6], "read_only": server_row[7],
        },
        "status": {
            "uptime_seconds": status_values.get("uptime", 0),
            "threads_connected": status_values.get("threads_connected", 0),
            "questions": status_values.get("questions", 0),
            "slow_queries": status_values.get("slow_queries", 0),
        },
        "summary": summary,
        "engines": engines,
        "largest_tables": largest_tables,
    })


def format_bytes(value):
    amount = float(_number(value))
    units = ("B", "KB", "MB", "GB", "TB")
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:,.0f} {unit}" if unit == "B" else f"{amount:,.1f} {unit}"
        amount /= 1024
    return f"{amount:,.1f} TB"


def format_uptime(seconds):
    remaining = _number(seconds)
    days, remaining = divmod(remaining, 86400)
    hours, remaining = divmod(remaining, 3600)
    minutes, seconds = divmod(remaining, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


def dashboard_summary_text(snapshot):
    data = normalize_dashboard_snapshot(snapshot)
    server, status, summary = data["server"], data["status"], data["summary"]
    return "\n".join((
        f"MySQL IDLE database dashboard — {data['database']}",
        f"Server: {server['version']} · {server['host']}:{server['port']}",
        f"Tables: {summary['tables']} · Views: {summary['views']} · Estimated rows: {summary['estimated_rows']}",
        f"Storage: {format_bytes(summary['data_bytes'])} data + {format_bytes(summary['index_bytes'])} indexes",
        f"Uptime: {format_uptime(status['uptime_seconds'])} · Connections: {status['threads_connected']}/{server['max_connections']}",
        f"Questions since startup: {status['questions']} · Slow queries: {status['slow_queries']}",
        f"Captured: {data['captured_at']}",
        "Table row counts and size estimates are read from information_schema; server counters are cumulative since startup.",
    ))


class DatabaseDashboardWindow:
    """Refreshable native dashboard driven only by the current database metadata."""

    def __init__(self, parent, refresh_callback, schema_callback, preview_callback):
        self.refresh_callback = refresh_callback
        self.schema_callback = schema_callback
        self.preview_callback = preview_callback
        self.snapshot = None
        self._refresh_after = None
        self.window = tk.Toplevel(parent, bg="#F5F8FC")
        self.window.title("MySQL IDLE — Database Dashboard")
        self.window.geometry("1120x760")
        self.window.minsize(820, 560)
        try:
            self.window.transient(parent)
        except tk.TclError:
            pass

        outer = ttk.Frame(self.window, padding=14)
        outer.pack(fill=tk.BOTH, expand=True)
        header = ttk.Frame(outer)
        header.pack(fill=tk.X)
        title_area = ttk.Frame(header)
        title_area.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(title_area, text="Database Dashboard", font=("Segoe UI", 17, "bold")).pack(anchor="w")
        self.database_var = tk.StringVar(value="Waiting for a database snapshot")
        ttk.Label(title_area, textvariable=self.database_var, foreground="#64748B").pack(anchor="w", pady=(3, 0))
        actions = ttk.Frame(header)
        actions.pack(side=tk.RIGHT)
        self.refresh_button = ttk.Button(actions, text="Refresh", command=self.refresh_callback)
        self.refresh_button.pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(actions, text="Schema Explorer", command=self.schema_callback).pack(side=tk.LEFT)
        self.status_var = tk.StringVar(value="Connect to a database, then refresh to load live metrics.")
        ttk.Label(outer, textvariable=self.status_var, foreground="#64748B").pack(anchor="w", pady=(8, 10))

        self.metrics_frame = ttk.Frame(outer)
        self.metrics_frame.pack(fill=tk.X, pady=(0, 10))
        self.metric_values = {}
        metrics = (
            ("Tables", "tables"), ("Views", "views"),
            ("Estimated rows", "estimated_rows"), ("Total storage", "total_bytes"),
            ("Server uptime", "uptime"),
        )
        for index, (label, key) in enumerate(metrics):
            card = tk.Frame(self.metrics_frame, bg="#FFFFFF", highlightbackground="#DCE5F0", highlightthickness=1, padx=12, pady=10)
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 6, 0))
            self.metrics_frame.columnconfigure(index, weight=1)
            tk.Label(card, text=label.upper(), bg="#FFFFFF", fg="#64748B", font=("Segoe UI", 8, "bold")).pack(anchor="w")
            value = tk.Label(card, text="—", bg="#FFFFFF", fg="#172033", font=("Segoe UI", 16, "bold"))
            value.pack(anchor="w", pady=(5, 0))
            self.metric_values[key] = value

        server_frame = ttk.LabelFrame(outer, text="Server health and configuration", padding=10)
        server_frame.pack(fill=tk.X, pady=(0, 10))
        self.server_var = tk.StringVar(value="Server details will appear after the first refresh.")
        ttk.Label(server_frame, textvariable=self.server_var, justify=tk.LEFT, wraplength=1040).pack(anchor="w")
        self.alert_var = tk.StringVar(value="")
        ttk.Label(server_frame, textvariable=self.alert_var, foreground="#9A6700", wraplength=1040).pack(anchor="w", pady=(6, 0))

        lower = ttk.Frame(outer)
        lower.pack(fill=tk.BOTH, expand=True)
        left = ttk.LabelFrame(lower, text="Largest tables by data + index size", padding=8)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8))
        columns = ("engine", "rows", "data", "indexes", "total")
        self.table_tree = ttk.Treeview(left, columns=columns, show="tree headings", height=12)
        self.table_tree.heading("#0", text="Table")
        for name, label in (("engine", "Engine"), ("rows", "Est. rows"), ("data", "Data"), ("indexes", "Indexes"), ("total", "Total")):
            self.table_tree.heading(name, text=label)
        self.table_tree.column("#0", width=180, stretch=True)
        self.table_tree.column("engine", width=72, stretch=False)
        self.table_tree.column("rows", width=78, stretch=False, anchor="e")
        for name in ("data", "indexes", "total"):
            self.table_tree.column(name, width=82, stretch=False, anchor="e")
        table_scroll = ttk.Scrollbar(left, orient=tk.VERTICAL, command=self.table_tree.yview)
        self.table_tree.configure(yscrollcommand=table_scroll.set)
        self.table_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        table_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.table_tree.bind("<Double-1>", lambda _event: self.preview_selected_table())

        right = ttk.Frame(lower)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=False)
        engine_frame = ttk.LabelFrame(right, text="Storage engine distribution", padding=8)
        engine_frame.pack(fill=tk.X)
        self.engine_tree = ttk.Treeview(engine_frame, columns=("tables", "rows"), show="tree headings", height=5)
        self.engine_tree.heading("#0", text="Engine")
        self.engine_tree.heading("tables", text="Tables")
        self.engine_tree.heading("rows", text="Est. rows")
        self.engine_tree.column("#0", width=120, stretch=True)
        self.engine_tree.column("tables", width=60, stretch=False, anchor="e")
        self.engine_tree.column("rows", width=92, stretch=False, anchor="e")
        self.engine_tree.pack(fill=tk.X)
        chart_frame = ttk.LabelFrame(right, text="Largest table footprint", padding=8)
        chart_frame.pack(fill=tk.BOTH, expand=True, pady=(8, 0))
        self.chart = tk.Canvas(chart_frame, width=360, height=210, background="#FFFFFF", highlightthickness=0)
        self.chart.pack(fill=tk.BOTH, expand=True)
        self.chart.bind("<Configure>", lambda _event: self._draw_chart())

        footer = ttk.Frame(outer)
        footer.pack(fill=tk.X, pady=(10, 0))
        self.auto_refresh = tk.BooleanVar(value=False)
        ttk.Checkbutton(footer, text="Auto-refresh every 30 seconds", variable=self.auto_refresh, command=self._auto_refresh_changed).pack(side=tk.LEFT)
        ttk.Label(footer, text="Estimated rows are approximate; counters reset when the server restarts.", foreground="#64748B").pack(side=tk.LEFT, padx=(12, 0))
        ttk.Button(footer, text="Copy summary", command=self.copy_summary).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(footer, text="Preview selected table", command=self.preview_selected_table).pack(side=tk.RIGHT)
        self.window.protocol("WM_DELETE_WINDOW", self.close)

    def set_loading(self, loading):
        self.refresh_button.configure(state=tk.DISABLED if loading else tk.NORMAL)
        if loading:
            self.status_var.set("Refreshing read-only server and database metadata…")

    def set_status(self, message):
        self.status_var.set(str(message))

    def render(self, snapshot):
        self.snapshot = normalize_dashboard_snapshot(snapshot)
        data, server, status, summary = self.snapshot, self.snapshot["server"], self.snapshot["status"], self.snapshot["summary"]
        self.database_var.set(f"Database: {data['database']} · {server['host']}:{server['port']}")
        self.metric_values["tables"].configure(text=f"{summary['tables']:,}")
        self.metric_values["views"].configure(text=f"{summary['views']:,}")
        self.metric_values["estimated_rows"].configure(text=f"{summary['estimated_rows']:,}")
        self.metric_values["total_bytes"].configure(text=format_bytes(summary["total_bytes"]))
        self.metric_values["uptime"].configure(text=format_uptime(status["uptime_seconds"]))
        utilization = status["connection_utilization_pct"]
        read_only = "READ ONLY" if server["read_only"] else "WRITABLE"
        self.server_var.set(
            f"{server['version']}  ·  {server['host']}:{server['port']}  ·  {read_only}\n"
            f"Character set: {server['character_set']}  ·  Collation: {server['collation']}\n"
            f"Connections: {status['threads_connected']:,}/{server['max_connections']:,} ({utilization:.1f}%)  ·  "
            f"Questions since startup: {status['questions']:,}  ·  Slow queries: {status['slow_queries']:,}  ·  "
            f"Average questions/sec since startup: {status['average_questions_per_second']:.2f}"
        )
        alerts = []
        if server["read_only"]:
            alerts.append("Server is in read-only mode.")
        if server["max_connections"] and utilization >= 80:
            alerts.append("Connection usage is at least 80% of max_connections.")
        if not summary["tables"]:
            alerts.append("No base tables were reported for this database.")
        self.alert_var.set("  ".join(alerts))
        self.table_tree.delete(*self.table_tree.get_children(""))
        for item in data["largest_tables"]:
            self.table_tree.insert("", tk.END, iid=item["name"], text=item["name"], values=(
                item["engine"], f"{item['estimated_rows']:,}", format_bytes(item["data_bytes"]),
                format_bytes(item["index_bytes"]), format_bytes(item["total_bytes"]),
            ))
        self.engine_tree.delete(*self.engine_tree.get_children(""))
        for index, item in enumerate(data["engines"]):
            self.engine_tree.insert("", tk.END, iid=f"engine-{index}", text=item["engine"], values=(
                f"{item['tables']:,}", f"{item['estimated_rows']:,}",
            ))
        self.status_var.set(f"Snapshot refreshed at {data['captured_at'] or 'unknown time'} · read-only metadata queries")
        self._draw_chart()

    def _draw_chart(self):
        if not hasattr(self, "chart"):
            return
        try:
            self.chart.delete("all")
            if not self.snapshot:
                self.chart.create_text(12, 16, anchor="nw", text="Refresh the dashboard to load table sizes.", fill="#64748B")
                return
            items = self.snapshot["largest_tables"][:6]
            width = max(180, self.chart.winfo_width() - 140)
            max_value = max((item["total_bytes"] for item in items), default=0) or 1
            for index, item in enumerate(items):
                y = 12 + index * 31
                self.chart.create_text(4, y + 7, anchor="nw", text=item["name"][:18], fill="#334155", font=("Segoe UI", 8))
                bar_width = max(2, int(width * item["total_bytes"] / max_value))
                self.chart.create_rectangle(124, y + 5, 124 + bar_width, y + 19, fill="#3B82F6", outline="")
                self.chart.create_text(128 + width, y + 7, anchor="ne", text=format_bytes(item["total_bytes"]), fill="#475569", font=("Segoe UI", 8))
        except tk.TclError:
            return

    def preview_selected_table(self):
        selected = self.table_tree.selection()
        if not selected or not self.snapshot:
            self.set_status("Select one of the largest tables first.")
            return
        self.preview_callback(str(selected[0]), self.snapshot["database"])

    def copy_summary(self):
        if not self.snapshot:
            self.set_status("Refresh the dashboard before copying a summary.")
            return
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(dashboard_summary_text(self.snapshot))
            self.set_status("Dashboard summary copied to the clipboard.")
        except tk.TclError:
            self.set_status("Clipboard access is unavailable.")

    def _auto_refresh_changed(self):
        if self._refresh_after is not None:
            try:
                self.window.after_cancel(self._refresh_after)
            except tk.TclError:
                pass
            self._refresh_after = None
        if self.auto_refresh.get():
            self._schedule_auto_refresh()

    def _schedule_auto_refresh(self):
        if not self.auto_refresh.get() or self._refresh_after is not None:
            return
        try:
            self._refresh_after = self.window.after(30000, self._auto_refresh_tick)
        except tk.TclError:
            self._refresh_after = None

    def _auto_refresh_tick(self):
        self._refresh_after = None
        try:
            if self.auto_refresh.get() and self.window.winfo_exists():
                self.refresh_callback()
                self._schedule_auto_refresh()
        except tk.TclError:
            return

    def close(self):
        if self._refresh_after is not None:
            try:
                self.window.after_cancel(self._refresh_after)
            except tk.TclError:
                pass
            self._refresh_after = None
        try:
            self.window.destroy()
        except tk.TclError:
            pass

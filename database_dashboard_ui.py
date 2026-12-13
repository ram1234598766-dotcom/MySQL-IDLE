"""Native Tkinter presentation for the shared MySQL database dashboard."""
from __future__ import annotations

import csv
import os
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from database_dashboard import (
    dashboard_csv_rows, dashboard_summary_text, format_bytes, format_uptime,
    normalize_dashboard_snapshot,
)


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
        ttk.Button(footer, text="Export top 10 CSV", command=self.export_csv).pack(side=tk.RIGHT, padx=(6, 0))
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

    def export_csv(self):
        """Save the bounded largest-table snapshot with spreadsheet-safe text cells."""
        if not self.snapshot:
            self.set_status("Refresh the dashboard before exporting a snapshot.")
            return False
        database = self.snapshot["database"] or "database"
        suggested = "".join(char if char.isalnum() or char in "-_." else "_" for char in database)[:64]
        selected = filedialog.asksaveasfilename(
            parent=self.window, title="Export database dashboard",
            initialfile=f"{suggested or 'database'}-dashboard-top-tables.csv",
            defaultextension=".csv",
            filetypes=(("CSV files", "*.csv"), ("All files", "*.*")),
        )
        if not selected:
            return False
        destination = Path(selected)
        temporary = None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary_name = tempfile.mkstemp(
                prefix=destination.name + ".", suffix=".tmp", dir=str(destination.parent)
            )
            temporary = Path(temporary_name)
            with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
                csv.writer(handle).writerows(dashboard_csv_rows(self.snapshot))
            os.replace(temporary, destination)
            self.set_status(f"Dashboard CSV exported: {destination.name}")
            return True
        except OSError as exc:
            self.set_status(f"Dashboard CSV export failed: {exc}")
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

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

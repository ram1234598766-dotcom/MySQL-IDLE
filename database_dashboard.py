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


def dashboard_csv_rows(snapshot):
    """Return a formula-safe CSV matrix for the largest-table snapshot."""
    data = normalize_dashboard_snapshot(snapshot)
    header = (
        "Database", "Table", "Engine", "Estimated rows (approx.)",
        "Data bytes", "Index bytes", "Total bytes", "Created at", "Updated at",
    )
    def safe_text(value):
        text = str(value or "")
        if text.lstrip(" \\t\\r\\n").startswith(("=", "+", "-", "@")):
            return "'" + text
        return text
    rows = [header]
    for item in data["largest_tables"]:
        rows.append((
            safe_text(data["database"]), safe_text(item["name"]), safe_text(item["engine"]),
            item["estimated_rows"], item["data_bytes"], item["index_bytes"], item["total_bytes"],
            safe_text(item["created_at"]), safe_text(item["updated_at"]),
        ))
    return rows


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

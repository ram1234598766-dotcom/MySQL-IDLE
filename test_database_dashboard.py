"""Regression tests for safe, bounded MySQL dashboard snapshots."""
import unittest

from database_dashboard import (
    collect_database_dashboard,
    dashboard_csv_rows,
    dashboard_summary_text,
    format_bytes,
    format_uptime,
    normalize_dashboard_snapshot,
)


class FakeDashboardCursor:
    def __init__(self, database="sales"):
        self.database = database
        self.one = None
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, args=None):
        normalized = " ".join(sql.casefold().split())
        self.one = None
        self.rows = []
        if normalized.startswith("select version(), database()"):
            self.one = (
                "8.0.test", self.database, "db-host", 3306, "utf8mb4",
                "utf8mb4_0900_ai_ci", 200, 0,
            )
        elif normalized.startswith("show global status"):
            self.rows = [
                ("Uptime", "86400"),
                ("Threads_connected", "12"),
                ("Questions", "172800"),
                ("Slow_queries", "3"),
            ]
        elif "group by table_type" in normalized:
            self.rows = [
                ("BASE TABLE", 3, 12500, 1048576, 262144),
                ("VIEW", 2, 0, 0, 0),
            ]
        elif "group by engine" in normalized:
            self.rows = [
                ("InnoDB", 2, 12000, 900000, 200000),
                ("MyISAM", 1, 500, 148576, 62144),
            ]
        elif "order by (coalesce(data_length" in normalized:
            self.rows = [
                ("orders", "InnoDB", 10000, 786432, 196608, None, None),
                ("users", "InnoDB", 2000, 262144, 65536, None, None),
            ]
        else:
            raise AssertionError("Unexpected dashboard query: " + normalized)

    def fetchone(self):
        return self.one

    def fetchall(self):
        return list(self.rows)


class FakeDashboardConnection:
    def __init__(self, database="sales"):
        self.database = database

    def cursor(self):
        return FakeDashboardCursor(self.database)


class DatabaseDashboardTests(unittest.TestCase):
    def test_collects_bounded_read_only_metrics_and_normalizes_server_values(self):
        snapshot = collect_database_dashboard(FakeDashboardConnection(), "sales")
        self.assertEqual(snapshot["database"], "sales")
        self.assertEqual(snapshot["server"]["version"], "8.0.test")
        self.assertEqual(snapshot["server"]["host"], "db-host")
        self.assertEqual(snapshot["server"]["max_connections"], 200)
        self.assertFalse(snapshot["server"]["read_only"])
        self.assertEqual(snapshot["summary"]["tables"], 3)
        self.assertEqual(snapshot["summary"]["views"], 2)
        self.assertEqual(snapshot["summary"]["estimated_rows"], 12500)
        self.assertEqual(snapshot["summary"]["total_bytes"], 1310720)
        self.assertEqual(snapshot["status"]["threads_connected"], 12)
        self.assertEqual(snapshot["status"]["connection_utilization_pct"], 6.0)
        self.assertEqual(snapshot["status"]["average_questions_per_second"], 2.0)
        self.assertEqual(snapshot["status"]["slow_queries"], 3)
        self.assertEqual(snapshot["largest_tables"][0]["name"], "orders")
        self.assertEqual(len(snapshot["largest_tables"]), 2)

    def test_dashboard_rejects_missing_database_and_connection(self):
        with self.assertRaisesRegex(ValueError, "Select a database"):
            collect_database_dashboard(FakeDashboardConnection(database=""), "")
        with self.assertRaisesRegex(RuntimeError, "Connect to MySQL"):
            collect_database_dashboard(None, "sales")

    def test_normalizer_caps_rows_and_rejects_invalid_numeric_fields_safely(self):
        payload = {
            "database": "sales",
            "server": {"max_connections": "0", "read_only": "0"},
            "status": {"threads_connected": "bad", "questions": "12", "uptime_seconds": "0"},
            "summary": {"tables": "-1", "views": "2"},
            "engines": [{"engine": "InnoDB", "tables": "x"} for _ in range(25)],
            "largest_tables": [{"name": f"table_{n}", "data_bytes": 64} for n in range(15)],
        }
        result = normalize_dashboard_snapshot(payload)
        self.assertEqual(result["summary"]["tables"], 0)
        self.assertEqual(result["summary"]["views"], 2)
        self.assertEqual(result["status"]["threads_connected"], 0)
        self.assertEqual(result["status"]["average_questions_per_second"], 12.0)
        self.assertEqual(len(result["engines"]), 20)
        self.assertEqual(len(result["largest_tables"]), 10)
        self.assertFalse(result["server"]["read_only"])

    def test_dashboard_csv_is_bounded_and_neutralizes_formula_like_identifiers(self):
        payload = {
            "database": "=evil_database",
            "summary": {},
            "largest_tables": [
                {"name": "+HYPERLINK(1)", "engine": "@cmd", "estimated_rows": 3,
                 "data_bytes": 12, "index_bytes": 4, "total_bytes": 16},
                {"name": "normal_table", "engine": "InnoDB", "estimated_rows": 1,
                 "data_bytes": 4, "index_bytes": 0, "total_bytes": 4},
            ],
        }
        rows = dashboard_csv_rows(payload)
        self.assertEqual(rows[0][0], "Database")
        self.assertEqual(rows[1][0], "'=evil_database")
        self.assertEqual(rows[1][1], "'+HYPERLINK(1)")
        self.assertEqual(rows[1][2], "'@cmd")
        whitespace_formula = dict(payload)
        whitespace_formula["largest_tables"] = [dict(payload["largest_tables"][0], name="  =cmd|'/C calc'!A0")]
        whitespace_rows = dashboard_csv_rows(whitespace_formula)
        self.assertEqual(whitespace_rows[1][1], "'=cmd|'/C calc'!A0")
        self.assertEqual(rows[1][3:7], (3, 12, 4, 16))
        self.assertEqual(len(rows), 3)

    def test_dashboard_summary_is_redacted_metadata_only_and_formatters_are_stable(self):
        snapshot = collect_database_dashboard(FakeDashboardConnection(), "sales")
        summary = dashboard_summary_text(snapshot)
        self.assertIn("Database Dashboard", summary)
        self.assertIn("Questions since startup: 172,800", summary)
        self.assertNotIn("password", summary.casefold())
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1024), "1.0 KB")
        self.assertEqual(format_uptime(90061), "1d 1h 1m 1s")


if __name__ == "__main__":
    unittest.main(verbosity=2)

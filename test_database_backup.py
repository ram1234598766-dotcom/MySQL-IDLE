"""Tests for bounded and atomic SQL logical backup export."""
import tempfile
import unittest
from pathlib import Path

from database_backup import (
    DatabaseBackupError,
    quote_identifier,
    write_database_backup,
)


class FakeCursor:
    def __init__(self):
        self.rows = []
        self.offset = 0
        self.description = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, args=None):
        self.rows = []
        self.offset = 0
        self.description = None
        if "information_schema.SCHEMATA" in sql:
            if "DEFAULT_CHARACTER_SET_NAME" not in sql or "DEFAULT_COLLATION_NAME" not in sql:
                raise AssertionError("Backup must request schema charset and collation metadata.")
            self.rows = [("demo", "utf8mb4", "utf8mb4_0900_ai_ci")]
        elif "information_schema.TABLES" in sql:
            self.rows = [("users", "BASE TABLE"), ("user_view", "VIEW")]
        elif "information_schema.COLUMNS" in sql:
            self.rows = [("id", ""), ("name", ""), ("payload", "")]
        elif sql.startswith("SHOW CREATE TABLE"):
            self.rows = [("users", "CREATE TABLE `users` (`id` int NOT NULL, `name` varchar(80), `payload` blob)")]
        elif sql.startswith("SHOW CREATE VIEW"):
            self.rows = [("user_view", "CREATE VIEW `user_view` AS SELECT `id` FROM `users`")]
        elif sql.startswith("SELECT ") and " FROM `demo`.`users`" in sql:
            self.description = (("id",), ("name",), ("payload",))
            self.rows = [
                (1, "O'Reilly", b"\x00\xff"),
                (2, "Second", None),
            ]
        else:
            raise AssertionError(f"Unexpected SQL: {sql}")

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchmany(self, size):
        batch = self.rows[self.offset:self.offset + size]
        self.offset += len(batch)
        return batch


class FakeConnection:
    def cursor(self, _cursor_class=None):
        return FakeCursor()

    @staticmethod
    def escape(value):
        if value is None:
            return "NULL"
        if isinstance(value, bytes):
            return "X'" + value.hex() + "'"
        if isinstance(value, str):
            return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
        return str(value)


class DatabaseBackupTests(unittest.TestCase):
    def test_identifier_quoting_escapes_backticks_and_rejects_nul(self):
        self.assertEqual(quote_identifier("odd`name"), "`odd``name`")
        with self.assertRaises(ValueError):
            quote_identifier("bad\x00name")
        with self.assertRaises(ValueError):
            quote_identifier("")

    def test_backup_exports_ddl_rows_and_views_with_progress(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_backup_") as tmp:
            destination = Path(tmp) / "demo.sql"
            progress = []
            result = write_database_backup(
                FakeConnection(), "demo", destination,
                data_cursor_class=object, progress=progress.append,
            )
            text = destination.read_text(encoding="utf-8")
            self.assertEqual(result["tables"], 1)
            self.assertEqual(result["views"], 1)
            self.assertEqual(result["rows"], 2)
            self.assertGreater(result["bytes"], 0)
            self.assertIn(
                "CREATE DATABASE IF NOT EXISTS `demo` DEFAULT CHARACTER SET utf8mb4 "
                "COLLATE utf8mb4_0900_ai_ci;",
                text,
            )
            self.assertIn("SET @MYSQL_IDLE_OLD_SQL_MODE=@@SESSION.SQL_MODE;", text)
            self.assertIn("SET SESSION SQL_MODE=@MYSQL_IDLE_OLD_SQL_MODE;", text)
            self.assertIn("CREATE TABLE `users`", text)
            self.assertIn("INSERT INTO `demo`.`users`", text)
            self.assertIn("O\\'Reilly", text)
            self.assertIn("X'00ff'", text)
            self.assertIn("CREATE VIEW `user_view`", text)
            self.assertIn("triggers, stored routines", text)
            self.assertNotIn("DROP TABLE", text)
            self.assertTrue(progress)

    def test_size_limit_preserves_previous_file_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_backup_limit_") as tmp:
            destination = Path(tmp) / "existing.sql"
            destination.write_text("previous backup", encoding="utf-8")
            with self.assertRaises(DatabaseBackupError):
                write_database_backup(FakeConnection(), "demo", destination, max_bytes=80)
            self.assertEqual(destination.read_text(encoding="utf-8"), "previous backup")
            self.assertEqual(sorted(path.name for path in Path(tmp).iterdir()), ["existing.sql"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

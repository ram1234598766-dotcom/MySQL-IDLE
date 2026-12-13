"""Bounded SQL logical backup export for a selected MySQL database.

The export runs on the database worker thread, writes atomically, and never
stores connection credentials. It includes base-table DDL, table rows and
views; triggers, stored routines and scheduled events are intentionally
excluded and documented in the dump header.
"""
from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path


MAX_BACKUP_TABLES = 5000
MAX_BACKUP_BYTES = 2 * 1024 * 1024 * 1024
BACKUP_FETCH_ROWS = 200
MAX_INSERT_BATCH_BYTES = 1024 * 1024


class DatabaseBackupError(RuntimeError):
    """Raised when a logical database export cannot be completed safely."""


def quote_identifier(value: str) -> str:
    """Quote one MySQL identifier, rejecting empty, oversized and NUL values."""
    if not isinstance(value, str) or not value or "\x00" in value or len(value) > 64:
        raise ValueError("A MySQL identifier must contain 1 to 64 characters and no NUL bytes.")
    return "`" + value.replace("`", "``") + "`"


def _escaped_value(connection, value) -> str:
    escaped = connection.escape(value)
    if isinstance(escaped, bytes):
        return escaped.decode("ascii")
    if not isinstance(escaped, str):
        raise DatabaseBackupError("The MySQL driver returned an unsupported escaped value.")
    return escaped


def _single_line(value):
    return str(value).replace("\r", " ").replace("\n", " ")


def _write_insert(write, database, table, columns, escaped_rows):
    if not escaped_rows:
        return
    column_list = ", ".join(quote_identifier(column) for column in columns)
    # Identifiers are individually validated and backtick-quoted; values were driver-escaped above.
    prefix = f"INSERT INTO {quote_identifier(database)}.{quote_identifier(table)} ({column_list}) VALUES\n"  # nosec B608
    write(prefix + ",\n".join(escaped_rows) + ";\n")


def write_database_backup(connection, database: str, destination, *,
                           data_cursor_class=None, progress=None,
                           max_bytes: int = MAX_BACKUP_BYTES):
    """Stream a database's table definitions and rows into an atomic SQL file.

    This is a logical backup for base tables and views. It deliberately emits no
    DROP statements and does not run SQL from the resulting file. Restore should
    target an empty database; a non-empty target may stop on existing table names.
    """
    if connection is None:
        raise DatabaseBackupError("Connect to MySQL before creating a backup.")
    database_sql = quote_identifier(str(database or ""))
    target = Path(destination)
    if not target.name:
        raise ValueError("Choose a destination filename for the backup.")
    if max_bytes <= 0:
        raise ValueError("The backup size limit must be positive.")
    target.parent.mkdir(parents=True, exist_ok=True)

    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    temporary = Path(temp_name)
    bytes_written = 0
    table_count = 0
    view_count = 0
    row_count = 0

    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            def write(text):
                nonlocal bytes_written
                encoded_size = len(text.encode("utf-8"))
                if bytes_written + encoded_size > max_bytes:
                    raise DatabaseBackupError(
                        f"Backup exceeded the configured {max_bytes:,}-byte limit. "
                        "The incomplete file was removed."
                    )
                handle.write(text)
                bytes_written += encoded_size

            write("-- MySQL IDLE logical database backup\n")
            write(f"-- Source database: {_single_line(database)}\n")
            write(f"-- Exported at: {datetime.now(timezone.utc).isoformat()}\n")
            write("-- Includes base-table definitions, table data and views.\n")
            write("-- Does not include triggers, stored routines, scheduled events or users/grants.\n")
            write("-- No DROP statements are generated. Restore into an empty database.\n\n")
            write("SET @MYSQL_IDLE_OLD_SQL_MODE=@@SESSION.SQL_MODE;\n")
            write(
                "SET SESSION SQL_MODE=TRIM(BOTH ',' FROM "
                "REPLACE(REPLACE(CONCAT(',', @@SESSION.SQL_MODE, ','), "
                "',NO_BACKSLASH_ESCAPES,', ','), ',,', ','));\n"
            )
            write("SET NAMES utf8mb4;\n")
            write("SET FOREIGN_KEY_CHECKS=0;\n")

            with connection.cursor() as metadata:
                metadata.execute(
                    "SELECT SCHEMA_NAME, DEFAULT_CHARACTER_SET_NAME, DEFAULT_COLLATION_NAME "
                    "FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=%s",
                    (database,),
                )
                schema_row = metadata.fetchone()
                if not schema_row:
                    raise DatabaseBackupError(
                        f"Database {database!r} does not exist or is not visible to this MySQL account."
                    )
                if len(schema_row) < 3 or not schema_row[1] or not schema_row[2]:
                    raise DatabaseBackupError(
                        f"MySQL did not return the default character set and collation for {database!r}."
                    )
                default_charset = str(schema_row[1])
                default_collation = str(schema_row[2])
                if not re.fullmatch(r"[A-Za-z0-9_]+", default_charset):
                    raise DatabaseBackupError("The database default character set name was not valid.")
                if not re.fullmatch(r"[A-Za-z0-9_]+", default_collation):
                    raise DatabaseBackupError("The database default collation name was not valid.")
                write(
                    f"CREATE DATABASE IF NOT EXISTS {database_sql} "
                    f"DEFAULT CHARACTER SET {default_charset} COLLATE {default_collation};\n"
                )
                write(f"USE {database_sql};\n\n")

                metadata.execute(
                    "SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME LIMIT %s",
                    (database, MAX_BACKUP_TABLES + 1),
                )
                objects = metadata.fetchall()

            if len(objects) > MAX_BACKUP_TABLES:
                raise DatabaseBackupError(
                    f"The database has more than {MAX_BACKUP_TABLES:,} objects. "
                    "The backup was stopped before exporting data."
                )

            base_tables = [(str(name), str(kind)) for name, kind in objects if str(kind).upper() == "BASE TABLE"]
            views = [(str(name), str(kind)) for name, kind in objects if str(kind).upper() == "VIEW"]

            for index, (table, _kind) in enumerate(base_tables, start=1):
                table_sql = quote_identifier(table)
                with connection.cursor() as metadata:
                    # Both identifiers are validated and backtick-quoted by quote_identifier.
                    metadata.execute(f"SHOW CREATE TABLE {database_sql}.{table_sql}")  # nosec B608
                    definition = metadata.fetchone()
                if not definition or len(definition) < 2 or not isinstance(definition[1], str):
                    raise DatabaseBackupError(f"MySQL did not return CREATE TABLE for {table!r}.")
                write(f"-- Table: {_single_line(table)}\n")
                write(definition[1].rstrip(";") + ";\n")

                with connection.cursor() as metadata:
                    metadata.execute(
                        "SELECT COLUMN_NAME, EXTRA FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION",
                        (database, table),
                    )
                    column_metadata = metadata.fetchall()
                if not column_metadata:
                    raise DatabaseBackupError(
                        f"MySQL did not return column metadata for table {table!r}; backup stopped."
                    )
                # Invisible columns are explicitly selected; generated columns are
                # omitted from INSERT because MySQL computes them during restore.
                columns = [
                    str(name) for name, extra in column_metadata
                    if "generated" not in str(extra or "").casefold()
                ]
                if not columns:
                    table_count += 1
                    if progress:
                        progress({
                            "phase": "table_complete",
                            "table": table,
                            "table_index": index,
                            "table_total": len(base_tables),
                            "rows_exported": row_count,
                        })
                    write("\n")
                    continue
                column_sql = ", ".join(quote_identifier(column) for column in columns)
                with connection.cursor(data_cursor_class) as cursor:
                    cursor.execute(
                        # Column and table identifiers were validated and backtick-quoted above.
                        f"SELECT {column_sql} FROM {database_sql}.{table_sql}"  # nosec B608
                    )
                    if not cursor.description:
                        raise DatabaseBackupError(
                            f"MySQL did not return a result description for table {table!r}; backup stopped."
                        )
                    columns = [str(item[0]) for item in cursor.description]
                    pending = []
                    pending_bytes = 0
                    while True:
                        batch = cursor.fetchmany(BACKUP_FETCH_ROWS)
                        if not batch:
                            break
                        for row in batch:
                            row_values = "(" + ", ".join(
                                _escaped_value(connection, value) for value in row
                            ) + ")"
                            size = len(row_values.encode("utf-8"))
                            if pending and (
                                len(pending) >= BACKUP_FETCH_ROWS
                                or pending_bytes + size > MAX_INSERT_BATCH_BYTES
                            ):
                                row_count += len(pending)
                                _write_insert(write, database, table, columns, pending)
                                pending = []
                                pending_bytes = 0
                            pending.append(row_values)
                            pending_bytes += size
                        if progress:
                            progress({
                                "phase": "table_data",
                                "table": table,
                                "table_index": index,
                                "table_total": len(base_tables),
                                "rows_exported": row_count + len(pending),
                            })
                    if pending:
                        row_count += len(pending)
                        _write_insert(write, database, table, columns, pending)
                table_count += 1
                if progress:
                    progress({
                        "phase": "table_complete",
                        "table": table,
                        "table_index": index,
                        "table_total": len(base_tables),
                        "rows_exported": row_count,
                    })
                write("\n")

            for index, (view, _kind) in enumerate(views, start=1):
                view_sql = quote_identifier(view)
                with connection.cursor() as metadata:
                    # Both identifiers are validated and backtick-quoted by quote_identifier.
                    metadata.execute(f"SHOW CREATE VIEW {database_sql}.{view_sql}")  # nosec B608
                    definition = metadata.fetchone()
                if not definition or len(definition) < 2 or not isinstance(definition[1], str):
                    raise DatabaseBackupError(f"MySQL did not return CREATE VIEW for {view!r}.")
                write(f"-- View: {_single_line(view)}\n")
                write(definition[1].rstrip(";") + ";\n\n")
                view_count += 1
                if progress:
                    progress({
                        "phase": "view_complete",
                        "table": view,
                        "table_index": index,
                        "table_total": len(views),
                        "rows_exported": row_count,
                    })

            write("SET SESSION SQL_MODE=@MYSQL_IDLE_OLD_SQL_MODE;\n")
            write("SET FOREIGN_KEY_CHECKS=1;\n")
            handle.flush()
            os.fsync(handle.fileno())

        if os.name != "nt":
            try:
                os.chmod(temporary, 0o600)
            except OSError:
                pass
        os.replace(temporary, target)
        return {
            "path": str(target),
            "tables": table_count,
            "views": view_count,
            "rows": row_count,
            "bytes": bytes_written,
        }
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise

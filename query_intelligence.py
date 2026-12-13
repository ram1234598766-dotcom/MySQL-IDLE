"""Read-only SQL explain and bounded schema metadata helpers."""
from __future__ import annotations
import json
from typing import Any

MAX_SQL_BYTES = 256 * 1024
MAX_SCHEMA_TABLES = 1000
MAX_SCHEMA_COLUMNS = 10000
MAX_SCHEMA_INDEX_ROWS = 20000
MAX_EXPLAIN_JSON_CHARS = 128 * 1024

_COMMAND_WORDS = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE", "REPLACE", "CALL", "DO", "LOAD", "CREATE", "ALTER", "DROP", "TRUNCATE", "GRANT", "REVOKE"})


class QueryIntelligenceError(ValueError):
    """Raised when an operation cannot be performed safely on the supplied SQL."""


def _top_level_words_and_terminator(sql: str):
    words = []
    depth = 0
    i = 0
    terminator = None
    quote = None
    n = len(sql)
    after_terminator = False
    while i < n:
        char = sql[i]
        if quote:
            if char == "\\" and quote != chr(96) and i + 1 < n:
                i += 2
                continue
            if char == quote:
                if i + 1 < n and sql[i + 1] == quote:
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if char in ("'", '"', chr(96)):
            if after_terminator:
                raise QueryIntelligenceError("Only one SQL statement can be explained.")
            quote = char
            i += 1
            continue
        if char == "#" or (sql.startswith("--", i) and (i + 2 >= n or sql[i + 2].isspace())):
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise QueryIntelligenceError("SQL contains an unterminated block comment.")
            i = end + 2
            continue
        if char == ";":
            if terminator is not None:
                raise QueryIntelligenceError("Only one SQL statement can be explained.")
            terminator = i
            after_terminator = True
            i += 1
            continue
        if after_terminator:
            if char.isspace():
                i += 1
                continue
            raise QueryIntelligenceError("Only one SQL statement can be explained.")
        if char == "(":
            depth += 1
            i += 1
            continue
        if char == ")":
            depth -= 1
            if depth < 0:
                raise QueryIntelligenceError("SQL has an unmatched closing parenthesis.")
            i += 1
            continue
        if char.isalpha() or char == "_":
            start = i
            i += 1
            while i < n and (sql[i].isalnum() or sql[i] in "_$"):
                i += 1
            if depth == 0:
                words.append(sql[start:i].upper())
            continue
        i += 1
    if quote:
        raise QueryIntelligenceError("SQL contains an unterminated quoted value or identifier.")
    if depth:
        raise QueryIntelligenceError("SQL contains an unmatched opening parenthesis.")
    return words, terminator


def build_explain_sql(sql: str) -> str:
    """Build EXPLAIN only for one SELECT (including SELECT-based CTEs)."""
    if not isinstance(sql, str) or not sql.strip():
        raise QueryIntelligenceError("Enter a SELECT statement to explain.")
    if len(sql.encode("utf-8")) > MAX_SQL_BYTES:
        raise QueryIntelligenceError("SQL statement exceeds the 256 KiB limit.")
    words, terminator = _top_level_words_and_terminator(sql)
    first_command = next((word for word in words if word in _COMMAND_WORDS), None)
    if first_command != "SELECT":
        raise QueryIntelligenceError("EXPLAIN is limited to a single SELECT query (including SELECT-based CTEs).")
    if "INTO" in words:
        raise QueryIntelligenceError("SELECT INTO is not accepted by the read-only EXPLAIN tool.")
    for index, word in enumerate(words):
        if word == "FOR" and index + 1 < len(words) and words[index + 1] in {"UPDATE", "SHARE"}:
            raise QueryIntelligenceError("Locking SELECT queries are not accepted by the read-only EXPLAIN tool.")
        if word == "LOCK" and words[index + 1:index + 4] == ["IN", "SHARE", "MODE"]:
            raise QueryIntelligenceError("Locking SELECT queries are not accepted by the read-only EXPLAIN tool.")
    statement = sql[:terminator].strip() if terminator is not None else sql.strip()
    if not statement:
        raise QueryIntelligenceError("Enter a SELECT statement to explain.")
    return "EXPLAIN FORMAT=JSON " + statement


def _as_text(value: Any):
    return None if value is None else str(value)


def summarize_explain_json(payload: Any):
    """Extract table access metrics and conservative index/sort warnings."""
    if isinstance(payload, (tuple, list)) and payload:
        payload = payload[0]
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", "replace")
    if isinstance(payload, str):
        try:
            document = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise QueryIntelligenceError("The server returned an invalid JSON EXPLAIN plan.") from exc
    elif isinstance(payload, dict):
        document = payload
    else:
        raise QueryIntelligenceError("The server returned an unsupported EXPLAIN result.")
    tables = []
    seen = set()

    def walk(node):
        if isinstance(node, dict):
            table_name = node.get("table_name")
            if table_name is not None and id(node) not in seen:
                seen.add(id(node))
                access = node.get("access_type") or node.get("type") or "UNKNOWN"
                rows = (node.get("rows_examined_per_scan") or node.get("rows_produced_per_join")
                        or node.get("rows_estimate") or node.get("rows"))
                possible = node.get("possible_keys") or []
                if isinstance(possible, str):
                    possible = [possible]
                tables.append({
                    "table": str(table_name), "access_type": str(access),
                    "key": _as_text(node.get("key")),
                    "possible_keys": [str(x) for x in possible if x is not None],
                    "rows": rows, "filtered": node.get("filtered"),
                    "using_index": bool(node.get("using_index")),
                    "using_temporary_table": bool(node.get("using_temporary_table")),
                    "using_filesort": bool(node.get("using_filesort")),
                })
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(document)
    warnings = []
    full_scans = 0
    total_rows = 0
    for item in tables:
        access = item["access_type"].upper()
        try:
            estimate = int(float(item["rows"])) if item["rows"] is not None else 0
        except (TypeError, ValueError, OverflowError):
            estimate = 0
        total_rows += max(0, estimate)
        if access in {"ALL", "INDEX"}:
            full_scans += 1
            if estimate >= 1000:
                warnings.append(f"{item['table']}: {access} access may examine approximately {estimate:,} rows.")
        if item["key"] is None and item["possible_keys"]:
            warnings.append(f"{item['table']}: candidate index(es) exist but the optimizer selected no index.")
        if item["using_filesort"]:
            warnings.append(f"{item['table']}: the plan reports a filesort operation.")
        if item["using_temporary_table"]:
            warnings.append(f"{item['table']}: the plan reports a temporary table.")
    return {
        "summary": {"table_count": len(tables), "full_scan_count": full_scans, "estimated_rows": total_rows},
        "tables": tables, "warnings": warnings,
        "raw_json": json.dumps(document, ensure_ascii=False, indent=2)[:MAX_EXPLAIN_JSON_CHARS],
    }


def build_schema_snapshot(database: str, table_rows: list[tuple[Any, ...]],
                          column_rows: list[tuple[Any, ...]], index_rows: list[tuple[Any, ...]],
                          foreign_key_rows: list[tuple[Any, ...]] = ()):
    """Normalize bounded information_schema results for desktop and Android."""
    tables = []
    columns = {}
    indexes = {}
    foreign_keys = []
    for row in table_rows[:MAX_SCHEMA_TABLES]:
        name = str(row[0])
        tables.append({
            "name": name, "type": _as_text(row[1]) if len(row) > 1 else None,
            "engine": _as_text(row[2]) if len(row) > 2 else None,
            "rows": row[3] if len(row) > 3 else None,
        })
        columns.setdefault(name, [])
        indexes.setdefault(name, {})
    for row in column_rows[:MAX_SCHEMA_COLUMNS]:
        name = str(row[0])
        columns.setdefault(name, []).append({
            "name": str(row[1]), "type": _as_text(row[2]), "nullable": _as_text(row[3]),
            "key": _as_text(row[4]), "default": _as_text(row[5]), "extra": _as_text(row[6]),
        })
    for row in index_rows[:MAX_SCHEMA_INDEX_ROWS]:
        table, index_name = str(row[0]), str(row[1])
        grouped = indexes.setdefault(table, {})
        entry = grouped.setdefault(index_name, {
            "name": index_name, "unique": not bool(row[2]), "columns": [],
            "type": _as_text(row[5]) if len(row) > 5 else None,
        })
        if len(row) > 4 and row[4] is not None:
            entry["columns"].append(str(row[4]))
    for row in foreign_key_rows[:MAX_SCHEMA_INDEX_ROWS]:
        if len(row) < 7:
            continue
        foreign_keys.append({
            "table": str(row[0]), "name": str(row[1]),
            "column": str(row[2]), "position": int(row[3] or 0),
            "referenced_schema": _as_text(row[4]),
            "referenced_table": str(row[5]),
            "referenced_column": str(row[6]),
        })
    return {
        "database": str(database), "tables": tables, "columns": columns,
        "indexes": {table: list(entries.values()) for table, entries in indexes.items()},
        "foreign_keys": foreign_keys,
        "truncated": (len(table_rows) > MAX_SCHEMA_TABLES or len(column_rows) > MAX_SCHEMA_COLUMNS
                      or len(index_rows) > MAX_SCHEMA_INDEX_ROWS
                      or len(foreign_key_rows) > MAX_SCHEMA_INDEX_ROWS),
    }

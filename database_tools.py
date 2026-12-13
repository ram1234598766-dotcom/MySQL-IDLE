"""Read-only schema comparison and conservative additive migration generation.

Generated SQL is a review artifact only. It never connects to MySQL or executes
statements. The generator emits CREATE TABLE for source-only tables and ADD
COLUMN for missing columns; it never emits DROP or MODIFY statements.
"""
from __future__ import annotations

import re


MAX_COMPARE_TABLES = 5000
MAX_COMPARE_COLUMNS = 100_000


class SchemaComparisonError(ValueError):
    """Raised when schema metadata is incomplete or not suitable for comparison."""


def quote_identifier(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or len(value) > 64:
        raise SchemaComparisonError("A schema identifier must contain 1 to 64 characters and no NUL bytes.")
    return "`" + value.replace("`", "``") + "`"


def _column_key(column):
    return str(column.get("name", "")).casefold()


def _single_line(value):
    return str(value).replace("\r", " ").replace("\n", " ")


def _sql_string(value):
    text = str(value)
    if "\\" in text or "\x00" in text:
        raise SchemaComparisonError(
            "A default/comment containing backslashes or NUL bytes needs manual SQL-mode-aware quoting."
        )
    return "'" + text.replace("'", "''") + "'"

def _safe_type(value):
    text = str(value or "").strip()
    if not text or not re.fullmatch(r"[\w\s(),.'+\\-]+", text, re.UNICODE):
        raise SchemaComparisonError(f"Unsupported column type metadata: {text!r}")
    return text


def render_add_column_definition(column):
    """Render conservative MySQL column DDL from information_schema metadata."""
    name = quote_identifier(str(column.get("name", "")))
    data_type = _safe_type(column.get("column_type"))
    extra = str(column.get("extra") or "")
    extra_lower = extra.casefold()
    generation = str(column.get("generation_expression") or "").strip()

    parts = [name]
    if column.get("key"):
        raise SchemaComparisonError(
            f"Column key {column.get('key')!r} requires an index/constraint plan; review manually."
        )
    if generation:
        if not re.fullmatch(r"[\w\s().,'+*/%<>=!|&^~-]+", generation, re.UNICODE):
            raise SchemaComparisonError("Generated-column expression needs manual review.")
        generated_kind = "STORED" if "stored generated" in extra_lower else "VIRTUAL"
        parts.extend([data_type, f"GENERATED ALWAYS AS ({generation})", generated_kind])
    else:
        parts.append(data_type)
        if str(column.get("nullable", "YES")).upper() == "NO":
            parts.append("NOT NULL")

        if "auto_increment" in extra_lower:
            raise SchemaComparisonError(
                "Adding AUTO_INCREMENT safely requires a matching primary-key/index plan; review manually."
            )
        default = column.get("default")
        if str(column.get("nullable", "YES")).upper() == "NO" and default is None:
            raise SchemaComparisonError(
                "A NOT NULL column without a default may fail when the target table already contains rows."
            )
        if default is not None:
            default_text = str(default)
            if "default_generated" in extra_lower:
                if not re.fullmatch(
                    r"(?i)(CURRENT_TIMESTAMP|CURRENT_DATE|CURRENT_TIME|LOCALTIME|LOCALTIMESTAMP)(\(\d*\))?",
                    default_text.strip(),
                ):
                    raise SchemaComparisonError(
                        f"Generated default {default_text!r} is not on the safe expression allowlist."
                    )
                parts.extend(["DEFAULT", default_text])
            elif re.fullmatch(r"(?i)(tinyint|smallint|mediumint|int|integer|bigint|decimal|numeric|float|double|real|bit).*", data_type):
                if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", default_text.strip()):
                    parts.extend(["DEFAULT", _sql_string(default_text)])
                else:
                    parts.extend(["DEFAULT", default_text])
            else:
                parts.extend(["DEFAULT", _sql_string(default_text)])

        update_match = re.search(
            r"on update (CURRENT_TIMESTAMP(?:\(\d*\))?)", extra, re.IGNORECASE
        )
        if update_match:
            parts.extend(["ON UPDATE", update_match.group(1)])
        if "invisible" in extra_lower:
            parts.append("INVISIBLE")

    charset = column.get("character_set")
    collation = column.get("collation")
    if charset:
        charset_name = str(charset)
        if not re.fullmatch(r"[A-Za-z0-9_]+", charset_name):
            raise SchemaComparisonError("Unsupported character set metadata; manual review is required.")
        parts.extend(["CHARACTER SET", charset_name])
    if collation:
        collation_name = str(collation)
        if not re.fullmatch(r"[A-Za-z0-9_]+", collation_name):
            raise SchemaComparisonError("Unsupported collation metadata; manual review is required.")
        parts.extend(["COLLATE", collation_name])
    comment = column.get("comment")
    if comment:
        parts.extend(["COMMENT", _sql_string(comment)])
    return " ".join(parts)


def _definition_signature(column):
    return (
        re.sub(r"\s+", " ", str(column.get("column_type") or "").strip().casefold()),
        str(column.get("nullable") or "").casefold(),
        str(column.get("extra") or "").casefold(),
        str(column.get("key") or "").casefold(),
        str(column.get("generation_expression") or "").strip(),
        str(column.get("character_set") or "").casefold(),
        str(column.get("collation") or "").casefold(),
        str(column.get("default") or ""),
        str(column.get("comment") or ""),
    )



def _object_signature(item):
    """Return a stable signature for normalized index or foreign-key metadata."""
    if not isinstance(item, dict):
        return ()
    if "columns" in item and "referenced_table" not in item and "referenced_schema" not in item:
        columns = tuple(
            (int(part.get("position", 0)), str(part.get("column") or "").casefold(),
             part.get("prefix_length"), str(part.get("collation") or "").casefold())
            for part in item.get("columns", ()) if isinstance(part, dict)
        )
        return (
            str(item.get("name") or "").casefold(),
            bool(item.get("unique", False)),
            str(item.get("index_type") or "").casefold(),
            columns,
        )
    columns = tuple(
        (int(part.get("position", 0)), str(part.get("column") or "").casefold())
        for part in item.get("columns", ()) if isinstance(part, dict)
    )
    return (
        str(item.get("name") or "").casefold(),
        columns,
        str(item.get("referenced_schema") or "").casefold(),
        str(item.get("referenced_table") or "").casefold(),
        tuple(str(value or "").casefold() for value in item.get("referenced_columns", ())),
        str(item.get("update_rule") or "").casefold(),
        str(item.get("delete_rule") or "").casefold(),
    )


def _compare_named_objects(changes, source_objects, target_objects, *,
                           object_kind, missing_kind, extra_kind, differs_kind):
    """Append metadata-only object differences; never create migration DDL."""
    source_map = {}
    target_map = {}
    for item in source_objects or ():
        if isinstance(item, dict) and item.get("table") and item.get("name"):
            source_map[(str(item["table"]).casefold(), str(item["name"]).casefold())] = item
    for item in target_objects or ():
        if isinstance(item, dict) and item.get("table") and item.get("name"):
            target_map[(str(item["table"]).casefold(), str(item["name"]).casefold())] = item
    for key in sorted(source_map.keys() - target_map.keys()):
        item = source_map[key]
        changes.append({
            "kind": missing_kind, "table": str(item["table"]),
            "column": str(item["name"]),
            "details": f"{object_kind} exists in the source but not the target; no DDL was generated.",
        })
    for key in sorted(target_map.keys() - source_map.keys()):
        item = target_map[key]
        changes.append({
            "kind": extra_kind, "table": str(item["table"]),
            "column": str(item["name"]),
            "details": f"{object_kind} exists only in the target; it is kept unchanged.",
        })
    for key in sorted(source_map.keys() & target_map.keys()):
        if _object_signature(source_map[key]) != _object_signature(target_map[key]):
            item = source_map[key]
            changes.append({
                "kind": differs_kind, "table": str(item["table"]),
                "column": str(item["name"]),
                "details": f"{object_kind} definition differs between source and target; review manually. No DDL was generated.",
            })

def build_schema_comparison(source_database: str, target_database: str, *,
                            source_tables, target_tables,
                            source_columns, target_columns,
                            source_create_statements=None,
                            source_indexes=None, target_indexes=None,
                            source_foreign_keys=None, target_foreign_keys=None):
    """Compare two normalized schema metadata sets and create additive SQL preview."""
    source_db_sql = quote_identifier(str(source_database or ""))
    target_db_sql = quote_identifier(str(target_database or ""))
    source_names = [str(name) for name in source_tables]
    target_names = [str(name) for name in target_tables]
    if len(source_names) > MAX_COMPARE_TABLES or len(target_names) > MAX_COMPARE_TABLES:
        raise SchemaComparisonError(f"Schema comparison is limited to {MAX_COMPARE_TABLES:,} tables per database.")
    if len(source_names) != len(set(source_names)) or len(target_names) != len(set(target_names)):
        raise SchemaComparisonError("The server returned duplicate table names; comparison was stopped.")
    if sum(len(value) for value in source_columns.values()) > MAX_COMPARE_COLUMNS:
        raise SchemaComparisonError(f"Schema comparison is limited to {MAX_COMPARE_COLUMNS:,} columns per database.")
    if sum(len(value) for value in target_columns.values()) > MAX_COMPARE_COLUMNS:
        raise SchemaComparisonError(f"Schema comparison is limited to {MAX_COMPARE_COLUMNS:,} columns per database.")

    source_set, target_set = set(source_names), set(target_names)
    common = source_set & target_set
    changes = []
    migration = [
        "-- MySQL IDLE additive schema migration preview",
        f"-- Source schema: {_single_line(source_database)}",
        f"-- Target schema: {_single_line(target_database)}",
        "-- Generated from read-only information_schema metadata.",
        "-- Review and test this file before use. It is NOT executed by MySQL IDLE.",
        "-- Only missing tables and missing columns are generated.",
        "-- No DROP TABLE, DROP COLUMN or MODIFY COLUMN statements are generated.",
        f"USE {target_db_sql};",
        "",
    ]
    generated_count = 0
    source_only = sorted(source_set - target_set)
    target_only = sorted(target_set - source_set)

    for table in source_only:
        create_sql = (source_create_statements or {}).get(table)
        if isinstance(create_sql, str) and re.match(r"^\s*CREATE\s+TABLE\b", create_sql, re.IGNORECASE):
            migration.extend([f"-- Create source-only table: {_single_line(table)}", create_sql.rstrip().rstrip(";") + ";", ""])
            generated_count += 1
            changes.append({
                "kind": "missing_table_in_target", "table": table, "column": "",
                "details": "Table exists in the source and will be created in the target.",
            })
        else:
            changes.append({
                "kind": "manual_table_ddl", "table": table, "column": "",
                "details": "Table is missing from the target, but CREATE TABLE metadata was unavailable.",
            })

    for table in target_only:
        changes.append({
            "kind": "target_only_table", "table": table, "column": "",
            "details": "Exists only in the target. Kept unchanged; no DROP TABLE is generated.",
        })

    for table in sorted(common):
        src_columns = {
            _column_key(item): item for item in source_columns.get(table, [])
            if isinstance(item, dict) and item.get("name")
        }
        dst_columns = {
            _column_key(item): item for item in target_columns.get(table, [])
            if isinstance(item, dict) and item.get("name")
        }
        for key in sorted(src_columns.keys() - dst_columns.keys()):
            column = src_columns[key]
            try:
                definition = render_add_column_definition(column)
                statement = (
                    f"ALTER TABLE {target_db_sql}.{quote_identifier(table)} "
                    f"ADD COLUMN {definition};"
                )
                migration.extend([
                    f"-- Add source-only column {_single_line(table)}.{_single_line(column['name'])}",
                    statement,
                    "",
                ])
                generated_count += 1
                changes.append({
                    "kind": "missing_column_in_target", "table": table,
                    "column": str(column["name"]),
                    "details": "Column exists in the source and can be added to the target.",
                })
            except (SchemaComparisonError, ValueError) as exc:
                changes.append({
                    "kind": "manual_column_addition", "table": table,
                    "column": str(column.get("name", "")),
                    "details": f"Column is missing in the target; DDL needs manual review: {exc}",
                })

        for key in sorted(dst_columns.keys() - src_columns.keys()):
            column = dst_columns[key]
            changes.append({
                "kind": "target_only_column", "table": table,
                "column": str(column["name"]),
                "details": "Exists only in the target. Kept unchanged; no DROP COLUMN is generated.",
            })

        for key in sorted(src_columns.keys() & dst_columns.keys()):
            source_column, target_column = src_columns[key], dst_columns[key]
            if _definition_signature(source_column) != _definition_signature(target_column):
                changes.append({
                    "kind": "column_definition_differs", "table": table,
                    "column": str(source_column["name"]),
                    "details": (
                        f"Source: {source_column.get('column_type')} / nullable={source_column.get('nullable')}; "
                        f"target: {target_column.get('column_type')} / nullable={target_column.get('nullable')}. "
                        "No MODIFY COLUMN statement was generated."
                    ),
                })

    _compare_named_objects(
        changes, source_indexes, target_indexes,
        object_kind="Index", missing_kind="missing_index_in_target",
        extra_kind="target_only_index", differs_kind="index_definition_differs",
    )
    _compare_named_objects(
        changes, source_foreign_keys, target_foreign_keys,
        object_kind="Foreign key", missing_kind="missing_foreign_key_in_target",
        extra_kind="target_only_foreign_key", differs_kind="foreign_key_definition_differs",
    )

    if generated_count == 0:
        migration.append("-- No safe additive changes were identified.")
    migration_text = "\n".join(migration).rstrip() + "\n"

    counts = {}
    for item in changes:
        counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return {
        "source_database": str(source_database),
        "target_database": str(target_database),
        "summary": {
            "source_tables": len(source_names),
            "target_tables": len(target_names),
            "common_tables": len(common),
            "generated_statements": generated_count,
            "change_count": len(changes),
            "counts": counts,
        },
        "changes": changes,
        "migration_sql": migration_text,
    }

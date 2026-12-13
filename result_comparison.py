"""Disk-backed comparison of two CSV-spooled SQL result sets.

Values are compared exactly as text because the desktop result spool stores a
CSV text representation rather than MySQL-native Python types.
"""
import csv
import json
import os
import sqlite3
import tempfile
from pathlib import Path

DEFAULT_DETAIL_LIMIT = 1000
FETCH_BATCH_SIZE = 512


def _column_lookup(columns, label):
    matches = [index for index, name in enumerate(columns) if str(name).casefold() == str(label).casefold()]
    if len(matches) != 1:
        raise ValueError(
            f"Column {label!r} must exist exactly once in both results to be used as a key."
        )
    return matches[0]


def _validate_columns(columns, side):
    if not isinstance(columns, (list, tuple)):
        raise ValueError(f"The {side} result has invalid column metadata.")
    names = [str(name) for name in columns]
    folded = [name.casefold() for name in names]
    seen = set()
    duplicate_names = set()
    for name in folded:
        if name in seen:
            duplicate_names.add(name)
        else:
            seen.add(name)
    duplicates = sorted(duplicate_names)
    if duplicates:
        raise ValueError(
            f"The {side} result contains duplicate column labels. Add unique SQL aliases before comparing: "
            + ", ".join(duplicates[:8])
        )
    return names


def _row_payload(columns, values):
    return json.dumps(dict(zip(columns, values)), ensure_ascii=False, separators=(",", ":"))


def _read_side(connection, side, result, source_columns, output_columns, selected_keys):
    source_path = os.fspath(result.get("path", ""))
    if not source_path or not os.path.isfile(source_path):
        raise OSError(f"The {side} result spool is no longer available.")

    source_index = {name.casefold(): index for index, name in enumerate(source_columns)}
    output_names = [name.casefold() for name in output_columns]
    key_indexes = [source_index[name.casefold()] for name in selected_keys]
    batch = []
    total = 0
    previous_limit = csv.field_size_limit()
    try:
        try:
            csv.field_size_limit(2**31 - 1)
        except OverflowError:
            csv.field_size_limit(2**30)
        with open(source_path, "r", newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            next(reader, None)
            for row in reader:
                values = [None] * len(output_columns)
                for output_index, name in enumerate(output_names):
                    source_position = source_index.get(name)
                    if source_position is not None and source_position < len(row):
                        values[output_index] = row[source_position]
                row_json = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
                key_values = [row[index] if index < len(row) else "" for index in key_indexes]
                key_json = json.dumps(key_values, ensure_ascii=False, separators=(",", ":"))
                batch.append((side, key_json, row_json))
                total += 1
                if len(batch) >= FETCH_BATCH_SIZE:
                    connection.executemany(
                        "INSERT INTO row_groups(side, key_json, row_json, row_count) "
                        "VALUES (?, ?, ?, 1) "
                        "ON CONFLICT(side, key_json, row_json) "
                        "DO UPDATE SET row_count = row_count + 1",
                        batch,
                    )
                    batch.clear()
            if batch:
                connection.executemany(
                    "INSERT INTO row_groups(side, key_json, row_json, row_count) "
                    "VALUES (?, ?, ?, 1) "
                    "ON CONFLICT(side, key_json, row_json) "
                    "DO UPDATE SET row_count = row_count + 1",
                    batch,
                )
        return total
    finally:
        csv.field_size_limit(previous_limit)


def compare_result_spools(reference, current, key_columns=None, max_details=DEFAULT_DETAIL_LIMIT, details_csv_path=None):
    """Compare two complete result spools using a temporary disk-backed SQLite index.

    When key_columns is supplied, a one-row-to-one-row match on that key is
    classified as changed when any non-key value differs. Duplicate or
    non-unique keys are handled conservatively as exact-row additions/removals.
    Without keys, comparison is an order-independent multiset comparison.
    """
    if not isinstance(reference, dict) or not isinstance(current, dict):
        raise ValueError("Both comparison inputs must be result metadata objects.")
    if not isinstance(max_details, int) or max_details < 0:
        raise ValueError("The detail limit must be a non-negative integer.")
    details_destination = Path(details_csv_path) if details_csv_path else None

    reference_columns = _validate_columns(reference.get("columns"), "reference")
    current_columns = _validate_columns(current.get("columns"), "current")
    reference_path = reference.get("path")
    current_path = current.get("path")
    if not reference_path or not os.path.isfile(os.fspath(reference_path)):
        raise OSError("The saved comparison result is no longer available.")
    if not current_path or not os.path.isfile(os.fspath(current_path)):
        raise OSError("The current result spool is no longer available.")
    if details_destination is not None:
        destination_identity = os.path.normcase(os.path.realpath(os.fspath(details_destination)))
        for source_path in (reference_path, current_path):
            if destination_identity == os.path.normcase(os.path.realpath(os.fspath(source_path))):
                raise ValueError("The comparison report destination must differ from both result spools.")

    ref_lookup = {name.casefold(): name for name in reference_columns}
    cur_lookup = {name.casefold(): name for name in current_columns}
    output_columns = list(reference_columns)
    output_folded = {name.casefold() for name in output_columns}
    for name in current_columns:
        if name.casefold() not in output_folded:
            output_columns.append(name)
            output_folded.add(name.casefold())

    if key_columns is None:
        selected_keys = []
    else:
        selected_keys = [str(name) for name in key_columns]
    if len({name.casefold() for name in selected_keys}) != len(selected_keys):
        raise ValueError("Choose each key column only once.")
    for name in selected_keys:
        if name.casefold() not in ref_lookup or name.casefold() not in cur_lookup:
            raise ValueError(f"Key column {name!r} must exist in both results.")
        _column_lookup(reference_columns, name)
        _column_lookup(current_columns, name)

    added = 0
    removed = 0
    changed = 0
    ambiguous_keys = 0
    details = []
    detail_total = 0
    details_temp_path = None
    details_writer = None
    details_handle = None
    if details_destination is not None:
        fd, details_temp_path = tempfile.mkstemp(
            prefix=f".{details_destination.name}.",
            suffix=".tmp",
            dir=str(details_destination.parent),
        )
        os.close(fd)

    def append_detail(kind, key_json, before_json, after_json, count):
        nonlocal detail_total
        detail_total += 1
        key_values = json.loads(key_json) if key_json else []
        key_label = (
            json.dumps(dict(zip(selected_keys, key_values)), ensure_ascii=False)
            if selected_keys else "—"
        )
        before_values = json.loads(before_json) if before_json else None
        after_values = json.loads(after_json) if after_json else None
        before = (
            json.dumps(dict(zip(output_columns, before_values)), ensure_ascii=False)
            if before_values is not None else ""
        )
        after = (
            json.dumps(dict(zip(output_columns, after_values)), ensure_ascii=False)
            if after_values is not None else ""
        )
        detail = {
            "change": kind,
            "key": key_label,
            "before": before,
            "after": after,
            "count": count,
        }
        if details_writer is not None:
            details_writer.writerow([kind, key_label, before, after, count])
        if len(details) < max_details:
            details.append(detail)

    try:
        if details_temp_path is not None:
            details_handle = open(details_temp_path, "w", newline="", encoding="utf-8-sig")
            details_writer = csv.writer(details_handle)
            details_writer.writerow(["Change", "Key", "Reference row", "Current row", "Count"])

        with tempfile.TemporaryDirectory(prefix="mysql_idle_compare_") as work:
            database_path = str(Path(work) / "comparison.sqlite3")
            connection = sqlite3.connect(database_path)
            try:
                connection.execute("PRAGMA journal_mode=OFF")
                connection.execute("PRAGMA synchronous=OFF")
                connection.execute("PRAGMA temp_store=FILE")
                connection.execute("PRAGMA cache_size=-8192")
                connection.execute(
                    "CREATE TABLE row_groups ("
                    "side TEXT NOT NULL, key_json TEXT NOT NULL, row_json TEXT NOT NULL, "
                    "row_count INTEGER NOT NULL, PRIMARY KEY(side, key_json, row_json)) WITHOUT ROWID"
                )
                reference_count = _read_side(
                    connection, "reference", reference, reference_columns, output_columns, selected_keys
                )
                current_count = _read_side(
                    connection, "current", current, current_columns, output_columns, selected_keys
                )
                connection.commit()

                key_cursor = connection.execute(
                    "SELECT key_json FROM row_groups WHERE side = 'reference' "
                    "UNION SELECT key_json FROM row_groups WHERE side = 'current' ORDER BY key_json"
                )
                for (key_json,) in key_cursor:
                    ref_total, ref_variants = connection.execute(
                        "SELECT COALESCE(SUM(row_count), 0), COUNT(*) FROM row_groups "
                        "WHERE side = 'reference' AND key_json = ?",
                        (key_json,),
                    ).fetchone()
                    cur_total, cur_variants = connection.execute(
                        "SELECT COALESCE(SUM(row_count), 0), COUNT(*) FROM row_groups "
                        "WHERE side = 'current' AND key_json = ?",
                        (key_json,),
                    ).fetchone()

                    if selected_keys and ref_total == 1 and cur_total == 1 and ref_variants == 1 and cur_variants == 1:
                        before_json = connection.execute(
                            "SELECT row_json FROM row_groups WHERE side='reference' AND key_json=?",
                            (key_json,),
                        ).fetchone()[0]
                        after_json = connection.execute(
                            "SELECT row_json FROM row_groups WHERE side='current' AND key_json=?",
                            (key_json,),
                        ).fetchone()[0]
                        if before_json != after_json:
                            changed += 1
                            append_detail("Changed", key_json, before_json, after_json, 1)
                        continue

                    reference_key_is_ambiguous = bool(ref_total) and (ref_total != 1 or ref_variants != 1)
                    current_key_is_ambiguous = bool(cur_total) and (cur_total != 1 or cur_variants != 1)
                    if selected_keys and (reference_key_is_ambiguous or current_key_is_ambiguous):
                        ambiguous_keys += 1

                    row_cursor = connection.execute(
                        "SELECT variants.row_json, "
                        "COALESCE(old_rows.row_count, 0), COALESCE(new_rows.row_count, 0) "
                        "FROM ("
                        "SELECT row_json FROM row_groups WHERE side='reference' AND key_json=? "
                        "UNION SELECT row_json FROM row_groups WHERE side='current' AND key_json=?"
                        ") AS variants "
                        "LEFT JOIN row_groups AS old_rows "
                        "ON old_rows.side='reference' AND old_rows.key_json=? AND old_rows.row_json=variants.row_json "
                        "LEFT JOIN row_groups AS new_rows "
                        "ON new_rows.side='current' AND new_rows.key_json=? AND new_rows.row_json=variants.row_json "
                        "ORDER BY variants.row_json",
                        (key_json, key_json, key_json, key_json),
                    )
                    for row_json, old_count, new_count in row_cursor:
                        if old_count > new_count:
                            delta = old_count - new_count
                            removed += delta
                            append_detail("Removed", key_json, row_json, "", delta)
                        elif new_count > old_count:
                            delta = new_count - old_count
                            added += delta
                            append_detail("Added", key_json, "", row_json, delta)
            finally:
                connection.close()

        if details_handle is not None:
            details_handle.flush()
            os.fsync(details_handle.fileno())
            details_handle.close()
            details_handle = None
            os.replace(details_temp_path, details_destination)
            details_temp_path = None

        return {
            "reference_rows": reference_count,
            "current_rows": current_count,
            "added": added,
            "removed": removed,
            "changed": changed,
            "ambiguous_keys": ambiguous_keys,
            "key_columns": selected_keys,
            "reference_columns": reference_columns,
            "current_columns": current_columns,
            "added_columns": [name for name in current_columns if name.casefold() not in ref_lookup],
            "removed_columns": [name for name in reference_columns if name.casefold() not in cur_lookup],
            "details": details,
            "detail_groups": detail_total,
            "details_truncated": max(0, detail_total - len(details)),
            "details_path": str(details_destination) if details_destination is not None else None,
        }
    finally:
        if details_handle is not None:
            details_handle.close()
        if details_temp_path is not None:
            try:
                os.unlink(details_temp_path)
            except OSError:
                pass

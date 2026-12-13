"""Multi-tab desktop SQL workspace with explicitly saved, local bookmarks.

SQL tab contents are memory-only until the user explicitly saves a .sql file.
Bookmarks are persisted as plain text in the user's settings file, so the UI
warns before saving and never auto-executes a loaded bookmark.
"""
from __future__ import annotations

import os
import re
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
            and index + 2 < length and source[index + 2].isspace()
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



MAX_SQL_DIAGNOSTICS = 100
MAX_SQL_DIAGNOSTIC_CHARS = 1_000_000


def analyze_sql_diagnostics(source):
    """Return bounded, navigable static diagnostics without executing or rewriting SQL."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")

    analysis_source = source[:MAX_SQL_DIAGNOSTIC_CHARS]
    diagnostics = []

    def add(severity, offset, message):
        if len(diagnostics) >= MAX_SQL_DIAGNOSTICS:
            return
        offset = max(0, min(int(offset), len(analysis_source)))
        prefix = analysis_source[:offset]
        line = prefix.count("\n") + 1
        column = offset - prefix.rfind("\n")
        diagnostics.append({
            "severity": severity,
            "line": line,
            "column": column,
            "message": message,
            "_offset": offset,
        })

    pairs = {"(": ")", "[": "]", "{": "}"}
    reverse = {value: key for key, value in pairs.items()}
    stack = []
    index = 0
    length = len(analysis_source)

    while index < length:
        char = analysis_source[index]

        if char == "#" or (
            analysis_source.startswith("--", index)
            and index + 2 < length
            and analysis_source[index + 2].isspace()
        ):
            newline = analysis_source.find("\n", index)
            index = length if newline < 0 else newline + 1
            continue

        if analysis_source.startswith("/*", index):
            close = analysis_source.find("*/", index + 2)
            if close < 0:
                add("Error", index, "Unterminated block comment; expected */.")
                index = length
            else:
                index = close + 2
            continue

        if char in ("'", '"', chr(96)):
            quote = char
            quote_start = index
            index += 1
            closed = False
            while index < length:
                current = analysis_source[index]
                if current == "\\" and quote != chr(96) and index + 1 < length:
                    index += 2
                    continue
                if current == quote:
                    if index + 1 < length and analysis_source[index + 1] == quote:
                        index += 2
                        continue
                    index += 1
                    closed = True
                    break
                index += 1
            if not closed:
                if quote == chr(96):
                    message = "Unterminated backtick identifier; expected a closing backtick."
                else:
                    message = "Unterminated quoted string; expected a closing quote."
                add("Error", quote_start, message)
            continue

        if char in pairs:
            stack.append((char, index))
            index += 1
            continue

        if char in reverse:
            if not stack:
                add("Error", index, f"Unmatched closing delimiter {char}.")
            elif pairs[stack[-1][0]] != char:
                opener, opener_offset = stack[-1]
                opener_prefix = analysis_source[:opener_offset]
                opener_line = opener_prefix.count("\n") + 1
                opener_column = opener_offset - opener_prefix.rfind("\n")
                expected = pairs[opener]
                add(
                    "Error", index,
                    f"Mismatched closing delimiter {char}; expected {expected} "
                    f"for opener at line {opener_line}, column {opener_column}.",
                )
            else:
                stack.pop()
            index += 1
            continue

        index += 1

    for opener, offset in reversed(stack):
        add("Error", offset, f"Unclosed opening delimiter {opener}.")

    # Mask literals, comments and quoted identifiers before applying style checks.
    masked = list(analysis_source)
    for kind, start, end in sql_highlight_spans(analysis_source):
        if kind in {"string", "comment", "identifier"}:
            for position in range(start, end):
                if masked[position] not in "\r\n":
                    masked[position] = " "
    masked_source = "".join(masked)

    for match in re.finditer(r"(?i)(?:<>|!=|=)\s*NULL\b", masked_source):
        add(
            "Warning", match.start(),
            "Comparisons with NULL do not evaluate as expected; use IS NULL or IS NOT NULL.",
        )

    for match in re.finditer(r"(?i)\bSELECT\s+\*", masked_source):
        add(
            "Info", match.start(),
            "SELECT * can return unnecessary columns; list the columns needed when practical.",
        )

    if len(source) > MAX_SQL_DIAGNOSTIC_CHARS:
        add(
            "Warning", MAX_SQL_DIAGNOSTIC_CHARS,
            "Static analysis was limited to the first 1,000,000 characters.",
        )

    diagnostics.sort(key=lambda item: (item["_offset"], item["severity"] != "Error"))
    return [
        {key: value for key, value in item.items() if key != "_offset"}
        for item in diagnostics[:MAX_SQL_DIAGNOSTICS]
    ]


MAX_SQL_COMPLETION_CANDIDATES = 80


def _quote_completion_identifier(value):
    """Quote a schema identifier only when it cannot be inserted as a bare name."""
    value = str(value)
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", value):
        return value
    tick = chr(96)
    return tick + value.replace(tick, tick + tick) + tick


def build_sql_completion_candidates(
    source, cursor_offset, schema, keywords=SQL_KEYWORDS,
    functions=SQL_FUNCTIONS, types=SQL_TYPES,
):
    """Build bounded context-aware MySQL completions from a cached schema snapshot."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")
    if type(cursor_offset) is not int:
        raise TypeError("Cursor offset must be an integer.")
    if cursor_offset < 0 or cursor_offset > len(source):
        raise ValueError("Cursor offset is outside the SQL source.")
    if not isinstance(schema, dict):
        schema = {}

    before = source[:cursor_offset]
    token_match = re.search(r"[A-Za-z0-9_$]*$", before)
    prefix = token_match.group(0) if token_match else ""
    token_start = cursor_offset - len(prefix)
    quoted_prefix = token_start > 0 and before[token_start - 1] == chr(96)
    if quoted_prefix:
        token_start -= 1

    context = before[:cursor_offset - len(prefix)]
    if quoted_prefix:
        context = context[:-1]
    context = context.rstrip()

    tables = [
        str(item) for item in schema.get("tables", [])
        if isinstance(item, str) and item
    ]
    raw_columns = schema.get("columns_by_table", {})
    columns_by_table = {}
    if isinstance(raw_columns, dict):
        for table, columns in raw_columns.items():
            if isinstance(table, str) and isinstance(columns, (list, tuple)):
                columns_by_table[table] = [
                    str(column) for column in columns
                    if isinstance(column, str) and column
                ]

    table_aliases = {}
    table_reference = re.compile(
        r"(?i)\b(?:FROM|JOIN)\s+(?:\x60([^\x60]+)\x60|([A-Za-z_$][A-Za-z0-9_$]*))"
        r"(?:\s+(?:AS\s+)?(?:\x60([^\x60]+)\x60|([A-Za-z_$][A-Za-z0-9_$]*)))?"
    )
    reserved_aliases = {
        "WHERE", "JOIN", "LEFT", "RIGHT", "INNER", "OUTER", "CROSS",
        "ON", "USING", "GROUP", "ORDER", "LIMIT", "HAVING", "UNION",
        "SET", "VALUES", "FOR", "LOCK", "OFFSET",
    }
    for match in table_reference.finditer(source):
        table_name = match.group(1) or match.group(2)
        alias = match.group(3) or match.group(4)
        if table_name:
            table_aliases[table_name.casefold()] = table_name
            if alias and alias.upper() not in reserved_aliases:
                table_aliases[alias.casefold()] = table_name

    qualifier_match = re.search(
        r"(?:\x60([^\x60]+)\x60|([A-Za-z_$][A-Za-z0-9_$]*))\s*\.\s*$",
        context,
    )
    table_context = re.search(
        r"(?i)\b(?:FROM|JOIN|UPDATE|INTO|TABLE|DESCRIBE|DESC)\s*$",
        context,
    )

    if table_context:
        sources = [(name, "Table") for name in tables]
    elif qualifier_match:
        qualifier = qualifier_match.group(1) or qualifier_match.group(2)
        table_name = table_aliases.get(qualifier.casefold(), qualifier)
        matched_table = next(
            (name for name in columns_by_table if name.casefold() == table_name.casefold()),
            table_name,
        )
        sources = [(name, "Column") for name in columns_by_table.get(matched_table, [])]
    else:
        sources = []
        sources.extend((str(item), "Keyword") for item in keywords)
        sources.extend((str(item), "Function") for item in functions)
        sources.extend((str(item), "Type") for item in types)
        sources.extend((name, "Table") for name in tables)
        seen_columns = set()
        for column_list in columns_by_table.values():
            for name in column_list:
                if name.casefold() not in seen_columns:
                    seen_columns.add(name.casefold())
                    sources.append((name, "Column"))

    candidates = []
    seen = set()
    lower_style = bool(prefix) and prefix.islower()
    for name, kind in sources:
        if not name or not name.casefold().startswith(prefix.casefold()):
            continue
        key = (name.casefold(), kind)
        if key in seen:
            continue
        seen.add(key)
        if kind in {"Keyword", "Function", "Type"}:
            insertion = name.lower() if lower_style else name.upper()
        else:
            insertion = _quote_completion_identifier(name)
        candidates.append({
            "label": f"{kind.lower():8} {name}",
            "name": name,
            "kind": kind,
            "insert": insertion,
            "start": token_start,
            "end": cursor_offset,
        })
        if len(candidates) >= MAX_SQL_COMPLETION_CANDIDATES:
            break

    candidates.sort(key=lambda item: (
        {"Table": 0, "Column": 1, "Keyword": 2, "Function": 3, "Type": 4}.get(item["kind"], 9),
        item["name"].casefold(),
        item["name"],
    ))
    return candidates[:MAX_SQL_COMPLETION_CANDIDATES]



MAX_SQL_BOOKMARKS = 25
MAX_SQL_BOOKMARK_NAME = 48
MAX_SQL_BOOKMARK_CHARS = 50_000
MAX_SQL_FILE_BYTES = 5 * 1024 * 1024



def toggle_sql_line_comments(source):
    """Toggle MySQL line comments across a block while preserving indentation and EOLs."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")
    lines = source.splitlines(keepends=True)
    bodies = []
    for line in lines:
        if line.endswith("\r\n"):
            bodies.append((line[:-2], "\r\n"))
        elif line.endswith(("\n", "\r")):
            bodies.append((line[:-1], line[-1:]))
        else:
            bodies.append((line, ""))

    nonblank = [body for body, _ending in bodies if body.strip()]
    if not nonblank:
        return source
    all_commented = all(
        re.match(r"^[ \t]*--[ \t]", body) is not None
        for body in nonblank
    )
    output = []
    for body, ending in bodies:
        if not body.strip():
            output.append(body + ending)
            continue
        indent_length = len(body) - len(body.lstrip(" \t"))
        indent, content = body[:indent_length], body[indent_length:]
        if all_commented:
            content = re.sub(r"^--[ \t]", "", content, count=1)
        elif re.match(r"^--[ \t]", content) is None:
            content = "-- " + content
        output.append(indent + content + ending)
    return "".join(output)


def adjust_sql_indentation(source, unindent=False, indent_unit="    "):
    """Indent or unindent each nonblank line in a selected SQL block."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")
    if not isinstance(indent_unit, str) or not indent_unit or not indent_unit.isspace():
        raise ValueError("Indent unit must contain whitespace.")
    lines = source.splitlines(keepends=True)
    output = []
    for line in lines:
        if line.endswith("\r\n"):
            body, ending = line[:-2], "\r\n"
        elif line.endswith(("\n", "\r")):
            body, ending = line[:-1], line[-1:]
        else:
            body, ending = line, ""
        if not body.strip():
            output.append(body + ending)
        elif not unindent:
            output.append(indent_unit + body + ending)
        elif body.startswith(indent_unit):
            output.append(body[len(indent_unit):] + ending)
        elif body.startswith("\t"):
            output.append(body[1:] + ending)
        elif body.startswith(" "):
            count = min(len(indent_unit), len(body) - len(body.lstrip(" ")))
            output.append(body[count:] + ending)
        else:
            output.append(body + ending)
    return "".join(output)


def sql_indent_for_newline(before_cursor, indent_width=4):
    """Compute conservative SQL indentation for the line inserted at the caret."""
    if not isinstance(before_cursor, str):
        raise TypeError("SQL source must be text.")
    if not isinstance(indent_width, int) or not 1 <= indent_width <= 16:
        raise ValueError("Indent width must be between 1 and 16.")
    line = before_cursor.rsplit("\n", 1)[-1].rstrip("\r")
    indent = line[:len(line) - len(line.lstrip(" \t"))]
    content = line[len(indent):].rstrip()
    unit = " " * indent_width
    if not content:
        return indent
    if content.startswith((")", "]", "}")):
        if indent.endswith(unit):
            return indent[:-indent_width]
        if indent.endswith("\t"):
            return indent[:-1]
        return indent

    last = len(content) - 1
    ignored = any(
        kind in {"string", "comment", "identifier"} and start <= last < end
        for kind, start, end in sql_highlight_spans(content)
    )
    if not ignored and content[-1] in "([{":
        return indent + unit
    clause_continuation = re.search(
        r"\b(?:SELECT|FROM|WHERE|HAVING|GROUP\s+BY|ORDER\s+BY|UNION|JOIN|"
        r"LEFT\s+JOIN|RIGHT\s+JOIN|INNER\s+JOIN|CROSS\s+JOIN|ON|AND|OR|SET|VALUES)\s*$",
        content,
        re.IGNORECASE,
    )
    if clause_continuation:
        return indent + unit
    return indent


def find_matching_delimiter(source, cursor_offset):
    """Find the matching (), [] or {} delimiter, ignoring strings and comments."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")
    if not isinstance(cursor_offset, int):
        raise TypeError("Cursor offset must be an integer.")
    if not source:
        return None
    ignored = bytearray(len(source))
    for kind, start, end in sql_highlight_spans(source):
        if kind in {"comment", "string", "identifier"}:
            ignored[start:end] = b"\x01" * (end - start)

    cursor_offset = max(0, min(cursor_offset, len(source)))
    candidate = None
    for position in (cursor_offset, cursor_offset - 1):
        if 0 <= position < len(source) and not ignored[position] and source[position] in "()[]{}":
            candidate = position
            break
    if candidate is None:
        return None

    pairs = {"(": ")", "[": "]", "{": "}"}
    reverse = {value: key for key, value in pairs.items()}
    char = source[candidate]
    if char in pairs:
        stack = [pairs[char]]
        for position in range(candidate + 1, len(source)):
            if ignored[position]:
                continue
            current = source[position]
            if current in pairs:
                stack.append(pairs[current])
            elif current in reverse:
                if not stack or current != stack[-1]:
                    return None
                stack.pop()
                if not stack:
                    return (candidate, position)
        return None

    stack = [reverse[char]]
    for position in range(candidate - 1, -1, -1):
        if ignored[position]:
            continue
        current = source[position]
        if current in reverse:
            stack.append(reverse[current])
        elif current in pairs:
            if not stack or current != stack[-1]:
                return None
            stack.pop()
            if not stack:
                return (position, candidate)
    return None


def extract_sql_selection(source, start_offset, end_offset):
    """Return an exact SQL selection after validating character offsets."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")
    if type(start_offset) is not int or type(end_offset) is not int:
        raise TypeError("Selection offsets must be integers.")
    if start_offset < 0 or end_offset < start_offset or end_offset > len(source):
        raise ValueError("SQL selection offsets are outside the source text.")
    return source[start_offset:end_offset]


def _sql_segment_has_code(segment):
    """Return whether a SQL segment contains anything beyond whitespace/comments."""
    index = 0
    length = len(segment)
    while index < length:
        char = segment[index]
        if char.isspace() or char == ";":
            index += 1
            continue
        if char == "#" or (
            segment.startswith("--", index)
            and (index + 2 >= length or segment[index + 2].isspace())
        ):
            newline = segment.find("\n", index)
            index = length if newline < 0 else newline + 1
            continue
        if segment.startswith("/*", index):
            close = segment.find("*/", index + 2)
            index = length if close < 0 else close + 2
            continue
        return True
    return False


def _trim_sql_span(source, span):
    """Trim only surrounding whitespace; retain leading/trailing SQL comments."""
    start, end = span
    while start < end and source[start].isspace():
        start += 1
    while end > start and source[end - 1].isspace():
        end -= 1
    return start, end


def sql_statement_span_at_offset(source, cursor_offset):
    """Return the offsets of the SQL statement containing the caret."""
    if not isinstance(source, str):
        raise TypeError("SQL source must be text.")
    if type(cursor_offset) is not int:
        raise TypeError("Cursor offset must be an integer.")
    length = len(source)
    if cursor_offset < 0 or cursor_offset > length:
        raise ValueError("Cursor offset is outside the SQL source.")

    spans = []
    segment_start = 0
    index = 0
    quote = None
    while index < length:
        char = source[index]
        if quote:
            if char == "\\" and quote != chr(96) and index + 1 < length:
                index += 2
                continue
            if char == quote:
                if index + 1 < length and source[index + 1] == quote:
                    index += 2
                    continue
                quote = None
            index += 1
            continue

        if char in ("'", '"', chr(96)):
            quote = char
            index += 1
            continue
        if source.startswith("/*", index):
            close = source.find("*/", index + 2)
            index = length if close < 0 else close + 2
            continue
        if char == "#" or (
            source.startswith("--", index)
            and (index + 2 >= length or source[index + 2].isspace())
        ):
            newline = source.find("\n", index)
            index = length if newline < 0 else newline + 1
            continue
        if char == ";":
            spans.append((segment_start, index + 1))
            segment_start = index + 1
        index += 1

    if segment_start < length:
        spans.append((segment_start, length))
    if not spans:
        return None

    containing_index = None
    for span_index, (start, end) in enumerate(spans):
        if start <= cursor_offset < end or cursor_offset == end == length:
            containing_index = span_index
            break
    if containing_index is None:
        return None

    candidate = spans[containing_index]
    if _sql_segment_has_code(source[candidate[0]:candidate[1]]):
        return _trim_sql_span(source, candidate)
    for span in spans[containing_index + 1:]:
        if _sql_segment_has_code(source[span[0]:span[1]]):
            return _trim_sql_span(source, span)
    for span in reversed(spans[:containing_index]):
        if _sql_segment_has_code(source[span[0]:span[1]]):
            return _trim_sql_span(source, span)
    return None


def unique_sql_tab_title(title, existing_titles):
    """Return a readable copy title that is unique without changing source tabs."""
    base = str(title or "Query").strip() or "Query"
    existing = {str(item).casefold() for item in existing_titles}
    candidate = f"{base} (copy)"
    if candidate.casefold() not in existing:
        return candidate
    suffix = 2
    while True:
        candidate = f"{base} (copy {suffix})"
        if candidate.casefold() not in existing:
            return candidate
        suffix += 1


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

    def __init__(
        self, parent, config, save_config, run_sql, completion_provider=None,
        cancel_sql=None, *, experience_mode="developer",
    ):
        self.parent = parent
        self.experience_mode = (
            experience_mode.strip().lower()
            if isinstance(experience_mode, str) and experience_mode.strip().lower() in {"beginner", "developer"}
            else "beginner"
        )
        self.config = config
        self.save_config = save_config
        self.run_sql = run_sql
        self.completion_provider = completion_provider or (lambda: {})
        self.cancel_sql = cancel_sql
        self._completion_popup = None
        self._completion_listbox = None
        self._completion_tab = None
        self._completion_candidates = []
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

        if self.experience_mode == "beginner":
            beginner_tip = ttk.Label(
                shell,
                text=(
                    "Beginner tip: start with SELECT to read data. Use Run SQL (Ctrl+Enter) "
                    "to execute, Validate SQL (Ctrl+Shift+V) to check common issues, and "
                    "Completion (Ctrl+Space) to discover table and column names. "
                    "High-impact changes may require Feature Governance approval."
                ),
                wraplength=1040, justify=tk.LEFT,
                foreground="#475569",
                padding=(10, 8),
                background="#EAF3F1",
            )
            beginner_tip.pack(fill=tk.X, pady=(0, 8))

        toolbar = ttk.Frame(shell)
        toolbar.pack(fill=tk.X, pady=(0, 8))
        for label, command, attribute in (
            ("New Tab", self.new_tab, None),
            ("Open SQL…", self.open_file, None),
            ("Save", self.save_current, "save_button"),
            ("Save All", self.save_all, "save_all_button"),
            ("Save As…", self.save_current_as, "save_as_button"),
            ("Duplicate", self.duplicate_current_tab, "duplicate_button"),
            ("Run SQL  (Ctrl+Enter)", self.run_current, "run_button"),
            ("Run Statement  (Alt+Enter)", self.run_statement_at_cursor, "run_statement_button"),
            ("Run Selection", self.run_selection, "run_selection_button"),
            ("Validate SQL", self.validate_current, "validate_button"),
            ("Complete  (Ctrl+Space)", self.show_completions, "completion_button"),
            ("Format", self.format_current, "format_button"),
            ("Comment  (Ctrl+/)", self.toggle_comment, "comment_button"),
            ("Find / Replace  (Ctrl+F)", self.toggle_find, "find_button"),
            ("Close Tab", self.close_current_tab, "close_button"),
        ):
            button = ttk.Button(toolbar, text=label, command=command)
            button.pack(side=tk.LEFT, padx=(0, 6))
            if attribute:
                setattr(self, attribute, button)

        self.find_bar = ttk.Frame(shell)
        self.find_var = tk.StringVar()
        self.replace_var = tk.StringVar()
        ttk.Label(self.find_bar, text="Find").pack(side=tk.LEFT, padx=(0, 6))
        self.find_entry = ttk.Entry(self.find_bar, textvariable=self.find_var, width=18)
        self.find_entry.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(self.find_bar, text="Replace").pack(side=tk.LEFT, padx=(0, 6))
        self.replace_entry = ttk.Entry(self.find_bar, textvariable=self.replace_var, width=16)
        self.replace_entry.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(self.find_bar, text="Previous", command=lambda: self.find_next(backwards=True)).pack(side=tk.LEFT, padx=2)
        ttk.Button(self.find_bar, text="Next", command=self.find_next).pack(side=tk.LEFT, padx=2)
        ttk.Button(self.find_bar, text="Replace", command=self.replace_current).pack(side=tk.LEFT, padx=2)
        ttk.Button(self.find_bar, text="Replace All", command=self.replace_all).pack(side=tk.LEFT, padx=2)
        ttk.Button(self.find_bar, text="Close", command=self.toggle_find).pack(side=tk.LEFT, padx=(8, 0))
        self.find_entry.bind("<Return>", lambda _event: (self.find_next(), "break")[1])
        self.find_entry.bind("<Shift-Return>", lambda _event: (self.find_next(backwards=True), "break")[1])
        self.replace_entry.bind("<Return>", lambda _event: (self.replace_current(), "break")[1])

        self.bookmark_bar = ttk.LabelFrame(shell, text="Saved SQL bookmarks", padding=(8, 6))
        bookmark_bar = self.bookmark_bar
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
        self.notebook.bind("<Button-3>", self._show_tab_context_menu)
        self.status = tk.StringVar(value="SQL tabs remain in memory until you explicitly save a .sql file.")
        self.execution_status = tk.StringVar(value="Execution: idle")
        self.editor_stats = tk.StringVar(value="Ln 1, Col 1 · 1 line · 0 chars")
        status_bar = ttk.Frame(shell)
        status_bar.pack(fill=tk.X, pady=(7, 0))
        ttk.Label(status_bar, textvariable=self.status, anchor="w").pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.cancel_button = ttk.Button(
            status_bar, text="Cancel Query", command=self.cancel_current_query, state=tk.DISABLED
        )
        self.cancel_button.pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Label(status_bar, textvariable=self.execution_status, anchor="e", foreground="#2563EB").pack(side=tk.RIGHT, padx=(10, 12))
        ttk.Label(status_bar, textvariable=self.editor_stats, anchor="e", foreground="#64748B").pack(side=tk.RIGHT)

        self.new_tab()
        self.window.protocol("WM_DELETE_WINDOW", self.close_window)
        self.window.bind("<Control-Return>", lambda _event: (self.run_current(), "break")[1])
        self.window.bind("<Control-KP_Enter>", lambda _event: (self.run_current(), "break")[1])
        self.window.bind("<Alt-Return>", lambda _event: (self.run_statement_at_cursor(), "break")[1])
        self.window.bind("<Alt-KP_Enter>", lambda _event: (self.run_statement_at_cursor(), "break")[1])
        self.window.bind("<Control-Shift-Return>", lambda _event: (self.run_selection(), "break")[1])
        self.window.bind("<Control-Shift-KP_Enter>", lambda _event: (self.run_selection(), "break")[1])
        self.window.bind("<Control-Shift-f>", lambda _event: (self.format_current(), "break")[1])
        self.window.bind("<Control-Shift-v>", lambda _event: (self.validate_current(), "break")[1])
        self.window.bind("<Control-space>", lambda _event: (self.show_completions(), "break")[1])
        self.window.bind("<Control-n>", lambda _event: (self.new_tab(), "break")[1])
        self.window.bind("<Control-o>", lambda _event: (self.open_file(), "break")[1])
        self.window.bind("<Control-s>", lambda _event: (self.save_current(), "break")[1])
        self.window.bind("<Control-Shift-s>", lambda _event: (self.save_all(), "break")[1])
        self.window.bind("<Control-Shift-d>", lambda _event: (self.duplicate_current_tab(), "break")[1])
        self.window.bind("<Control-f>", lambda _event: (self.toggle_find(), "break")[1])
        self.window.bind("<F3>", lambda _event: (self.find_next(), "break")[1])
        self.window.bind("<Shift-F3>", lambda _event: (self.find_next(backwards=True), "break")[1])
        self.window.bind("<Control-slash>", lambda _event: (self.toggle_comment(), "break")[1])

    def _current_tab(self):
        selected = self.notebook.select()
        return next((tab for tab in self.tabs if str(tab["frame"]) == selected), None)

    def _show_tab_context_menu(self, event):
        """Show tab lifecycle actions only when the pointer is over a notebook tab."""
        try:
            index = self.notebook.index(f"@{event.x},{event.y}")
            tab = self.tabs[index]
        except (tk.TclError, IndexError):
            return "break"

        self.notebook.select(tab["frame"])
        self._refresh_controls()
        menu = tk.Menu(self.window, tearoff=0)
        menu.add_command(label="Duplicate Tab", command=lambda item=tab: self.duplicate_tab(item))
        menu.add_command(label="Save Tab", command=lambda item=tab: self._save_tab(item))
        menu.add_command(label="Save All Tabs", command=self.save_all)
        menu.add_separator()
        menu.add_command(label="Close Tab", command=lambda item=tab: self.close_tab(item))
        menu.add_command(
            label="Close Other Tabs",
            command=lambda item=tab: self.close_other_tabs(item),
            state=tk.NORMAL if len(self.tabs) > 1 else tk.DISABLED,
        )
        menu.add_command(
            label="Close Tabs to the Right",
            command=lambda item=tab: self.close_tabs_to_right(item),
            state=tk.NORMAL if index < len(self.tabs) - 1 else tk.DISABLED,
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass
        return "break"

    def _sync_tab_caption(self, tab):
        if tab not in self.tabs:
            return
        caption = tab["title"] + (" •" if tab["dirty"] else "")
        try:
            self.notebook.tab(tab["frame"], text=caption)
        except tk.TclError:
            pass
        save_all_button = getattr(self, "save_all_button", None)
        if save_all_button is not None:
            has_changes = any(item["dirty"] for item in self.tabs)
            save_all_button.configure(state=tk.NORMAL if has_changes else tk.DISABLED)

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
        self._schedule_highlight(tab)
        self._update_editor_stats(tab)

    def _on_editor_modified(self, tab):
        editor = tab["editor"]
        if editor.edit_modified():
            editor.edit_modified(False)
            tab["dirty"] = True
            self._sync_tab_caption(tab)
            self.status.set("Unsaved SQL changes are held in memory only.")
            self._schedule_highlight(tab)
            self._update_editor_stats(tab)

    def _schedule_highlight(self, tab):
        pending = tab.get("highlight_after_id")
        if pending:
            try:
                self.window.after_cancel(pending)
            except tk.TclError:
                pass
        try:
            tab["highlight_after_id"] = self.window.after(
                90, lambda item=tab: self._apply_syntax_highlighting(item)
            )
        except tk.TclError:
            tab["highlight_after_id"] = None

    def _apply_syntax_highlighting(self, tab):
        editor = tab.get("editor")
        if editor is None:
            return
        try:
            if not editor.winfo_exists():
                return
            tab["highlight_after_id"] = None
            for tag in ("sql_keyword", "sql_type", "sql_function", "sql_string",
                        "sql_number", "sql_comment", "sql_constant"):
                editor.tag_remove(tag, "1.0", "end")
            source = editor.get("1.0", "end-1c")
            tag_names = {
                "keyword": "sql_keyword",
                "type": "sql_type",
                "function": "sql_function",
                "string": "sql_string",
                "number": "sql_number",
                "comment": "sql_comment",
                "constant": "sql_constant",
            }
            for kind, start, end in sql_highlight_spans(source):
                tag = tag_names.get(kind)
                if tag:
                    editor.tag_add(tag, f"1.0+{start}c", f"1.0+{end}c")
            editor.tag_raise("sel")
            self._update_current_line(tab)
        except tk.TclError:
            return

    def _update_current_line(self, tab):
        editor = tab.get("editor")
        if editor is None:
            return
        try:
            editor.tag_remove("sql_current_line", "1.0", "end")
            line = editor.index("insert").split(".")[0]
            editor.tag_add("sql_current_line", f"{line}.0", f"{line}.0 lineend")
            editor.tag_lower("sql_current_line")
            editor.tag_raise("sel")
            self._update_delimiter_match(tab)
        except tk.TclError:
            pass

    def _update_delimiter_match(self, tab):
        editor = tab.get("editor")
        if editor is None:
            return
        try:
            editor.tag_remove("sql_matching_delimiter", "1.0", "end")
            source = editor.get("1.0", "end-1c")
            offset = len(editor.get("1.0", "insert"))
            match = find_matching_delimiter(source, offset)
            if match:
                for position in match:
                    editor.tag_add(
                        "sql_matching_delimiter",
                        f"1.0+{position}c",
                        f"1.0+{position + 1}c",
                    )
                editor.tag_raise("sql_matching_delimiter")
                editor.tag_raise("sel")
        except tk.TclError:
            pass

    def _update_editor_stats(self, tab):
        editor = tab.get("editor")
        if editor is None:
            return
        try:
            if tab is not self._current_tab():
                return
            line, column = editor.index("insert").split(".")
            source = editor.get("1.0", "end-1c")
            line_count = int(editor.index("end-1c").split(".")[0])
            self.editor_stats.set(
                f"Ln {int(line)}, Col {int(column) + 1} · "
                f"{line_count} line(s) · {len(source):,} chars"
            )
            self._update_current_line(tab)
            self._redraw_gutter(tab)
        except (tk.TclError, ValueError):
            pass

    def _on_editor_yview(self, tab, first, last):
        try:
            tab["yscrollbar"].set(first, last)
            self._redraw_gutter(tab)
        except (KeyError, tk.TclError):
            pass

    def _redraw_gutter(self, tab):
        editor = tab.get("editor")
        gutter = tab.get("gutter")
        if editor is None or gutter is None:
            return
        try:
            gutter.delete("all")
            first_line = int(editor.index("@0,0").split(".")[0])
            last_line = int(editor.index(f"@0,{max(0, editor.winfo_height() - 1)}").split(".")[0]) + 1
            current_line = int(editor.index("insert").split(".")[0])
            for line in range(first_line, last_line + 1):
                info = editor.dlineinfo(f"{line}.0")
                if info:
                    y, height = info[1], info[3]
                    gutter.create_text(
                        38, y + height / 2, anchor="e", text=str(line),
                        fill="#2563EB" if line == current_line else "#8492A6",
                        font=("Segoe UI", 9, "bold" if line == current_line else "normal"),
                    )
        except (tk.TclError, ValueError):
            pass

    def _selected_line_bounds(self, editor):
        selection = editor.tag_ranges("sel")
        if len(selection) >= 2:
            first = editor.index(selection[0])
            last = editor.index(selection[1])
            first_line = int(first.split(".")[0])
            last_line, last_column = (int(part) for part in last.split("."))
            if last_line > first_line and last_column == 0:
                last_line -= 1
            return first_line, max(first_line, last_line), True
        line = int(editor.index("insert").split(".")[0])
        return line, line, False

    def _transform_selected_lines(self, transform):
        tab = self._current_tab()
        if not tab:
            return False
        editor = tab["editor"]
        first_line, last_line, _had_selection = self._selected_line_bounds(editor)
        start = f"{first_line}.0"
        end = f"{last_line}.end"
        original = editor.get(start, end)
        updated = transform(original)
        if updated == original:
            return False
        editor.delete(start, end)
        editor.insert(start, updated)
        new_end = editor.index(f"{start}+{len(updated)}c")
        editor.tag_remove("sel", "1.0", "end")
        editor.tag_add("sel", start, new_end)
        editor.mark_set("insert", new_end)
        editor.see("insert")
        editor.edit_modified(True)
        self._update_editor_stats(tab)
        return True

    def toggle_comment(self):
        changed = self._transform_selected_lines(toggle_sql_line_comments)
        self.status.set(
            "SQL line comments toggled. Review the script before running."
            if changed else "No nonblank SQL lines to comment or uncomment."
        )
        return changed

    def indent_selection(self, unindent=False):
        tab = self._current_tab()
        if not tab:
            return False
        editor = tab["editor"]
        selection = editor.tag_ranges("sel")
        if len(selection) < 2:
            if not unindent:
                editor.insert("insert", "    ")
                editor.edit_modified(True)
                self._update_editor_stats(tab)
                return True
            line = int(editor.index("insert").split(".")[0])
            start, end = f"{line}.0", f"{line}.end"
            original = editor.get(start, end)
            updated = adjust_sql_indentation(original, unindent=True)
            if updated == original:
                return False
            column = int(editor.index("insert").split(".")[1])
            removed = len(original) - len(updated)
            editor.delete(start, end)
            editor.insert(start, updated)
            editor.mark_set("insert", f"{line}.{max(0, column - removed)}")
            editor.edit_modified(True)
            self._update_editor_stats(tab)
            return True
        return self._transform_selected_lines(
            lambda value: adjust_sql_indentation(value, unindent=unindent)
        )

    def _indent_from_key(self, _tab):
        if self._completion_listbox is not None:
            self.accept_completion()
            return "break"
        self.indent_selection()
        return "break"

    def _unindent_from_key(self, _tab):
        self.indent_selection(unindent=True)
        return "break"

    def _smart_newline(self, tab):
        editor = tab["editor"]
        selection = editor.tag_ranges("sel")
        if len(selection) >= 2:
            editor.delete(selection[0], selection[1])
        before_cursor = editor.get("insert linestart", "insert")
        indent = sql_indent_for_newline(before_cursor)
        editor.insert("insert", chr(10) + indent)
        editor.edit_modified(True)
        editor.see("insert")
        self._update_editor_stats(tab)
        return "break"

    def toggle_find(self):
        if self.find_bar.winfo_manager():
            self.find_bar.pack_forget()
            tab = self._current_tab()
            if tab:
                tab["editor"].focus_set()
            return
        self.find_bar.pack(fill=tk.X, pady=(0, 8), before=self.bookmark_bar)
        tab = self._current_tab()
        if tab:
            selected = tab["editor"].tag_ranges("sel")
            if len(selected) >= 2:
                self.find_var.set(tab["editor"].get(selected[0], selected[1]))
        self.find_entry.focus_set()
        self.find_entry.selection_range(0, tk.END)

    def find_next(self, backwards=False):
        tab = self._current_tab()
        needle = self.find_var.get()
        if tab is None or not needle:
            self.status.set("Enter text to find in the current SQL tab.")
            return False
        editor = tab["editor"]
        selection = editor.tag_ranges("sel")
        start = editor.index("insert")
        if len(selection) >= 2:
            start = editor.index(selection[0] if backwards else selection[1])
        try:
            if backwards:
                match = editor.search(needle, start, stopindex="1.0", backwards=True, nocase=True)
                if not match:
                    match = editor.search(needle, "end-1c", stopindex=start, backwards=True, nocase=True)
            else:
                match = editor.search(needle, start, stopindex="end-1c", nocase=True)
                if not match:
                    match = editor.search(needle, "1.0", stopindex=start, nocase=True)
            editor.tag_remove("sql_search_match", "1.0", "end")
            if not match:
                self.status.set(f"No match for {needle!r} in the current SQL tab.")
                return False
            finish = editor.index(f"{match}+{len(needle)}c")
            editor.tag_add("sql_search_match", match, finish)
            editor.tag_remove("sel", "1.0", "end")
            editor.tag_add("sel", match, finish)
            editor.mark_set("insert", finish if not backwards else match)
            editor.see(match)
            editor.focus_set()
            self.status.set(f"Found match at line {editor.index(match).split('.')[0]}.")
            self._update_editor_stats(tab)
            return True
        except tk.TclError:
            self.status.set("Search could not be completed for this editor.")
            return False

    def replace_current(self):
        tab = self._current_tab()
        needle = self.find_var.get()
        if tab is None or not needle:
            self.status.set("Enter text to find before replacing.")
            return False
        editor = tab["editor"]
        selection = editor.tag_ranges("sel")
        if len(selection) < 2 or editor.get(selection[0], selection[1]).casefold() != needle.casefold():
            if not self.find_next():
                return False
            selection = editor.tag_ranges("sel")
        if len(selection) < 2:
            return False
        start = editor.index(selection[0])
        editor.delete(selection[0], selection[1])
        replacement = self.replace_var.get()
        editor.insert(start, replacement)
        editor.mark_set("insert", f"{start}+{len(replacement)}c")
        editor.edit_modified(True)
        self.status.set("One occurrence replaced.")
        return self.find_next()

    def replace_all(self):
        tab = self._current_tab()
        needle = self.find_var.get()
        if tab is None or not needle:
            self.status.set("Enter text to find before using Replace All.")
            return 0
        editor = tab["editor"]
        matches = []
        cursor = "1.0"
        try:
            while True:
                match = editor.search(needle, cursor, stopindex="end-1c", nocase=True)
                if not match:
                    break
                finish = editor.index(f"{match}+{len(needle)}c")
                matches.append((match, finish))
                cursor = finish
            if not matches:
                self.status.set(f"No match for {needle!r} in the current SQL tab.")
                return 0
            replacement = self.replace_var.get()
            for start, finish in reversed(matches):
                editor.delete(start, finish)
                editor.insert(start, replacement)
            editor.tag_remove("sql_search_match", "1.0", "end")
            editor.edit_modified(True)
            self.status.set(f"Replaced {len(matches):,} occurrence(s).")
            return len(matches)
        except tk.TclError:
            self.status.set("Replace All could not be completed for this editor.")
            return 0

    def new_tab(self, content="", title=None, path=None):
        self._tab_sequence += 1
        frame = ttk.Frame(self.notebook)
        editor_frame = ttk.Frame(frame)
        editor_frame.pack(fill=tk.BOTH, expand=True)
        gutter = tk.Canvas(
            editor_frame, width=46, background="#F1F5FA",
            highlightthickness=0, borderwidth=0,
        )
        gutter.pack(side=tk.LEFT, fill=tk.Y)
        editor = tk.Text(
            editor_frame, wrap=tk.NONE, undo=True,
            font=("Consolas", 11), padx=12, pady=10,
            background="#FFFFFF", foreground="#172033", insertbackground="#2563EB",
            selectbackground="#C9DDFB", relief=tk.FLAT,
            highlightthickness=1, highlightbackground="#DCE5F0",
            highlightcolor="#93B4E8", tabs=("4c",),
        )
        ys = ttk.Scrollbar(editor_frame, orient=tk.VERTICAL, command=editor.yview)
        xs = ttk.Scrollbar(editor_frame, orient=tk.HORIZONTAL, command=editor.xview)
        xs.pack(side=tk.BOTTOM, fill=tk.X)
        ys.pack(side=tk.RIGHT, fill=tk.Y)
        editor.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        editor.tag_configure("sql_current_line", background="#F5F8FD")
        editor.tag_configure("sql_keyword", foreground="#2457C5", font=("Consolas", 11, "bold"))
        editor.tag_configure("sql_type", foreground="#7C3AED")
        editor.tag_configure("sql_function", foreground="#0F766E", font=("Consolas", 11, "bold"))
        editor.tag_configure("sql_string", foreground="#16803C")
        editor.tag_configure("sql_number", foreground="#B45309")
        editor.tag_configure("sql_comment", foreground="#8995A7", font=("Consolas", 11, "italic"))
        editor.tag_configure("sql_constant", foreground="#C2410C", font=("Consolas", 11, "bold"))
        editor.tag_configure("sql_search_match", background="#FDE68A", foreground="#422006")
        editor.tag_configure("sql_matching_delimiter", background="#BBF7D0", foreground="#14532D", underline=True)
        editor.tag_lower("sql_current_line")

        tab = {
            "frame": frame,
            "editor": editor,
            "gutter": gutter,
            "yscrollbar": ys,
            "highlight_after_id": None,
            "title": title or f"Query {self._tab_sequence}",
            "path": Path(path) if path else None,
            "dirty": False,
            "execution_request_id": None,
            "execution_state": "Idle",
            "execution_detail": "",
        }
        editor.configure(yscrollcommand=lambda first, last, item=tab: self._on_editor_yview(item, first, last))
        gutter.bind("<Button-1>", lambda event, widget=editor: (widget.mark_set("insert", widget.index(f"@0,{event.y}")), widget.focus_set()))
        editor.bind("<KeyRelease>", lambda _event, item=tab: self._update_editor_stats(item), add="+")
        editor.bind("<Return>", lambda _event, item=tab: self._smart_newline(item))
        editor.bind("<Control-space>", lambda _event: (self.show_completions(), "break")[1])
        editor.bind("<Tab>", lambda _event, item=tab: self._indent_from_key(item))
        editor.bind("<Shift-Tab>", lambda _event, item=tab: self._unindent_from_key(item))
        editor.bind("<Control-slash>", lambda _event: (self.toggle_comment(), "break")[1])
        editor.bind("<ButtonRelease-1>", lambda _event, item=tab: self._update_editor_stats(item), add="+")
        editor.bind("<Configure>", lambda _event, item=tab: self._redraw_gutter(item), add="+")
        editor.bind("<MouseWheel>", lambda _event, item=tab: self._redraw_gutter(item), add="+")
        self.tabs.append(tab)
        self.notebook.add(frame, text=tab["title"])
        self.notebook.select(frame)
        editor.bind("<<Modified>>", lambda _event, item=tab: self._on_editor_modified(item))
        editor.bind("<Control-Return>", lambda _event: (self.run_current(), "break")[1])
        editor.bind("<Control-KP_Enter>", lambda _event: (self.run_current(), "break")[1])
        editor.bind("<Alt-Return>", lambda _event: (self.run_statement_at_cursor(), "break")[1])
        editor.bind("<Alt-KP_Enter>", lambda _event: (self.run_statement_at_cursor(), "break")[1])
        editor.bind("<Control-Shift-Return>", lambda _event: (self.run_selection(), "break")[1])
        editor.bind("<Control-Shift-KP_Enter>", lambda _event: (self.run_selection(), "break")[1])
        if content:
            self._set_tab_content(tab, content, path=path, title=title)
        else:
            editor.edit_modified(False)
        self._schedule_highlight(tab)
        self._update_editor_stats(tab)
        editor.focus_set()
        self._refresh_controls()
        return tab

    def _refresh_controls(self):
        tab = self._current_tab()
        enabled = tab is not None
        for widget_name in (
            "save", "save_as", "run", "run_statement", "run_selection", "validate", "completion", "format", "find", "close", "duplicate"
        ):
            widget = getattr(self, widget_name + "_button", None)
            if widget is not None:
                widget.configure(state=tk.NORMAL if enabled else tk.DISABLED)
        save_all_button = getattr(self, "save_all_button", None)
        if save_all_button is not None:
            has_changes = any(item["dirty"] for item in self.tabs)
            save_all_button.configure(state=tk.NORMAL if has_changes else tk.DISABLED)
        if tab is not None:
            self._update_editor_stats(tab)
            self._display_execution_status(tab)
        else:
            self.execution_status.set("Execution: idle")

    def _display_execution_status(self, tab):
        state = tab.get("execution_state", "Idle")
        detail = tab.get("execution_detail", "")
        label = f"Execution: {state}"
        if detail:
            label += f" · {detail}"
        self.execution_status.set(label)
        cancel_button = getattr(self, "cancel_button", None)
        if cancel_button is not None:
            can_cancel = (
                state == "Running"
                and bool(tab.get("execution_request_id"))
                and self.cancel_sql is not None
            )
            cancel_button.configure(state=tk.NORMAL if can_cancel else tk.DISABLED)

    def update_execution_status(self, request_id, state, outcome=None):
        """Apply a worker completion event only to the tab that submitted it."""
        for tab in self.tabs:
            if tab.get("execution_request_id") != request_id:
                continue
            tab["execution_state"] = str(state)
            if isinstance(outcome, dict):
                completed = max(0, int(outcome.get("completed", 0) or 0))
                total = max(0, int(outcome.get("total", 0) or 0))
                try:
                    elapsed = max(0.0, float(outcome.get("elapsed", 0.0) or 0.0))
                except (TypeError, ValueError):
                    elapsed = 0.0
                tab["execution_detail"] = f"{completed}/{total} statement(s) · {elapsed:.2f}s"
            elif state == "Queued":
                tab["execution_detail"] = "waiting for database worker"
            else:
                tab["execution_detail"] = ""
            if state in {"Completed", "Failed", "Cancelled"}:
                tab["execution_request_id"] = None
            if tab is self._current_tab():
                self._display_execution_status(tab)
            return True
        return False

    def update_cancel_status(self, request_id, success, message):
        """Reflect the result of a request-scoped cancellation attempt."""
        for tab in self.tabs:
            if tab.get("execution_request_id") != request_id:
                continue
            if success:
                tab["execution_state"] = "Cancelling"
                tab["execution_detail"] = "MySQL interruption sent · awaiting worker"
            elif tab.get("execution_state") == "Cancelling":
                tab["execution_state"] = "Running"
                tab["execution_detail"] = "cancellation not confirmed"
            self.status.set(str(message or "Cancellation status updated."))
            if tab is self._current_tab():
                self._display_execution_status(tab)
            return True
        return False

    def cancel_current_query(self):
        """Ask MySQL to stop only the active statement owned by the selected tab."""
        tab = self._current_tab()
        request_id = tab.get("execution_request_id") if tab else None
        if (
            tab is None
            or tab.get("execution_state") != "Running"
            or not request_id
            or self.cancel_sql is None
        ):
            self.status.set("There is no cancellable SQL Workspace statement running in this tab.")
            return False
        if not messagebox.askyesno(
            "Cancel running SQL query?",
            "Cancel this SQL Workspace batch? MySQL will be asked to stop the active statement, "
            "and any remaining statements will be skipped.\n\n"
            "Statements already completed are not undone. If autocommit is off, "
            "review the transaction and roll it back if appropriate. If the server cannot "
            "interrupt the active statement, it may finish normally before the batch stops.",
            icon="warning", parent=self.window,
        ):
            return False
        tab["execution_state"] = "Cancelling"
        tab["execution_detail"] = "requesting MySQL interruption"
        self._display_execution_status(tab)
        try:
            accepted = self.cancel_sql(request_id)
        except Exception as exc:
            accepted = False
            self.status.set(f"Could not request query cancellation: {exc}")
        if accepted is False:
            tab["execution_state"] = "Running"
            tab["execution_detail"] = "cancellation request was not accepted"
            self._display_execution_status(tab)
            return False
        self.status.set("Cancellation accepted. Waiting for the active statement; remaining batch statements will be skipped.")
        return True

    def _track_execution_submission(self, tab, submission):
        if isinstance(submission, str) and submission:
            tab["execution_request_id"] = submission
            tab["execution_state"] = "Queued"
            tab["execution_detail"] = "waiting for database worker"
            if tab is self._current_tab():
                self._display_execution_status(tab)

    def duplicate_current_tab(self):
        return self.duplicate_tab(self._current_tab())

    def duplicate_tab(self, tab=None):
        """Create an independent unsaved copy without inheriting the original file path."""
        tab = tab or self._current_tab()
        if not tab or tab not in self.tabs:
            return None
        source = tab["editor"]
        content = source.get("1.0", "end-1c")
        title = unique_sql_tab_title(tab["title"], (item["title"] for item in self.tabs))
        duplicated = self.new_tab(content=content, title=title, path=None)
        duplicated["dirty"] = True
        self._sync_tab_caption(duplicated)
        try:
            duplicated["editor"].mark_set("insert", source.index("insert"))
        except tk.TclError:
            pass
        self.status.set(f"Duplicated {tab['title']} into an independent unsaved tab.")
        self._refresh_controls()
        return duplicated

    def save_all(self):
        """Save every modified tab, stopping safely if a save is cancelled or fails."""
        changed = [tab for tab in self.tabs if tab["dirty"]]
        if not changed:
            self.status.set("All SQL tabs are already saved.")
            self._refresh_controls()
            return True
        saved = 0
        for tab in changed:
            if not self._save_tab(tab):
                self.status.set(f"Save All stopped after saving {saved} of {len(changed)} modified tab(s).")
                self._refresh_controls()
                return False
            saved += 1
        self.status.set(f"Saved {saved} modified SQL tab(s).")
        self._refresh_controls()
        return True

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
        self._schedule_highlight(tab)
        self._update_editor_stats(tab)

    def validate_current(self):
        """Show static SQL diagnostics and let the user jump to each source location."""
        tab = self._current_tab()
        if not tab:
            return []

        source = tab["editor"].get("1.0", "end-1c")
        try:
            diagnostics = analyze_sql_diagnostics(source)
        except (TypeError, ValueError) as exc:
            messagebox.showwarning("SQL Diagnostics", str(exc), parent=self.window)
            return []

        counts = {
            severity: sum(item["severity"] == severity for item in diagnostics)
            for severity in ("Error", "Warning", "Info")
        }
        summary = (
            f"{counts['Error']} error(s) · {counts['Warning']} warning(s) · "
            f"{counts['Info']} suggestion(s)"
        )
        self.status.set("Static SQL analysis: " + summary)

        if not diagnostics:
            messagebox.showinfo(
                "SQL Diagnostics",
                "No structural issues or selected style warnings were detected.\n\n"
                "This is a lightweight static check, not a full MySQL syntax validator.",
                parent=self.window,
            )
            return []

        dialog = tk.Toplevel(self.window, bg="#F5F8FC")
        dialog.title(f"SQL Diagnostics — {tab['title']}")
        dialog.geometry("800x360")
        dialog.minsize(620, 260)
        dialog.transient(self.window)
        outer = ttk.Frame(dialog, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        ttk.Label(
            outer,
            text=summary + "  ·  Double-click a finding to jump to its location.",
            foreground="#475569",
        ).pack(anchor="w", pady=(0, 8))

        table_frame = ttk.Frame(outer)
        table_frame.pack(fill=tk.BOTH, expand=True)
        columns = ("severity", "line", "column", "message")
        tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        tree.heading("severity", text="Severity")
        tree.heading("line", text="Line")
        tree.heading("column", text="Column")
        tree.heading("message", text="Finding")
        tree.column("severity", width=90, stretch=False, anchor="center")
        tree.column("line", width=60, stretch=False, anchor="e")
        tree.column("column", width=70, stretch=False, anchor="e")
        tree.column("message", width=540, stretch=True)
        tree.tag_configure("Error", foreground="#B91C1C")
        tree.tag_configure("Warning", foreground="#9A6700")
        tree.tag_configure("Info", foreground="#2563EB")
        scrollbar = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        for index, item in enumerate(diagnostics):
            tree.insert(
                "", tk.END, iid=str(index),
                values=(item["severity"], item["line"], item["column"], item["message"]),
                tags=(item["severity"],),
            )

        def jump_to_finding(_event=None):
            selected = tree.selection()
            if not selected:
                return "break"
            try:
                item = diagnostics[int(selected[0])]
                editor = tab["editor"]
                editor.mark_set("insert", f"{item['line']}.{item['column'] - 1}")
                editor.see("insert")
                self.notebook.select(tab["frame"])
                editor.focus_set()
                self._update_current_line(tab)
                self._update_delimiter_match(tab)
                self._update_editor_stats(tab)
            except (ValueError, IndexError, tk.TclError):
                self.status.set("The selected diagnostic location is no longer available.")
            dialog.destroy()
            return "break"

        tree.bind("<Double-1>", jump_to_finding)
        footer = ttk.Frame(outer)
        footer.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(
            footer,
            text="Static checks are advisory; the MySQL server remains the final syntax authority.",
            foreground="#64748B",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(footer, text="Close", command=dialog.destroy).pack(side=tk.RIGHT)
        tree.selection_set("0")
        tree.focus("0")
        return diagnostics

    def _close_completion_popup(self, restore_focus=False):
        popup = self._completion_popup
        self._completion_popup = None
        self._completion_listbox = None
        self._completion_tab = None
        self._completion_candidates = []
        if popup is not None:
            try:
                if popup.winfo_exists():
                    popup.destroy()
            except tk.TclError:
                pass
        if restore_focus:
            tab = self._current_tab()
            if tab is not None:
                try:
                    tab["editor"].focus_set()
                except tk.TclError:
                    pass

    def show_completions(self):
        """Show database-aware SQL suggestions at the active editor caret."""
        tab = self._current_tab()
        if tab is None:
            return []
        self._close_completion_popup()
        editor = tab["editor"]
        source = editor.get("1.0", "end-1c")
        try:
            cursor = editor.count("1.0", "insert", "chars")
            if not cursor:
                raise tk.TclError("Cannot determine caret position.")
            schema = self.completion_provider() or {}
            candidates = build_sql_completion_candidates(source, int(cursor[0]), schema)
            bbox = editor.bbox("insert")
            if not candidates:
                self.status.set("No SQL completions match the current context.")
                return []
            if not bbox:
                editor.see("insert")
                bbox = editor.bbox("insert")
            if not bbox:
                self.status.set("Move the caret into the visible editor area to show completions.")
                return candidates

            popup = tk.Toplevel(self.window)
            popup.wm_overrideredirect(True)
            popup.configure(background="#CBD5E1")
            listbox = tk.Listbox(
                popup, height=min(10, len(candidates)), width=48,
                background="#FFFFFF", foreground="#172033",
                selectbackground="#DCEBFF", selectforeground="#1D4ED8",
                activestyle="none", relief=tk.FLAT, borderwidth=0,
                highlightthickness=1, highlightbackground="#CBD5E1",
                font=("Consolas", 10),
            )
            listbox.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
            for candidate in candidates:
                listbox.insert(tk.END, candidate["label"])
            listbox.selection_set(0)
            listbox.activate(0)

            popup.update_idletasks()
            x = editor.winfo_rootx() + bbox[0]
            y = editor.winfo_rooty() + bbox[1] + bbox[3] + 2
            height = popup.winfo_reqheight()
            width = popup.winfo_reqwidth()
            if y + height > popup.winfo_screenheight():
                y = max(0, editor.winfo_rooty() + bbox[1] - height - 2)
            x = min(max(0, x), max(0, popup.winfo_screenwidth() - width))
            popup.geometry(f"+{x}+{y}")

            self._completion_popup = popup
            self._completion_listbox = listbox
            self._completion_tab = tab
            self._completion_candidates = candidates
            listbox.bind("<Return>", lambda _event: (self.accept_completion(), "break")[1])
            listbox.bind("<Tab>", lambda _event: (self.accept_completion(), "break")[1])
            listbox.bind("<Double-Button-1>", lambda _event: (self.accept_completion(), "break")[1])
            listbox.bind("<Escape>", lambda _event: (self._close_completion_popup(True), "break")[1])
            listbox.focus_set()
            self.status.set(
                f"{len(candidates)} completion(s) · Enter or Tab to insert · Esc to dismiss."
            )
            return candidates
        except (tk.TclError, TypeError, ValueError, KeyError) as exc:
            self.status.set(f"SQL completion unavailable: {exc}")
            self._close_completion_popup(True)
            return []

    def accept_completion(self):
        listbox = self._completion_listbox
        tab = self._completion_tab
        if listbox is None or tab is None or tab not in self.tabs:
            self._close_completion_popup(True)
            return False
        selection = listbox.curselection()
        if not selection:
            self._close_completion_popup(True)
            return False
        try:
            candidate = self._completion_candidates[int(selection[0])]
            editor = tab["editor"]
            start = candidate["start"]
            end = candidate["end"]
            editor.delete(f"1.0 + {start} chars", f"1.0 + {end} chars")
            editor.insert(f"1.0 + {start} chars", candidate["insert"])
            self._close_completion_popup()
            editor.focus_set()
            editor.mark_set("insert", f"1.0 + {start + len(candidate['insert'])} chars")
            self._schedule_highlight(tab)
            self._update_current_line(tab)
            self._update_delimiter_match(tab)
            self._update_editor_stats(tab)
            self.status.set(f"Inserted {candidate['kind'].lower()} {candidate['name']}.")
            return True
        except (tk.TclError, IndexError, KeyError, TypeError, ValueError):
            self._close_completion_popup(True)
            self.status.set("The selected SQL completion could not be inserted.")
            return False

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
            self._track_execution_submission(tab, submitted)
            self.status.set(f"Submitted SQL from {tab['title']} to the guarded database worker.")
        else:
            self.status.set("SQL was not submitted. Check the MySQL IDLE shell for the connection or policy message.")

    def run_statement_at_cursor(self):
        """Submit only the SQL statement containing the editor caret."""
        tab = self._current_tab()
        if not tab:
            return False
        editor = tab["editor"]
        source = editor.get("1.0", "end-1c")
        try:
            cursor_count = editor.count("1.0", "insert", "chars")
            if not cursor_count:
                raise tk.TclError("Cannot determine the caret position.")
            span = sql_statement_span_at_offset(source, int(cursor_count[0]))
        except (tk.TclError, TypeError, ValueError, IndexError):
            span = None
        if span is None:
            self.status.set("Place the caret inside a SQL statement. Nothing was submitted.")
            return False

        statement = extract_sql_selection(source, span[0], span[1])
        if not statement.strip():
            self.status.set("No SQL statement found at the caret.")
            return False
        submitted = self.run_sql(statement, f"{tab['title']} (statement)")
        if submitted:
            self._track_execution_submission(tab, submitted)
            self.status.set(
                f"Submitted the statement at the caret in {tab['title']} to the guarded database worker."
            )
        else:
            self.status.set(
                "Statement was not submitted. Check the MySQL IDLE shell for the connection or policy message."
            )
        return bool(submitted)

    def run_selection(self):
        """Submit only the highlighted SQL through the app's guarded execution path."""
        tab = self._current_tab()
        if not tab:
            return False

        editor = tab["editor"]
        source = editor.get("1.0", "end-1c")
        try:
            start_count = editor.count("1.0", "sel.first", "chars")
            end_count = editor.count("1.0", "sel.last", "chars")
            if not start_count or not end_count:
                raise tk.TclError("No selection")
            selected_sql = extract_sql_selection(
                source, int(start_count[0]), int(end_count[0])
            )
        except (tk.TclError, TypeError, ValueError, IndexError):
            self.status.set("Select the SQL to run. The full tab was not submitted.")
            return False

        if not selected_sql.strip():
            self.status.set("The selected text is empty. The full tab was not submitted.")
            return False

        submitted = self.run_sql(selected_sql, f"{tab['title']} (selection)")
        if submitted:
            self._track_execution_submission(tab, submitted)
            self.status.set(
                f"Submitted selected SQL from {tab['title']} to the guarded database worker."
            )
        else:
            self.status.set(
                "Selected SQL was not submitted. Check the MySQL IDLE shell for the connection or policy message."
            )
        return bool(submitted)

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
        self._schedule_highlight(tab)
        self._update_editor_stats(tab)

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

    def _prepare_tabs_for_close(self, tabs, prompt_suffix="before closing?"):
        """Resolve every dirty tab before any target tab is destroyed."""
        for tab in tabs:
            if tab not in self.tabs or not tab["dirty"]:
                continue
            choice = messagebox.askyesnocancel(
                "Unsaved SQL changes",
                f"Save changes to '{tab['title']}' {prompt_suffix}",
                parent=self.window,
            )
            if choice is None:
                return False
            if choice and not self._save_tab(tab):
                return False
        return True

    def _dispose_tab(self, tab):
        """Cancel editor callbacks and remove a tab after its save decision is resolved."""
        if self._completion_tab is tab:
            self._close_completion_popup()
        pending = tab.get("highlight_after_id")
        if pending:
            try:
                self.window.after_cancel(pending)
            except tk.TclError:
                pass
        try:
            self.notebook.forget(tab["frame"])
        except tk.TclError:
            pass
        if tab in self.tabs:
            self.tabs.remove(tab)
        try:
            tab["frame"].destroy()
        except tk.TclError:
            pass

    def close_tab(self, tab=None):
        tab = tab or self._current_tab()
        if not tab or tab not in self.tabs:
            return False
        if not self._prepare_tabs_for_close([tab], "before closing?"):
            return False
        self._dispose_tab(tab)
        if not self.tabs:
            self.new_tab()
        else:
            self._refresh_controls()
        return True

    def close_current_tab(self):
        return self.close_tab(self._current_tab())

    def close_other_tabs(self, keep_tab=None):
        keep_tab = keep_tab or self._current_tab()
        if not keep_tab or keep_tab not in self.tabs:
            return False
        targets = [tab for tab in self.tabs if tab is not keep_tab]
        if not targets:
            self.status.set("There are no other SQL tabs to close.")
            return True
        if not self._prepare_tabs_for_close(targets, "before closing other tabs?"):
            return False
        for tab in targets:
            self._dispose_tab(tab)
        self.notebook.select(keep_tab["frame"])
        self.status.set(f"Closed {len(targets)} other SQL tab(s).")
        self._refresh_controls()
        return True

    def close_tabs_to_right(self, anchor_tab=None):
        anchor_tab = anchor_tab or self._current_tab()
        if not anchor_tab or anchor_tab not in self.tabs:
            return False
        anchor_index = self.tabs.index(anchor_tab)
        targets = self.tabs[anchor_index + 1:]
        if not targets:
            self.status.set("There are no SQL tabs to the right.")
            return True
        if not self._prepare_tabs_for_close(targets, "before closing tabs to the right?"):
            return False
        for tab in targets:
            self._dispose_tab(tab)
        self.notebook.select(anchor_tab["frame"])
        self.status.set(f"Closed {len(targets)} SQL tab(s) to the right.")
        self._refresh_controls()
        return True

    def close_window(self):
        tabs_to_close = list(self.tabs)
        if not self._prepare_tabs_for_close(tabs_to_close, "before closing the SQL workspace?"):
            return False
        self._close_completion_popup()
        for tab in tabs_to_close:
            self._dispose_tab(tab)
        self.window.destroy()
        return True

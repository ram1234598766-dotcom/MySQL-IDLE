"""Conservative, dependency-free MySQL SQL formatting shared by desktop and mobile."""

from __future__ import annotations

from typing import NamedTuple


class _Token(NamedTuple):
    kind: str
    text: str


_KEYWORDS = frozenset("""
    ADD ALL ALTER ANALYZE AND AS ASC BETWEEN BY CASE CHANGE COLUMN COMMIT
    CONSTRAINT CREATE CROSS CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP
    DATABASE DATABASES DEFAULT DELETE DESC DESCRIBE DISTINCT DROP ELSE END
    EXISTS EXPLAIN FALSE FIRST FLUSH FOREIGN FROM FULL FULLTEXT GRANT GROUP
    HAVING IF IGNORE IN INDEX INNER INSERT INTERVAL INTO IS JOIN KEY KEYS
    LAST LEFT LIKE LIMIT LOCK MATCH NATURAL NOT NULL OFFSET ON OR ORDER OUTER
    PARTITION PRIMARY PROCEDURE REFERENCES RELEASE RENAME REPLACE RESTRICT
    RIGHT ROLLBACK ROW ROWS SELECT SET SHOW START TABLE TABLES THEN TO
    TRANSACTION TRIGGER TRUNCATE UNION UNIQUE UNLOCK UPDATE USE USING VALUES
    VALUE VIEW WHEN WHERE WITH WRITE
""".split())

_MULTI_OPERATORS = ("<=>", "->>", "->", "<=", ">=", "<>", "!=", ":=", "||", "&&", "<<", ">>")
_OPERATOR_CHARS = frozenset("=<>!+-*/%~^&|:")

_CLAUSES = (
    ("LEFT", "OUTER", "JOIN"),
    ("RIGHT", "OUTER", "JOIN"),
    ("FULL", "OUTER", "JOIN"),
    ("INSERT", "INTO"),
    ("DELETE", "FROM"),
    ("GROUP", "BY"),
    ("ORDER", "BY"),
    ("UNION", "ALL"),
    ("LEFT", "JOIN"),
    ("RIGHT", "JOIN"),
    ("INNER", "JOIN"),
    ("OUTER", "JOIN"),
    ("CROSS", "JOIN"),
    ("FULL", "JOIN"),
    ("NATURAL", "JOIN"),
)
_LINE_CLAUSES = frozenset({
    "SELECT", "FROM", "WHERE", "HAVING", "LIMIT", "OFFSET", "UNION",
    "JOIN", "ON", "SET", "VALUES", "RETURNING", "WITH",
    "CREATE", "ALTER", "DROP", "UPDATE", "TRUNCATE", "EXPLAIN",
})


def _tokens(sql: str) -> list[_Token]:
    """Tokenize SQL without changing text inside literals, identifiers or comments."""
    result: list[_Token] = []
    i, size = 0, len(sql)

    while i < size:
        char = sql[i]
        if char.isspace():
            i += 1
            continue

        if sql.startswith("--", i) and (i + 2 == size or sql[i + 2].isspace()):
            end = sql.find("\n", i)
            if end < 0:
                end = size
            result.append(_Token("comment", sql[i:end].rstrip()))
            i = end
            continue

        if char == "#":
            end = sql.find("\n", i)
            if end < 0:
                end = size
            result.append(_Token("comment", sql[i:end].rstrip()))
            i = end
            continue

        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            end = size if end < 0 else end + 2
            result.append(_Token("comment", sql[i:end]))
            i = end
            continue

        if char in ("'", '"', chr(96)):
            quote = char
            start = i
            i += 1
            while i < size:
                if sql[i] == "\\" and quote != chr(96) and i + 1 < size:
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < size and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            kind = "identifier" if quote == chr(96) else "literal"
            result.append(_Token(kind, sql[start:i]))
            continue

        if char.isalpha() or char == "_" or char in "@$" or ord(char) > 127:
            start = i
            i += 1
            while i < size:
                current = sql[i]
                if current.isalnum() or current in "_@$" or ord(current) > 127:
                    i += 1
                else:
                    break
            result.append(_Token("word", sql[start:i]))
            continue

        if char.isdigit():
            start = i
            i += 1
            while i < size and (sql[i].isalnum() or sql[i] in "._"):
                i += 1
            result.append(_Token("number", sql[start:i]))
            continue

        operator = next((op for op in _MULTI_OPERATORS if sql.startswith(op, i)), None)
        if operator:
            result.append(_Token("operator", operator))
            i += len(operator)
            continue

        if char in _OPERATOR_CHARS:
            result.append(_Token("operator", char))
        elif char in "(),.;":
            result.append(_Token("punctuation", char))
        else:
            result.append(_Token("symbol", char))
        i += 1

    return result


def format_sql(sql: str) -> str:
    """Format MySQL SQL into a stable, readable layout.

    This lexical formatter is not a SQL parser. It preserves the text and case
    of string literals, quoted identifiers and comments; retains non-keyword
    identifier casing; and safely accepts incomplete editor input.
    """
    if not isinstance(sql, str):
        raise TypeError("SQL must be text.")
    if not sql.strip():
        return ""

    tokens = _tokens(sql)
    if not tokens:
        return ""

    lines: list[str] = []
    current = ""
    depth = 0
    previous: _Token | None = None

    def ensure_space() -> None:
        nonlocal current
        if current and not current.endswith((" ", "\t")):
            current += " "

    def trim_space() -> None:
        nonlocal current
        current = current.rstrip()

    def start_line(level: int | None = None) -> None:
        nonlocal current
        trim_space()
        if current.strip():
            lines.append(current)
        indent = depth if level is None else max(0, level)
        current = "    " * indent

    def append(value: str, space: bool = False) -> None:
        nonlocal current
        if space:
            ensure_space()
        current += value

    def word_value(token: _Token) -> str:
        if token.kind == "word" and token.text.upper() in _KEYWORDS:
            return token.text.upper()
        return token.text

    index = 0
    while index < len(tokens):
        token = tokens[index]
        upper = token.text.upper() if token.kind == "word" else ""

        if token.kind == "comment":
            if current.strip():
                ensure_space()
            append(token.text)
            start_line(depth)
            previous = token
            index += 1
            continue

        clause: tuple[str, ...] | None = None
        if token.kind == "word":
            for candidate in _CLAUSES:
                actual = tuple(
                    item.text.upper() if item.kind == "word" else ""
                    for item in tokens[index:index + len(candidate)]
                )
                if actual == candidate:
                    clause = candidate
                    break

        if clause and depth == 0:
            start_line(0)
            append(" ".join(clause))
            previous = _Token("word", clause[-1])
            index += len(clause)
            continue

        if token.kind == "word" and depth == 0 and upper in _LINE_CLAUSES:
            start_line(0)
            append(upper)
            previous = token
            index += 1
            continue

        if token.kind == "word" and depth == 0 and upper in {"AND", "OR"}:
            start_line(1)
            append(upper)
            previous = token
            index += 1
            continue

        if token.text == "(":
            spaced_after = previous is not None and (
                previous.kind == "word" and previous.text.upper() in {
                    "IN", "NOT", "EXISTS", "VALUES", "FROM", "AS", "SELECT",
                    "WHERE", "ON", "USING", "OVER", "PARTITION",
                }
            )
            append("(", spaced_after)
            depth += 1
        elif token.text == ")":
            trim_space()
            depth = max(0, depth - 1)
            append(")")
        elif token.text == ".":
            trim_space()
            append(".")
        elif token.text == ",":
            trim_space()
            append(",")
            if depth == 0:
                start_line(1)
            else:
                ensure_space()
        elif token.text == ";":
            trim_space()
            append(";")
            start_line(0)
        elif token.kind == "operator":
            unary = token.text in {"+", "-"} and (
                previous is None or previous.text in {
                    "(", ",", "=", "+", "-", "*", "/", "%", "<", ">", "<=", ">=", "!=", "<>",
                } or (
                    previous.kind == "word" and previous.text.upper() in {
                        "SELECT", "VALUES", "THEN", "ELSE", "WHEN", "AND", "OR", "NOT", "RETURNING",
                    }
                )
            )
            if token.text == "*" and previous is not None and previous.text in {"(", "."}:
                trim_space()
                append(token.text)
            elif unary:
                if previous is not None and previous.text == "(":
                    trim_space()
                else:
                    ensure_space()
                append(token.text)
                previous = _Token("unaryop", token.text)
                index += 1
                continue
            else:
                ensure_space()
                append(token.text)
                ensure_space()
        else:
            value = word_value(token)
            needs_space = bool(current.strip()) and not current.endswith((" ", "\t"))
            if previous is not None and (
                previous.text in {".", "("}
                or previous.kind == "unaryop"
                or token.text in {".", ")"}
            ):
                needs_space = False
            append(value, needs_space)

        previous = token
        index += 1

    trim_space()
    if current.strip():
        lines.append(current)

    return "\n".join(line for line in lines if line.strip()).strip()

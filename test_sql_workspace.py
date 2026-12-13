"""Regression tests for saved SQL workspace bookmarks and editor tokenization."""
import unittest

from sql_workspace import (
    MAX_SQL_BOOKMARKS,
    MAX_SQL_BOOKMARK_CHARS,
    delete_sql_bookmark,
    sanitize_sql_bookmarks,
    sql_highlight_spans,
    upsert_sql_bookmark,
)


class SQLBookmarkTests(unittest.TestCase):
    def test_sanitizer_rejects_malformed_items_and_case_insensitive_duplicates(self):
        source = [
            None,
            {"name": "One", "sql": "SELECT 1;"},
            {"name": " one ", "sql": "SELECT 2;"},
            {"name": "", "sql": "SELECT 3;"},
            {"name": "No SQL", "sql": "  "},
            {"name": "Bad type", "sql": 123},
            {"name": "Password", "sql": "x" * (MAX_SQL_BOOKMARK_CHARS + 1)},
        ]
        self.assertEqual(sanitize_sql_bookmarks(source), [{"name": "One", "sql": "SELECT 1;"}])

    def test_sanitizer_caps_number_of_bookmarks(self):
        source = [{"name": f"Query {n}", "sql": f"SELECT {n};"} for n in range(MAX_SQL_BOOKMARKS + 5)]
        clean = sanitize_sql_bookmarks(source)
        self.assertEqual(len(clean), MAX_SQL_BOOKMARKS)
        self.assertEqual(clean[-1]["name"], f"Query {MAX_SQL_BOOKMARKS - 1}")

    def test_upsert_requires_explicit_replace_and_enforces_sql_limit(self):
        saved = [{"name": "Daily report", "sql": "SELECT 1;"}]
        with self.assertRaises(ValueError):
            upsert_sql_bookmark(saved, "daily REPORT", "SELECT 2;")
        replaced = upsert_sql_bookmark(saved, "daily REPORT", "SELECT 2;", replace=True)
        self.assertEqual(replaced, [{"name": "daily REPORT", "sql": "SELECT 2;"}])
        with self.assertRaises(ValueError):
            upsert_sql_bookmark([], "Large", "x" * (MAX_SQL_BOOKMARK_CHARS + 1))

    def test_delete_is_case_insensitive_and_does_not_mutate_input(self):
        saved = [{"name": "Nightly", "sql": "SELECT 1;"}]
        result = delete_sql_bookmark(saved, "nightly")
        self.assertEqual(result, [])
        self.assertEqual(saved, [{"name": "Nightly", "sql": "SELECT 1;"}])


class SQLSyntaxHighlightTests(unittest.TestCase):
    def test_highlighter_distinguishes_tokens_from_literals_comments_and_identifiers(self):
        tick = chr(96)
        source = (
            "SELECT COUNT(*) AS total FROM " + tick + "select" + tick
            + " WHERE amount >= 42 AND note = 'FROM -- not a comment'; "
            + "-- UPDATE should stay a comment\n"
            + "/* DELETE FROM hidden_table */ INSERT INTO logs VALUES (1, NULL);"
        )
        spans = sql_highlight_spans(source)
        by_tag = {
            tag: [source[start:end] for actual, start, end in spans if actual == tag]
            for tag in ("keyword", "function", "string", "number", "comment", "constant", "identifier")
        }
        self.assertEqual(by_tag["keyword"], [
            "SELECT", "AS", "FROM", "WHERE", "AND", "INSERT", "INTO", "VALUES"
        ])
        self.assertEqual(by_tag["function"], ["COUNT"])
        self.assertEqual(by_tag["string"], ["'FROM -- not a comment'"])
        self.assertEqual(by_tag["number"], ["42", "1"])
        self.assertEqual(by_tag["constant"], ["NULL"])
        self.assertEqual(by_tag["comment"], [
            "-- UPDATE should stay a comment", "/* DELETE FROM hidden_table */"
        ])
        self.assertEqual(by_tag["identifier"], [tick + "select" + tick])
        self.assertTrue(all(spans[i][2] <= spans[i + 1][1] for i in range(len(spans) - 1)))

    def test_highlighter_handles_escaped_and_doubled_quotes_and_unterminated_comments(self):
        tick = chr(96)
        source = "SELECT 'it\\'s ok', \"a\"\"b\", " + tick + "a" + tick * 2 + "b" + tick + " /* never closed"
        spans = sql_highlight_spans(source)
        string_values = [source[start:end] for tag, start, end in spans if tag == "string"]
        identifier_values = [source[start:end] for tag, start, end in spans if tag == "identifier"]
        comment_values = [source[start:end] for tag, start, end in spans if tag == "comment"]
        self.assertEqual(string_values, ["'it\\'s ok'", '"a""b"'])
        self.assertEqual(identifier_values, [tick + "a" + tick * 2 + "b" + tick])
        self.assertEqual(comment_values, ["/* never closed"])

    def test_highlighter_does_not_mark_keyword_prefixes_or_mysql_double_hyphen_expression_as_comments(self):
        source = "SELECTIVE, user_id--1, JOINED FROM table_name, trailing--"
        spans = sql_highlight_spans(source)
        keywords = [source[start:end] for tag, start, end in spans if tag == "keyword"]
        comments = [source[start:end] for tag, start, end in spans if tag == "comment"]
        self.assertEqual(keywords, ["FROM"])
        self.assertEqual(comments, [])

    def test_highlighter_rejects_non_text_input(self):
        with self.assertRaises(TypeError):
            sql_highlight_spans(None)


if __name__ == "__main__":
    unittest.main(verbosity=2)

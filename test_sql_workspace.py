"""Pure regression tests for saved SQL workspace bookmarks."""
import unittest

from sql_workspace import (
    MAX_SQL_BOOKMARKS,
    MAX_SQL_BOOKMARK_CHARS,
    delete_sql_bookmark,
    sanitize_sql_bookmarks,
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


if __name__ == "__main__":
    unittest.main(verbosity=2)

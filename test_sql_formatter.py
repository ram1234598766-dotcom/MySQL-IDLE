"""Regression tests for shared, conservative MySQL SQL formatting."""

import unittest

from sql_formatter import format_sql


class SQLFormatterTests(unittest.TestCase):
    def test_formats_clauses_and_predicates_consistently(self):
        source = "select id,name from users where active=1 and name like 'A%' order by name;"
        self.assertEqual(
            format_sql(source),
            "SELECT id,\n"
            "    name\n"
            "FROM users\n"
            "WHERE active = 1\n"
            "    AND name LIKE 'A%'\n"
            "ORDER BY name;",
        )

    def test_preserves_string_literals_quoted_identifiers_and_comments(self):
        quoted = chr(96)
        source = (
            "select 'FROM  users', " + quoted + "order" + quoted +
            " /* keep  MixedCase */ from " + quoted + "table" + quoted + ";"
        )
        result = format_sql(source)
        self.assertIn("'FROM  users'", result)
        self.assertIn(quoted + "order" + quoted, result)
        self.assertIn("/* keep  MixedCase */", result)
        self.assertIn("FROM " + quoted + "table" + quoted, result)

    def test_formats_functions_parentheses_negative_numbers_and_insert_values(self):
        source = "insert into t(a,b) values (count(*),-2),(sum(x),3);"
        result = format_sql(source)
        self.assertIn("INSERT INTO t(a, b)", result)
        self.assertIn("count(*)", result)
        self.assertIn("-2", result)
        self.assertIn("(sum(x), 3)", result)

    def test_qualified_wildcards_remain_attached_to_the_table_name(self):
        formatted = format_sql("select users.* from users;")
        self.assertIn("users.*", formatted)
        self.assertIn("FROM users", formatted)

    def test_formatting_is_idempotent_and_handles_incomplete_input(self):
        for source in (
            "select a,b from t where x=1 and y=2",
            "select 'unfinished literal",
            "select a /* unfinished comment",
            "select (count(*) from t",
        ):
            with self.subTest(source=source):
                first = format_sql(source)
                self.assertEqual(format_sql(first), first)

    def test_empty_input_and_invalid_types(self):
        self.assertEqual(format_sql(" \n\t "), "")
        with self.assertRaises(TypeError):
            format_sql(None)


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Regression tests for saved SQL workspace bookmarks and editor tokenization."""
import unittest

from sql_workspace import (
    MAX_SQL_BOOKMARKS,
    MAX_SQL_BOOKMARK_CHARS,
    delete_sql_bookmark,
    extract_sql_selection,
    unique_sql_tab_title,
    sql_statement_span_at_offset,
    sanitize_sql_bookmarks,
    sql_highlight_spans,
    upsert_sql_bookmark,
    toggle_sql_line_comments,
    adjust_sql_indentation,
    sql_indent_for_newline,
    find_matching_delimiter,
    analyze_sql_diagnostics,
    build_sql_completion_candidates,
)


class SQLStatementLocatorTests(unittest.TestCase):
    def test_locates_statement_at_cursor_between_multiple_statements(self):
        source = "SELECT 1;\n\nUPDATE accounts SET active = 1;\nSELECT 3"
        start = source.index("UPDATE")
        span = sql_statement_span_at_offset(source, start + 8)
        self.assertEqual(source[span[0]:span[1]], "UPDATE accounts SET active = 1;")
        final_start = source.index("SELECT 3")
        final_span = sql_statement_span_at_offset(source, final_start + 2)
        self.assertEqual(source[final_span[0]:final_span[1]], "SELECT 3")

    def test_ignores_semicolons_inside_strings_and_backtick_identifiers(self):
        tick = chr(96)
        source = (
            "SELECT 'a;b', \"c;d\", 'it''s; fine', 'escaped\\';still'; "
            + "SELECT " + tick + "semi;colon" + tick + " FROM t;"
        )
        second = source.index("SELECT", source.index(";") + 1)
        span = sql_statement_span_at_offset(source, second + 2)
        self.assertEqual(source[span[0]:span[1]], source[second:])

    def test_ignores_semicolons_inside_line_and_block_comments(self):
        source = (
            "SELECT 1 /* ; ignored */;\n"
            "-- comment ; ignored\n"
            "SELECT 2 # ; ignored\n"
            ";\nSELECT 3;"
        )
        second = source.index("SELECT 2")
        span = sql_statement_span_at_offset(source, second + 2)
        self.assertEqual(
            source[span[0]:span[1]],
            "-- comment ; ignored\nSELECT 2 # ; ignored\n;",
        )

    def test_cursor_on_trailing_comment_uses_nearest_real_statement(self):
        source = "SELECT 1; -- trailing ; comment"
        span = sql_statement_span_at_offset(source, len(source) - 1)
        self.assertEqual(source[span[0]:span[1]], "SELECT 1;")

    def test_cursor_at_boundary_selects_following_statement(self):
        source = "SELECT 1; SELECT 2;"
        boundary = source.index(";") + 1
        span = sql_statement_span_at_offset(source, boundary)
        self.assertEqual(source[span[0]:span[1]], "SELECT 2;")

    def test_empty_or_comment_only_sql_has_no_statement(self):
        self.assertIsNone(sql_statement_span_at_offset("", 0))
        self.assertIsNone(sql_statement_span_at_offset("-- just a note", 4))
        self.assertIsNone(sql_statement_span_at_offset("/* note */ ;", 2))

    def test_locator_trims_outer_whitespace_but_preserves_leading_comments(self):
        source = "  \n-- keep this comment\nSELECT 1;  \n"
        span = sql_statement_span_at_offset(source, source.index("SELECT") + 2)
        self.assertEqual(source[span[0]:span[1]], "-- keep this comment\nSELECT 1;")

        trailing = "SELECT 2  \n"
        final_span = sql_statement_span_at_offset(trailing, len(trailing))
        self.assertEqual(source[span[0]:span[1]], "-- keep this comment\nSELECT 1;")
        self.assertEqual(trailing[final_span[0]:final_span[1]], "SELECT 2")

    def test_locator_validates_source_and_cursor_offsets(self):
        with self.assertRaises(TypeError):
            sql_statement_span_at_offset(None, 0)
        with self.assertRaises(TypeError):
            sql_statement_span_at_offset("SELECT 1", True)
        with self.assertRaises(ValueError):
            sql_statement_span_at_offset("SELECT 1", -1)
        with self.assertRaises(ValueError):
            sql_statement_span_at_offset("SELECT 1", 9)


class SQLTabTitleTests(unittest.TestCase):
    def test_copy_title_is_unique_case_insensitively(self):
        self.assertEqual(unique_sql_tab_title("report.sql", ["report.sql"]), "report.sql (copy)")
        self.assertEqual(
            unique_sql_tab_title("report.sql", ["report.sql", "REPORT.SQL (COPY)"]),
            "report.sql (copy 2)",
        )

    def test_copy_title_handles_empty_and_repeated_titles(self):
        self.assertEqual(unique_sql_tab_title("", []), "Query (copy)")
        self.assertEqual(
            unique_sql_tab_title("Query", ["Query (copy)", "Query (copy 2)"]),
            "Query (copy 3)",
        )


class SQLSelectionTests(unittest.TestCase):
    def test_extract_returns_only_the_exact_selected_range(self):
        source = "SELECT 1;\n\nUPDATE accounts SET active = 1;"
        start = source.index("UPDATE")
        end = len(source)
        self.assertEqual(
            extract_sql_selection(source, start, end),
            "UPDATE accounts SET active = 1;",
        )

    def test_extract_preserves_partial_statements_and_whitespace(self):
        source = "  SELECT 1;  "
        self.assertEqual(extract_sql_selection(source, 2, 11), "SELECT 1;")

    def test_extract_allows_empty_selection_but_rejects_invalid_offsets(self):
        self.assertEqual(extract_sql_selection("SELECT 1", 3, 3), "")
        for start, end in ((-1, 1), (4, 3), (0, 9)):
            with self.subTest(start=start, end=end):
                with self.assertRaises(ValueError):
                    extract_sql_selection("SELECT 1", start, end)

    def test_extract_rejects_non_text_and_non_integer_offsets(self):
        with self.assertRaises(TypeError):
            extract_sql_selection(None, 0, 0)
        with self.assertRaises(TypeError):
            extract_sql_selection("SELECT 1", True, 1)
        with self.assertRaises(TypeError):
            extract_sql_selection("SELECT 1", 0, 1.0)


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


class SQLSmartEditingTests(unittest.TestCase):
    def test_comment_toggle_preserves_indentation_blank_lines_and_newlines(self):
        source = "SELECT 1;\r\n    WHERE id = 7;\r\n\r\n"
        commented = toggle_sql_line_comments(source)
        self.assertEqual(
            commented,
            "-- SELECT 1;\r\n    -- WHERE id = 7;\r\n\r\n",
        )
        self.assertEqual(toggle_sql_line_comments(commented), source)

    def test_comment_toggle_mixed_block_only_comments_uncommented_lines(self):
        source = "-- SELECT 1;\nWHERE id = 7;\n"
        self.assertEqual(
            toggle_sql_line_comments(source),
            "-- SELECT 1;\n-- WHERE id = 7;\n",
        )

    def test_indent_and_unindent_preserve_blank_lines_and_line_endings(self):
        source = "SELECT 1;\r\n\r\nWHERE id = 7;"
        indented = adjust_sql_indentation(source)
        self.assertEqual(indented, "    SELECT 1;\r\n\r\n    WHERE id = 7;")
        self.assertEqual(adjust_sql_indentation(indented, unindent=True), source)

    def test_unindent_removes_one_level_without_touching_unindented_lines(self):
        source = "        SELECT 1;\n  WHERE id=2;\n"
        self.assertEqual(
            adjust_sql_indentation(source, unindent=True),
            "    SELECT 1;\nWHERE id=2;\n",
        )

    def test_smart_newline_indents_after_openers_and_sql_clauses(self):
        self.assertEqual(sql_indent_for_newline("SELECT"), "    ")
        self.assertEqual(sql_indent_for_newline("    WHERE"), "        ")
        self.assertEqual(sql_indent_for_newline("SELECT ("), "    ")
        self.assertEqual(sql_indent_for_newline("        )"), "    ")
        self.assertEqual(sql_indent_for_newline("SELECT * FROM users"), "")

    def test_smart_newline_does_not_indent_for_delimiters_inside_literals_or_comments(self):
        self.assertEqual(sql_indent_for_newline("SELECT '('"), "")
        self.assertEqual(sql_indent_for_newline("SELECT 1 -- ( ignored"), "")
        tick = chr(96)
        self.assertEqual(sql_indent_for_newline("SELECT " + tick + "col(" + tick), "")

    def test_delimiter_match_handles_nested_pairs_in_both_directions(self):
        source = "SELECT COALESCE((a + b), JSON_OBJECT('x', [1, 2]))"
        open_position = source.index("(")
        closing_position = source.rfind(")")
        self.assertEqual(
            find_matching_delimiter(source, open_position),
            (open_position, closing_position),
        )
        self.assertEqual(
            find_matching_delimiter(source, closing_position + 1),
            (open_position, closing_position),
        )

    def test_delimiter_match_ignores_string_comment_and_backtick_delimiters(self):
        tick = chr(96)
        source = "SELECT ('('), " + tick + "column)" + tick + " /* ) */ -- )\nFROM t"
        first_open = source.index("(")
        self.assertEqual(
            find_matching_delimiter(source, first_open),
            (first_open, source.index(")", first_open)),
        )

    def test_delimiter_match_returns_none_for_mismatched_or_absent_pairs(self):
        source = "SELECT ([)]"
        self.assertIsNone(find_matching_delimiter(source, source.index("(")))
        self.assertIsNone(find_matching_delimiter("SELECT 1", 2))

    def test_edit_helpers_validate_input(self):
        with self.assertRaises(TypeError):
            toggle_sql_line_comments(None)
        with self.assertRaises(ValueError):
            adjust_sql_indentation("SELECT 1", indent_unit="x")
        with self.assertRaises(ValueError):
            sql_indent_for_newline("SELECT", indent_width=0)
        with self.assertRaises(TypeError):
            find_matching_delimiter(None, 0)


class SQLDiagnosticsTests(unittest.TestCase):
    def test_detects_unclosed_delimiters_and_quoted_strings(self):
        findings = analyze_sql_diagnostics("SELECT ('unterminated")
        errors = [item for item in findings if item["severity"] == "Error"]
        messages = [item["message"] for item in errors]
        self.assertTrue(any("Unterminated quoted string" in item for item in messages))
        self.assertTrue(any("Unclosed opening delimiter (" in item for item in messages))

    def test_detects_mismatched_and_unmatched_closing_delimiters(self):
        findings = analyze_sql_diagnostics("SELECT ([1)]")
        errors = [item for item in findings if item["severity"] == "Error"]
        self.assertTrue(any("Mismatched closing delimiter" in item["message"] for item in errors))

        unmatched = analyze_sql_diagnostics("SELECT 1)")
        self.assertTrue(any("Unmatched closing delimiter" in item["message"] for item in unmatched))

    def test_detects_unterminated_block_comments_and_backtick_identifiers(self):
        comment = analyze_sql_diagnostics("SELECT 1 /* not closed")
        self.assertTrue(any("Unterminated block comment" in item["message"] for item in comment))

        tick = chr(96)
        identifier = analyze_sql_diagnostics("SELECT " + tick + "unfinished")
        self.assertTrue(any("Unterminated backtick identifier" in item["message"] for item in identifier))

    def test_ignores_delimiters_and_null_comparisons_inside_literals_and_comments(self):
        tick = chr(96)
        source = (
            "SELECT '(' AS marker, 'value = NULL' AS note FROM " + tick + "table(" + tick + "; "
            "-- ) = NULL\n/* ( != NULL */ SELECT 1"
        )
        self.assertEqual(analyze_sql_diagnostics(source), [])

    def test_reports_null_comparison_and_select_star_with_locations(self):
        source = "SELECT * FROM users\nWHERE deleted_at = NULL OR created_at != NULL"
        findings = analyze_sql_diagnostics(source)
        warnings = [item for item in findings if item["severity"] == "Warning"]
        suggestions = [item for item in findings if item["severity"] == "Info"]
        self.assertEqual(len(warnings), 2)
        self.assertEqual(len(suggestions), 1)
        self.assertTrue(all(item["line"] == 2 for item in warnings))
        self.assertEqual(suggestions[0]["line"], 1)
        self.assertGreaterEqual(warnings[0]["column"], 1)

    def test_diagnostics_are_bounded_and_input_is_validated(self):
        self.assertEqual(analyze_sql_diagnostics("SELECT 1"), [])
        with self.assertRaises(TypeError):
            analyze_sql_diagnostics(None)



class SQLCompletionTests(unittest.TestCase):
    def setUp(self):
        self.schema = {
            "database": "app",
            "tables": ["customers", "orders", "order_items"],
            "columns_by_table": {
                "customers": ["customer_id", "customer_name", "email"],
                "orders": ["order_id", "customer_id", "created_at"],
                "order_items": ["order_item_id", "order_id", "sku"],
            },
        }

    def test_table_context_only_suggests_tables(self):
        source = "SELECT * FROM cus"
        candidates = build_sql_completion_candidates(source, len(source), self.schema)
        self.assertEqual([item["name"] for item in candidates], ["customers"])
        self.assertEqual(candidates[0]["kind"], "Table")

    def test_qualified_table_and_alias_context_suggests_its_columns(self):
        source = "SELECT c.cus FROM customers AS c"
        cursor = source.index(" FROM")
        candidates = build_sql_completion_candidates(source, cursor, self.schema)
        self.assertEqual([item["name"] for item in candidates], ["customer_id", "customer_name"])
        self.assertTrue(all(item["kind"] == "Column" for item in candidates))

    def test_qualified_table_name_suggests_columns(self):
        source = "SELECT customers.em FROM customers"
        cursor = source.index(" FROM")
        candidates = build_sql_completion_candidates(source, cursor, self.schema)
        self.assertEqual([item["name"] for item in candidates], ["email"])

    def test_unqualified_context_includes_keywords_tables_and_columns(self):
        source = "SEL"
        candidates = build_sql_completion_candidates(source, len(source), self.schema)
        self.assertTrue(any(item["name"] == "SELECT" and item["kind"] == "Keyword" for item in candidates))
        source = "cust"
        candidates = build_sql_completion_candidates(source, len(source), self.schema)
        self.assertTrue(any(item["name"] == "customers" and item["kind"] == "Table" for item in candidates))
        self.assertTrue(any(item["name"] == "customer_id" and item["kind"] == "Column" for item in candidates))

    def test_completion_quotes_non_bare_identifiers_and_preserves_prefix_style(self):
        schema = {"tables": ["order details", "orders"], "columns_by_table": {}}
        source = "SELECT ord"
        candidates = build_sql_completion_candidates(source, len(source), schema)
        table = next(item for item in candidates if item["name"] == "order details")
        self.assertEqual(table["insert"], chr(96) + "order details" + chr(96))
        lower = build_sql_completion_candidates("sel", 3, schema)
        self.assertEqual(next(item for item in lower if item["name"] == "SELECT")["insert"], "select")

    def test_completion_caps_results_and_validates_offsets(self):
        many = {"tables": [f"table_{n}" for n in range(200)], "columns_by_table": {}}
        candidates = build_sql_completion_candidates("", 0, many)
        self.assertLessEqual(len(candidates), 80)
        with self.assertRaises(ValueError):
            build_sql_completion_candidates("SELECT", 99, self.schema)
        with self.assertRaises(TypeError):
            build_sql_completion_candidates(None, 0, self.schema)



if __name__ == "__main__":
    unittest.main(verbosity=2)

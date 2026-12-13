"""Tests for safe EXPLAIN construction, plan analysis and schema snapshots."""
import json
import unittest
from query_intelligence import QueryIntelligenceError, build_explain_sql, build_schema_snapshot, summarize_explain_json

class ExplainSQLTests(unittest.TestCase):
    def test_builds_explain_for_simple_select(self):
        self.assertEqual(build_explain_sql("SELECT id FROM users WHERE id = 7;"),
                         "EXPLAIN FORMAT=JSON SELECT id FROM users WHERE id = 7")

    def test_accepts_select_based_cte_and_leading_comments(self):
        sql = "/* report */ WITH active AS (SELECT id FROM users) SELECT id FROM active;"
        self.assertEqual(build_explain_sql(sql), "EXPLAIN FORMAT=JSON " + sql[:-1])

    def test_rejects_mutations_and_other_statement_types(self):
        for sql in ("DELETE FROM users", "UPDATE users SET active = 0", "DROP TABLE users", "SHOW TABLES", "CALL cleanup()"):
            with self.subTest(sql=sql), self.assertRaises(QueryIntelligenceError):
                build_explain_sql(sql)

    def test_rejects_multi_statement_payloads(self):
        for sql in ("SELECT 1; SELECT 2", "SELECT 1;;", "SELECT 1; DROP TABLE users"):
            with self.subTest(sql=sql), self.assertRaises(QueryIntelligenceError):
                build_explain_sql(sql)

    def test_ignores_semicolons_inside_strings_and_comments(self):
        self.assertEqual(build_explain_sql("SELECT 'a;b' AS value /* ; */; -- trailing comment"),
                         "EXPLAIN FORMAT=JSON SELECT 'a;b' AS value /* ; */")

    def test_rejects_side_effect_and_locking_select_forms(self):
        for sql in ("SELECT * INTO OUTFILE '/tmp/x' FROM users", "SELECT * FROM users FOR UPDATE",
                    "SELECT * FROM users FOR SHARE", "SELECT * FROM users LOCK IN SHARE MODE"):
            with self.subTest(sql=sql), self.assertRaises(QueryIntelligenceError):
                build_explain_sql(sql)

    def test_rejects_incomplete_and_oversized_input(self):
        for sql in ("", "SELECT 'unterminated", "SELECT (1"):
            with self.subTest(sql=sql), self.assertRaises(QueryIntelligenceError):
                build_explain_sql(sql)
        with self.assertRaises(QueryIntelligenceError):
            build_explain_sql("SELECT '" + ("x" * (256 * 1024)) + "'")

class ExplainAnalysisTests(unittest.TestCase):
    def test_extracts_table_access_and_conservative_warnings(self):
        payload = {"query_block": {"nested_loop": [
            {"table": {"table_name": "orders", "access_type": "ALL", "possible_keys": ["idx_customer"],
                       "key": None, "rows_examined_per_scan": 4200, "filtered": 80, "using_filesort": True}},
            {"table": {"table_name": "customers", "access_type": "ref", "key": "PRIMARY",
                       "rows_examined_per_scan": 1}},
        ]}}
        plan = summarize_explain_json(json.dumps(payload))
        self.assertEqual(plan["summary"]["table_count"], 2)
        self.assertEqual(plan["summary"]["full_scan_count"], 1)
        self.assertEqual(plan["tables"][0]["table"], "orders")
        self.assertIn("approximately 4,200 rows", plan["warnings"][0])
        self.assertTrue(any("filesort" in warning for warning in plan["warnings"]))

    def test_invalid_plan_json_is_reported(self):
        with self.assertRaises(QueryIntelligenceError):
            summarize_explain_json("{broken")

class SchemaSnapshotTests(unittest.TestCase):
    def test_groups_columns_and_composite_indexes(self):
        snapshot = build_schema_snapshot(
            "demo",
            [("users", "BASE TABLE", "InnoDB", 15)],
            [("users", "id", "bigint", "NO", "PRI", None, "auto_increment"),
             ("users", "email", "varchar(255)", "NO", "UNI", None, "")],
            [("users", "PRIMARY", 0, 1, "id", "BTREE"),
             ("users", "idx_email", 0, 1, "email", "BTREE")],
        )
        self.assertEqual(snapshot["database"], "demo")
        self.assertEqual(len(snapshot["tables"]), 1)
        self.assertEqual(snapshot["columns"]["users"][0]["name"], "id")
        self.assertTrue(next(x for x in snapshot["indexes"]["users"] if x["name"] == "PRIMARY")["unique"])


    def test_includes_foreign_key_relationships_for_er_diagrams(self):
        snapshot = build_schema_snapshot(
            "sales",
            [("orders", "BASE TABLE", "InnoDB", 10),
             ("customers", "BASE TABLE", "InnoDB", 4)],
            [("orders", "customer_id", "bigint", "NO", "MUL", None, ""),
             ("customers", "id", "bigint", "NO", "PRI", None, "auto_increment")],
            [],
            [("orders", "fk_orders_customer", "customer_id", 1,
              "sales", "customers", "id")],
        )
        self.assertEqual(len(snapshot["foreign_keys"]), 1)
        relation = snapshot["foreign_keys"][0]
        self.assertEqual(relation["table"], "orders")
        self.assertEqual(relation["column"], "customer_id")
        self.assertEqual(relation["referenced_table"], "customers")
        self.assertEqual(relation["referenced_column"], "id")

    def test_schema_snapshot_without_foreign_keys_remains_backward_compatible(self):
        snapshot = build_schema_snapshot("empty", [], [], [])
        self.assertEqual(snapshot["foreign_keys"], [])

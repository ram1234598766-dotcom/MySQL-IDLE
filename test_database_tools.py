"""Tests for conservative read-only schema comparison and SQL generation."""
import unittest

from database_tools import (
    SchemaComparisonError,
    build_schema_comparison,
    quote_identifier,
    render_add_column_definition,
)


def col(name, data_type, nullable="YES", default=None, extra="", **kwargs):
    return {
        "name": name,
        "column_type": data_type,
        "nullable": nullable,
        "default": default,
        "extra": extra,
        **kwargs,
    }


class SchemaComparisonTests(unittest.TestCase):
    def test_generates_only_missing_tables_and_missing_columns(self):
        result = build_schema_comparison(
            "source_db", "target_db",
            source_tables=["users", "audit_log"],
            target_tables=["users", "legacy"],
            source_columns={
                "users": [
                    col("id", "int", "NO"),
                    col("status", "varchar(24)", "NO", "active", comment="current status"),
                ],
            },
            target_columns={
                "users": [
                    col("id", "bigint", "NO"),
                ],
            },
            source_create_statements={
                "audit_log": "CREATE TABLE `audit_log` (`id` bigint NOT NULL)",
            },
        )
        sql = result["migration_sql"]
        self.assertEqual(result["summary"]["generated_statements"], 2)
        self.assertIn("CREATE TABLE `audit_log`", sql)
        self.assertIn("ALTER TABLE `target_db`.`users` ADD COLUMN `status` varchar(24) NOT NULL DEFAULT 'active' COMMENT 'current status';", sql)
        self.assertNotIn("DROP TABLE", sql)
        self.assertNotIn("DROP COLUMN", sql)
        self.assertNotIn("MODIFY COLUMN", sql)
        kinds = {item["kind"] for item in result["changes"]}
        self.assertIn("column_definition_differs", kinds)
        self.assertIn("target_only_table", kinds)

    def test_additive_generator_quotes_identifiers_and_handles_generated_timestamp_default(self):
        self.assertEqual(quote_identifier("a`b"), "`a``b`")
        definition = render_add_column_definition(col(
            "created_at", "timestamp", "NO", "CURRENT_TIMESTAMP",
            "DEFAULT_GENERATED", comment="created",
        ))
        self.assertIn("DEFAULT CURRENT_TIMESTAMP", definition)
        self.assertIn("COMMENT 'created'", definition)

    def test_backslash_default_requires_manual_review_and_timestamp_update_precision_is_supported(self):
        with self.assertRaises(SchemaComparisonError):
            render_add_column_definition(col(
                "path", "varchar(120)", "YES", r"C:\\temp\\file"
            ))
        definition = render_add_column_definition(col(
            "changed_at", "timestamp", "YES", "CURRENT_TIMESTAMP()",
            "DEFAULT_GENERATED on update CURRENT_TIMESTAMP()",
        ))
        self.assertIn("DEFAULT CURRENT_TIMESTAMP()", definition)
        self.assertIn("ON UPDATE CURRENT_TIMESTAMP()", definition)

    def test_unsupported_generated_default_requires_manual_review(self):
        with self.assertRaises(SchemaComparisonError):
            render_add_column_definition(col(
                "token", "varchar(64)", "NO", "UUID()", "DEFAULT_GENERATED"
            ))

    def test_missing_keyed_or_required_without_default_columns_are_manual(self):
        result = build_schema_comparison(
            "src", "dst",
            source_tables=["users"], target_tables=["users"],
            source_columns={
                "users": [
                    col("id", "int", "NO", None, "auto_increment", key="PRI"),
                    col("status", "varchar(20)", "NO"),
                ],
            },
            target_columns={"users": []},
        )
        self.assertEqual(result["summary"]["generated_statements"], 0)
        self.assertEqual(
            [item["kind"] for item in result["changes"]],
            ["manual_column_addition", "manual_column_addition"],
        )
        self.assertNotIn("ADD COLUMN", result["migration_sql"])

    def test_missing_create_table_definition_is_not_guessed(self):
        result = build_schema_comparison(
            "src", "dst",
            source_tables=["new_table"], target_tables=[],
            source_columns={"new_table": []}, target_columns={},
        )
        self.assertEqual(result["summary"]["generated_statements"], 0)
        self.assertEqual(result["changes"][0]["kind"], "manual_table_ddl")
        self.assertIn("No safe additive changes", result["migration_sql"])

    def test_rejects_nul_identifier_and_duplicate_table_metadata(self):
        with self.assertRaises(SchemaComparisonError):
            quote_identifier("unsafe\x00db")
        with self.assertRaises(SchemaComparisonError):
            build_schema_comparison(
                "src", "dst",
                source_tables=["users", "users"], target_tables=[],
                source_columns={}, target_columns={},
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)

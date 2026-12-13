"""Focused regression tests for MySQL IDLE's pure parsing and streaming helpers."""
import csv
import io
import json
import importlib
import logging
import os
import time
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
import types
import unittest
from unittest.mock import patch
from pathlib import Path


# Keep these helper tests runnable on systems where PyMySQL is not installed.
if importlib.util.find_spec("pymysql") is None:
    pymysql_stub = types.ModuleType("pymysql")
    cursors_stub = types.SimpleNamespace(SSCursor=type("SSCursor", (), {}))
    pymysql_stub.cursors = cursors_stub
    pymysql_stub.__version__ = "test-stub"
    pymysql_stub.connect = lambda **kwargs: None
    sys.modules["pymysql"] = pymysql_stub

import mysql_idle
import result_comparison
from result_comparison import compare_result_spools


class DesktopAppearanceTests(unittest.TestCase):
    def test_primary_toolbar_action_uses_teal_and_white_contrast(self):
        background, foreground = mysql_idle._toolbar_button_colors(primary=True)
        self.assertEqual(background, "#0F766E")
        self.assertEqual(foreground, "#FFFFFF")

    def test_toolbar_hover_states_are_distinct_and_neutral_actions_stay_neutral(self):
        normal, normal_text = mysql_idle._toolbar_button_colors()
        hovered, hovered_text = mysql_idle._toolbar_button_colors(hovered=True)
        self.assertEqual(normal, "#F8FAFC")
        self.assertEqual(normal_text, "#172536")
        self.assertEqual(hovered, "#EAF0F6")
        self.assertEqual(hovered_text, "#172536")
        self.assertNotEqual(normal, hovered)


class MobileCompanionMenuStateTests(unittest.TestCase):
    class FakeMenu:
        def __init__(self):
            self.calls = []

        def entryconfig(self, index, **options):
            self.calls.append((index, options))

    def test_start_enables_only_mobile_companion_commands(self):
        menu = self.FakeMenu()
        mysql_idle._set_mobile_companion_menu_state(
            menu, companion_enabled=True, stop_enabled=True
        )
        self.assertEqual(menu.calls, [
            (mysql_idle.MOBILE_COMPANION_MENU_INDEX, {"state": mysql_idle.tk.NORMAL}),
            (mysql_idle.STOP_MOBILE_COMPANION_MENU_INDEX, {"state": mysql_idle.tk.NORMAL}),
        ])
        self.assertNotIn(1, [index for index, _options in menu.calls])
        self.assertNotIn(0, [index for index, _options in menu.calls])

    def test_stopping_disables_mobile_actions_and_finished_state_restores_start(self):
        menu = self.FakeMenu()
        mysql_idle._set_mobile_companion_menu_state(
            menu, companion_enabled=False, stop_enabled=False
        )
        mysql_idle._set_mobile_companion_menu_state(
            menu, companion_enabled=True, stop_enabled=False
        )
        self.assertEqual(menu.calls, [
            (2, {"state": mysql_idle.tk.DISABLED}),
            (3, {"state": mysql_idle.tk.DISABLED}),
            (2, {"state": mysql_idle.tk.NORMAL}),
            (3, {"state": mysql_idle.tk.DISABLED}),
        ])

    def test_menu_destroyed_during_shutdown_is_ignored(self):
        class ClosingMenu:
            def entryconfig(self, index, **options):
                raise mysql_idle.tk.TclError("application is closing")

        mysql_idle._set_mobile_companion_menu_state(
            ClosingMenu(), companion_enabled=False, stop_enabled=False
        )


class GridClipboardTests(unittest.TestCase):
    def test_full_result_row_reader_returns_untruncated_quoted_and_unicode_values(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_full_cell_") as tmp:
            path = Path(tmp) / "result.csv"
            expected = "start\t" + ("long-value-" * 25) + "\n東京, \"quoted\""
            with path.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "payload"])
                writer.writerow(["1", "short"])
                writer.writerow(["2", expected])
            value = mysql_idle.read_csv_result_row(path, 1)
            self.assertEqual(value, ["2", expected])
            self.assertGreater(len(value[1]), mysql_idle.MAX_CELL_WIDTH)

    def test_full_result_row_reader_rejects_invalid_or_missing_rows(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_full_cell_range_") as tmp:
            path = Path(tmp) / "result.csv"
            with path.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id"])
                writer.writerow(["1"])
            for invalid in (-1, True, 1.5):
                with self.subTest(invalid=invalid):
                    with self.assertRaises(ValueError):
                        mysql_idle.read_csv_result_row(path, invalid)
            with self.assertRaises(IndexError):
                mysql_idle.read_csv_result_row(path, 1)

    def test_grid_clipboard_tsv_round_trips_tabs_newlines_quotes_and_unicode(self):
        columns = ["id", "description"]
        rows = [
            ["1", 'first\tsecond\n"quoted"'],
            ["2", "東京"],
            ["3", ""],
        ]
        payload = mysql_idle.format_grid_clipboard_tsv(columns, rows)
        parsed = list(csv.reader(io.StringIO(payload, newline=""), delimiter="\t"))
        self.assertEqual(parsed, [columns, *rows])

    def test_grid_clipboard_rejects_mismatched_row_width(self):
        with self.assertRaisesRegex(ValueError, "match the selected column count"):
            mysql_idle.format_grid_clipboard_tsv(["id", "name"], [["1"]])

    def test_full_and_selected_csv_exports_neutralize_formula_like_text(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_csv_formula_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            full = root / "full.csv"
            selected = root / "selected.csv"
            headers = ["=header", "normal"]
            with source.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(headers)
                writer.writerow(["=1+1", "safe"])
                writer.writerow(["  @SUM(1)", "-42"])
            count = mysql_idle.export_csv_result_to_csv(source, full, headers)
            self.assertEqual(count, 2)
            with full.open("r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows[0], ["'=header", "normal"])
            self.assertEqual(rows[1], ["'=1+1", "safe"])
            self.assertEqual(rows[2], ["'  @SUM(1)", "'-42"])
            exported = mysql_idle.export_csv_result_rows(source, selected, headers, [0, 1])
            self.assertEqual(exported, 2)
            with selected.open("r", encoding="utf-8-sig", newline="") as handle:
                selected_rows = list(csv.reader(handle))
            self.assertEqual(selected_rows, rows)

    def test_selected_row_csv_export_uses_full_values_and_original_result_order(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_csv_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            destination = root / "selected.csv"
            full_value = "start\t" + ("long-payload-" * 20) + "\n東京, \"quoted\""
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "payload"])
                writer.writerow(["1", "first"])
                writer.writerow(["2", full_value])
                writer.writerow(["3", "third"])
            exported = mysql_idle.export_csv_result_rows(
                source, destination, ["id", "payload"], [2, 1, 1]
            )
            self.assertEqual(exported, 2)
            with destination.open("r", newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows, [
                ["id", "payload"], ["2", full_value], ["3", "third"]
            ])
            self.assertGreater(len(rows[1][1]), mysql_idle.MAX_CELL_WIDTH)

    def test_selected_row_csv_export_rejects_source_overwrite_and_missing_rows(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_csv_guard_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            source.write_text("id\n1\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be different"):
                mysql_idle.export_csv_result_rows(source, source, ["id"], [0])
            destination = root / "selected.csv"
            destination.write_text("previous-content", encoding="utf-8")
            with self.assertRaises(IndexError):
                mysql_idle.export_csv_result_rows(
                    source, destination, ["id"], [4]
                )
            self.assertEqual(destination.read_text(encoding="utf-8"), "previous-content")
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                ["selected.csv", "source.csv"],
            )

    def test_selected_row_json_export_preserves_full_values_and_query_order(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_json_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            destination = root / "selected.json"
            full_value = "start\t" + ("json-payload-" * 20) + '\n東京, "quoted"'
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "payload"])
                writer.writerow(["1", "first"])
                writer.writerow(["2", full_value])
                writer.writerow(["3", "third"])
            exported = mysql_idle.export_result_rows(
                source, destination, ["id", "payload"], [2, 1, 1]
            )
            self.assertEqual(exported, 2)
            self.assertEqual(json.loads(destination.read_text(encoding="utf-8")), [
                {"id": "2", "payload": full_value},
                {"id": "3", "payload": "third"},
            ])
            self.assertGreater(len(json.loads(destination.read_text(encoding="utf-8"))[0]["payload"]),
                               mysql_idle.MAX_CELL_WIDTH)
            self.assertEqual(sorted(path.name for path in root.iterdir()),
                             ["selected.json", "source.csv"])

    def test_selected_row_xlsx_export_keeps_full_values_as_literal_text(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_xlsx_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            destination = root / "selected.xlsx"
            full_value = "start\t" + ("xlsx-payload-" * 20) + '\n東京'
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "payload", "formula_like"])
                writer.writerow(["1", "first", "safe"])
                writer.writerow(["2", full_value, "=1+1"])
            exported = mysql_idle.export_result_rows(
                source, destination, ["id", "payload", "formula_like"], [1]
            )
            self.assertEqual(exported, 1)
            with zipfile.ZipFile(destination) as workbook:
                sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
            namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            values = {}
            for cell in sheet.findall(".//x:c", namespace):
                text_node = cell.find(".//x:t", namespace)
                values[cell.attrib["r"]] = (
                    cell.attrib.get("t"), text_node.text if text_node is not None else ""
                )
            self.assertEqual(values["A2"][1], "2")
            self.assertEqual(values["B2"][1], full_value)
            self.assertEqual(values["C2"], ("inlineStr", "=1+1"))
            self.assertEqual(sorted(path.name for path in root.iterdir()),
                             ["selected.xlsx", "source.csv"])

    def test_selected_row_export_rejects_unsupported_extensions_and_source_overwrite(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_export_guard_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            source.write_text("id\n1\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "different from the temporary result file"):
                mysql_idle.export_result_rows(source, source, ["id"], [0])
            with self.assertRaisesRegex(ValueError, "Choose a .csv, .json, or .xlsx"):
                mysql_idle.export_result_rows(
                    source, root / "selected.txt", ["id"], [0]
                )

    def test_selected_row_xlsx_export_preserves_existing_file_on_cell_limit_failure(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_xlsx_atomic_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            destination = root / "selected.xlsx"
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["payload"])
                writer.writerow(["x" * 32768])
            destination.write_text("keep-existing", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "32,767-character limit"):
                mysql_idle.export_result_rows(source, destination, ["payload"], [0])
            self.assertEqual(destination.read_text(encoding="utf-8"), "keep-existing")
            self.assertEqual(sorted(path.name for path in root.iterdir()),
                             ["selected.xlsx", "source.csv"])

    def test_filter_searches_full_cell_text_beyond_display_truncation(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_spool_filter_") as tmp:
            source = Path(tmp) / "result.csv"
            long_value = ("x" * (mysql_idle.MAX_CELL_WIDTH + 40)) + "NeedleAtTheEnd"
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "payload"])
                writer.writerow(["1", long_value])
                writer.writerow(["2", "another row"])
            matches = mysql_idle.filter_csv_result_rows(
                source, "needleattheend", max_rows=2
            )
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0][0], 0)
            self.assertEqual(
                matches[0][1][1],
                long_value[:mysql_idle.MAX_CELL_WIDTH - 3] + "...",
            )
            self.assertNotIn("NeedleAtTheEnd", matches[0][1][1])

    def test_filter_search_is_case_insensitive_and_respects_preview_row_limit(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_spool_filter_limit_") as tmp:
            source = Path(tmp) / "result.csv"
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "payload"])
                writer.writerow(["1", "first MATCH"])
                writer.writerow(["2", "second match"])
                writer.writerow(["3", "third MATCH"])
            matches = mysql_idle.filter_csv_result_rows(
                source, "match", max_rows=2
            )
            self.assertEqual([item[0] for item in matches], [0, 1])
            self.assertEqual(
                mysql_idle.filter_csv_result_rows(source, "missing", max_rows=3), []
            )

    def test_filter_helper_validates_arguments_and_restores_csv_field_limit(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_spool_filter_validation_") as tmp:
            source = Path(tmp) / "result.csv"
            source.write_text("id\n1\n", encoding="utf-8")
            previous_limit = csv.field_size_limit()
            self.assertEqual(
                mysql_idle.filter_csv_result_rows(source, "1"), [(0, ["1"])]
            )
            self.assertEqual(csv.field_size_limit(), previous_limit)
            with self.assertRaises(TypeError):
                mysql_idle.filter_csv_result_rows(source, None)
            with self.assertRaises(ValueError):
                mysql_idle.filter_csv_result_rows(source, "x", max_rows=-1)
            with self.assertRaises(ValueError):
                mysql_idle.filter_csv_result_rows(source, "x", max_cell_width=2)
            self.assertEqual(csv.field_size_limit(), previous_limit)


    def test_selected_row_csv_export_preserves_destination_on_replace_failure(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_selected_csv_replace_") as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            source.write_text("id\n1\n", encoding="utf-8")
            destination = root / "selected.csv"
            destination.write_text("keep-existing", encoding="utf-8")
            with patch.object(mysql_idle.os, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaisesRegex(OSError, "simulated replace failure"):
                    mysql_idle.export_csv_result_rows(source, destination, ["id"], [0])
            self.assertEqual(destination.read_text(encoding="utf-8"), "keep-existing")
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                ["selected.csv", "source.csv"],
            )


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.offset = 0
        self.description = None
        self.rowcount = -1

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql):
        sql = sql.strip().lower()
        if sql.startswith("select synthetic"):
            self.description = (("id",), ("payload",))
            self.rows = [(i, b"x" * 1000) for i in range(1100)]
            self.offset = 0
        elif sql.startswith("select database()"):
            self.description = (("DATABASE()",),)
            self.rows = [("demo",)]
            self.offset = 0
        else:
            self.description = None
            self.rowcount = 1
            self.rows = []
            self.offset = 0

    def fetchone(self):
        batch = self.fetchmany(1)
        return batch[0] if batch else None

    def fetchmany(self, size):
        batch = self.rows[self.offset:self.offset + size]
        self.offset += len(batch)
        return batch


class FakeConnection:
    def ping(self, reconnect=False):
        return None

    def thread_id(self):
        return 456

    def cursor(self, cursorclass=None):
        return FakeCursor([])


class SplitSQLTests(unittest.TestCase):
    def test_semicolons_inside_quotes_and_comments(self):
        sql = "SELECT 'a;b'; SELECT \"x;y\"; SELECT `t;z`; -- ; ignore\nSELECT 4;"
        statements, rest = mysql_idle.split_sql(sql)
        self.assertEqual(len(statements), 4)
        self.assertEqual(rest, "")

    def test_doubled_quote_escape(self):
        statements, rest = mysql_idle.split_sql("SELECT 'it''s; fine'; SELECT 2;")
        self.assertEqual(len(statements), 2)
        self.assertEqual(statements[0], "SELECT 'it''s; fine'")
        self.assertEqual(rest, "")

    def test_incomplete_statement_is_preserved(self):
        statements, rest = mysql_idle.split_sql("SELECT 1; SELECT 'unfinished")
        self.assertEqual(statements, ["SELECT 1"])
        self.assertEqual(rest, " SELECT 'unfinished")

    def test_config_save_never_persists_password(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_config_test_") as tmp:
            target = Path(tmp) / "settings.json"
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "SAVE_HISTORY", False):
                mysql_idle.save_config({
                    "last_connection": {
                        "host": "localhost", "user": "tester", "password": "never-save-me"
                    },
                    "history": ["SELECT 1;"],
                })
            saved = target.read_text(encoding="utf-8")
            self.assertNotIn("never-save-me", saved)
            self.assertNotIn('"password"', saved)
            self.assertNotIn('"history"', saved)

    def test_legacy_settings_are_migrated_and_secret_removed(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_migrate_test_") as tmp:
            root = Path(tmp)
            legacy = root / "old.json"
            target = root / "app" / "settings.json"
            legacy.write_text(json.dumps({
                "last_connection": {
                    "host": "localhost", "user": "tester", "password": "legacy-secret",
                    "tls_verify": True,
                },
                "history": ["SELECT 1;"],
            }), encoding="utf-8")
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "LEGACY_CONFIG_PATH", legacy), patch.object(mysql_idle, "SAVE_HISTORY", False):
                cfg = mysql_idle.load_config()
            self.assertTrue(target.is_file())
            self.assertFalse(legacy.exists())
            self.assertEqual(cfg["last_connection"]["user"], "tester")
            self.assertNotIn("password", cfg["last_connection"])
            self.assertFalse(cfg["last_connection"]["tls_verify"])
            self.assertEqual(cfg["last_connection"]["tls_verify_setting_version"], 3)
            self.assertNotIn("history", cfg)
            migrated = target.read_text(encoding="utf-8")
            self.assertNotIn("legacy-secret", migrated)
            self.assertNotIn('"history"', migrated)


    def test_existing_tls_preference_migrates_once_without_overwriting_new_user_choice(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_tls_migrate_") as tmp:
            target = Path(tmp) / "settings.json"
            legacy = Path(tmp) / "missing-legacy-settings.json"
            target.write_text(json.dumps({
                "last_connection": {
                    "host": "localhost", "user": "tester", "tls_verify": True,
                    "tls_verify_setting_version": 2,
                }
            }), encoding="utf-8")
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "LEGACY_CONFIG_PATH", legacy), patch.object(mysql_idle, "SAVE_HISTORY", False):
                migrated = mysql_idle.load_config()
                self.assertFalse(migrated["last_connection"]["tls_verify"])
                self.assertEqual(migrated["last_connection"]["tls_verify_setting_version"], 3)

                # A new explicit preference is preserved after the one-time migration.
                migrated["last_connection"]["tls_verify"] = True
                mysql_idle.save_config(migrated)
                saved_again = mysql_idle.load_config()
            self.assertTrue(saved_again["last_connection"]["tls_verify"])

    def test_v2_saved_verified_tls_choice_is_reset_after_upgrade(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_tls_v2_upgrade_") as tmp:
            target = Path(tmp) / "settings.json"
            target.write_text(json.dumps({
                "last_connection": {
                    "host": "localhost", "port": 3306, "user": "root",
                    "tls_verify": True, "tls_verify_setting_version": 2,
                }
            }), encoding="utf-8")
            legacy = Path(tmp) / "missing-legacy-settings.json"
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "LEGACY_CONFIG_PATH", legacy), patch.object(mysql_idle, "SAVE_HISTORY", False):
                migrated = mysql_idle.load_config()
                self.assertFalse(migrated["last_connection"]["tls_verify"])
                self.assertEqual(migrated["last_connection"]["tls_verify_setting_version"], 3)
                saved = json.loads(target.read_text(encoding="utf-8"))
                self.assertFalse(saved["last_connection"]["tls_verify"])
                self.assertEqual(saved["last_connection"]["tls_verify_setting_version"], 3)

    def test_history_can_only_be_persisted_when_explicitly_enabled(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_history_optin_") as tmp:
            target = Path(tmp) / "settings.json"
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "SAVE_HISTORY", True):
                mysql_idle.save_config({"history": ["SELECT 1;", "SELECT 'private literal';"]})
            saved = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(saved["history"], ["SELECT 1;", "SELECT 'private literal';"])


class ConnectionProfileTests(unittest.TestCase):
    def test_experience_mode_switch_shows_exactly_one_toolbar_layout(self):
        class FakeVar:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        class FakePanel:
            def __init__(self):
                self.visible = False

            def pack_forget(self):
                self.visible = False

            def pack(self, **_kwargs):
                self.visible = True

        app = types.SimpleNamespace(
            experience_mode_var=FakeVar(),
            cfg={},
            beginner_guide_frame=FakePanel(),
            developer_toolbar=FakePanel(),
        )
        mysql_idle.MySQLIDLE.set_experience_mode(app, "developer", persist=False, announce=False)
        self.assertFalse(app.beginner_guide_frame.visible)
        self.assertTrue(app.developer_toolbar.visible)
        self.assertEqual(app.experience_mode, "developer")
        mysql_idle.MySQLIDLE.set_experience_mode(app, "beginner", persist=False, announce=False)
        self.assertTrue(app.beginner_guide_frame.visible)
        self.assertFalse(app.developer_toolbar.visible)
        self.assertEqual(app.experience_mode, "beginner")

    def test_experience_mode_normalizes_supported_and_unknown_values(self):
        self.assertEqual(mysql_idle.normalize_experience_mode("beginner"), "beginner")
        self.assertEqual(mysql_idle.normalize_experience_mode("Developer"), "developer")
        self.assertEqual(mysql_idle.normalize_experience_mode("  DEVELOPER  "), "developer")
        self.assertEqual(mysql_idle.normalize_experience_mode("expert"), "beginner")
        self.assertEqual(mysql_idle.normalize_experience_mode(None), "beginner")

    def test_experience_mode_is_persisted_as_a_supported_setting(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_experience_") as tmp:
            target = Path(tmp) / "settings.json"
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "SAVE_HISTORY", False):
                mysql_idle.save_config({"experience_mode": "developer"})
                self.assertEqual(
                    json.loads(target.read_text(encoding="utf-8"))["experience_mode"],
                    "developer",
                )
                mysql_idle.save_config({"experience_mode": "unsupported"})
                self.assertEqual(
                    json.loads(target.read_text(encoding="utf-8"))["experience_mode"],
                    "beginner",
                )

    def test_old_settings_default_to_beginner_without_changing_other_preferences(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_experience_migration_") as tmp:
            target = Path(tmp) / "settings.json"
            legacy = Path(tmp) / "missing-legacy.json"
            target.write_text(
                json.dumps({"last_connection": {"host": "localhost", "user": "root"}}),
                encoding="utf-8",
            )
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(
                mysql_idle, "LEGACY_CONFIG_PATH", legacy
            ):
                loaded = mysql_idle.load_config()
            self.assertEqual(loaded["experience_mode"], "beginner")
            self.assertEqual(loaded["last_connection"]["host"], "localhost")

    def test_profile_sanitizer_strips_passwords_and_rejects_invalid_ports(self):
        profiles = mysql_idle.sanitize_connection_profiles([
            {
                "name": "Main DB", "host": "localhost", "port": "3306",
                "user": "root", "database": "app", "password": "never-save-this",
                "tls_verify": True,
            },
            {"name": "main db", "host": "other", "port": 3306, "user": "other"},
            {"name": "Bad port", "host": "localhost", "port": 70000, "user": "root"},
            {"name": "Empty host", "host": "  ", "port": 3306, "user": "root"},
            {"name": "Not a mapping"},
        ])
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0]["name"], "Main DB")
        self.assertEqual(profiles[0]["port"], 3306)
        self.assertTrue(profiles[0]["tls_verify"])
        self.assertNotIn("password", profiles[0])

    def test_settings_save_never_persists_mysql_password_in_profiles(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_profiles_") as tmp:
            target = Path(tmp) / "settings.json"
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "SAVE_HISTORY", False):
                mysql_idle.save_config({
                    "connection_profiles": [{
                        "name": "Production", "host": "db.example", "port": 3306,
                        "user": "app_user", "database": "app", "password": "profile-secret",
                    }],
                    "last_connection": {"host": "localhost", "user": "root", "password": "last-secret"},
                })
            saved_text = target.read_text(encoding="utf-8")
            self.assertNotIn("profile-secret", saved_text)
            self.assertNotIn("last-secret", saved_text)
            self.assertNotIn('"password"', saved_text)
            saved = json.loads(saved_text)
            self.assertEqual(saved["connection_profiles"][0]["name"], "Production")
            self.assertEqual(saved["connection_profiles"][0]["port"], 3306)

    def test_bookmarks_are_bounded_and_saved_only_as_an_explicit_config_field(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_bookmarks_") as tmp:
            target = Path(tmp) / "settings.json"
            with patch.object(mysql_idle, "CONFIG_PATH", target), patch.object(mysql_idle, "SAVE_HISTORY", False):
                mysql_idle.save_config({
                    "sql_bookmarks": [
                        {"name": "Daily report", "sql": "SELECT 1;"},
                        {"name": "daily REPORT", "sql": "SELECT 2;"},
                    ]
                })
            saved = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(saved["sql_bookmarks"], [{"name": "Daily report", "sql": "SELECT 1;"}])


class ConnectionSecurityTests(unittest.TestCase):
    def test_mysql_connect_requires_verified_tls_and_forwards_ca_path(self):
        events = __import__("queue").Queue()
        worker = mysql_idle.DatabaseWorker.__new__(mysql_idle.DatabaseWorker)
        worker.events = events
        worker.conn = None
        worker.conn_info = {}
        worker.current_db = None
        worker.identifiers = set()
        worker._credentials = None
        worker.output = lambda *args, **kwargs: None
        worker._refresh_state = lambda: None
        fake_connection = types.SimpleNamespace(
            get_server_info=lambda: "8.0-test",
            close=lambda: None,
        )
        captured = {}
        with tempfile.TemporaryDirectory(prefix="mysql_idle_tls_") as tmp:
            ca_path = Path(tmp) / "mysql-ca.pem"
            ca_path.write_text("test-only CA placeholder", encoding="ascii")
            with patch.object(mysql_idle.pymysql, "connect", side_effect=lambda **kwargs: (captured.update(kwargs) or fake_connection)):
                worker._connect({
                    "host": "db.example.test",
                    "port": 3306,
                    "user": "tester",
                    "password": "test-password",
                    "database": "sample",
                    "ssl_ca": str(ca_path),
                    "tls_verify": True,
                    "autocommit": True,
                })
        self.assertTrue(captured["ssl_verify_cert"])
        self.assertTrue(captured["ssl_verify_identity"])
        self.assertEqual(captured["ssl_ca"], str(ca_path))
        self.assertTrue(worker._credentials["tls_verify"])
        self.assertEqual(worker._credentials["ssl_ca"], str(ca_path))

    def test_mysql_connect_defaults_to_certificate_optional_tls_without_ca(self):
        events = __import__("queue").Queue()
        worker = mysql_idle.DatabaseWorker.__new__(mysql_idle.DatabaseWorker)
        worker.events = events
        worker.conn = None
        worker.conn_info = {}
        worker.current_db = None
        worker.identifiers = set()
        worker._credentials = None
        worker.output = lambda *args, **kwargs: None
        worker._refresh_state = lambda: None
        fake_connection = types.SimpleNamespace(
            get_server_info=lambda: "8.0-test",
            close=lambda: None,
        )
        captured = {}
        with patch.object(mysql_idle.pymysql, "connect", side_effect=lambda **kwargs: (captured.update(kwargs) or fake_connection)):
            worker._connect({
                "host": "localhost",
                "port": 3306,
                "user": "tester",
                "password": "test-password",
                "database": None,
                # A stale optional CA path must not block the default mode.
                "ssl_ca": "/path/that/does/not/exist/mysql-ca.pem",
                "autocommit": True,
            })
        self.assertNotIn("ssl_verify_cert", captured)
        self.assertNotIn("ssl_verify_identity", captured)
        self.assertNotIn("ssl_ca", captured)
        self.assertFalse(worker._credentials["tls_verify"])


class RuntimeBootstrapTests(unittest.TestCase):
    def test_runtime_setup_creates_per_user_log_directory(self):
        logger = logging.getLogger()
        original_handlers = list(logger.handlers)
        with tempfile.TemporaryDirectory(prefix="mysql_idle_bootstrap_test_") as tmp:
            root = Path(tmp)
            try:
                with patch.object(mysql_idle, "APP_DATA_DIR", root / "app"), patch.object(mysql_idle, "LOG_DIR", root / "app" / "logs"), patch.object(mysql_idle.tempfile, "gettempdir", return_value=tmp):
                    mysql_idle.setup_runtime_environment()
                    self.assertTrue((root / "app" / "logs" / "application.log").is_file())
                    self.assertIn("Application version:", mysql_idle.runtime_diagnostics())
                    live = root / "mysql_idle_mobile_live_test"
                    stale = root / "mysql_idle_mobile_stale_test"
                    live.mkdir()
                    (live / ".owner_pid").write_text(str(os.getpid()), encoding="ascii")
                    stale.mkdir()
                    os.utime(live, (time.time() - 8 * 86400, time.time() - 8 * 86400))
                    os.utime(stale, (time.time() - 8 * 86400, time.time() - 8 * 86400))
                    mysql_idle.setup_runtime_environment()
                    self.assertTrue(live.exists(), "an active process's spool must never be deleted")
                    self.assertFalse(stale.exists(), "old unowned spools should be cleaned up")
            finally:
                # Close the test-created file handler before TemporaryDirectory cleanup (Windows).
                for handler in list(logger.handlers):
                    if handler not in original_handlers:
                        logger.removeHandler(handler)
                        handler.close()


class JSONResultExportTests(unittest.TestCase):
    def test_exports_all_rows_with_unique_keys_and_unicode(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_json_export_") as tmp:
            root = Path(tmp)
            source = root / "spool.csv"
            destination = root / "result.json"
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["duplicate", "duplicate", ""])
                writer.writerow(["1", "東京", "a,b"])
                writer.writerow(["2", "second", "line\nbreak"])
            previous_limit = csv.field_size_limit()
            exported = mysql_idle.export_csv_result_to_json(
                source, destination, ["id", "ID", None]
            )
            self.assertEqual(exported, destination)
            self.assertEqual(csv.field_size_limit(), previous_limit)
            with destination.open("r", encoding="utf-8") as handle:
                records = json.load(handle)
            self.assertEqual(records, [
                {"id": "1", "ID_2": "東京", "column_3": "a,b"},
                {"id": "2", "ID_2": "second", "column_3": "line\nbreak"},
            ])
            self.assertTrue(source.is_file(), "the source spool must remain untouched")

    def test_refuses_to_replace_the_source_spool(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_json_same_path_") as tmp:
            source = Path(tmp) / "spool.csv"
            source.write_text("id\n1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mysql_idle.export_csv_result_to_json(source, source, ["id"])
            self.assertEqual(source.read_text(encoding="utf-8"), "id\n1\n")

    def test_export_is_atomic_and_cleans_temporary_file_on_failure(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_json_failure_") as tmp:
            root = Path(tmp)
            source = root / "spool.csv"
            destination = root / "result.json"
            source.write_text("id\n1\n", encoding="utf-8")
            destination.write_text("previous-result", encoding="utf-8")
            with patch.object(mysql_idle.os, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    mysql_idle.export_csv_result_to_json(source, destination, ["id"])
            self.assertEqual(destination.read_text(encoding="utf-8"), "previous-result")
            self.assertEqual(sorted(path.name for path in root.iterdir()), ["result.json", "spool.csv"])



class XLSXResultExportTests(unittest.TestCase):
    def test_streams_full_result_as_safe_inline_string_cells(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_xlsx_export_") as tmp:
            root = Path(tmp)
            source = root / "spool.csv"
            destination = root / "result.xlsx"
            with source.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "note"])
                writer.writerow(["1", "=SUM(A1:A2)"])
                writer.writerow(["2", "東京 & <tag>\nsecond line"])
                writer.writerow(["3", "control\x01 removed"])
            previous_limit = csv.field_size_limit()
            exported = mysql_idle.export_csv_result_to_xlsx(
                source, destination, ["id", "note"]
            )
            self.assertEqual(exported, destination)
            self.assertEqual(csv.field_size_limit(), previous_limit)
            with zipfile.ZipFile(destination) as workbook:
                self.assertIsNone(workbook.testzip())
                sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
            namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            rows = sheet.findall(".//x:sheetData/x:row", namespace)
            self.assertEqual(len(rows), 4)
            cells = rows[1].findall("x:c", namespace)
            self.assertEqual(cells[1].attrib["t"], "inlineStr")
            self.assertEqual(cells[1].findtext("x:is/x:t", namespaces=namespace), "=SUM(A1:A2)")
            third_row = rows[2].findall("x:c", namespace)
            self.assertEqual(
                third_row[1].findtext("x:is/x:t", namespaces=namespace),
                "東京 & <tag>\nsecond line",
            )
            fourth_row = rows[3].findall("x:c", namespace)
            self.assertEqual(
                fourth_row[1].findtext("x:is/x:t", namespaces=namespace),
                "control removed",
            )
            self.assertTrue(source.is_file(), "the CSV result spool must remain untouched")

    def test_excel_column_names_and_limits(self):
        self.assertEqual(mysql_idle._xlsx_column_name(1), "A")
        self.assertEqual(mysql_idle._xlsx_column_name(26), "Z")
        self.assertEqual(mysql_idle._xlsx_column_name(27), "AA")
        self.assertEqual(mysql_idle._xlsx_column_name(16384), "XFD")
        with self.assertRaises(ValueError):
            mysql_idle._xlsx_column_name(16385)

    def test_oversized_cell_preserves_existing_destination_and_cleans_temp(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_xlsx_limit_") as tmp:
            root = Path(tmp)
            source = root / "spool.csv"
            destination = root / "result.xlsx"
            with source.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["value"])
                writer.writerow(["x" * 32768])
            destination.write_text("previous-result", encoding="utf-8")
            with self.assertRaises(ValueError):
                mysql_idle.export_csv_result_to_xlsx(source, destination, ["value"])
            self.assertEqual(destination.read_text(encoding="utf-8"), "previous-result")
            self.assertEqual(sorted(path.name for path in root.iterdir()), ["result.xlsx", "spool.csv"])



class ResultComparisonTests(unittest.TestCase):
    def _make_result(self, root, name, columns, rows):
        path = root / name
        with path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(columns)
            writer.writerows(rows)
        return {"columns": columns, "row_count": len(rows), "path": str(path)}

    def test_keyed_comparison_identifies_changed_added_removed_and_column_order(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_result_compare_") as tmp:
            root = Path(tmp)
            reference = self._make_result(
                root, "reference.csv", ["id", "name", "score"],
                [["1", "Ada", "10"], ["2", "Lin", "20"], ["3", "Sam", "30"]],
            )
            current = self._make_result(
                root, "current.csv", ["score", "name", "id"],
                [["11", "Ada", "1"], ["20", "Lin", "2"], ["40", "Dee", "4"]],
            )
            report = compare_result_spools(reference, current, ["id"])
            self.assertEqual(report["reference_rows"], 3)
            self.assertEqual(report["current_rows"], 3)
            self.assertEqual(report["changed"], 1)
            self.assertEqual(report["added"], 1)
            self.assertEqual(report["removed"], 1)
            self.assertEqual(report["ambiguous_keys"], 0)
            changes = {item["change"]: item for item in report["details"]}
            self.assertIn('"id": "1"', changes["Changed"]["key"])
            self.assertIn('"score": "10"', changes["Changed"]["before"])
            self.assertIn('"score": "11"', changes["Changed"]["after"])

    def test_exact_row_comparison_is_order_independent_and_preserves_duplicates(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_multiset_compare_") as tmp:
            root = Path(tmp)
            reference = self._make_result(
                root, "reference.csv", ["id", "label"],
                [["1", "A"], ["2", "B"], ["2", "B"]],
            )
            current = self._make_result(
                root, "current.csv", ["label", "id"],
                [["B", "2"], ["C", "3"], ["B", "2"]],
            )
            report = compare_result_spools(reference, current)
            self.assertEqual(report["added"], 1)
            self.assertEqual(report["removed"], 1)
            self.assertEqual(report["changed"], 0)
            self.assertEqual(report["ambiguous_keys"], 0)

    def test_non_unique_keys_fall_back_to_exact_row_deltas(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_ambiguous_key_") as tmp:
            root = Path(tmp)
            reference = self._make_result(
                root, "reference.csv", ["id", "value"],
                [["1", "A"], ["1", "B"]],
            )
            current = self._make_result(
                root, "current.csv", ["id", "value"],
                [["1", "A"], ["1", "C"]],
            )
            report = compare_result_spools(reference, current, ["id"])
            self.assertEqual(report["changed"], 0)
            self.assertEqual(report["added"], 1)
            self.assertEqual(report["removed"], 1)
            self.assertEqual(report["ambiguous_keys"], 1)

    def test_duplicate_key_on_one_side_alone_is_reported_as_ambiguous(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_one_sided_ambiguous_key_") as tmp:
            root = Path(tmp)
            reference = self._make_result(
                root, "reference.csv", ["id", "value"], [["1", "A"], ["1", "B"]]
            )
            current = self._make_result(
                root, "current.csv", ["id", "value"], [["2", "C"]]
            )
            report = compare_result_spools(reference, current, ["id"])
            self.assertEqual(report["ambiguous_keys"], 1)
            self.assertEqual(report["added"], 1)
            self.assertEqual(report["removed"], 2)

    def test_schema_addition_is_reported_as_changed_for_a_unique_key(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_schema_compare_") as tmp:
            root = Path(tmp)
            reference = self._make_result(
                root, "reference.csv", ["id", "name"], [["1", "Ada"]]
            )
            current = self._make_result(
                root, "current.csv", ["id", "name", "status"], [["1", "Ada", "active"]]
            )
            report = compare_result_spools(reference, current, ["id"])
            self.assertEqual(report["added_columns"], ["status"])
            self.assertEqual(report["removed_columns"], [])
            self.assertEqual(report["changed"], 1)

    def test_duplicate_column_labels_are_rejected_to_avoid_ambiguous_alignment(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_duplicate_columns_") as tmp:
            root = Path(tmp)
            reference = self._make_result(root, "reference.csv", ["id", "id"], [["1", "2"]])
            current = self._make_result(root, "current.csv", ["id", "id"], [["1", "3"]])
            with self.assertRaisesRegex(ValueError, "duplicate column labels"):
                compare_result_spools(reference, current)

    def test_streams_all_difference_groups_to_csv_when_ui_details_are_capped(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_compare_csv_") as tmp:
            root = Path(tmp)
            reference = self._make_result(
                root, "reference.csv", ["id"], [["1"], ["2"], ["3"]]
            )
            current = self._make_result(
                root, "current.csv", ["id"], [["4"]]
            )
            details_path = root / "all-differences.csv"
            report = compare_result_spools(
                reference, current, max_details=1, details_csv_path=details_path
            )
            self.assertEqual(report["detail_groups"], 4)
            self.assertEqual(len(report["details"]), 1)
            self.assertEqual(report["details_truncated"], 3)
            self.assertEqual(report["details_path"], str(details_path))
            with details_path.open("r", newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 4)
            self.assertEqual(sum(int(row["Count"]) for row in rows if row["Change"] == "Removed"), 3)
            self.assertEqual(sum(int(row["Count"]) for row in rows if row["Change"] == "Added"), 1)

    def test_detail_export_preserves_destination_and_cleans_temp_on_replace_failure(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_compare_csv_failure_") as tmp:
            root = Path(tmp)
            reference = self._make_result(root, "reference.csv", ["id"], [["1"]])
            current = self._make_result(root, "current.csv", ["id"], [["2"]])
            details_path = root / "all-differences.csv"
            details_path.write_text("previous-report", encoding="utf-8")
            with patch.object(result_comparison.os, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    compare_result_spools(
                        reference, current, details_csv_path=details_path
                    )
            self.assertEqual(details_path.read_text(encoding="utf-8"), "previous-report")
            self.assertEqual(
                sorted(path.name for path in root.iterdir()),
                ["all-differences.csv", "current.csv", "reference.csv"],
            )

    def test_detail_export_cannot_overwrite_either_result_spool(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_compare_csv_source_") as tmp:
            root = Path(tmp)
            reference = self._make_result(root, "reference.csv", ["id"], [["1"]])
            current = self._make_result(root, "current.csv", ["id"], [["2"]])
            with self.assertRaisesRegex(ValueError, "must differ"):
                compare_result_spools(
                    reference, current, details_csv_path=reference["path"]
                )
            self.assertTrue(Path(reference["path"]).is_file())

    def test_detail_limit_does_not_change_aggregate_counts(self):
        with tempfile.TemporaryDirectory(prefix="mysql_idle_compare_detail_limit_") as tmp:
            root = Path(tmp)
            reference = self._make_result(
                root, "reference.csv", ["id"], [["1"], ["2"], ["3"]]
            )
            current = self._make_result(
                root, "current.csv", ["id"], [["4"], ["5"], ["6"]]
            )
            report = compare_result_spools(reference, current, max_details=2)
            self.assertEqual(report["added"], 3)
            self.assertEqual(report["removed"], 3)
            self.assertEqual(len(report["details"]), 2)
            self.assertEqual(report["details_truncated"], 4)



class ResultStreamingTests(unittest.TestCase):
    def test_result_is_spooled_and_preview_is_bounded(self):
        events = __import__("queue").Queue()
        worker = mysql_idle.DatabaseWorker.__new__(mysql_idle.DatabaseWorker)
        worker.events = events
        worker.conn = FakeConnection()
        worker.conn_info = {"host": "localhost", "port": 3306, "user": "tester"}
        worker.current_db = "demo"
        worker.identifiers = set()
        worker._credentials = None
        worker._active_lock = __import__("threading").Lock()
        worker._active_thread_id = None
        with tempfile.TemporaryDirectory(prefix="mysql_idle_test_") as tmp:
            worker._temp_dir = types.SimpleNamespace(name=tmp)
            self.assertTrue(worker._execute_statement("SELECT synthetic"))
            kind, columns, preview, count, elapsed, path = events.get_nowait()
            self.assertEqual(kind, "result")
            self.assertEqual(columns, ["id", "payload"])
            self.assertEqual(count, 1100)
            self.assertEqual(len(preview), mysql_idle.MAX_DISPLAY_ROWS)
            self.assertLessEqual(len(preview[0][1]), mysql_idle.MAX_CELL_WIDTH)
            self.assertTrue(os.path.exists(path))
            with open(path, "r", newline="", encoding="utf-8-sig") as fh:
                reader = csv.reader(fh)
                header = next(reader)
                rows = list(reader)
            self.assertEqual(header, columns)
            self.assertEqual(len(rows), 1100)
            self.assertEqual(len(rows[0][1]), 1000)  # full data remains exportable


class QueryBatchOutcomeTests(unittest.TestCase):
    class AllowGovernor:
        @staticmethod
        def _digest(statement):
            return str(statement)

        @staticmethod
        def check_sql(statement, externally_approved=False):
            return {"decision": "allow", "reason": "", "risk": "low"}

        @staticmethod
        def fingerprint(statement):
            return "test-fingerprint"

    class DenyGovernor(AllowGovernor):
        @staticmethod
        def check_sql(statement, externally_approved=False):
            return {"decision": "block", "reason": "test policy block", "risk": "high"}

    def make_worker(self, execute):
        worker = mysql_idle.DatabaseWorker.__new__(mysql_idle.DatabaseWorker)
        worker.conn = object()
        worker.governor = self.AllowGovernor()
        worker.output = lambda *args, **kwargs: None
        worker._execute_statement = execute
        return worker

    def test_statement_start_guard_prevents_dispatch_after_cancel_is_accepted(self):
        worker = mysql_idle.DatabaseWorker.__new__(mysql_idle.DatabaseWorker)
        worker.conn = FakeConnection()
        worker._active_lock = __import__("threading").Lock()
        worker._active_thread_id = None
        worker._active_workspace_request_id = "workspace-guard"
        worker._cancelled_workspace_request_id = "workspace-guard"
        worker.output = lambda *args, **kwargs: None
        executed = []
        class RecordingCursor(FakeCursor):
            def execute(self, sql):
                executed.append(sql)
                super().execute(sql)
        class RecordingConnection(FakeConnection):
            def cursor(self, cursorclass=None):
                return RecordingCursor([])
        worker.conn = RecordingConnection()
        self.assertFalse(worker._execute_statement("UPDATE important SET value = 1"))
        self.assertEqual(executed, [])
        self.assertIsNone(worker._active_thread_id)

    def test_workspace_cancel_stops_remaining_batch_statements(self):
        worker = self.make_worker(lambda _statement: True)
        worker._active_lock = __import__("threading").Lock()
        worker._active_workspace_request_id = "workspace-test"
        worker._cancelled_workspace_request_id = None
        calls = []
        def execute(statement):
            calls.append(statement)
            if statement == "SELECT 1":
                with worker._active_lock:
                    worker._cancelled_workspace_request_id = "workspace-test"
            return True
        worker._execute_statement = execute
        result = worker._run_query_batch(
            ["SELECT 1", "UPDATE t SET value = 2", "SELECT 3"], stop_on_error=True
        )
        self.assertFalse(result["success"])
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["completed"], 1)
        self.assertEqual(result["total"], 3)
        self.assertEqual(calls, ["SELECT 1"])

    def test_query_batch_reports_success_count_and_elapsed_time(self):
        worker = self.make_worker(lambda _statement: True)
        result = worker._run_query_batch(["SELECT 1", "SELECT 2"], stop_on_error=True)
        self.assertTrue(result["success"])
        self.assertEqual(result["completed"], 2)
        self.assertEqual(result["total"], 2)
        self.assertGreaterEqual(result["elapsed"], 0.0)

    def test_query_batch_reports_partial_failure_without_claiming_success(self):
        calls = []
        def execute(statement):
            calls.append(statement)
            return statement != "SELECT fail"
        worker = self.make_worker(execute)
        result = worker._run_query_batch(
            ["SELECT 1", "SELECT fail", "SELECT 3"], stop_on_error=True
        )
        self.assertFalse(result["success"])
        self.assertEqual(result["completed"], 1)
        self.assertEqual(result["total"], 3)
        self.assertEqual(calls, ["SELECT 1", "SELECT fail"])

    def test_query_batch_policy_block_returns_failed_outcome_without_execution(self):
        worker = self.make_worker(lambda _statement: self.fail("blocked SQL must not execute"))
        worker.governor = self.DenyGovernor()
        result = worker._run_query_batch(["DROP TABLE important"], stop_on_error=True)
        self.assertFalse(result["success"])
        self.assertEqual(result["completed"], 0)
        self.assertEqual(result["total"], 1)

    def test_query_batch_reports_disconnected_state(self):
        worker = self.make_worker(lambda _statement: self.fail("disconnected SQL must not execute"))
        worker.conn = None
        result = worker._run_query_batch(["SELECT 1"])
        self.assertFalse(result["success"])
        self.assertEqual(result["completed"], 0)
        self.assertEqual(result["total"], 1)




class WorkspaceQueryCancellationTests(unittest.TestCase):
    def make_worker(self, active_request_id="workspace-7", thread_id=4321):
        worker = mysql_idle.DatabaseWorker.__new__(mysql_idle.DatabaseWorker)
        worker._active_lock = __import__("threading").Lock()
        worker._active_thread_id = thread_id
        worker._active_workspace_request_id = active_request_id
        worker._cancelled_workspace_request_id = None
        worker._credentials = {
            "host": "localhost", "port": 3306, "user": "tester",
            "password": "test-only", "tls_verify": False,
        }
        worker.output = lambda *args, **kwargs: None
        emitted = []
        worker.emit = lambda *event: emitted.append(event)
        return worker, emitted

    def test_stale_workspace_cancel_never_targets_a_different_active_request(self):
        worker, emitted = self.make_worker(active_request_id="workspace-8")
        with patch.object(mysql_idle.pymysql, "connect", side_effect=AssertionError("must not connect")):
            worker._cancel_active_query(False, "workspace-7")
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0][0], "workspace_query_cancel_result")
        self.assertEqual(emitted[0][1:], (
            "workspace-7", False,
            "The selected workspace query is no longer active; no other query was cancelled.",
        ))

    def test_matching_workspace_without_active_statement_reports_safe_noop(self):
        worker, emitted = self.make_worker(active_request_id="workspace-7", thread_id=None)
        with patch.object(mysql_idle.pymysql, "connect", side_effect=AssertionError("must not connect")):
            worker._cancel_active_query(False, "workspace-7")
        self.assertEqual(emitted[0][0], "workspace_query_cancel_result")
        self.assertIs(emitted[0][2], True)
        self.assertIn("remaining statements", emitted[0][3])
        self.assertEqual(worker._cancelled_workspace_request_id, "workspace-7")

    def test_matching_workspace_sends_kill_query_to_the_active_thread(self):
        worker, emitted = self.make_worker()
        statements = []
        class FakeCursor:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def execute(self, statement):
                statements.append(statement)
        closed = []
        class FakeControlConnection:
            def cursor(self):
                return FakeCursor()
            def close(self):
                closed.append(True)
        with patch.object(mysql_idle.pymysql, "connect", return_value=FakeControlConnection()):
            worker._cancel_active_query(False, "workspace-7")
        self.assertEqual(statements, ["KILL QUERY 4321"])
        self.assertEqual(closed, [True])
        self.assertEqual(emitted[0][0], "workspace_query_cancel_result")
        self.assertEqual(emitted[0][1], "workspace-7")
        self.assertIs(emitted[0][2], True)
        self.assertIn("remaining", emitted[0][3])
        self.assertEqual(worker._cancelled_workspace_request_id, "workspace-7")


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Regression checks for Tk widget configuration values that previously crashed startup."""

import ast
from pathlib import Path
import unittest


class TkLayoutConfigurationTests(unittest.TestCase):
    def test_sql_console_frame_uses_pack_for_asymmetric_vertical_spacing(self):
        source_path = Path(__file__).with_name("mysql_idle.py")
        tree = ast.parse(source_path.read_text(encoding="utf-8"))

        build_ui = None
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == "MySQLIDLE":
                build_ui = next(
                    (
                        member for member in node.body
                        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and member.name == "build_ui"
                    ),
                    None,
                )
                break

        self.assertIsNotNone(build_ui, "MySQLIDLE.build_ui must exist")
        frame_constructor = None
        frame_pack = None
        for node in ast.walk(build_ui):
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "frame"
                for target in node.targets
            ):
                value = node.value
                if (
                    isinstance(value, ast.Call)
                    and isinstance(value.func, ast.Attribute)
                    and isinstance(value.func.value, ast.Name)
                    and value.func.value.id == "tk"
                    and value.func.attr == "Frame"
                ):
                    frame_constructor = value
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "frame"
                and node.func.attr == "pack"
            ):
                frame_pack = node

        self.assertIsNotNone(frame_constructor, "SQL console frame constructor must exist")
        self.assertIsNotNone(frame_pack, "SQL console frame must be geometry-managed")

        widget_pady = next(
            (keyword.value for keyword in frame_constructor.keywords if keyword.arg == "pady"),
            None,
        )
        pack_pady = next(
            (keyword.value for keyword in frame_pack.keywords if keyword.arg == "pady"),
            None,
        )

        self.assertIsNotNone(widget_pady, "Tk frame should define scalar widget padding")
        self.assertFalse(
            isinstance(widget_pady, (ast.Tuple, ast.List)),
            "tk.Frame(pady=...) accepts one distance, not a tuple of distances",
        )
        self.assertIsInstance(
            pack_pady,
            ast.Tuple,
            "Asymmetric outer spacing belongs in frame.pack(pady=(top, bottom))",
        )


if __name__ == "__main__":
    unittest.main()

"""Regression tests for recoverable Tk startup callback failures."""

import unittest
from unittest.mock import patch

import mysql_idle


class _FakeRoot:
    def __init__(self):
        self.callbacks = []
        self.visible = False
        self.lifted = False
        self.destroyed = False

    def after_idle(self, callback):
        self.callbacks.append(callback)

    def deiconify(self):
        self.visible = True

    def lift(self):
        self.lifted = True

    def withdraw(self):
        self.visible = False

    def winfo_viewable(self):
        return self.visible

    def destroy(self):
        self.destroyed = True


class _FakeValue:
    def __init__(self):
        self.value = ""

    def set(self, value):
        self.value = value


class _FakeApp:
    def __init__(self, results, *, authenticated=False):
        self.results = list(results)
        self.master_authenticated = authenticated
        self.hint_var = _FakeValue()
        self.status_updates = 0
        self.closed = False

    def startup_authenticate(self):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def update_status(self):
        self.status_updates += 1

    def on_close(self):
        self.closed = True


class StartupCallbackRecoveryTests(unittest.TestCase):
    def test_unverified_startup_error_offers_retry_without_closing(self):
        root = _FakeRoot()
        app = _FakeApp([RuntimeError("dialog creation failed"), True])

        with patch.object(mysql_idle.messagebox, "askretrycancel", return_value=True) as prompt:
            result = mysql_idle._run_startup_authentication(app, root)

        self.assertFalse(result)
        prompt.assert_called_once()
        self.assertEqual(len(root.callbacks), 1)
        self.assertFalse(app.closed)

        self.assertTrue(root.callbacks.pop(0)())
        self.assertFalse(app.closed)
        self.assertFalse(root.visible)

    def test_authenticated_startup_error_recovers_to_workspace(self):
        root = _FakeRoot()
        app = _FakeApp([RuntimeError("credential reconnect failed")], authenticated=True)

        with patch.object(mysql_idle.messagebox, "showerror") as prompt:
            result = mysql_idle._run_startup_authentication(app, root)

        self.assertFalse(result)
        self.assertTrue(root.visible)
        self.assertTrue(root.lifted)
        self.assertIn("recovery mode", app.hint_var.value)
        self.assertEqual(app.status_updates, 1)
        self.assertFalse(app.closed)
        prompt.assert_called_once()

    def test_authenticated_recovery_survives_secondary_ui_errors(self):
        root = _FakeRoot()
        app = _FakeApp([RuntimeError("credential reconnect failed")], authenticated=True)
        app.update_status = lambda: (_ for _ in ()).throw(RuntimeError("status refresh failed"))

        with patch.object(
            mysql_idle.messagebox, "showerror",
            side_effect=RuntimeError("Tk message box is unavailable"),
        ):
            result = mysql_idle._run_startup_authentication(app, root)

        self.assertFalse(result)
        self.assertTrue(root.visible)
        self.assertTrue(root.lifted)
        self.assertFalse(app.closed)

    def test_fatal_startup_error_uses_existing_root(self):
        root = _FakeRoot()

        with (
            patch.object(mysql_idle.tk, "Tk", side_effect=AssertionError("second Tk root")),
            patch.object(mysql_idle.messagebox, "showerror") as prompt,
        ):
            mysql_idle._show_startup_error("Startup failure", "Constructor failed", parent=root)

        prompt.assert_called_once_with("Startup failure", "Constructor failed", parent=root)
        self.assertFalse(root.destroyed)

    def test_temporary_error_root_is_destroyed_when_dialog_fails(self):
        temp_root = _FakeRoot()

        with (
            patch.object(mysql_idle.tk, "Tk", return_value=temp_root),
            patch.object(
                mysql_idle.messagebox, "showerror",
                side_effect=RuntimeError("dialog backend failed"),
            ),
        ):
            mysql_idle._show_startup_error("Startup failure", "Cannot show window")

        self.assertTrue(temp_root.destroyed)

    def test_unverified_startup_error_exits_cleanly_when_retry_is_declined(self):
        root = _FakeRoot()
        app = _FakeApp([RuntimeError("unlock window failed")])

        with patch.object(mysql_idle.messagebox, "askretrycancel", return_value=False):
            result = mysql_idle._run_startup_authentication(app, root)

        self.assertFalse(result)
        self.assertTrue(app.closed)
        self.assertFalse(root.visible)



    def test_startup_connection_error_dialog_failure_reveals_authenticated_workspace(self):
        root = _FakeRoot()
        app = object.__new__(mysql_idle.MySQLIDLE)
        app._closing = False
        app._startup_reveal_pending = True
        app.connected = False
        app._pending_startup_connect_error = "MySQL server is unavailable"
        app._startup_retry_defaults = {"host": "localhost"}
        app.root = root
        app.hint_var = _FakeValue()
        app.update_status = lambda: setattr(app, "status_refreshed", True)
        app.connect_dialog = lambda **kwargs: None

        with (
            patch.object(
                mysql_idle.messagebox, "showerror",
                side_effect=RuntimeError("Tk message box backend failed"),
            ),
            patch.object(mysql_idle.logging, "exception"),
        ):
            mysql_idle.MySQLIDLE._handle_startup_connection_failure(app)

        self.assertTrue(root.visible)
        self.assertTrue(root.lifted)
        self.assertIn("File → Connect", app.hint_var.value)
        self.assertTrue(app.status_refreshed)
        self.assertFalse(app._startup_reveal_pending)

    def test_startup_connection_retry_scheduling_failure_reveals_workspace(self):
        root = _FakeRoot()
        root.after_idle = lambda callback: (_ for _ in ()).throw(RuntimeError("Tk is closing"))
        app = object.__new__(mysql_idle.MySQLIDLE)
        app._closing = False
        app._startup_reveal_pending = True
        app.connected = False
        app._pending_startup_connect_error = "Access denied"
        app._startup_retry_defaults = {"user": "root"}
        app.root = root
        app.hint_var = _FakeValue()
        app.update_status = lambda: setattr(app, "status_refreshed", True)
        app.connect_dialog = lambda **kwargs: None

        with (
            patch.object(mysql_idle.messagebox, "showerror"),
            patch.object(mysql_idle.logging, "exception"),
        ):
            mysql_idle.MySQLIDLE._handle_startup_connection_failure(app)

        self.assertTrue(root.visible)
        self.assertTrue(root.lifted)
        self.assertIn("File → Connect", app.hint_var.value)
        self.assertTrue(app.status_refreshed)


    def test_startup_retry_dialog_construction_failure_reveals_workspace(self):
        root = _FakeRoot()
        app = object.__new__(mysql_idle.MySQLIDLE)
        app._closing = False
        app._startup_reveal_pending = True
        app.connected = False
        app._pending_startup_connect_error = "MySQL server is unavailable"
        app._startup_retry_defaults = {"host": "localhost"}
        app.root = root
        app.hint_var = _FakeValue()
        app.update_status = lambda: setattr(app, "status_refreshed", True)
        app.connect_dialog = lambda **kwargs: (_ for _ in ()).throw(RuntimeError("dialog construction failed"))

        with (
            patch.object(mysql_idle.messagebox, "showerror") as prompt,
            patch.object(mysql_idle.logging, "exception"),
        ):
            mysql_idle.MySQLIDLE._handle_startup_connection_failure(app)
            self.assertEqual(len(root.callbacks), 1)
            root.callbacks.pop(0)()

        self.assertTrue(root.visible)
        self.assertTrue(root.lifted)
        self.assertIn("File → Connect", app.hint_var.value)
        self.assertTrue(app.status_refreshed)
        self.assertEqual(prompt.call_count, 2)


    def test_global_callback_error_reveals_authenticated_hidden_workspace(self):
        root = _FakeRoot()
        app = object.__new__(mysql_idle.MySQLIDLE)
        app.root = root
        app.master_authenticated = True
        app.hint_var = _FakeValue()
        app.update_status = lambda: setattr(app, "status_refreshed", True)

        with (
            patch.object(mysql_idle.logging, "error"),
            patch.object(mysql_idle.messagebox, "showerror"),
        ):
            app.report_callback_exception(RuntimeError, RuntimeError("callback failed"), None)

        self.assertTrue(root.visible)
        self.assertTrue(root.lifted)
        self.assertIn("workspace is available", app.hint_var.value)
        self.assertTrue(app.status_refreshed)

    def test_global_callback_error_does_not_reveal_workspace_before_authentication(self):
        root = _FakeRoot()
        app = object.__new__(mysql_idle.MySQLIDLE)
        app.root = root
        app.master_authenticated = False
        app.hint_var = _FakeValue()
        app.update_status = lambda: setattr(app, "status_refreshed", True)

        with (
            patch.object(mysql_idle.logging, "error"),
            patch.object(mysql_idle.messagebox, "showerror"),
        ):
            app.report_callback_exception(RuntimeError, RuntimeError("unlock callback failed"), None)

        self.assertFalse(root.visible)
        self.assertFalse(root.lifted)
        self.assertFalse(hasattr(app, "status_refreshed"))

    def test_global_callback_error_reporter_swallows_non_tcl_dialog_errors(self):
        root = _FakeRoot()
        app = object.__new__(mysql_idle.MySQLIDLE)
        app.root = root
        app.master_authenticated = False

        with (
            patch.object(mysql_idle.logging, "error"),
            patch.object(mysql_idle.logging, "exception"),
            patch.object(
                mysql_idle.messagebox, "showerror",
                side_effect=RuntimeError("dialog backend failure"),
            ),
        ):
            app.report_callback_exception(RuntimeError, RuntimeError("callback failed"), None)

if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Tests for shared Windows/Android master-password storage."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import password_auth


class CredentialVaultTests(unittest.TestCase):
    def credentials(self):
        return {
            "host": "127.0.0.1",
            "port": 3307,
            "user": "app_user",
            "password": "MySQL account secret with symbols !@#",
            "database": "inventory",
            "ssl_ca": "",
            "tls_verify": False,
        }

    def test_mysql_credentials_round_trip_under_master_password(self):
        master = "A sufficiently strong master password"
        credentials = self.credentials()
        record, key, salt = password_auth.encrypt_mysql_credentials(master, credentials)
        self.assertNotIn(credentials["password"], json.dumps(record))
        self.assertNotIn(master, json.dumps(record))
        restored, restored_key, restored_salt = password_auth.decrypt_mysql_credentials(master, record)
        self.assertEqual(restored, credentials)
        self.assertEqual(restored_key, key)
        self.assertEqual(restored_salt, salt)

    def test_vault_is_saved_atomically_and_loaded_without_plaintext(self):
        master = "Persistent master password for the vault"
        credentials = self.credentials()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mysql_credentials.enc"
            record, _key, _salt = password_auth.encrypt_mysql_credentials(master, credentials)
            password_auth.save_encrypted_mysql_credentials(path, record)
            stored_text = path.read_text(encoding="utf-8")
            self.assertNotIn(credentials["password"], stored_text)
            self.assertNotIn(master, stored_text)
            restored, _restored_key, _restored_salt = (
                password_auth.load_encrypted_mysql_credentials(path, master)
            )
            self.assertEqual(restored, credentials)
            self.assertIsNone(
                password_auth.load_encrypted_mysql_credentials(Path(tmp) / "missing.enc", master)
            )
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_wrong_master_password_and_ciphertext_tampering_fail_closed(self):
        master = "A master password used for credential vault"
        record, _key, _salt = password_auth.encrypt_mysql_credentials(master, self.credentials())
        with self.assertRaisesRegex(ValueError, "could not be authenticated"):
            password_auth.decrypt_mysql_credentials("a different master password", record)

        tampered = dict(record)
        encoded = tampered["ciphertext"]
        tampered["ciphertext"] = ("A" if encoded[0] != "A" else "B") + encoded[1:]
        with self.assertRaises(ValueError):
            password_auth.decrypt_mysql_credentials(master, tampered)

    def test_credential_vault_rejects_unbounded_or_malformed_connection_fields(self):
        invalid = self.credentials()
        invalid["host"] = ""
        with self.assertRaisesRegex(ValueError, "host"):
            password_auth.encrypt_mysql_credentials("A sufficiently strong master password", invalid)

        invalid = self.credentials()
        invalid["port"] = True
        with self.assertRaisesRegex(ValueError, "port"):
            password_auth.encrypt_mysql_credentials("A sufficiently strong master password", invalid)

        invalid = self.credentials()
        invalid["password"] = "x" * 4097
        with self.assertRaisesRegex(ValueError, "password"):
            password_auth.encrypt_mysql_credentials("A sufficiently strong master password", invalid)

    def test_explicit_local_reset_can_preserve_encrypted_vault_backup(self):
        master = "A sufficiently strong password for backup"
        credentials = self.credentials()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mysql_credentials.enc"
            record, _key, _salt = password_auth.encrypt_mysql_credentials(master, credentials)
            password_auth.save_encrypted_mysql_credentials(path, record)
            original = path.read_bytes()
            backup = password_auth.backup_encrypted_mysql_credentials(path)
            self.assertFalse(path.exists())
            self.assertIsNotNone(backup)
            self.assertEqual(backup.read_bytes(), original)
            self.assertIsNone(password_auth.backup_encrypted_mysql_credentials(path))


class PasswordAuthTests(unittest.TestCase):
    def test_password_record_verifies_without_storing_plaintext(self):
        password = "This is a test master password!"
        record = password_auth.create_password_record(password)
        self.assertTrue(password_auth.verify_password(password, record))
        self.assertFalse(password_auth.verify_password("a different password", record))
        self.assertNotIn(password, json.dumps(record))
        self.assertTrue(password_auth.is_password_record(record))

    def test_creation_rejects_weak_or_oversized_passwords(self):
        with self.assertRaises(ValueError):
            password_auth.create_password_record("short")
        with self.assertRaises(ValueError):
            password_auth.create_password_record("p" * (password_auth.MAX_PASSWORD_LENGTH + 1))

    def test_verification_fails_closed_for_malformed_records(self):
        self.assertFalse(password_auth.verify_password("correct password", None))
        record = password_auth.create_password_record("a sufficiently long password")
        tampered = dict(record, iterations=10_000_000_000)
        self.assertFalse(password_auth.verify_password("a sufficiently long password", tampered))
        tampered = dict(record, digest="00")
        self.assertFalse(password_auth.verify_password("a sufficiently long password", tampered))

    def test_verifier_is_saved_atomically_and_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master_password.json"
            password = "Persistent master password"
            saved = password_auth.save_password_record(path, password)
            loaded = password_auth.load_password_record(path)
            self.assertEqual(loaded, saved)
            self.assertTrue(password_auth.verify_password(password, loaded))
            self.assertNotIn(password, path.read_text(encoding="utf-8"))
            self.assertIsNone(password_auth.load_password_record(Path(tmp) / "missing.json"))

    def test_explicit_reset_backs_up_verifier_without_plaintext(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master_password.json"
            password_auth.save_password_record(path, "A sufficiently strong master password")
            backup = password_auth.backup_password_record(path)
            self.assertFalse(path.exists())
            self.assertIsNotNone(backup)
            self.assertTrue(backup.is_file())
            self.assertTrue(password_auth.verify_password(
                "A sufficiently strong master password",
                password_auth.load_password_record(backup),
            ))
            self.assertIsNone(password_auth.backup_password_record(path))

    def test_corrupt_existing_file_does_not_trigger_first_run_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "master_password.json"
            path.write_text('{"password":"plaintext"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                password_auth.load_password_record(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)

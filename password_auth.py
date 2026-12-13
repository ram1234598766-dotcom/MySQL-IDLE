"""Master-password hashing and storage for MySQL IDLE.

The password itself is never persisted. Only a salted PBKDF2-HMAC-SHA256
verifier is stored in the current Windows user's application-data directory.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from typing import (
    Any,
    Dict,
    Mapping,
    Sequence,
    TypeVar,
    Generic,
    overload,
    Literal,
)

# ---------------------------------------------------------------------------
# Algorithm constants
# ---------------------------------------------------------------------------

ALGORITHM = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 600_000
MIN_ITERATIONS = 200_000
MAX_ITERATIONS = 1_000_000
SALT_BYTES = 16
DIGEST_BYTES = 32

# Password length enforcement
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 1024

# Version tracking for future-proofing
RECORD_VERSION = 1

T = TypeVar("T", bound="PasswordRecord")


# ---------------------------------------------------------------------------
# Password record data class / type
# ---------------------------------------------------------------------------

class PasswordRecord(Dict[str, Any]):
    """Immutable-like wrapper for a password verifier record.

    This class wraps a dict representing a password verifier record and
    provides validation methods. The raw password is never stored; only
    the salted hash verifier is persisted.

    Attributes
    ----------
    version : int
        The record version (always 1 for now).
    algorithm : str
        The hashing algorithm name ("pbkdf2_sha256").
    iterations : int
        The number of PBKDF2 iterations used (between MIN_ITERATIONS and
        MAX_ITERATIONS).
    salt : bytes
        The salt bytes (16 bytes).
    digest : bytes
        The PBKDF2-derived key (32 bytes).
    """

    __slots__ = ()

    def __init__(self, version: int, algorithm: str, iterations: int,
                 salt: bytes, digest: bytes) -> None:
        super().__init__({
            "version": version,
            "algorithm": algorithm,
            "iterations": iterations,
            "salt": salt.hex(),
            "digest": digest.hex(),
        })

    @property
    def version(self) -> int:
        return self["version"]

    @property
    def algorithm(self) -> str:
        return self["algorithm"]

    @property
    def iterations(self) -> int:
        return self["iterations"]

    @property
    def salt(self) -> bytes:
        return bytes.fromhex(self["salt"])

    @property
    def digest(self) -> bytes:
        return bytes.fromhex(self["digest"])

    def verify(self, password: str) -> bool:
        """Verify a candidate password against this record.

        Uses constant-time comparison to prevent timing attacks.

        Parameters
        ----------
        password : str
            The plaintext password to verify.

        Returns
        -------
        bool
            True if the password matches, False otherwise.
        """
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), self.salt, self.iterations, dklen=DIGEST_BYTES
        )
        return hmac.compare_digest(actual, self.digest)


# ---------------------------------------------------------------------------
# Public API functions
# ---------------------------------------------------------------------------

@overload
def create_password_record(password: str) -> dict[str, Any]: ...
@overload
def create_password_record(password: str, /) -> dict[str, Any]: ...


def create_password_record(password: str) -> dict[str, Any]:
    """Create a salted password verifier; do not return or store the raw password.

    Generates a new salted PBKDF2-HMAC-SHA256 verifier for the given password.
    The password itself is never returned or persisted; only the verifier record
    is written to disk.

    Parameters
    ----------
    password : str
        The master password to create a verifier for. Must be at least
        :data:`MIN_PASSWORD_LENGTH` characters and at most
        :data:`MAX_PASSWORD_LENGTH` characters.

    Returns
    -------
    dict[str, Any]
        A verifier record dict with keys: ``version``, ``algorithm``,
        ``iterations``, ``salt`` (hex-encoded), ``digest`` (hex-encoded).

    Raises
    ------
    TypeError
        If *password* is not a string.
    ValueError
        If *password* is too short or too long.
    """
    if not isinstance(password, str):
        raise TypeError("Password must be text.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Master password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Master password must not exceed {MAX_PASSWORD_LENGTH} characters.")

    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS, dklen=DIGEST_BYTES
    )
    return {
        "version": RECORD_VERSION,
        "algorithm": ALGORITHM,
        "iterations": PBKDF2_ITERATIONS,
        "salt": salt.hex(),
        "digest": digest.hex(),
    }


def is_password_record(record: Any) -> bool:
    """Return True only for a supported and bounded stored verifier record.

    Validates that a dict has the expected structure and bounded values for
    a password verifier record. This is used to ensure data integrity before
    attempting verification.

    Parameters
    ----------
    record : Any
        The record to validate.

    Returns
    -------
    bool
        True if the record is a valid password verifier, False otherwise.
    """
    if not isinstance(record, dict):
        return False
    expected_keys: set[str] = {"version", "algorithm", "iterations", "salt", "digest"}
    if set(record) != expected_keys:
        return False
    if type(record.get("version")) is not int or record.get("version") != RECORD_VERSION:
        return False
    if record.get("algorithm") != ALGORITHM:
        return False
    iterations = record.get("iterations")
    if type(iterations) is not int or not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS:
        return False
    try:
        salt = bytes.fromhex(record["salt"])
        digest = bytes.fromhex(record["digest"])
    except (KeyError, TypeError, ValueError):
        return False
    return len(salt) == SALT_BYTES and len(digest) == DIGEST_BYTES


@overload
def verify_password(password: str, record: PasswordRecord) -> bool: ...
@overload
def verify_password(password: str, record: Any, /) -> bool: ...


def verify_password(password: Any, record: Any) -> bool:
    """Constant-time compare a candidate password to a validated verifier.

    Uses constant-time comparison (hmac.compare_digest) to prevent timing
    attacks that could reveal information about the stored verifier.

    Parameters
    ----------
    password : Any
        The candidate password to verify. If not a string or longer than
        MAX_PASSWORD_LENGTH, returns False immediately.
    record : Any
        The password verifier record, as returned by :func:`load_password_record`
        or :func:`create_password_record`.

    Returns
    -------
    bool
        True if the password matches the verifier, False otherwise.
    """
    if not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
        return False
    if not is_password_record(record):
        return False
    salt = bytes.fromhex(record["salt"])
    expected = bytes.fromhex(record["digest"])
    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, record["iterations"], dklen=DIGEST_BYTES
    )
    return hmac.compare_digest(actual, expected)


def backup_password_record(path: str | os.PathLike[str]) -> Path | None:
    """Move an existing verifier aside before an explicitly requested local reset.

    The backup contains only the salted verifier, never the plaintext password.
    The caller must obtain user confirmation before invoking this function.
    """
    target = Path(path)
    if not target.exists():
        return None
    # Validate first: never move an unexpected or corrupt file as a valid record.
    load_password_record(target)
    from datetime import datetime, timezone
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = target.with_name(f"{target.name}.backup-{stamp}")
    suffix = 1
    while backup.exists():
        backup = target.with_name(f"{target.name}.backup-{stamp}-{suffix}")
        suffix += 1
    os.replace(target, backup)
    return backup


def load_password_record(path: str | os.PathLike[str]) -> dict[str, Any] | None:
    """Load a verifier from disk.

    Missing file means first run (no verifier set up yet). A corrupt file
    fails closed — the caller should treat this as "no password set up".

    Parameters
    ----------
    path : str | os.PathLike[str]
        The filesystem path to the verifier JSON file.

    Returns
    -------
    dict[str, Any] | None
        The verifier record dict if found and valid, or None if the file
        does not exist (first run).
    """
    target = Path(path)
    if not target.exists():
        return None
    if not target.is_file():
        raise ValueError("Master-password verifier is not a regular file.")
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Master-password verifier could not be read.") from exc
    if not is_password_record(record):
        raise ValueError("Master-password verifier is invalid or unsupported.")
    return record


@overload
def save_password_record(path: str | os.PathLike[str], password: str) -> dict[str, Any]: ...
@overload
def save_password_record(path: str | os.PathLike[str], password: str, /) -> dict[str, Any]: ...


def save_password_record(
    path: str | os.PathLike[str], password: str
) -> dict[str, Any]:
    """Atomically persist the verifier only, with restrictive POSIX mode where available.

    Writes the password verifier to disk atomically using a write-temp-then-rename
    pattern. On POSIX systems, the file is chmod'd to 0600 (owner-read only).
    On Windows, this is a no-op (Windows ACLs handle privacy).

    The *password* parameter is used to create the verifier but the raw password
    is never stored. Only the verifier record (salted hash) is written.

    Parameters
    ----------
    path : str | os.PathLike[str]
        The filesystem path where the verifier should be persisted.
    password : str
        The master password used to create the verifier. Not stored; only used
        to derive the salted hash.

    Returns
    -------
    dict[str, Any]
        The created verifier record dict.

    Raises
    ------
    OSError
        If the file could not be written.
    ValueError
        If the password does not meet length requirements.
    """
    record = create_password_record(password)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    temp_path = Path(temp_name)
    try:
        if os.name != "nt":
            os.chmod(temp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(record, stream, ensure_ascii=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, target)
        if os.name != "nt":
            os.chmod(target, 0o600)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise
    return record


# ---------------------------------------------------------------------------
# Master-password-encrypted MySQL credential vault
# ---------------------------------------------------------------------------

CREDENTIALS_RECORD_VERSION = 1
CREDENTIALS_KDF = "pbkdf2_sha256"
CREDENTIALS_CIPHER = "aes_256_gcm"
CREDENTIALS_KDF_ITERATIONS = PBKDF2_ITERATIONS
CREDENTIALS_SALT_BYTES = 16
CREDENTIALS_NONCE_BYTES = 12
CREDENTIALS_KEY_BYTES = 32
MAX_CREDENTIAL_VAULT_BYTES = 64 * 1024
_CREDENTIALS_AAD = b"MySQL IDLE encrypted MySQL credentials v1"


def _validate_mysql_credentials(credentials: Any) -> dict[str, Any]:
    """Return a bounded, normalized set of connection fields for encryption."""
    if not isinstance(credentials, dict):
        raise ValueError("MySQL credentials must be an object.")

    host = credentials.get("host", "localhost")
    port = credentials.get("port", 3306)
    user = credentials.get("user", "")
    password = credentials.get("password", "")
    database = credentials.get("database", "")
    ssl_ca = credentials.get("ssl_ca", "")
    tls_verify = credentials.get("tls_verify", False)

    if not isinstance(host, str) or not host.strip() or len(host.strip()) > 255:
        raise ValueError("MySQL host must contain 1 to 255 characters.")
    if isinstance(port, bool):
        raise ValueError("MySQL port must be an integer from 1 to 65535.")
    try:
        port = int(port)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("MySQL port must be an integer from 1 to 65535.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("MySQL port must be an integer from 1 to 65535.")
    if not isinstance(user, str) or len(user) > 128:
        raise ValueError("MySQL username must not exceed 128 characters.")
    if not isinstance(password, str) or len(password.encode("utf-8")) > 4096:
        raise ValueError("MySQL account password must not exceed 4096 UTF-8 bytes.")
    if not isinstance(database, str) or len(database) > 128:
        raise ValueError("MySQL database name must not exceed 128 characters.")
    if not isinstance(ssl_ca, str) or len(ssl_ca) > 2048:
        raise ValueError("MySQL CA certificate path must not exceed 2048 characters.")
    if type(tls_verify) is not bool:
        raise ValueError("MySQL TLS verification setting must be a boolean.")

    return {
        "host": host.strip(),
        "port": port,
        "user": user.strip(),
        "password": password,
        "database": database.strip(),
        "ssl_ca": ssl_ca.strip(),
        "tls_verify": tls_verify,
    }


def _validate_encrypted_credentials_record(record: Any) -> dict[str, Any]:
    """Validate bounded vault metadata before running its deliberately costly KDF."""
    if not isinstance(record, dict):
        raise ValueError("Encrypted MySQL credential vault is invalid.")
    if (
        type(record.get("version")) is not int
        or record.get("version") != CREDENTIALS_RECORD_VERSION
        or record.get("kdf") != CREDENTIALS_KDF
        or record.get("cipher") != CREDENTIALS_CIPHER
        or type(record.get("iterations")) is not int
        or record.get("iterations") != CREDENTIALS_KDF_ITERATIONS
    ):
        raise ValueError("Encrypted MySQL credential vault uses an unsupported format.")

    try:
        salt = bytes.fromhex(record.get("salt", ""))
        nonce = bytes.fromhex(record.get("nonce", ""))
        ciphertext_text = record.get("ciphertext", "")
        if not isinstance(ciphertext_text, str):
            raise ValueError
        ciphertext = base64.b64decode(ciphertext_text.encode("ascii"), validate=True)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("Encrypted MySQL credential vault is malformed.") from exc

    if len(salt) != CREDENTIALS_SALT_BYTES or len(nonce) != CREDENTIALS_NONCE_BYTES:
        raise ValueError("Encrypted MySQL credential vault has invalid cryptographic parameters.")
    if not 16 <= len(ciphertext) <= 16 * 1024:
        raise ValueError("Encrypted MySQL credential vault has an invalid payload size.")
    return {"salt": salt, "nonce": nonce, "ciphertext": ciphertext}


def _derive_credentials_key(master_password: str, salt: bytes) -> bytes:
    if (
        not isinstance(master_password, str)
        or not MIN_PASSWORD_LENGTH <= len(master_password) <= MAX_PASSWORD_LENGTH
    ):
        raise ValueError("The master password is invalid for credential-vault encryption.")
    if not isinstance(salt, bytes) or len(salt) != CREDENTIALS_SALT_BYTES:
        raise ValueError("The credential-vault salt is invalid.")
    return hashlib.pbkdf2_hmac(
        "sha256",
        master_password.encode("utf-8"),
        salt,
        CREDENTIALS_KDF_ITERATIONS,
        dklen=CREDENTIALS_KEY_BYTES,
    )


def create_mysql_credentials_key(master_password: str) -> tuple[bytes, bytes]:
    """Create a fresh session key and salt after the master password is verified."""
    salt = secrets.token_bytes(CREDENTIALS_SALT_BYTES)
    return _derive_credentials_key(master_password, salt), salt


def encrypt_mysql_credentials(
    master_password: str, credentials: Any
) -> tuple[dict[str, Any], bytes, bytes]:
    """Encrypt MySQL connection credentials using a master-password-derived AES-256-GCM key.

    Returns (vault_record, session_key, salt). The raw master password is not
    included in the record. Callers may retain the derived key only in memory
    for the authenticated session so manual connection updates do not need to
    retain the master password.
    """
    normalized = _validate_mysql_credentials(credentials)
    salt = secrets.token_bytes(CREDENTIALS_SALT_BYTES)
    key = _derive_credentials_key(master_password, salt)
    record = encrypt_mysql_credentials_with_key(key, salt, normalized)
    return record, key, salt


def encrypt_mysql_credentials_with_key(
    key: bytes, salt: bytes, credentials: Any
) -> dict[str, Any]:
    """Create a fresh authenticated ciphertext with the already-unlocked session key."""
    if not isinstance(key, bytes) or len(key) != CREDENTIALS_KEY_BYTES:
        raise ValueError("The in-memory credential-vault key is invalid.")
    if not isinstance(salt, bytes) or len(salt) != CREDENTIALS_SALT_BYTES:
        raise ValueError("The credential-vault salt is invalid.")
    normalized = _validate_mysql_credentials(credentials)
    plaintext = json.dumps(
        normalized, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    nonce = secrets.token_bytes(CREDENTIALS_NONCE_BYTES)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, _CREDENTIALS_AAD)
    return {
        "version": CREDENTIALS_RECORD_VERSION,
        "kdf": CREDENTIALS_KDF,
        "iterations": CREDENTIALS_KDF_ITERATIONS,
        "cipher": CREDENTIALS_CIPHER,
        "salt": salt.hex(),
        "nonce": nonce.hex(),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }


def decrypt_mysql_credentials(
    master_password: str, record: Any
) -> tuple[dict[str, Any], bytes, bytes]:
    """Authenticate and decrypt a vault. Wrong passwords or tampering fail closed."""
    metadata = _validate_encrypted_credentials_record(record)
    key = _derive_credentials_key(master_password, metadata["salt"])
    try:
        plaintext = AESGCM(key).decrypt(
            metadata["nonce"], metadata["ciphertext"], _CREDENTIALS_AAD
        )
    except InvalidTag as exc:
        raise ValueError(
            "Saved MySQL credentials could not be authenticated. The vault may be damaged "
            "or may have been encrypted with a different master password."
        ) from exc
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Saved MySQL credentials contain an invalid encrypted payload.") from exc
    return _validate_mysql_credentials(payload), key, metadata["salt"]


def save_encrypted_mysql_credentials(
    path: str | os.PathLike[str], record: Any
) -> None:
    """Atomically persist a structurally valid encrypted credential-vault record."""
    _validate_encrypted_credentials_record(record)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
    )
    temp_path = Path(temp_name)
    try:
        if os.name != "nt":
            os.chmod(temp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(record, stream, ensure_ascii=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, target)
        if os.name != "nt":
            os.chmod(target, 0o600)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def load_encrypted_mysql_credentials(
    path: str | os.PathLike[str], master_password: str
) -> tuple[dict[str, Any], bytes, bytes] | None:
    """Load and decrypt a vault; return None only when the file is absent."""
    target = Path(path)
    if not target.exists():
        return None
    if not target.is_file():
        raise ValueError("Encrypted MySQL credential vault is not a regular file.")
    try:
        if target.stat().st_size > MAX_CREDENTIAL_VAULT_BYTES:
            raise ValueError("Encrypted MySQL credential vault exceeds the size limit.")
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Encrypted MySQL credential vault could not be read.") from exc
    return decrypt_mysql_credentials(master_password, record)


def backup_encrypted_mysql_credentials(path: str | os.PathLike[str]) -> Path | None:
    """Preserve the old encrypted vault when the user explicitly resets local access."""
    target = Path(path)
    if not target.exists():
        return None
    if not target.is_file():
        raise ValueError("Encrypted MySQL credential vault is not a regular file.")
    from datetime import datetime, timezone
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = target.with_name(f"{target.name}.backup-{stamp}")
    suffix = 1
    while backup.exists():
        backup = target.with_name(f"{target.name}.backup-{stamp}-{suffix}")
        suffix += 1
    os.replace(target, backup)
    return backup

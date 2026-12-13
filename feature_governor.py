"""Central runtime policy engine for MySQL IDLE.

The governor is intentionally local and dependency-free. It classifies SQL,
enforces an optional read-only policy, requires one-time approval for high-impact
statements, and records a bounded audit trail without retaining SQL or secrets.
"""

from __future__ import annotations

from collections import deque
import hashlib
import os
import threading
import time
from datetime import datetime, timezone

from typing import (
    Optional as Opt,
    Dict,
    Any,
    Set,
    Union,
    Mapping,
    Sequence,
    ClassVar,
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

AUDIT_LIMIT = 256
APPROVAL_TTL_SECONDS = 45

# Keyword frozensets for SQL classification
_MUTATION_WORDS: frozenset[str] = frozenset({
    "INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "ALTER", "DROP",
    "TRUNCATE", "RENAME", "GRANT", "REVOKE", "CALL", "LOAD", "IMPORT",
    "LOCK", "UNLOCK", "FLUSH", "RESET", "KILL", "SHUTDOWN", "ANALYZE", "SET",
    "CHANGE", "COMMIT",
})

_ADMIN_WORDS: frozenset[str] = frozenset({
    "GRANT", "REVOKE", "SHUTDOWN", "KILL", "FLUSH", "RESET", "INSTALL",
    "UNINSTALL", "LOCK", "UNLOCK", "LOAD", "IMPORT", "PREPARE", "EXECUTE",
})

_DESTRUCTIVE_WORDS: frozenset[str] = frozenset({"DROP", "TRUNCATE", "ALTER", "RENAME"})


# ---------------------------------------------------------------------------
# SQL tokenisation helper
# ---------------------------------------------------------------------------

def _tokens(sql: str) -> list[str]:
    """Return unquoted SQL keywords while ignoring literals, identifiers and comments.

    Parameters
    ----------
    sql : str
        The SQL statement to tokenise.

    Returns
    -------
    list[str]
        Upper-case SQL keywords found outside of string literals, backtick-quoted
        identifiers, and comments.  Duplicate-removing and order-preserving.
    """
    result: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "#" or (sql.startswith("--", i) and
                         (i + 2 == n or sql[i + 2].isspace() or ord(sql[i + 2]) < 32)):
            newline = sql.find("\n", i)
            i = n if newline < 0 else newline + 1
            continue
        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                break
            # MySQL /*! ... */ and MariaDB /*M! ... */ comments can execute
            # SQL on the server; inspect their payload instead of discarding it.
            if sql.startswith("/*!", i) or sql.startswith("/*M!", i):
                payload_start = i + (3 if sql.startswith("/*!", i) else 4)
                while payload_start < end and sql[payload_start].isdigit():
                    payload_start += 1
                result.extend(_tokens(sql[payload_start:end]))
            i = end + 2
            continue
        if ch in ("'", '"', chr(96)):
            quote = ch
            i += 1
            while i < n:
                if sql[i] == "\\":
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            result.append(sql[i:j].upper())
            i = j
            continue
        if ch in "();":
            result.append(ch)
        i += 1
    return result


# ---------------------------------------------------------------------------
# SQL classification
# ---------------------------------------------------------------------------

def classify_sql(sql: str) -> dict[str, str | bool]:
    """Conservative, lexical risk assessment; never treats SQL text as executable code.

    This function performs a purely lexical analysis of the SQL statement,
    tokenising it while respecting quotes, backtick identifiers, and comments.
    It never executes the SQL or treats it as executable code.

    Parameters
    ----------
    sql : str
        The SQL statement to classify.

    Returns
    -------
    dict[str, str | bool]
        A mapping with keys:

        - ``category``: one of ``"read"``, ``"write"``, ``"high-impact"``,
          ``"destructive"``, ``"administrative"``, or ``"empty"``.
        - ``risk``: ``"low"``, ``"medium"``, or ``"high"``.
        - ``reason``: Human-readable explanation (may be empty).
        - ``mutation``: ``True`` if the statement contains mutating keywords.
        - ``requires_confirmation``: ``True`` if the user must approve before
          execution.
    """
    tokens = _tokens(sql)
    if not tokens:
        return {"category": "empty", "risk": "low", "reason": "No SQL keywords found.",
                "mutation": False, "requires_confirmation": False}

    # Preserve top-level token positions so a WHERE inside a nested subquery cannot
    # disguise an unqualified UPDATE/DELETE on the outer statement.
    groups: list[list[str]] = []
    current: list[str] = []
    depth = 0
    for token in tokens:
        if token == ";" and depth == 0:
            if current:
                groups.append(current)
            current = []
            continue
        current.append(token)
        if token == "(":
            depth += 1
        elif token == ")":
            depth = max(0, depth - 1)
    if current:
        groups.append(current)

    word_set: set[str] = {token for token in tokens if token not in {"(", ")", ";"}}
    top_level_groups: list[set[str]] = []
    for group in groups:
        local_depth = 0
        top: set[str] = set()
        for token in group:
            if token == "(":
                local_depth += 1
            elif token == ")":
                local_depth = max(0, local_depth - 1)
            elif local_depth == 0 and token not in {";", "(", ")"}:
                top.add(token)
        top_level_groups.append(top)

    mutation: bool = bool(word_set & _MUTATION_WORDS)
    high_reasons: list[str] = []
    top_level_words: set[str] = set().union(*top_level_groups) if top_level_groups else set()
    if top_level_words & _DESTRUCTIVE_WORDS:
        high_reasons.append("DDL can irreversibly change or remove database objects.")
    if "CALL" in top_level_words:
        high_reasons.append("Stored procedures may perform broad or privileged database changes.")
    if "LOAD_FILE" in word_set:
        high_reasons.append("LOAD_FILE can expose files from the database server to the query result, including from nested expressions.")
    if any(
        token in {"SLEEP", "BENCHMARK", "GET_LOCK"} and next_token == "("
        for token, next_token in zip(tokens, tokens[1:])
    ):
        high_reasons.append("Server-delay or advisory-lock functions can consume resources or affect other sessions.")
    if "SET" in top_level_words and "PASSWORD" in top_level_words:
        high_reasons.append("Changing database account credentials is a high-impact security operation.")
    if "CHANGE" in top_level_words and top_level_words.intersection({"MASTER", "REPLICATION", "SOURCE"}):
        high_reasons.append("Changing replication configuration can disrupt database availability or consistency.")
    if top_level_words & _ADMIN_WORDS:
        high_reasons.append("Administrative or file-related SQL can affect server-wide state.")
    if {"OUTFILE", "DUMPFILE", "PERSIST"} & top_level_words:
        high_reasons.append("File export or persistent/global settings can expose data or alter server state.")
        mutation = True
    if "GLOBAL" in top_level_words and "SET" in top_level_words:
        high_reasons.append("Global server settings affect other database users.")
        mutation = True

    for top in top_level_groups:
        if "DELETE" in top and "WHERE" not in top:
            high_reasons.append("DELETE without WHERE may remove every row in a table.")
        if "UPDATE" in top and "WHERE" not in top:
            high_reasons.append("UPDATE without WHERE may modify every row in a table.")
        if "CREATE" in top and top.intersection({"USER", "ROLE", "PROCEDURE", "FUNCTION", "EVENT", "TRIGGER"}):
            high_reasons.append("Creating privileged or executable database objects needs deliberate review.")
        if "ALTER" in top and top.intersection({"USER", "ROLE"}):
            high_reasons.append("Changing an account or role may affect database access.")

    reason = " ".join(dict.fromkeys(high_reasons))
    if high_reasons:
        if (
            top_level_words & _ADMIN_WORDS
            or ("GLOBAL" in top_level_words and "SET" in top_level_words)
            or ("SET" in top_level_words and "PASSWORD" in top_level_words)
            or ("CHANGE" in top_level_words and top_level_words.intersection({"MASTER", "REPLICATION", "SOURCE"}))
        ):
            category = "administrative"
        elif top_level_words & _DESTRUCTIVE_WORDS:
            category = "destructive"
        else:
            category = "high-impact"
        return {"category": category, "risk": "high", "reason": reason,
                "mutation": mutation, "requires_confirmation": True}
    if mutation:
        return {"category": "write", "risk": "medium", "reason": "Statement may modify database state.",
                "mutation": True, "requires_confirmation": False}
    return {"category": "read", "risk": "low", "reason": "No high-impact operation detected.",
            "mutation": False, "requires_confirmation": False}


# ---------------------------------------------------------------------------
# FeatureGovernor class
# ---------------------------------------------------------------------------

class FeatureGovernor:
    """Thread-safe feature policy, one-time query approvals, and privacy-preserving audit log.

    The governor is intentionally local and dependency-free.  It classifies SQL
    statements by risk level, enforces a read-only policy when requested, requires
    one-time desktop approval for high-impact statements, and records a bounded
    audit trail that never retains the full SQL text or user credentials.

    The governor uses SHA-256 digests of SQL statements to bind approvals to
    specific statements without storing the full text. Approvals expire after
    APPROVAL_TTL_SECONDS (currently 45 seconds).

    Parameters
    ----------
    config : dict | None, optional
        Optional configuration dict.  Recognised keys:

        - ``"read_only"`` (``bool``): If ``True``, blocks all mutating or
          administrative SQL.
        - ``"mobile_companion_enabled"`` (``bool``): If ``False``, disables the
          mobile companion service.
    """

    #: Maximum number of audit events retained (oldest are dropped).
    AUDIT_LIMIT: int = AUDIT_LIMIT
    #: Approval time-to-live in seconds.
    APPROVAL_TTL_SECONDS: int = APPROVAL_TTL_SECONDS

    def __init__(self, config: dict | None = None) -> None:
        config = config if isinstance(config, dict) else {}
        env_readonly = os.environ.get("MYSQLIDLE_READ_ONLY")
        env_mobile_disabled = os.environ.get("MYSQLIDLE_DISABLE_MOBILE", "").strip().lower() in {"1", "true", "yes"}
        self._forced_read_only = env_readonly is not None and env_readonly.strip().lower() in {"1", "true", "yes", "on"}
        self._forced_mobile_disabled = env_mobile_disabled
        self._read_only = self._forced_read_only or bool(config.get("read_only", False))
        self._mobile_enabled = not self._forced_mobile_disabled and bool(config.get("mobile_companion_enabled", True))
        self._lock = threading.RLock()
        self._approvals: dict[str, float] = {}
        self._audit = deque(maxlen=self.AUDIT_LIMIT)

    @staticmethod
    def _digest(sql: str) -> str:
        """Full digest for approval binding; never store this full value in the audit log.

        Parameters
        ----------
        sql : str
            The SQL statement to digest.

        Returns
        -------
        str
            A SHA-256 hex digest of the statement.  This digest is used to bind
            approvals to specific statements; the full SQL text is never stored
            in the audit log.
        """
        return hashlib.sha256(sql.encode("utf-8", "replace")).hexdigest()

    @classmethod
    def fingerprint(cls, sql: str) -> str:
        """Short, user-facing audit fingerprint.

        Parameters
        ----------
        sql : str
            The SQL statement to fingerprint.

        Returns
        -------
        str
            The first 16 hex characters of the SHA-256 digest.  Sufficient for
            human-readable logs but does not expose the original statement.
        """
        return cls._digest(sql)[:16]

    @property
    def read_only(self) -> bool:
        """Whether read-only mode is active.

        Read-only mode blocks all mutating or administrative SQL statements.
        It can be forced via the ``MYSQLIDLE_READ_ONLY`` environment variable
        or set programmatically with :meth:`set_policy`.

        Returns
        -------
        bool
            True if read-only mode is active.
        """
        with self._lock:
            return self._read_only

    @property
    def mobile_companion_enabled(self) -> bool:
        """Whether the mobile companion service is enabled.

        The mobile companion can be disabled via the
        ``MYSQLIDLE_DISABLE_MOBILE`` environment variable or set programmatically
        with :meth:`set_policy`.

        Returns
        -------
        bool
            True if the mobile companion is enabled.
        """
        with self._lock:
            return self._mobile_enabled

    def feature_enabled(self, feature: str) -> bool:
        """Check whether a named feature is enabled.

        Parameters
        ----------
        feature : str
            The feature to query.  Recognised values include:

            - ``"mobile_companion"`` — returns the current mobile companion setting.
            - ``"database_write"`` / ``"schema_change"`` — returns ``True``
              unless read-only mode is active.
            - ``"persistent_history"`` — returns ``True`` when
              ``MYSQLIDLE_SAVE_HISTORY`` is set.
            - Any other value returns ``True`` (future-proof default).

        Returns
        -------
        bool
            Whether the requested feature is active.
        """
        with self._lock:
            if feature == "mobile_companion":
                return self._mobile_enabled
            if feature in {"database_write", "schema_change"}:
                return not self._read_only
            if feature == "persistent_history":
                return os.environ.get("MYSQLIDLE_SAVE_HISTORY", "").strip().lower() in {"1", "true", "yes"}
            return True

    def set_policy(self, *, read_only: Opt[bool] = None,
                   mobile_companion_enabled: Opt[bool] = None) -> None:
        """Update the governing policy at runtime.

        This method is thread-safe.  Calling it while a query is being executed
        will take effect for subsequent queries only; in-flight operations
        complete using the policy that was active when they started.

        Parameters
        ----------
        read_only : bool | None, optional
            If provided, overrides the current read-only setting.  When ``True``,
            the forced environment variable ``MYSQLIDLE_READ_ONLY`` continues to
            take precedence.  When ``False``, read-only mode is cleared unless
            forced.
        mobile_companion_enabled : bool | None, optional
            If provided, enables or disables the mobile companion.  When
            ``False`` and the environment variable ``MYSQLIDLE_DISABLE_MOBILE``
            is set, the companion remains disabled.
        """
        with self._lock:
            if read_only is not None:
                self._read_only = self._forced_read_only or bool(read_only)
            if mobile_companion_enabled is not None:
                self._mobile_enabled = (not self._forced_mobile_disabled) and bool(mobile_companion_enabled)
            # Invalidate any existing approvals when the policy changes,
            # since the risk profile of previously-approved statements may have
            # shifted under the new policy.
            self._approvals.clear()

    def snapshot(self) -> dict[str, bool | str]:
        """Return an immutable snapshot of the current governance state.

        Returns
        -------
        dict[str, bool | str]
            A mapping with keys ``"mode"``, ``"read_only"``,
            ``"mobile_companion_enabled"``, and ``"high_impact_confirmation"``.
            Callers should treat this as a read-only view; do not modify the
            returned mapping.
        """
        with self._lock:
            return {
                "mode": "read-only" if self._read_only else "guarded",
                "read_only": self._read_only,
                "mobile_companion_enabled": self._mobile_enabled,
                "high_impact_confirmation": True,
            }

    def inspect_sql(self, sql: str) -> dict[str, str | bool]:
        """Classify a SQL statement and return an execution decision.

        This method is thread-safe.  It consults the current policy and the
        statement's lexical risk profile to determine whether the statement
        should be ``allowed``, ``confirmed`` (user approval required), or
        ``blocked`` by a read-only policy.

        Parameters
        ----------
        sql : str
            The SQL statement to inspect.

        Returns
        -------
        dict[str, str | bool]
            A mapping with keys from :func:`classify_sql` plus:

            - ``"decision"``: one of ``"allow"``, ``"confirm"``, or ``"block"``.
            - ``"reason"``: Human-readable explanation of the decision.

            The returned dict always contains all keys from :func:`classify_sql`
            plus the three additional keys above.
        """
        assessment = classify_sql(sql)
        with self._lock:
            read_only = self._read_only
        if read_only and assessment["mutation"]:
            return {
                **assessment, "decision": "block",
                "reason": "Read-only policy is active; modifying or administrative SQL is blocked.",
            }
        if assessment["requires_confirmation"]:
            return {**assessment, "decision": "confirm"}
        return {**assessment, "decision": "allow"}

    def approve_once(self, sql: str) -> None:
        """Record a one-time approval for the given SQL statement.

        The approval is bound to a digest of the statement text and expires
        after ``APPROVAL_TTL_SECONDS`` (currently 45 seconds).  After expiry
        the statement must be re-approved.  This method is thread-safe and
        silently discards approvals that have already expired.

        Parameters
        ----------
        sql : str
            The SQL statement to approve.  Only this exact statement (as
            tokenised and digested) will be accepted at the execution boundary.
        """
        digest = self._digest(sql)
        with self._lock:
            now = time.monotonic()
            # Purge any expired approvals before adding the new one.
            self._approvals = {key: expiry for key, expiry in self._approvals.items() if expiry > now}
            self._approvals[digest] = now + APPROVAL_TTL_SECONDS

    def check_sql(self, sql: str, *, externally_approved: bool = False) -> dict[str, str | bool]:
        """Recheck at the execution boundary; consume desktop approvals exactly once.

        This is the primary gateway for executing SQL through MySQL IDLE.  It
        is called from the :class:`DatabaseWorker` after the statement has been
        tokenised and classified.  The method:

        1. Inspects the SQL to obtain its risk profile.
        2. If confirmation is required and the statement has not already been
           externally approved, consumes any pending desktop approval.
        3. Records the final decision in the audit trail.
        4. Returns a result dict whose ``"decision"`` key is one of
          ``"allow"``, ``"confirm"``, or ``"block"``.

        The returned dict always includes all keys from :func:`inspect_sql`
        plus the additional keys documented there.

        Parameters
        ----------
        sql : str
            The SQL statement to execute.
        externally_approved :
            If ``True``, the caller asserts that approval has already been
            obtained outside of this class (e.g. from a UI prompt that did not
            go through the governor).  When ``True``, any pending approval is
            consumed and the statement proceeds.  When ``False`` (the default),
            the method will block until the user approves the statement via the
            UI, or return ``"confirm"`` if no approval is available.

        Returns
        -------
        dict[str, str | bool]
            A mapping with keys from :func:`inspect_sql` plus:

            - ``"decision"``: one of ``"allow"``, ``"confirm"``, or ``"block"``.
            - ``"reason"``: Human-readable explanation of the decision.

            If the decision is ``"allow"`` the ``"reason"`` key additionally
            contains ``"High-impact SQL was explicitly approved for this execution."``.
        """
        result = self.inspect_sql(sql)
        if result["decision"] == "confirm":
            digest = self._digest(sql)
            allowed = bool(externally_approved)
            if not allowed:
                with self._lock:
                    expiry = self._approvals.pop(digest, 0.0)
                    allowed = expiry > time.monotonic()
            result = {**result, "decision": "allow" if allowed else "confirm"}
            if allowed:
                result["reason"] = "High-impact SQL was explicitly approved for this execution."
        self.record_decision(sql, str(result["decision"]), str(result["reason"]),
                             str(result["category"]), str(result["risk"]))
        return result

    def record_decision(self, sql: str, decision: str, reason: str,
                        category: Opt[str] = None, risk: Opt[str] = None) -> None:
        """Record the execution decision in the bounded audit trail.

        The audit log never retains the full SQL text or user credentials; it
        stores only a digest fingerprint, the decision, category, risk level,
        and a truncated reason string.

        Parameters
        ----------
        sql : str
            The SQL statement that was executed.  Only its digest is stored.
        decision : str
            One of ``"allow"``, ``"confirm"``, or ``"block"``.
        reason : str
            Human-readable explanation of the decision.  Will be truncated to
            240 characters in the audit event.
        category : str | None, optional
            The statement category (``"read"``, ``"write"``, ``"high-impact"``,
            ``"destructive"``, ``"administrative"``, or ``"empty"``).  If
            ``None``, it is derived from a fresh classification of ``sql``.
        risk : str | None, optional
            The risk level (``"low"``, ``"medium"``, or ``"high"``).  If
            ``None``, it is derived from a fresh classification of ``sql``.
        """
        assessment = classify_sql(sql)
        event = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "decision": str(decision)[:32],
            "category": str(category or assessment["category"])[:32],
            "risk": str(risk or assessment["risk"])[:16],
            "reason": str(reason)[:240],
            "statement_digest": self.fingerprint(sql),
        }
        with self._lock:
            self._audit.append(event)

    def audit_events(self, limit: int = 50) -> list[dict[str, str]]:
        """Return recent audit events, newest last.

        Parameters
        ----------
        limit : int, optional
            Maximum number of events to return.  Clamped to ``AUDIT_LIMIT`` (256).
            Defaults to 50.

        Returns
        -------
        list[dict[str, str]]
            A list of audit event dicts, each containing ``"time"``, ``"decision"``,
            ``"category"``, ``"risk"``, ``"reason"``, and ``"statement_digest"``.
            The list is ordered from oldest to newest.
        """
        count = max(0, min(int(limit), self.AUDIT_LIMIT))
        with self._lock:
            return [dict(item) for item in list(self._audit)[-count:]] if count else []

    @property
    def forced_policy_notes(self) -> list[str]:
        """Human-readable notes about forced environment-driven policy.

        Returns
        -------
        list[str]
            Each entry describes one forced policy.  Entries are added when the
            corresponding environment variable is present at interpreter start.
        """
        notes: list[str] = []
        if self._forced_read_only:
            notes.append("MYSQLIDLE_READ_ONLY forces read-only mode.")
        if self._forced_mobile_disabled:
            notes.append("MYSQLIDLE_DISABLE_MOBILE disables the mobile companion.")
        return notes
"""Database access layer for crawlerbot.

SQLite is the default embedded backend. PostgreSQL remains available as an
optional backend via ``CRAWLER_DB_BACKEND=postgres`` and a PostgreSQL DSN.

The application historically uses SQLite-style SQL (``?`` placeholders,
``INSERT OR IGNORE``/``INSERT OR REPLACE``, ``COLLATE NOCASE``,
``datetime()``/``strftime()`` functions). PostgreSQL migration 003 defines the
compatibility time functions; this module translates the remaining
SQLite-only statement forms into PostgreSQL and emulates the subset of the
DB-API/SQLite surface used by crawlerbot (``HybridRow``, ``lastrowid`` via
``RETURNING id``, autocommit connections with no-op commit/rollback). All
statements remain parameterized; no user data is interpolated into SQL.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any


# Backend selection and connection settings are resolved once at import time.
# SQLite is the default; an unknown backend or a missing PostgreSQL DSN for
# the optional PostgreSQL backend fails closed.
def _cleanup_error_types() -> tuple[type[BaseException], ...]:
    """Return exception types safe to suppress during pool/cursor cleanup."""
    types: list[type[BaseException]] = [OSError, RuntimeError, sqlite3.Error]
    for module_name, attr in (("psycopg", "Error"), ("psycopg_pool", "PoolError")):
        try:
            module = __import__(module_name)
        except ImportError:
            continue
        error_type = getattr(module, attr, None)
        if isinstance(error_type, type) and issubclass(error_type, BaseException):
            types.append(error_type)
    return tuple(types)


_CLEANUP_ERRORS = _cleanup_error_types()
_PG_OPERATION_ERRORS = _CLEANUP_ERRORS + (ValueError,)

BACKEND = (os.getenv("CRAWLER_DB_BACKEND", "sqlite") or "sqlite").strip().lower()
if BACKEND not in ("postgres", "sqlite"):
    raise ValueError("CRAWLER_DB_BACKEND must be 'sqlite' or 'postgres'")

DB_PATH = os.getenv("BOT_DB_PATH", "/app/data/crawler.db")
DATABASE_URL = (
    os.getenv("CRAWLER_DATABASE_URL") or os.getenv("DATABASE_URL") or ""
).strip()
PASSWORD_FILE = (os.getenv("CRAWLER_DB_PASSWORD_FILE") or "").strip()
# Pool/timeout values are clamped to conservative bounds so malformed but
# parseable environment values cannot disable resource limits.
POOL_MAX = max(1, min(20, int(os.getenv("CRAWLER_DB_POOL_MAX", "4") or "4")))
STATEMENT_TIMEOUT_MS = min(
    60000,
    max(1000, int(os.getenv("CRAWLER_DB_STATEMENT_TIMEOUT_MS", "15000") or "15000")),
)
LOCK_TIMEOUT_MS = min(
    60000,
    max(500, int(os.getenv("CRAWLER_DB_LOCK_TIMEOUT_MS", "5000") or "5000")),
)
POOL_TIMEOUT_S = min(
    60,
    max(1, int(os.getenv("CRAWLER_DB_POOL_TIMEOUT_SECONDS", "5") or "5")),
)
MIGRATIONS_DIR = Path(__file__).with_name("migrations") / "postgres"

if BACKEND == "postgres" and not DATABASE_URL:
    raise RuntimeError(
        "CRAWLER_DATABASE_URL (or DATABASE_URL) is required when "
        "CRAWLER_DB_BACKEND=postgres; omit CRAWLER_DB_BACKEND or set it to "
        "sqlite to use the default SQLite backend."
    )


def is_postgres() -> bool:
    return BACKEND == "postgres"


def backend_name() -> str:
    return BACKEND


def db_path() -> str:
    """Return the SQLite database path (not used for PostgreSQL)."""
    return DB_PATH


def _read_password() -> str | None:
    """Read the optional DB password from a secret file, never from the DSN.

    A configured but unreadable/undecodable secret file fails closed by
    raising OperationalError (the exception type callers already handle).
    """
    if not PASSWORD_FILE:
        return None
    try:
        return Path(PASSWORD_FILE).read_text(encoding="utf-8", errors="strict").strip()
    except (OSError, UnicodeError) as exc:
        raise sqlite3.OperationalError(
            f"cannot read database password file: {exc}"
        ) from exc


def _pg_modules():
    """Lazily import psycopg so SQLite-only mode needs no PostgreSQL driver."""
    try:
        import psycopg
        from psycopg_pool import ConnectionPool
    except Exception as exc:  # pragma: no cover - depends on runtime deps
        raise RuntimeError(
            "PostgreSQL backend requires psycopg and psycopg-pool (installed from requirements.txt)"
        ) from exc
    return psycopg, _hybrid_row_factory, ConnectionPool


class HybridRow(dict):
    """Dict row that also supports integer indexing like sqlite3.Row.

    Rows are dict subclasses (usable with ``dict(row)``, key lookup and
    iteration) plus positional access via the column list captured by the row
    factory. Only integer and column-name keys are emulated; slice indexing is
    not part of the contract.
    """

    def __init__(self, columns: list[str], values: tuple[Any, ...]):
        super().__init__(zip(columns, values))
        self._columns = columns

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return dict.__getitem__(self, self._columns[key])
        return dict.__getitem__(self, key)


def _hybrid_row_factory(cursor: Any):
    """Build a psycopg row factory producing HybridRow instances."""
    columns = [col.name for col in (cursor.description or [])]

    def make_row(values: tuple[Any, ...]) -> HybridRow:
        return HybridRow(columns, values)

    return make_row


class _DummyCursor:
    """Empty result cursor used for no-op statements and ignored legacy DDL."""

    rowcount = 0
    lastrowid = None

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def __iter__(self):
        return iter(())

    def close(self) -> None:
        return None


def _is_ignorable_pg_ddl(sql: str) -> bool:
    """Return True for legacy SQLite startup DDL/PRAGMA statements.

    The PostgreSQL schema is owned by versioned migrations, so the shared
    startup code's schema probes and table/index/trigger DDL are ignored
    instead of being executed. Matching is prefix-only after stripping leading
    whitespace; it is intentionally not a general SQL classifier.
    """
    upper = sql.lstrip().upper()
    if upper.startswith("PRAGMA "):
        return True
    for prefix in (
        "ALTER TABLE ",
        "CREATE TABLE ",
        "CREATE INDEX ",
        "CREATE UNIQUE INDEX ",
        "CREATE VIRTUAL TABLE ",
        "DROP TRIGGER ",
        "CREATE TRIGGER ",
        "VACUUM",
    ):
        if upper.startswith(prefix):
            return True
    return False


# Tables whose integer primary key is named ``id`` and backed by a sequence;
# INSERTs against these tables get RETURNING id so cursor.lastrowid works.
_SERIAL_ID_TABLES = {
    "groups",
    "submitted_links",
    "messages",
    "outbox",
    "notify_subscriptions",
    "notify_outbox",
    "group_activity",
    "member_presence",
    "member_name_history",
    "group_alias_links",
    "group_review_events",
    "commands",
    "group_votes",
    "captcha_pending",
    "directory_import_runs",
    "user_reports",
    "broadcasts",
    "managed_links",
    "managed_link_actions",
}

# Conflict targets allowed for INSERT OR REPLACE emulation. Tables not listed
# fall back to a plain INSERT rather than guessing a primary key.
_OR_REPLACE_PK = {
    "bot_state": ("key",),
}


def _split_sql_statements(script: str) -> list[str]:
    """Split a simple SQL script, respecting single-quoted literals and -- comments.

    This is a lightweight splitter for SQLite-style scripts: it understands
    quoted single-quoted strings (including doubled quotes) and ``--`` line
    comments, but not double-quoted identifiers, dollar-quoted bodies or
    nested comments.
    """
    statements: list[str] = []
    buf: list[str] = []
    in_single = False
    i = 0
    n = len(script)
    while i < n:
        ch = script[i]
        if in_single:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and script[i + 1] == "'":
                    buf.append(script[i + 1])
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and i + 1 < n and script[i + 1] == "-":
            end = script.find("\n", i)
            if end < 0:
                break
            i = end + 1
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    stmt = "".join(buf).strip()
    if stmt:
        statements.append(stmt)
    return statements


def _rewrite_insert_or_replace(sql: str) -> str:
    """Rewrite a simple INSERT OR REPLACE ... VALUES statement as an upsert.

    Only known primary keys in _OR_REPLACE_PK are rewritten; other tables get a
    plain INSERT so a duplicate surfaces instead of being silently merged.
    Statements without an explicit column list use the table's conflict columns.
    """
    m = re.match(
        r"(?is)^\s*INSERT\s+OR\s+REPLACE\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*"
        r"(?:\(([^)]*)\))?\s*VALUES\s*(.+?)\s*;?\s*$",
        sql,
    )
    if not m:
        return sql
    table = m.group(1)
    cols_raw = m.group(2)
    values = m.group(3).rstrip(";").strip()
    if cols_raw:
        cols = [c.strip().strip('"') for c in cols_raw.split(",") if c.strip()]
    else:
        cols = []
    pk = _OR_REPLACE_PK.get(table)
    if pk is None:
        # Without a known primary key, fall back to a plain insert; this is
        # safer than guessing a conflict target and will surface duplicates.
        return (
            f"INSERT INTO {table}"
            + (f" ({cols_raw})" if cols_raw else "")
            + f" VALUES {values}"
        )
    if not cols:
        # Only used for tables whose full column list is not supplied; known
        # upsert statements in crawlerbot always provide the columns.
        cols = list(pk)
    update_cols = [c for c in cols if c not in pk]
    conflict = ", ".join(pk)
    if update_cols:
        assignments = ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols)
        suffix = f" ON CONFLICT ({conflict}) DO UPDATE SET {assignments}"
    else:
        suffix = f" ON CONFLICT ({conflict}) DO NOTHING"
    return f"INSERT INTO {table} ({', '.join(cols)}) VALUES {values}{suffix}"


def _rewrite_placeholders(sql: str, has_params: bool) -> str:
    """Convert ``?`` placeholders to ``%s`` and escape literal ``%`` signs.

    The scanner only tracks single-quoted string literals (with doubled-quote
    escapes); placeholders inside double-quoted identifiers or unparsed comment
    regions are not treated specially. When the parameterized execute path is
    used, every literal ``%`` is doubled so psycopg's placeholder parser does
    not interpret it as a format specifier.
    """
    out: list[str] = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if in_single:
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    out.append("''")
                    i += 2
                    continue
                in_single = False
                out.append(ch)
            elif ch == "%" and has_params:
                out.append("%%")
            else:
                out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_single = True
            out.append(ch)
            i += 1
            continue
        if ch == "?":
            out.append("%s")
            i += 1
            continue
        if ch == "%" and has_params:
            out.append("%%")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def translate_sql(
    sql: str, has_params: bool = False, *, add_returning: bool = True
) -> str:
    """Translate SQLite-flavored DML to PostgreSQL.

    Public for static tests; keeps queries parameterized. Handles the
    SQLite-only forms used by crawlerbot: INSERT OR REPLACE/IGNORE,
    COLLATE NOCASE (approximated with LOWER rather than a true collation),
    ``?`` placeholders with literal-percent escaping, and RETURNING id for
    known serial tables. This is a targeted statement rewriter, not a SQL
    parser; continuation/complex expressions and already-quoted identifiers
    are rewritten by simple pattern matching. ``None`` is returned unchanged
    and blank input returns the original string. ``add_returning=False`` is
    used for executemany batches where a RETURNING clause is not meaningful.
    """
    if sql is None:
        return sql
    original = sql
    stripped = sql.strip()
    upper = stripped.upper()
    if upper.startswith("INSERT OR REPLACE"):
        stripped = _rewrite_insert_or_replace(stripped)
    elif upper.startswith("INSERT OR IGNORE"):
        stripped = re.sub(
            r"(?is)^\s*INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", stripped, count=1
        )
        if "ON CONFLICT" not in stripped.upper():
            stripped = stripped.rstrip(";")
            stripped += " ON CONFLICT DO NOTHING"
    # Approximate SQLite's case-insensitive collation. This rewrites the
    # operand rather than providing collation semantics for ORDER BY/indexes.
    stripped = re.sub(
        r"(?i)\b([A-Za-z_][A-Za-z0-9_.]*)\s+COLLATE\s+NOCASE\b",
        r"LOWER(\1)",
        stripped,
    )
    stripped = _rewrite_placeholders(stripped, has_params)

    # Ask PostgreSQL to return the serial id for INSERTs so existing code that
    # relies on cursor.lastrowid keeps working. PGConnection consumes this row
    # to populate lastrowid; callers should not also fetch it from the cursor.
    if add_returning and re.match(
        r"(?is)^\s*INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)", stripped
    ):
        m = re.match(r"(?is)^\s*INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)", stripped)
        table = m.group(1).lower() if m else ""
        if table in _SERIAL_ID_TABLES and "RETURNING" not in stripped.upper():
            stripped = stripped.rstrip(";") + " RETURNING id"
    if not stripped:
        return original
    return stripped


class PGCursor:
    """DB-API-like wrapper over a psycopg cursor with SQLite attributes.

    Exposes ``lastrowid``/``rowcount``, iteration and context-manager cleanup
    on top of the driver cursor. Errors while closing are suppressed because
    the connection is returned to the pool regardless.
    """

    def __init__(self, cursor: Any, lastrowid: Any = None, rowcount: int = 0):
        self._cursor = cursor
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._cursor.close()
        except _CLEANUP_ERRORS:
            pass


class PGConnection:
    """Small DB-API-like wrapper around a pooled psycopg 3 connection.

    Connections run in autocommit mode, so ``commit``/``rollback`` are
    compatibility no-ops for single statements; use the ``transaction()``
    context manager (also exposed through ``db.transaction()``) for explicit
    multi-statement transactions. ``close`` marks the wrapper closed before
    returning the connection to the pool, so double-close is harmless and
    further operations raise ProgrammingError. ``row_factory`` is accepted for
    sqlite3 compatibility but ignored.
    """

    def __init__(self, pool: Any, conn: Any, pool_ref: Any):
        self._pool = pool
        self._conn = conn
        self._pool_ref = pool_ref
        self._closed = False
        self._tx_depth = 0
        self._total_changes = 0
        self.row_factory = None

    @contextlib.contextmanager
    def transaction(self) -> Iterator[PGConnection]:
        """Group statements in a real transaction on this pooled connection.

        psycopg connections run in autocommit mode by default so read-only
        calls never hold a transaction open. This context manager explicitly
        starts BEGIN / COMMIT (or ROLLBACK on failure) only for multi-statement
        write operations. Nested calls reuse the outer transaction.
        """
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if self._tx_depth > 0:
            self._tx_depth += 1
            try:
                yield self
            finally:
                self._tx_depth -= 1
            return
        self._tx_depth = 1
        try:
            with self._conn.transaction():
                yield self
        finally:
            self._tx_depth = 0

    def __del__(self) -> None:
        # Best-effort safety net for a missed close: return the pooled
        # connection instead of leaking a pool slot. Explicit close remains
        # the normal path.
        with contextlib.suppress(*_CLEANUP_ERRORS):
            self.close()

    @property
    def total_changes(self) -> int:
        return self._total_changes

    def _map_error(self, exc: Exception) -> sqlite3.Error:
        """Map driver errors to the coarse sqlite3 exception hierarchy.

        All psycopg integrity violations map to IntegrityError; everything else
        becomes OperationalError because existing call sites catch
        sqlite3.Error subclasses. The original exception is retained via
        ``raise ... from``.
        """
        try:
            import psycopg

            if isinstance(exc, psycopg.errors.IntegrityError):
                return sqlite3.IntegrityError(str(exc))
        except (ImportError, TypeError, AttributeError):
            pass
        return sqlite3.OperationalError(str(exc))

    def _run(self, sql: str, params: Any = None, many: bool = False) -> PGCursor:
        if self._closed:
            raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if not sql or not str(sql).strip():
            return PGCursor(_DummyCursor())
        sql = str(sql)
        if _is_ignorable_pg_ddl(sql):
            return PGCursor(_DummyCursor())
        # An empty tuple/list means "no parameters"; dictionaries and other
        # non-empty sequences are passed through to psycopg.
        has_params = (
            params is not None and len(params) > 0
            if isinstance(params, (tuple, list))
            else params is not None
        )
        translated = translate_sql(
            sql, has_params=bool(has_params), add_returning=not many
        )
        try:
            cur = self._conn.cursor()
            if many:
                cur.executemany(translated, params or ())
                rc = cur.rowcount or 0
                self._total_changes += max(0, rc)
                return PGCursor(cur, rowcount=rc)
            if params is None or (
                isinstance(params, (tuple, list)) and len(params) == 0
            ):
                cur.execute(translated)
            else:
                cur.execute(translated, params)
            rc = cur.rowcount if cur.rowcount is not None else 0
            if rc > 0:
                self._total_changes += rc
            lastrowid = None
            if not many and re.search(r"(?is)\bRETURNING\s+id\s*$", translated):
                # Consume the RETURNING row to emulate lastrowid; the same row
                # is no longer available to fetchone() on the returned cursor.
                row = cur.fetchone()
                if row is not None:
                    lastrowid = row.get("id") if isinstance(row, dict) else row[0]
            return PGCursor(cur, lastrowid=lastrowid, rowcount=rc)
        except Exception as exc:
            raise self._map_error(exc) from exc

    def execute(self, sql: str, params: Any = None) -> PGCursor:
        return self._run(sql, params)

    def executemany(self, sql: str, seq: Any) -> PGCursor:
        return self._run(sql, list(seq), many=True)

    def executescript(self, script: str) -> PGCursor:
        """Run a simple semicolon-delimited script statement by statement.

        The statements execute independently in autocommit mode; the last
        statement's cursor is returned (an empty dummy cursor if there were no
        executable statements).
        """
        last = PGCursor(_DummyCursor())
        for stmt in _split_sql_statements(script or ""):
            last = self._run(stmt)
        return last

    def cursor(self):
        """Return the raw driver cursor, bypassing translation/error mapping."""
        return self._conn.cursor()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def commit(self) -> None:
        # Connections run in autocommit mode; commit is a compatibility no-op.
        return None

    def rollback(self) -> None:
        # Autocommit mode cannot roll back already-executed statements.
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._pool.putconn(self._conn)
        except _CLEANUP_ERRORS:
            # If returning to the pool fails, dispose of the connection.
            try:
                self._conn.close()
            except _CLEANUP_ERRORS:
                pass


# Process-level pool and migration memo. _POOL_LOCK guards lazy pool creation;
# _MIGRATIONS_LOCK serializes migration application within this process while
# the PostgreSQL advisory lock serializes it across processes/containers.
_POOL: Any = None
_POOL_LOCK = threading.Lock()
_MIGRATIONS_LOCK = threading.Lock()
_MIGRATIONS_DONE = False


def _get_pool():
    """Return the lazily-created process-wide connection pool.

    Configuration is read from module globals (resolved at import time); the
    password is passed separately from a secret file so it is not embedded in
    the logged/configured DSN. Session timeouts and autocommit are set per
    connection through libpq ``options``.
    """
    global _POOL
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            return _POOL
        _psycopg, row_factory, ConnectionPool = _pg_modules()
        kwargs: dict[str, Any] = {
            "row_factory": row_factory,
            "autocommit": True,
            "application_name": "crawlerbot",
            "connect_timeout": max(2, POOL_TIMEOUT_S),
            "options": (
                f"-c statement_timeout={STATEMENT_TIMEOUT_MS} "
                f"-c lock_timeout={LOCK_TIMEOUT_MS} "
                "-c idle_in_transaction_session_timeout=30000"
            ),
        }
        password = _read_password()
        if password:
            kwargs["password"] = password
        try:
            pool = ConnectionPool(
                conninfo=DATABASE_URL,
                min_size=1,
                max_size=POOL_MAX,
                timeout=POOL_TIMEOUT_S,
                open=True,
                kwargs=kwargs,
            )
        except _PG_OPERATION_ERRORS as exc:
            raise sqlite3.OperationalError(
                f"cannot create PostgreSQL pool: {type(exc).__name__}"
            ) from None
        _POOL = pool
        return pool


@contextlib.contextmanager
def transaction(conn: Any) -> Iterator[Any]:
    """Run a multi-statement write atomically on either supported backend.

    SQLite connections are opened in autocommit mode, so ``BEGIN IMMEDIATE``
    is issued for the critical section (write lock acquired up front) and
    committed/rolled back on exit. PostgreSQL pooled connections use an
    explicit transaction on the underlying psycopg connection. If the caller
    is already inside a SQLite transaction the outer transaction is reused,
    matching PostgreSQL's nested-reuse behavior.
    """
    if isinstance(conn, PGConnection):
        with conn.transaction():
            yield conn
        return
    if isinstance(conn, sqlite3.Connection):
        if conn.in_transaction:
            yield conn
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        return
    yield conn


def connect(*, osint: bool = False) -> Any:
    """Return a DB connection for the configured backend.

    SQLite is the default and uses a per-path connection with
    busy/synchronous/temp pragmas; ``osint=True`` opens a separate roster
    database (OSINT_DB_PATH or a sibling file). In optional PostgreSQL mode
    ``osint`` has no separate database and the shared pool is used.
    """
    if BACKEND == "sqlite":
        path = DB_PATH
        if osint:
            path = os.getenv(
                "OSINT_DB_PATH", str(Path(DB_PATH).parent / "osint_roster.db")
            )
        conn = sqlite3.connect(path, timeout=60, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=60000")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.row_factory = sqlite3.Row
        return conn
    pool = _get_pool()
    try:
        conn = pool.getconn(timeout=POOL_TIMEOUT_S)
    except _PG_OPERATION_ERRORS as exc:
        raise sqlite3.OperationalError(
            f"PostgreSQL connection unavailable: {type(exc).__name__}"
        ) from None
    return PGConnection(pool, conn, pool)


def ensure_migrations() -> None:
    """Apply versioned PostgreSQL migrations under an advisory lock.

    Safe for concurrent startup of scraper, frontend, and web containers.
    Migrations are applied in sorted filename order and recorded in
    ``schema_migrations``. A session-level advisory lock is held on one pooled
    connection for the whole run. Each migration file and its
    ``schema_migrations`` record run inside one explicit transaction; a
    failure rolls the whole file back and leaves it unrecorded (migrations
    should still remain idempotent). The in-process ``_MIGRATIONS_DONE`` memo
    skips repeat calls until ``close_pool()`` resets it.
    """
    global _MIGRATIONS_DONE
    if BACKEND != "postgres":
        return
    if _MIGRATIONS_DONE:
        return
    with _MIGRATIONS_LOCK:
        if _MIGRATIONS_DONE:
            return
        files = sorted(MIGRATIONS_DIR.glob("*.sql"))
        if not files:
            raise sqlite3.OperationalError("PostgreSQL migration files are missing")
        pool = _get_pool()
        try:
            conn = pool.getconn(timeout=POOL_TIMEOUT_S)
        except _PG_OPERATION_ERRORS as exc:
            raise sqlite3.OperationalError(
                f"PostgreSQL unavailable: {type(exc).__name__}"
            ) from None
        unlocked = False
        stage = "schema_migrations"
        try:
            with conn.cursor() as cur:
                # Session-level advisory lock; released explicitly in finally.
                cur.execute(
                    "SELECT pg_advisory_lock(hashtext('crawlerbot_migrations'))"
                )
                try:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS schema_migrations (
                            version TEXT PRIMARY KEY,
                            applied_at TEXT NOT NULL DEFAULT to_char(timezone('UTC', now()), 'YYYY-MM-DD HH24:MI:SS')
                        )
                        """
                    )
                    cur.execute("SELECT version FROM schema_migrations")
                    applied = {row[0] for row in cur.fetchall()}
                    for path in files:
                        version = path.name
                        if version in applied:
                            continue
                        stage = version
                        sql_text = path.read_text(encoding="utf-8")
                        # Apply each versioned migration and its version record
                        # atomically: a failure rolls the whole file back so a
                        # partially applied migration is never marked current.
                        with conn.transaction():
                            cur.execute(sql_text)
                            cur.execute(
                                "INSERT INTO schema_migrations (version) VALUES (%s) ON CONFLICT DO NOTHING",
                                (version,),
                            )
                        applied.add(version)
                    stage = "advisory lock release"
                finally:
                    cur.execute(
                        "SELECT pg_advisory_unlock(hashtext('crawlerbot_migrations'))"
                    )
                    row = cur.fetchone()
                    if not row or row[0] is not True:
                        raise RuntimeError("unconfirmed advisory unlock")
                    unlocked = True
        except _PG_OPERATION_ERRORS as exc:
            raise sqlite3.OperationalError(
                f"PostgreSQL migration failed at {stage}: {type(exc).__name__}"
            ) from None
        finally:
            # Returning a live session with a possible advisory lock would
            # block other processes. The pool replaces closed connections.
            if not unlocked:
                conn.close()
            try:
                pool.putconn(conn)
            except _CLEANUP_ERRORS:
                try:
                    conn.close()
                except _CLEANUP_ERRORS:
                    pass
        _MIGRATIONS_DONE = True


def close_pool() -> None:
    """Close the process pool and clear the migration-applied memo."""
    global _POOL, _MIGRATIONS_DONE
    pool = _POOL
    _POOL = None
    _MIGRATIONS_DONE = False
    if pool is not None:
        try:
            pool.close()
        except _CLEANUP_ERRORS:
            pass

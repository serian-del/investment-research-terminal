"""Engine and session management."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from invterm.config import get_settings
from invterm.db.models import Base, Setting, Watchlist
from invterm.defaults import DEFAULT_SETTINGS

_engines: dict[str, Engine] = {}

DEFAULT_WATCHLISTS = [
    ("Long-term opportunities", "long_term"),
    ("Swing trading", "swing"),
    ("Undervalued", "undervalued"),
    ("Growth", "growth"),
    ("Dividend", "dividend"),
    ("Approaching entry", "near_entry"),
]


BUSY_TIMEOUT_S = 60  # how long a writer waits for another writer (the app and scheduler share the file)


def set_busy_timeout(seconds: float) -> None:
    """Change how long this process waits for a locked database. Call before the first engine is made."""
    global BUSY_TIMEOUT_S
    BUSY_TIMEOUT_S = seconds

# (index name, table, columns)
INDEXES = [
    ("ix_quotes_ticker_retrieved", "quotes", "ticker, retrieved_at DESC"),
    ("ix_fx_pair_retrieved", "fx_rates", "base, quote, retrieved_at DESC"),
    ("ix_fundamentals_ticker_retrieved", "fundamentals_snapshots", "ticker, retrieved_at DESC"),
    ("ix_holdings_active", "holdings", "is_active, ticker"),
    ("ix_transactions_type_ts", "transactions", "type, ts"),
]


def _sqlite_pragmas(dbapi_conn, _record):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA journal_mode=WAL")
    # The app, the CLI and scheduled jobs share one file: wait for another writer instead of failing at once.
    cur.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_S * 1000}")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()


def get_engine(db_path: Path | str | None = None) -> Engine:
    if db_path is None:
        s = get_settings()
        s.ensure_dirs()
        db_path = s.db_path
    url = "sqlite://" if str(db_path) == ":memory:" else f"sqlite:///{db_path}"
    if url not in _engines:
        kwargs = {}
        if url == "sqlite://":
            from sqlalchemy.pool import StaticPool

            kwargs = {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
        else:
            kwargs = {"connect_args": {"check_same_thread": False, "timeout": BUSY_TIMEOUT_S}}
        eng = create_engine(url, future=True, **kwargs)
        event.listen(eng, "connect", _sqlite_pragmas)
        _engines[url] = eng
    return _engines[url]


def dispose_engines() -> None:
    for e in _engines.values():
        e.dispose()
    _engines.clear()


def _pending_data_changes(engine: Engine) -> list[str]:
    """Migration steps that would alter or remove stored rows (index creation is not one)."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    tables = set(insp.get_table_names())
    todo = []
    for table in ("holdings", "transactions", "cash_balances"):
        if table in tables and "account" not in {x["name"] for x in insp.get_columns(table)}:
            todo.append(f"add account to {table}")
    if "price_history" in tables:
        with engine.connect() as c:
            if c.execute(text("SELECT 1 FROM price_history WHERE source='sample' AND interval='1d' LIMIT 1")).first():
                todo.append("remove legacy sample price bars")
    return todo


def _backup_before_migration(engine: Engine, steps: list[str]) -> Path | None:
    """Copy the database file aside before a migration changes stored data.

    The copy goes to backups/pre-migration (kept separately from the nightly rotation). If the
    copy cannot be made the migration does not run: an old database is never altered unprotected.
    """
    import logging

    db_file = engine.url.database
    if not db_file or db_file == ":memory:" or not Path(db_file).exists():
        return None
    from invterm.db.backup import backup_database

    target_dir = Path(db_file).parent / "backups" / "pre-migration"
    try:
        target = backup_database(Path(db_file), target_dir, keep=5)
    except Exception as exc:  # noqa: BLE001 - any failure must stop the migration
        raise RuntimeError(f"could not back up {db_file} before migrating ({'; '.join(steps)}): {exc}. "
                           "Nothing was changed.") from exc
    logging.getLogger("invterm.db").warning("database backed up to %s before migration: %s", target, "; ".join(steps))
    return target


def _migrate(engine: Engine) -> None:
    """Small additive migrations for databases created by earlier versions.

    Any step that changes stored rows is preceded by an automatic backup of the database file.
    """
    from sqlalchemy import inspect, text

    steps = _pending_data_changes(engine)
    if steps:
        _backup_before_migration(engine, steps)
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    with engine.begin() as c:
        if "account" not in {x["name"] for x in insp.get_columns("holdings")}:
            c.execute(text("ALTER TABLE holdings ADD COLUMN account VARCHAR(48) DEFAULT 'Main'"))
            c.execute(text("UPDATE holdings SET account='Main' WHERE account IS NULL"))
        if "account" not in {x["name"] for x in insp.get_columns("transactions")}:
            c.execute(text("ALTER TABLE transactions ADD COLUMN account VARCHAR(48)"))
        if "account" not in {x["name"] for x in insp.get_columns("cash_balances")}:
            # rebuild: the unique key changes from (currency) to (account, currency)
            c.execute(text("ALTER TABLE cash_balances RENAME TO cash_balances_old"))
            Base.metadata.tables["cash_balances"].create(c)
            c.execute(text("INSERT INTO cash_balances (id, account, currency, amount, as_of, source) "
                           "SELECT id, 'Main', currency, amount, as_of, source FROM cash_balances_old"))
            c.execute(text("DROP TABLE cash_balances_old"))
        if "remove legacy sample price bars" in steps:
            # Synthetic bars written by sample mode before it had its own interval code ("s1d"): they shared
            # rows with real history. They are regenerated on demand, so removing them loses nothing real.
            c.execute(text("DELETE FROM price_history WHERE source='sample' AND interval='1d'"))
        # Indexes for the lookups every page makes (latest quote per ticker, latest FX rate, latest
        # fundamentals, active holdings, transactions by type). IF NOT EXISTS keeps this safe to re-run.
        for name, table, cols in INDEXES:
            if table in tables:
                c.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})"))


def init_db(engine: Engine | None = None) -> Engine:
    engine = engine or get_engine()
    Base.metadata.create_all(engine)
    _migrate(engine)
    with Session(engine) as s:
        for key, value in DEFAULT_SETTINGS.items():
            if s.get(Setting, key) is None:
                s.add(Setting(key=key, value=value))
        existing = set(s.scalars(select(Watchlist.name)))
        for name, kind in DEFAULT_WATCHLISTS:
            if name not in existing:
                s.add(Watchlist(name=name, kind=kind))
        s.commit()
    return engine


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    engine = engine or get_engine()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_setting(session: Session, key: str, default=None):
    row = session.get(Setting, key)
    if row is None:
        return DEFAULT_SETTINGS.get(key, default)
    return row.value


def set_setting(session: Session, key: str, value) -> None:
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value

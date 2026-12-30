"""The portfolio's storage: one SQLite file in the add-on's data area.

palaia has one owner per install (plan 8.1), so the file holds that owner's
data and nothing else. It keeps only the owner's own data (plan section 2):
portfolios, instruments as resolved once (6.6) with each service's own
symbol for them, transactions, supplied prices, the last valuation price per
instrument, confirmed price jumps, and watchlists (6.5).
It never keeps a price history, and never a price from a service whose
terms forbid storing it; :meth:`Store.save_valuation_price` refuses those.

The schema grows by numbered migrations (``MIGRATIONS``); the file records
the version it has in ``PRAGMA user_version``. A follow-up feature appends
a migration, it never edits an applied one.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DB_NAME = "portfolio.sqlite3"

TRANSACTION_TYPES = (
    "buy",
    "sell",
    "delivery_in",
    "delivery_out",
    "dividend",
    "split",
    "corporate_action",
)

MIGRATIONS: tuple[str, ...] = (
    # 1: portfolios, instruments, transactions, supplied prices, valuation
    # references and confirmed jumps.
    """
    CREATE TABLE portfolios (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        broker TEXT,
        base_currency TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'transactions'
            CHECK (kind IN ('transactions', 'cointracking')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX portfolios_one_cointracking
        ON portfolios(kind) WHERE kind = 'cointracking';

    CREATE TABLE instruments (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('security', 'crypto')),
        isin TEXT,
        wkn TEXT,
        symbol TEXT,
        exchange TEXT,
        coin TEXT,
        name TEXT,
        figi TEXT,
        currency TEXT,
        type TEXT NOT NULL DEFAULT 'other',
        resolved_by TEXT,
        created_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX instruments_isin ON instruments(isin) WHERE isin IS NOT NULL;
    CREATE UNIQUE INDEX instruments_coin ON instruments(coin) WHERE coin IS NOT NULL;

    CREATE TABLE transactions (
        id INTEGER PRIMARY KEY,
        portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
        instrument_id INTEGER NOT NULL REFERENCES instruments(id),
        type TEXT NOT NULL CHECK (type IN ('buy', 'sell', 'delivery_in', 'delivery_out',
                                           'dividend', 'split', 'corporate_action')),
        date TEXT NOT NULL,
        quantity REAL,
        price REAL,
        currency TEXT,
        unit TEXT,
        fees REAL NOT NULL DEFAULT 0,
        taxes REAL NOT NULL DEFAULT 0,
        note TEXT,
        external_ref TEXT,
        provisional INTEGER NOT NULL DEFAULT 0,
        new_instrument_id INTEGER REFERENCES instruments(id),
        ratio_from REAL,
        ratio_to REAL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE UNIQUE INDEX transactions_external_ref
        ON transactions(portfolio_id, external_ref) WHERE external_ref IS NOT NULL;
    CREATE INDEX transactions_portfolio ON transactions(portfolio_id, date, id);
    CREATE INDEX transactions_instrument ON transactions(instrument_id);

    CREATE TABLE supplied_prices (
        instrument_id INTEGER PRIMARY KEY REFERENCES instruments(id),
        price REAL NOT NULL,
        currency TEXT NOT NULL,
        unit TEXT NOT NULL,
        source TEXT NOT NULL,
        price_time TEXT NOT NULL,
        supplied_at TEXT NOT NULL
    );

    CREATE TABLE valuation_prices (
        instrument_id INTEGER PRIMARY KEY REFERENCES instruments(id),
        price REAL NOT NULL,
        currency TEXT NOT NULL,
        unit TEXT NOT NULL,
        provider TEXT NOT NULL,
        price_time TEXT,
        stored_at TEXT NOT NULL
    );

    CREATE TABLE price_confirmations (
        id INTEGER PRIMARY KEY,
        instrument_id INTEGER NOT NULL REFERENCES instruments(id),
        reference_kind TEXT NOT NULL,
        reference_hash TEXT NOT NULL,
        reason TEXT NOT NULL,
        confirmed_at TEXT NOT NULL
    );
    CREATE INDEX price_confirmations_instrument ON price_confirmations(instrument_id);
    """,
    # 2: watchlists and their entries (plan 6.5), and each service's own
    # symbol of an instrument, resolved once (6.6).
    """
    CREATE TABLE watchlists (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE watchlist_entries (
        id INTEGER PRIMARY KEY,
        watchlist_id INTEGER NOT NULL REFERENCES watchlists(id) ON DELETE CASCADE,
        instrument_id INTEGER NOT NULL REFERENCES instruments(id),
        note TEXT,
        target_price REAL CHECK (target_price IS NULL OR target_price > 0),
        stop_price REAL CHECK (stop_price IS NULL OR stop_price > 0),
        currency TEXT,
        unit TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK ((target_price IS NULL AND stop_price IS NULL)
               OR (currency IS NOT NULL AND unit IS NOT NULL))
    );
    CREATE UNIQUE INDEX watchlist_entries_instrument
        ON watchlist_entries(watchlist_id, instrument_id);

    CREATE TABLE instrument_symbols (
        instrument_id INTEGER NOT NULL REFERENCES instruments(id),
        service TEXT NOT NULL,
        symbol TEXT NOT NULL,
        exchange TEXT,
        provider_symbol TEXT,
        resolved_at TEXT NOT NULL,
        PRIMARY KEY (instrument_id, service)
    );
    """,
    # 3: latest bank snapshots for explicit reconciliation proposals, never credentials.
    """
    CREATE TABLE bank_snapshots (
        connection TEXT NOT NULL,
        account_id TEXT NOT NULL,
        operation TEXT NOT NULL,
        data TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        PRIMARY KEY (connection, account_id, operation)
    );
    """,
    # 4: rejected PIN verifiers, never the PIN. Separate from bank snapshots/results.
    """
    CREATE TABLE bank_pin_rejections (
        connection TEXT PRIMARY KEY,
        salt BLOB NOT NULL,
        digest BLOB NOT NULL
    );
    """,
    # 5: this connection's value in the owner's setting bank_unlocked at the
    # rejection; the block holds until the owner enters a new one.
    """
    ALTER TABLE bank_pin_rejections ADD COLUMN unlocked TEXT NOT NULL DEFAULT '';
    """,
    # 6: the IDs under which a bank listed an IBAN, hashed. The ID changes when
    # the bank starts to name a subaccount; its bookings must stay recognized.
    """
    CREATE TABLE bank_accounts (
        bank TEXT NOT NULL,
        account_id TEXT NOT NULL,
        iban TEXT NOT NULL,
        first_listing INTEGER NOT NULL,
        last_listing INTEGER NOT NULL,
        PRIMARY KEY (bank, account_id)
    );
    """,
    # 7: how far a confirmed price lay from its reference (price / reference,
    # four significant digits, so no service's price is kept). Empty for older
    # confirmations: what they confirmed is unknown, so they no longer count.
    """
    ALTER TABLE price_confirmations ADD COLUMN confirmed_factor REAL;
    """,
)


class StoreError(Exception):
    """A write the store refuses; the message is safe to show."""


class NotStorable(StoreError):
    """A price from a service whose terms forbid storing it."""


def wkn_of(isin: str | None) -> str | None:
    """The WKN inside a German ISIN (DE, three zeros, WKN, check digit)."""
    return isin[5:11] if isin and len(isin) == 12 and isin.startswith("DE000") else None


def contradict(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two securities' identifiers say that they are different."""
    if a.get("isin") and b.get("isin"):
        return a["isin"] != b["isin"]
    known = [{x.get("wkn"), wkn_of(x.get("isin"))} - {None, ""} for x in (a, b)]
    return bool(known[0] and known[1]) and len(known[0] | known[1]) > 1


def exact_now() -> str:
    """With microseconds, where the order within a second matters."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class Store:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._depth = 0

    # ------------------------------------------------------------- opening

    @classmethod
    def open(cls, data_dir: Path | str) -> Store:
        """Open (and create or migrate) the database in ``data_dir``."""
        path = Path(data_dir)
        path.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            path / DB_NAME, isolation_level=None, check_same_thread=False, timeout=10
        )
        store = cls(conn)
        store._prepare()
        return store

    @classmethod
    def memory(cls) -> Store:
        conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        store = cls(conn)
        store._prepare()
        return store

    def _prepare(self) -> None:
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.migrate()

    @property
    def version(self) -> int:
        return int(self.conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        current = self.version
        if current > len(MIGRATIONS):
            raise StoreError(
                f"The portfolio database has schema version {current}, newer than this "
                f"add-on knows ({len(MIGRATIONS)}); update the add-on."
            )
        for number, script in enumerate(MIGRATIONS[current:], start=current + 1):
            # executescript commits first; the version moves with the script.
            self.conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """All writes inside happen together or not at all (nests)."""
        name = f"sp{self._depth}"
        self.conn.execute(f"SAVEPOINT {name}")
        self._depth += 1
        try:
            yield
        except BaseException:
            self.conn.execute(f"ROLLBACK TO {name}")
            self.conn.execute(f"RELEASE {name}")
            raise
        else:
            self.conn.execute(f"RELEASE {name}")
        finally:
            self._depth -= 1

    # ------------------------------------------------------------- helpers

    def _one(self, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, args).fetchone()
        return dict(row) if row is not None else None

    def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    # ----------------------------------------------------------- portfolios

    def bank_pin_rejection(self, connection: str, unlocked: str = "") -> tuple[bytes, bytes] | None:
        """The rejected PIN's verifier, unless the owner has unlocked since.

        Only a new value lifts the block, never a removed one.
        """
        row = self.conn.execute(
            "SELECT salt, digest FROM bank_pin_rejections "
            "WHERE connection = ? AND (? = '' OR unlocked = ?)",
            (connection, unlocked, unlocked),
        ).fetchone()
        return (row["salt"], row["digest"]) if row else None

    def reject_bank_pin(
        self, connection: str, salt: bytes, digest: bytes, unlocked: str = ""
    ) -> None:
        self.conn.execute(
            "INSERT INTO bank_pin_rejections (connection, salt, digest, unlocked) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(connection) DO UPDATE SET "
            "salt = excluded.salt, digest = excluded.digest, unlocked = excluded.unlocked",
            (connection, salt, digest, unlocked),
        )

    def bank_accounts_listed(self, bank: str, accounts: dict[str, str]) -> None:
        """Remember one complete listing: account ID to hashed IBAN."""
        with self.transaction():
            (last,) = self.conn.execute(
                "SELECT COALESCE(MAX(last_listing), 0) FROM bank_accounts"
            ).fetchone()
            for account_id, iban in accounts.items():
                self.conn.execute(
                    "INSERT INTO bank_accounts VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(bank, account_id) DO UPDATE SET "
                    "iban = excluded.iban, last_listing = excluded.last_listing",
                    (bank, account_id, iban, last + 1, last + 1),
                )

    def other_bank_account_ids(self, bank: str, account_id: str) -> list[str]:
        """The account's IDs before and after a change: same IBAN, one gone before
        the other appeared. IDs that were ever listed together are distinct accounts."""
        return [
            row["account_id"]
            for row in self._all(
                "SELECT other.account_id FROM bank_accounts AS own JOIN bank_accounts AS other "
                "ON other.bank = own.bank AND other.iban = own.iban "
                "AND (other.last_listing < own.first_listing "
                "OR own.last_listing < other.first_listing) "
                "WHERE own.bank = ? AND own.account_id = ? ORDER BY other.last_listing DESC",
                (bank, account_id),
            )
        ]

    def bank_snapshot(self, connection: str, account_id: str, operation: str, data: dict) -> None:
        self.conn.execute(
            "INSERT INTO bank_snapshots VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(connection, account_id, operation) DO UPDATE SET "
            "data = excluded.data, fetched_at = excluded.fetched_at",
            (connection, account_id, operation, json.dumps(data), now_iso()),
        )

    def get_bank_snapshot(self, connection: str, account_id: str, operation: str) -> dict | None:
        row = self._one(
            "SELECT data, fetched_at FROM bank_snapshots "
            "WHERE connection = ? AND account_id = ? AND operation = ?",
            (connection, account_id, operation),
        )
        return {"data": json.loads(row["data"]), "fetched_at": row["fetched_at"]} if row else None

    def portfolios(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM portfolios ORDER BY id")

    def portfolio(self, portfolio_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM portfolios WHERE id = ?", (portfolio_id,))

    def portfolio_by_name(self, name: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM portfolios WHERE name = ?", (name,))

    def cointracking_portfolio(self) -> dict[str, Any] | None:
        return self._one("SELECT * FROM portfolios WHERE kind = 'cointracking'")

    def add_portfolio(
        self, name: str, broker: str | None, base_currency: str, kind: str = "transactions"
    ) -> dict[str, Any]:
        if self.portfolio_by_name(name) is not None:
            raise StoreError(f"A portfolio named {name!r} exists already.")
        stamp = now_iso()
        cur = self.conn.execute(
            "INSERT INTO portfolios (name, broker, base_currency, kind, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, broker, base_currency, kind, stamp, stamp),
        )
        return self.portfolio(int(cur.lastrowid or 0)) or {}

    def update_portfolio(self, portfolio_id: int, **fields: Any) -> dict[str, Any]:
        allowed = {"name", "broker", "base_currency"}
        changes = {k: v for k, v in fields.items() if k in allowed}
        if "name" in changes:
            other = self.portfolio_by_name(changes["name"])
            if other is not None and other["id"] != portfolio_id:
                raise StoreError(f"A portfolio named {changes['name']!r} exists already.")
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)
            self.conn.execute(
                f"UPDATE portfolios SET {sets}, updated_at = ? WHERE id = ?",  # noqa: S608 - fixed names
                (*changes.values(), now_iso(), portfolio_id),
            )
        return self.portfolio(portfolio_id) or {}

    def delete_portfolio(self, portfolio_id: int) -> None:
        self.conn.execute("DELETE FROM portfolios WHERE id = ?", (portfolio_id,))

    # ---------------------------------------------------------- instruments

    def instrument(self, instrument_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM instruments WHERE id = ?", (instrument_id,))

    def instruments(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM instruments ORDER BY id")

    def find_instrument(
        self,
        *,
        isin: str | None = None,
        wkn: str | None = None,
        symbol: str | None = None,
        exchange: str | None = None,
        coin: str | None = None,
    ) -> dict[str, Any] | None:
        """The stored instrument these identifiers name, if any. An ISIN or a
        coin decides alone; a WKN next; a symbol only with the same exchange
        (or both without one). A German ISIN contains the WKN, so either finds
        an instrument stored with the other."""
        if coin:
            return self._one("SELECT * FROM instruments WHERE coin = ?", (coin,))
        if isin:
            hit = self._one("SELECT * FROM instruments WHERE isin = ?", (isin,))
            known = wkn_of(isin) or wkn
            if hit is None and known:
                hit = self._one(
                    "SELECT * FROM instruments WHERE isin IS NULL AND wkn = ? ORDER BY id", (known,)
                )
            return hit
        if wkn:
            # The entry stored with this WKN first: an older database can hold
            # the security a second time under its ISIN.
            hit = self._one(
                "SELECT * FROM instruments WHERE wkn = ? OR substr(isin, 1, 11) = 'DE000' || ? "
                "ORDER BY wkn IS NOT ?, id",
                (wkn, wkn, wkn),
            )
            if hit is not None:
                return hit
        rows = self.listed_as(symbol, exchange, wkn=wkn) if symbol else []
        return rows[0] if rows else None

    def listed_as(
        self, symbol: str, exchange: str | None, *, wkn: str | None = None
    ) -> list[dict[str, Any]]:
        """The securities stored with exactly this symbol and exchange (or
        without one), except those known to have another WKN."""
        rows = self._all(
            "SELECT * FROM instruments WHERE kind = 'security' AND symbol = ? "
            "AND COALESCE(exchange, '') = ? ORDER BY id",
            (symbol, exchange or ""),
        )
        return [r for r in rows if not contradict(r, {"wkn": wkn})]

    def add_instrument(self, **fields: Any) -> dict[str, Any]:
        columns = (
            "kind",
            "isin",
            "wkn",
            "symbol",
            "exchange",
            "coin",
            "name",
            "figi",
            "currency",
            "type",
            "resolved_by",
        )
        values = [fields.get(c) for c in columns]
        if values[columns.index("type")] is None:
            values[columns.index("type")] = "other"
        cur = self.conn.execute(
            f"INSERT INTO instruments ({', '.join(columns)}, created_at) "  # noqa: S608 - fixed names
            f"VALUES ({', '.join('?' for _ in columns)}, ?)",
            (*values, now_iso()),
        )
        return self.instrument(int(cur.lastrowid or 0)) or {}

    INSTRUMENT_COLUMNS = (
        "isin",
        "wkn",
        "symbol",
        "exchange",
        "name",
        "figi",
        "currency",
        "type",
        "resolved_by",
    )

    def update_instrument(self, instrument_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        changes = {k: v for k, v in fields.items() if k in self.INSTRUMENT_COLUMNS}
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)
            self.conn.execute(
                f"UPDATE instruments SET {sets} WHERE id = ?",  # noqa: S608 - fixed names
                (*changes.values(), instrument_id),
            )
        return self.instrument(instrument_id) or {}

    def forget_listing(self, instrument_id: int, *, supplied: bool = False) -> None:
        """Drop what was kept for the listing the instrument had before its
        identifiers were corrected; ``supplied``: also its supplied price."""
        tables = ("instrument_symbols", "valuation_prices", "price_confirmations")
        for table in (*tables, *(("supplied_prices",) if supplied else ())):
            self.conn.execute(
                f"DELETE FROM {table} WHERE instrument_id = ?",  # noqa: S608 - fixed names
                (instrument_id,),
            )

    def merge_instrument(self, old: int, new: int) -> dict[str, Any]:
        """Move everything stored for ``old`` to ``new`` and delete ``old``.
        A split recorded for both in one portfolio counts once. Returns what
        was moved and which splits were removed or made neutral."""
        splits = [a for a in self.corporate_actions() if a["type"] == "split"]

        def key(a: dict[str, Any]) -> tuple[Any, ...]:
            ratio = float(a["ratio_to"]) / float(a["ratio_from"])
            return a["portfolio_id"], a["date"], f"{ratio:.12g}"

        kept = Counter(key(a) for a in splits if int(a["instrument_id"]) == new)
        doubled = []
        for a in splits:
            if int(a["instrument_id"]) != old or not kept[key(a)]:
                continue
            kept[key(a)] -= 1
            doubled.append(a)
            if a["external_ref"] is None and a["note"] is None:
                self.delete_transaction(int(a["id"]))
                continue
            # Stays with its reference, so importing it again books nothing.
            note = f"Recorded twice before merging: {a['ratio_from']:g} to {a['ratio_to']:g}."
            self.update_transaction(
                int(a["id"]),
                {"ratio_from": 1, "ratio_to": 1, "note": f"{a['note'] or ''}\n{note}".strip()},
            )
        moved = [
            r["id"]
            for r in self._all(
                "SELECT id FROM transactions WHERE instrument_id = ? OR new_instrument_id = ? "
                "ORDER BY id",
                (old, old),
            )
        ]
        for column in ("instrument_id", "new_instrument_id"):
            self.conn.execute(
                f"UPDATE transactions SET {column} = ? WHERE {column} = ?",  # noqa: S608
                (new, old),
            )
        entries = self._all("SELECT * FROM watchlist_entries WHERE instrument_id = ?", (old,))
        for entry in entries:
            other = self.entry_for(int(entry["watchlist_id"]), new)
            if other is None:
                self.conn.execute(
                    "UPDATE watchlist_entries SET instrument_id = ? WHERE id = ?",
                    (new, entry["id"]),
                )
                continue
            fields: dict[str, Any] = {}
            notes = [n for n in (other["note"], entry["note"]) if n]
            notes = list(dict.fromkeys(notes))
            levels = ("target_price", "stop_price")
            money = ("currency", "unit")
            theirs, ours = ({k: e[k] for k in levels if e[k] is not None} for e in (entry, other))
            if theirs and ours:
                if any(entry[k] != other[k] for k in money) or any(
                    theirs[k] != ours[k] for k in theirs.keys() & ours.keys()
                ):
                    raise StoreError(
                        f"Watchlist {entry['watchlist_id']} has both, with different target or "
                        "stop prices or currencies. Set the ones to keep on one entry and remove "
                        "the other with watchlist_edit and watchlist_remove, then join them. "
                        "Nothing was changed."
                    )
            if theirs:
                fields.update(theirs, **{k: entry[k] for k in money})
            fields["note"] = "\n".join(notes) or None
            self.update_entry(int(other["id"]), fields)
            self.delete_entry(int(entry["id"]))
        prices = [p for p in (self.supplied_price(old), self.supplied_price(new)) if p]
        if prices:
            newest = max(prices, key=lambda p: str(p["price_time"]))
            self.conn.execute(
                "DELETE FROM supplied_prices WHERE instrument_id IN (?, ?)", (old, new)
            )
            self.conn.execute(
                "INSERT INTO supplied_prices (instrument_id, price, currency, unit, source, "
                "price_time, supplied_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    new,
                    *(newest[k] for k in ("price", "currency", "unit", "source", "price_time")),
                    newest["supplied_at"],
                ),
            )
        self.conn.execute(
            "UPDATE OR IGNORE instrument_symbols SET instrument_id = ? WHERE instrument_id = ?",
            (new, old),
        )
        self.forget_listing(old)
        self.conn.execute("DELETE FROM instruments WHERE id = ?", (old,))
        return {"moved": moved, "doubled": doubled}

    # --------------------------------------------------------- transactions

    def transaction_row(self, tx_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM transactions WHERE id = ?", (tx_id,))

    def transactions_of(self, portfolio_id: int) -> list[dict[str, Any]]:
        """All transactions of a portfolio in booking order (date, then ID)."""
        return self._all(
            "SELECT * FROM transactions WHERE portfolio_id = ? ORDER BY date, id", (portfolio_id,)
        )

    def all_transactions(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM transactions ORDER BY date, id")

    def transaction_by_ref(self, portfolio_id: int, external_ref: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM transactions WHERE portfolio_id = ? AND external_ref = ?",
            (portfolio_id, external_ref),
        )

    def provisional_transactions(self, portfolio_id: int) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM transactions WHERE portfolio_id = ? AND provisional = 1 "
            "ORDER BY date, id",
            (portfolio_id,),
        )

    TX_COLUMNS = (
        "portfolio_id",
        "instrument_id",
        "type",
        "date",
        "quantity",
        "price",
        "currency",
        "unit",
        "fees",
        "taxes",
        "note",
        "external_ref",
        "provisional",
        "new_instrument_id",
        "ratio_from",
        "ratio_to",
    )

    def add_transaction(self, fields: dict[str, Any]) -> dict[str, Any]:
        stamp = now_iso()
        defaults = {"fees": 0.0, "taxes": 0.0, "provisional": 0}
        values = [fields.get(c, defaults.get(c)) for c in self.TX_COLUMNS]
        cur = self.conn.execute(
            f"INSERT INTO transactions ({', '.join(self.TX_COLUMNS)}, created_at, updated_at) "  # noqa: S608
            f"VALUES ({', '.join('?' for _ in self.TX_COLUMNS)}, ?, ?)",
            (*values, exact_now(), stamp),
        )
        return self.transaction_row(int(cur.lastrowid or 0)) or {}

    def update_transaction(self, tx_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        changes = {k: v for k, v in fields.items() if k in self.TX_COLUMNS and k != "portfolio_id"}
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)
            self.conn.execute(
                f"UPDATE transactions SET {sets}, updated_at = ? WHERE id = ?",  # noqa: S608
                (*changes.values(), now_iso(), tx_id),
            )
        return self.transaction_row(tx_id) or {}

    def delete_transaction(self, tx_id: int) -> None:
        self.conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))

    def corporate_actions(self) -> list[dict[str, Any]]:
        """Splits and changes of instrument across all portfolios."""
        return self._all(
            "SELECT * FROM transactions WHERE type IN ('split', 'corporate_action') "
            "ORDER BY date, id"
        )

    def last_priced_transaction(self, instrument_id: int) -> dict[str, Any] | None:
        """The most recent buy, sell or delivery of the instrument with a price."""
        return self._one(
            "SELECT * FROM transactions WHERE instrument_id = ? AND price IS NOT NULL "
            "AND type IN ('buy', 'sell', 'delivery_in', 'delivery_out') "
            "ORDER BY date DESC, id DESC",
            (instrument_id,),
        )

    # ------------------------------------------------------ supplied prices

    def supplied_price(self, instrument_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM supplied_prices WHERE instrument_id = ?", (instrument_id,))

    def put_supplied_price(
        self,
        instrument_id: int,
        price: float,
        currency: str,
        unit: str,
        source: str,
        price_time: str,
    ) -> dict[str, Any]:
        self.conn.execute(
            "INSERT INTO supplied_prices (instrument_id, price, currency, unit, source, "
            "price_time, supplied_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(instrument_id) DO UPDATE SET price = excluded.price, "
            "currency = excluded.currency, unit = excluded.unit, source = excluded.source, "
            "price_time = excluded.price_time, supplied_at = excluded.supplied_at",
            (instrument_id, price, currency, unit, source, price_time, exact_now()),
        )
        return self.supplied_price(instrument_id) or {}

    # ------------------------------------------------- last valuation price

    def valuation_price(self, instrument_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM valuation_prices WHERE instrument_id = ?", (instrument_id,))

    def save_valuation_price(
        self,
        instrument_id: int,
        price: float,
        currency: str,
        unit: str,
        provider: str,
        price_time: str | None,
        *,
        storable: bool,
    ) -> None:
        """Keep the last valuation price (plan section 2). A price whose
        service forbids storing it is refused here, whoever calls."""
        if not storable:
            raise NotStorable(f"{provider}: prices from this service may not be stored.")
        self.conn.execute(
            "INSERT INTO valuation_prices (instrument_id, price, currency, unit, provider, "
            "price_time, stored_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(instrument_id) DO UPDATE SET price = excluded.price, "
            "currency = excluded.currency, unit = excluded.unit, provider = excluded.provider, "
            "price_time = excluded.price_time, stored_at = excluded.stored_at",
            (instrument_id, price, currency, unit, provider, price_time, now_iso()),
        )

    # --------------------------------------------------- confirmed jumps

    def confirmations(self, instrument_id: int) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM price_confirmations WHERE instrument_id = ? ORDER BY id",
            (instrument_id,),
        )

    def add_confirmation(
        self,
        instrument_id: int,
        reference_kind: str,
        reference_hash: str,
        reason: str,
        factor: float,
    ) -> dict[str, Any]:
        """``factor``: the confirmed price over the reference value, made
        coarse by the caller, so the price itself is not kept."""
        # Older confirmations belong to earlier reference values and have
        # expired with them (plan section 7).
        self.conn.execute(
            "DELETE FROM price_confirmations WHERE instrument_id = ?", (instrument_id,)
        )
        cur = self.conn.execute(
            "INSERT INTO price_confirmations (instrument_id, reference_kind, reference_hash, "
            "reason, confirmed_at, confirmed_factor) VALUES (?, ?, ?, ?, ?, ?)",
            (
                instrument_id,
                reference_kind,
                reference_hash,
                reason,
                now_iso(),
                factor,
            ),
        )
        return (
            self._one("SELECT * FROM price_confirmations WHERE id = ?", (int(cur.lastrowid or 0),))
            or {}
        )

    # ------------------------------------------------- instrument symbols

    def symbols(self, instrument_id: int) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM instrument_symbols WHERE instrument_id = ? ORDER BY service",
            (instrument_id,),
        )

    def put_symbol(
        self,
        instrument_id: int,
        service: str,
        symbol: str,
        exchange: str | None,
        provider_symbol: str | None,
    ) -> dict[str, Any] | None:
        """Keep a service's symbol of an instrument; one per service, the
        first one stays. Returns the row when it was added."""
        cur = self.conn.execute(
            "INSERT INTO instrument_symbols (instrument_id, service, symbol, exchange, "
            "provider_symbol, resolved_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(instrument_id, service) DO NOTHING",
            (instrument_id, service, symbol, exchange, provider_symbol, now_iso()),
        )
        if cur.rowcount != 1:
            return None
        return self._one(
            "SELECT * FROM instrument_symbols WHERE instrument_id = ? AND service = ?",
            (instrument_id, service),
        )

    # ---------------------------------------------------------- watchlists

    def watchlists(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM watchlists ORDER BY id")

    def watchlist(self, watchlist_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM watchlists WHERE id = ?", (watchlist_id,))

    def watchlist_by_name(self, name: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM watchlists WHERE name = ?", (name,))

    def add_watchlist(self, name: str) -> dict[str, Any]:
        if self.watchlist_by_name(name) is not None:
            raise StoreError(f"A watchlist named {name!r} exists already.")
        stamp = now_iso()
        cur = self.conn.execute(
            "INSERT INTO watchlists (name, created_at, updated_at) VALUES (?, ?, ?)",
            (name, stamp, stamp),
        )
        return self.watchlist(int(cur.lastrowid or 0)) or {}

    def rename_watchlist(self, watchlist_id: int, name: str) -> dict[str, Any]:
        other = self.watchlist_by_name(name)
        if other is not None and other["id"] != watchlist_id:
            raise StoreError(f"A watchlist named {name!r} exists already.")
        self.conn.execute(
            "UPDATE watchlists SET name = ?, updated_at = ? WHERE id = ?",
            (name, now_iso(), watchlist_id),
        )
        return self.watchlist(watchlist_id) or {}

    def delete_watchlist(self, watchlist_id: int) -> None:
        self.conn.execute("DELETE FROM watchlists WHERE id = ?", (watchlist_id,))

    def entries_of(self, watchlist_id: int) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM watchlist_entries WHERE watchlist_id = ? ORDER BY id", (watchlist_id,)
        )

    def entry(self, entry_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM watchlist_entries WHERE id = ?", (entry_id,))

    def entry_for(self, watchlist_id: int, instrument_id: int) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM watchlist_entries WHERE watchlist_id = ? AND instrument_id = ?",
            (watchlist_id, instrument_id),
        )

    ENTRY_COLUMNS = ("note", "target_price", "stop_price", "currency", "unit")

    def add_entry(
        self, watchlist_id: int, instrument_id: int, fields: dict[str, Any]
    ) -> dict[str, Any]:
        stamp = now_iso()
        values = [fields.get(c) for c in self.ENTRY_COLUMNS]
        cur = self.conn.execute(
            "INSERT INTO watchlist_entries (watchlist_id, instrument_id, "  # noqa: S608 - fixed names
            f"{', '.join(self.ENTRY_COLUMNS)}, created_at, updated_at) "
            f"VALUES (?, ?, {', '.join('?' for _ in self.ENTRY_COLUMNS)}, ?, ?)",
            (watchlist_id, instrument_id, *values, stamp, stamp),
        )
        return self.entry(int(cur.lastrowid or 0)) or {}

    def update_entry(self, entry_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        changes = {k: v for k, v in fields.items() if k in self.ENTRY_COLUMNS}
        if changes:
            sets = ", ".join(f"{k} = ?" for k in changes)
            self.conn.execute(
                f"UPDATE watchlist_entries SET {sets}, updated_at = ? WHERE id = ?",  # noqa: S608
                (*changes.values(), now_iso(), entry_id),
            )
        return self.entry(entry_id) or {}

    def delete_entry(self, entry_id: int) -> None:
        self.conn.execute("DELETE FROM watchlist_entries WHERE id = ?", (entry_id,))

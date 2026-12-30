"""The portfolio tools (plan 6.1–6.4, section 7, 9.4).

:class:`PortfolioService` is the one entry point to the portfolio data: the
MCP tools and bank-supplied prices go through it,
so every booking passes the same checks (external reference, provisional
replacement, FIFO holdings).

Prices come only from the owner's active services through the router, or
from supplied prices; they are fetched per call and never stored, except
the last valuation price of an instrument, and that only when its service
allows storing (plan 6.3, section 2).
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..adapters.openfigi import isin_valid
from ..envelope import Envelope, Metadata, Warning_
from ..models import (
    CryptoHistoryRequest,
    CryptoPortfolioRequest,
    CryptoQuoteRequest,
    FxRequest,
    HistoryRequest,
    InstrumentRef,
    QuoteRequest,
    SearchRequest,
)
from ..router import Router
from ..settings import Settings
from ..units import check_currency
from . import fifo
from .models import (
    InstrumentInput,
    PortfolioInput,
    SuppliedPriceInput,
    TransactionInput,
    check_booking,
    money_unit,
)
from .plausibility import (
    Check,
    Reset,
    check,
    choose_reference,
    coarse_factor,
    is_stale,
    to_major,
    trading_days_between,
)
from .store import NotStorable, Store, StoreError, contradict, wkn_of

PROVIDER = "palaia-finance"
MAX_VALUATION_DATES = 12
#: Seconds until a security no service resolved is looked up again: soon when
#: a limit or an outage was the reason, else once a day.
RETRY_SOON = 60.0
RETRY_LATER = 86_400.0
#: A price's day: banks and exchanges here date prices in German time, and a
#: price of midnight must not fall on the day before.
PRICE_TIME = ZoneInfo("Europe/Berlin")
#: Securities one ``portfolio_list`` looks up again.
MAX_LOOKUPS = 10


class PortfolioError(Exception):
    """A request the portfolio refuses; the message says why and is safe to show."""


# ------------------------------------------------------------------ helpers


def instrument_label(row: dict[str, Any] | None) -> str:
    if row is None:
        return "?"
    if row["kind"] == "crypto":
        return str(row["coin"])
    ident = row.get("isin") or row.get("symbol") or row.get("wkn") or f"#{row['id']}"
    return f"{row['name']} ({ident})" if row.get("name") else str(ident)


def instrument_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "label": instrument_label(row),
        "name": row.get("name"),
        "isin": row.get("isin"),
        "wkn": row.get("wkn"),
        "symbol": row.get("symbol"),
        "exchange": row.get("exchange"),
        "coin": row.get("coin"),
        "type": row.get("type"),
        "currency": row.get("currency"),
        "resolved_by": row.get("resolved_by"),
    }


def symbol_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "service": row["service"],
        "symbol": row["symbol"],
        "exchange": row.get("exchange"),
        "provider_symbol": row.get("provider_symbol"),
    }


def _pair(symbol: str | None, exchange: str | None) -> tuple[str, str] | None:
    return (symbol.upper(), exchange) if symbol and exchange else None


def _plain(name: str | None) -> str:
    return re.sub(r"[^0-9a-z]", "", (name or "").casefold())


def portfolio_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "broker": row.get("broker"),
        "base_currency": row["base_currency"],
        "kind": row["kind"],
        "read_only": row["kind"] == "cointracking",
    }


def _round(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(value, digits)


@dataclass
class Priced:
    """A current price for one instrument, as one call found it."""

    value: float
    currency: str
    unit: str
    provider: str
    #: "service", "supplied" or "cointracking".
    origin: str
    storable: bool
    time: datetime | None = None
    previous_close: float | None = None
    supplied_source: str | None = None
    stale: bool = False
    age_trading_days: int | None = None

    @property
    def major(self) -> float:
        return to_major(self.value, self.unit)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "value": self.value,
            "currency": self.currency,
            "unit": self.unit,
            "source": self.provider,
            "time": self.time.isoformat() if self.time else None,
        }
        if self.origin == "supplied":
            out["supplied"] = True
            out["note"] = "supplied, not from a price service"
            out["supplied_by"] = self.supplied_source
            out["age_trading_days"] = self.age_trading_days
            out["stale"] = self.stale
        if self.origin == "cointracking":
            out["note"] = "CoinTracking's own price for the linked portfolio"
        return out


@dataclass
class Call:
    """What one tool call collects: warnings, notices of the services used,
    whether everything it returns may be stored, and per-call memos so one
    call asks a service once per instrument or rate."""

    warnings: list[Warning_] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    storable: bool = True
    prices: dict[tuple[int, str], Priced | None] = field(default_factory=dict)
    checks: dict[tuple[int, str], Check] = field(default_factory=dict)
    rates: dict[tuple[str, str, date | None], float | None] = field(default_factory=dict)
    cointracking: Envelope | None = None
    #: Securities looked up again in this call.
    lookups: int = 0

    def warn(self, code: str, message: str, provider: str | None = None) -> None:
        if not any(w.code == code and w.message == message for w in self.warnings):
            self.warnings.append(Warning_(code=code, message=message, provider=provider))

    def took(self, env: Envelope) -> None:
        for w in env.warnings:
            if not any(x.code == w.code and x.message == w.message for x in self.warnings):
                self.warnings.append(w)
        if env.provider:
            if env.provider not in self.services:
                self.services.append(env.provider)
            for notice in env.metadata.notices:
                if notice not in self.notices:
                    self.notices.append(notice)
            if env.metadata.extras.get("storage_allowed") is False:
                self.storable = False

    def envelope(self, data: Any = None, error: str | None = None) -> dict[str, Any]:
        return Envelope(
            data=data,
            provider=PROVIDER,
            warnings=self.warnings,
            metadata=Metadata(
                notices=self.notices,
                tried=self.services,
                extras={"storage_allowed": self.storable},
            ),
            error=error,
        ).model_dump(mode="json")


@dataclass
class Resolved:
    """A stored instrument (``row``) with the fields to add to it (``fill``),
    or the fields to store for a new one."""

    row: dict[str, Any] | None
    fields: dict[str, Any] | None = None
    fill: dict[str, Any] = field(default_factory=dict)


def _storable(env: Envelope) -> bool:
    return env.metadata.extras.get("storage_allowed") is not False


# ------------------------------------------------------------------ service


class PortfolioService:
    def __init__(
        self,
        settings: Settings,
        router: Router,
        open_store: Callable[[], Store] | None = None,
        *,
        today: Callable[[], date] | None = None,
    ) -> None:
        self.settings = settings
        self.router = router
        self._open_store = open_store or (lambda: Store.open(settings.data_dir))
        self._store: Store | None = None
        self.today = today or (lambda: datetime.now(UTC).date())
        #: When an unresolved instrument may be looked up again (monotonic).
        self._retry_at: dict[int, float] = {}

    @property
    def store(self) -> Store:
        """Opened on first use, so an add-on with the portfolio switched off
        never touches the data volume."""
        if self._store is None:
            self._store = self._open_store()
        return self._store

    def _call(self) -> Call:
        call = Call()
        for w in self.router.settings_warnings:
            call.warnings.append(w)
        return call

    async def _guarded(self, run: Callable[[Call], Any]) -> dict[str, Any]:
        call = self._call()
        try:
            data = await run(call)
        except (PortfolioError, StoreError, fifo.FifoError) as exc:
            return call.envelope(error=str(exc))
        except sqlite3.IntegrityError as exc:
            return call.envelope(error=f"The portfolio database refused the change: {exc}.")
        return call.envelope(data=data)

    # ---------------------------------------------------------- lookups

    def _portfolio(self, portfolio_id: int) -> dict[str, Any]:
        row = self.store.portfolio(portfolio_id)
        if row is None:
            raise PortfolioError(f"No portfolio with ID {portfolio_id}.")
        return row

    def _writable(self, portfolio_id: int) -> dict[str, Any]:
        row = self._portfolio(portfolio_id)
        if row["kind"] == "cointracking":
            raise PortfolioError(
                f"Portfolio {portfolio_id} is linked from CoinTracking and read-only; its "
                "positions come from CoinTracking's balances."
            )
        return row

    def _instrument(self, instrument_id: int) -> dict[str, Any]:
        row = self.store.instrument(instrument_id)
        if row is None:
            raise PortfolioError(f"No instrument with ID {instrument_id}.")
        return row

    def _tx(self, tx_id: int) -> dict[str, Any]:
        row = self.store.transaction_row(tx_id)
        if row is None:
            raise PortfolioError(f"No transaction with ID {tx_id}.")
        return row

    def tx_out(self, row: dict[str, Any]) -> dict[str, Any]:
        inst = self.store.instrument(int(row["instrument_id"]))
        out: dict[str, Any] = {
            "id": row["id"],
            "portfolio_id": row["portfolio_id"],
            "instrument": {"id": row["instrument_id"], "label": instrument_label(inst)},
            "type": row["type"],
            "date": row["date"],
            "quantity": row["quantity"],
            "price": row["price"],
            "currency": row["currency"],
            "unit": row["unit"],
            "fees": row["fees"],
            "taxes": row["taxes"],
            "note": row["note"],
            "external_ref": row["external_ref"],
            "provisional": bool(row["provisional"]),
        }
        if row["type"] in ("split", "corporate_action"):
            out["ratio"] = {"from": row["ratio_from"], "to": row["ratio_to"]}
        if row["type"] == "corporate_action":
            new = self.store.instrument(int(row["new_instrument_id"]))
            out["new_instrument"] = {"id": row["new_instrument_id"], "label": instrument_label(new)}
        if row["type"] in ("buy", "delivery_in") and row["price"] is None:
            out["cost"] = "unknown"
        return out

    def lineage(self, instrument_id: int) -> list[int]:
        """The instrument and every instrument it came from by a change of
        instrument, so queries on the new one include the time before."""
        sources: dict[int, set[int]] = {}
        for ca in self.store.corporate_actions():
            if ca["type"] == "corporate_action":
                sources.setdefault(int(ca["new_instrument_id"]), set()).add(
                    int(ca["instrument_id"])
                )
        seen = [instrument_id]
        todo = [instrument_id]
        while todo:
            for old in sorted(sources.get(todo.pop(), ())):
                if old not in seen:
                    seen.append(old)
                    todo.append(old)
        return seen

    def _reset(self, instrument_id: int) -> Reset | None:
        actions = [
            ca
            for ca in self.store.corporate_actions()
            if int(ca["instrument_id"]) == instrument_id
            or (
                ca["new_instrument_id"] is not None
                and int(ca["new_instrument_id"]) == instrument_id
            )
        ]
        return Reset.of(actions)

    # ------------------------------------------------------ resolution

    async def find(self, call: Call, inp: InstrumentInput) -> dict[str, Any]:
        """The stored instrument ``inp`` names; never stores one."""
        resolved = await self.resolve(call, inp, create=False)
        assert resolved.row is not None
        return resolved.row

    async def resolve(
        self,
        call: Call,
        inp: InstrumentInput,
        *,
        create: bool = True,
        other_than: int | None = None,
    ) -> Resolved:
        """The stored instrument ``inp`` names, or what to store for it on
        first use, resolved through the active services (plan 6.6). Nothing
        is written here; :meth:`materialize` stores it inside the booking's
        database transaction, so no await happens while that is open.

        Only the same ISIN, WKN, coin or symbol and exchange names a stored
        security; when a new one resembles a stored one, the caller is asked.
        ``other_than`` is an instrument it is known not to be: the old one of
        a corporate action, whose new one may keep symbol, name and FIGI."""
        store = self.store
        if contradict({"isin": inp.isin}, {"wkn": inp.wkn}):
            raise PortfolioError(
                f"The ISIN {inp.isin} contains the WKN {wkn_of(inp.isin)}, not {inp.wkn}."
            )
        if inp.instrument_id:
            row = self._instrument(inp.instrument_id)
            if row["kind"] == "security" and contradict(row, {"isin": inp.isin, "wkn": inp.wkn}):
                raise PortfolioError(
                    f"Instrument {row['id']} is {instrument_label(row)}, "
                    f"not {inp.isin or inp.wkn}. Name one security, or correct the stored one with "
                    "portfolio_edit_instrument."
                )
            return await self._completed(call, row, inp) if create else Resolved(row)
        if inp.coin:
            coin = inp.coin.strip().upper()
            row = store.find_instrument(coin=coin)
            if row is not None:
                return Resolved(row)
            if not create:
                raise PortfolioError(f"No stored instrument for the coin {coin}.")
            return Resolved(
                None,
                {
                    "kind": "crypto",
                    "coin": coin,
                    "symbol": coin,
                    "type": "crypto",
                    "resolved_by": "caller",
                },
            )
        if inp.isin and not isin_valid(inp.isin):
            raise PortfolioError(f"{inp.isin} is not a valid ISIN (check digit).")
        row = self._stored(call, inp)
        if row is not None:
            if inp.exchange and row.get("exchange") and inp.exchange != row["exchange"]:
                call.warn(
                    "assumption",
                    f"{instrument_label(row)} is stored with the exchange {row['exchange']}; "
                    f"used that stored instrument, not {inp.exchange}.",
                )
            return await self._completed(call, row, inp) if create else Resolved(row)
        given = {
            "isin": inp.isin,
            "wkn": inp.wkn,
            "symbol": inp.symbol,
            "exchange": inp.exchange,
        }
        if not create:
            self._ask_if_known(call, given, other_than)
            raise PortfolioError(f"No stored instrument for {inp.label()}.")
        fields = await self._search(call, inp)
        if not inp.separate:
            if inp.exchange and fields["isin"]:
                # The service's ISIN for exactly the listing named.
                row = store.find_instrument(isin=fields["isin"], wkn=inp.wkn)
                if row is not None and row["id"] != other_than and not contradict(row, given):
                    return await self._completed(call, row, inp)
            self._ask_if_known(call, fields, other_than)
        elif fields["isin"] != inp.isin and store.find_instrument(isin=fields["isin"]):
            # The service's guess is the very security it is not.
            fields = {**fields, **given, "type": inp.type or "other", "resolved_by": "caller"}
            for name in ("name", "figi", "currency", "_listing"):
                fields.pop(name, None)
        fields["_separate"] = inp.separate
        return Resolved(None, fields)

    def _marks(self, row: dict[str, Any]) -> tuple[str | None, set[Any], set[str]]:
        """What identifies a stored security beside ISIN and WKN: its FIGI, its
        listings and its symbols. Versions before 0.2.1 could keep a namesake
        from another exchange for a security named by symbol and exchange."""
        kept = self.store.symbols(int(row["id"]))
        figi = row["figi"]
        if row["exchange"] and not (row["isin"] or row["wkn"]):
            if any(k["exchange"] not in (None, row["exchange"]) for k in kept):
                figi = None
            kept = [k for k in kept if k["exchange"] in (None, row["exchange"])]
        pairs = {_pair(k["symbol"], k["exchange"]) for k in kept}
        pairs.add(_pair(row["symbol"], row["exchange"]))
        symbols = {str(k["symbol"]).upper() for k in kept}
        if row["symbol"]:
            symbols.add(str(row["symbol"]).upper())
        return figi, pairs - {None}, symbols

    def _stored(self, call: Call, inp: InstrumentInput) -> dict[str, Any] | None:
        """The security stored under these identifiers. A symbol that names
        several is asked about."""
        if inp.isin or inp.wkn:
            row = self.store.find_instrument(isin=inp.isin, wkn=inp.wkn)
            if row is not None or inp.isin:
                return row
        if not inp.symbol:
            return None
        rows = self.store.listed_as(inp.symbol, inp.exchange, wkn=inp.wkn)
        if not rows:
            return None
        # A corporate action's new security can have kept the symbol; which of
        # the two a booking means depends on its date and on the owner.
        ids = {int(r["id"]) for r in rows}
        symbol, pair = inp.symbol.upper(), _pair(inp.symbol, inp.exchange)
        for row in self.store.instruments():
            if int(row["id"]) in ids or not ids & set(self.lineage(int(row["id"]))):
                continue
            _, pairs, symbols = self._marks(row)
            if not symbols or (pair in pairs if pair else symbol in symbols):
                rows.append(row)
        if len(rows) > 1:
            if inp.separate:
                return None
            self._ask(call, inp.label(), rows)
        return rows[0]

    def _ask(self, call: Call, asked: str, rows: list[dict[str, Any]]) -> None:
        named = ", ".join(f"{r['id']} ({instrument_label(r)})" for r in rows[:5])
        text = (
            f"{asked} is probably a stored security: instrument {named}. Ask the owner. If it is, "
            "repeat with that instrument_id and the same identifiers, which are then kept with it "
            "where it has none; if it is another security, repeat with its ISIN or with "
            "separate_instrument true."
        )
        call.warn("possible_same_instrument", text)
        raise PortfolioError(text)

    def _ask_if_known(self, call: Call, fields: dict[str, Any], other_than: int | None) -> None:
        """Refuse and name the stored securities that ``fields`` (identifiers,
        and after a search the listings found) may mean: the same ISIN, FIGI
        or listing found, the same symbol without exchange, the same name."""
        listings = fields.get("_listings") or []
        isins = {m["isin"] for m in listings if m.get("isin")} | {fields.get("isin")} - {None}
        wkns = {wkn_of(i) for i in isins} - {None}
        figis = {m["figi"] for m in listings if m.get("figi")}
        pairs = {_pair(m.get("symbol"), m.get("exchange")) for m in listings}
        pairs.add(_pair(fields.get("symbol"), fields.get("exchange")))
        symbols = {str(m["symbol"]).upper() for m in listings if m.get("symbol")}
        if fields.get("symbol"):
            symbols.add(str(fields["symbol"]).upper())
        name = _plain(fields.get("_name"))
        former = set(self.lineage(other_than)) if other_than is not None else set()

        def bare(x: dict[str, Any]) -> bool:
            """Only a symbol: which exchange's was meant is a guess."""
            return x.get("_bare", not (x.get("isin") or x.get("wkn") or x.get("exchange")))

        likely: list[dict[str, Any]] = []
        for row in self.store.instruments():
            if row["kind"] != "security" or row["id"] in former or contradict(row, fields):
                continue
            figi, stored, stored_symbols = self._marks(row)
            same = (
                row["isin"] in isins
                or row["wkn"] in wkns
                or (figi and figi in figis)
                or pairs & stored
            )
            alike = other_than is None and (
                ((bare(row) or bare(fields)) and symbols & stored_symbols)
                or (
                    name
                    and name == _plain(row["name"])
                    and (
                        "other" in (row["type"], fields.get("type"))
                        or row["type"] == fields.get("type")
                    )
                )
            )
            if same or alike:
                likely.append(row)
        if likely:
            asked = fields.get("isin") or fields.get("wkn") or fields.get("symbol")
            self._ask(call, str(asked), likely)

    async def _completed(self, call: Call, row: dict[str, Any], inp: InstrumentInput) -> Resolved:
        """A stored security with what ``inp`` adds to it, and with what the
        services say when none could resolve it before."""
        if row["kind"] != "security":
            return Resolved(row)
        store = self.store
        fill: dict[str, Any] = {}
        merged = {**row}

        def add(**values: Any) -> None:
            fill.update(values)
            merged.update(values)

        if inp.isin and not row["isin"]:
            if not isin_valid(inp.isin):
                raise PortfolioError(f"{inp.isin} is not a valid ISIN (check digit).")
            other = store.find_instrument(isin=inp.isin)
            if other is None or other["id"] == row["id"]:
                add(isin=inp.isin)
        if inp.wkn and not row["wkn"] and not contradict({"wkn": inp.wkn}, merged):
            other = store.find_instrument(wkn=inp.wkn)
            if other is None or other["id"] == row["id"]:
                add(wkn=inp.wkn)
        if inp.symbol and not row["symbol"]:
            if inp.exchange or row["exchange"] or str(merged["isin"] or "").startswith("US"):
                add(symbol=inp.symbol, exchange=inp.exchange or row["exchange"])
            else:
                # Alone, some services take it for a US symbol: another company's.
                call.warn(
                    "assumption",
                    f"The symbol {inp.symbol} was not kept for {instrument_label(row)}: name its "
                    "exchange (MIC) too.",
                )
        elif inp.exchange and not row["exchange"] and inp.symbol == row["symbol"]:
            add(exchange=inp.exchange)
        if inp.type and row["type"] == "other":
            add(type=inp.type)
        found = await self._look_up_again(call, merged)
        return Resolved(row, None, {**fill, **found})

    async def _look_up_again(
        self, call: Call, row: dict[str, Any], *, now: bool = False
    ) -> dict[str, Any]:
        """What the services say about a stored security that none could
        resolve before; empty when it is resolved or was asked too recently."""
        inst_id = int(row["id"])
        if row["kind"] != "security" or row["resolved_by"] != "caller":
            return {}
        if not (row["isin"] or row["wkn"] or row["exchange"]):
            # A symbol alone names different companies on different exchanges.
            return {}
        if not now and time.monotonic() < self._retry_at.get(inst_id, 0.0):
            return {}
        scratch = Call()
        try:
            found = await self._search(
                scratch,
                InstrumentInput(
                    isin=row["isin"],
                    wkn=row["wkn"],
                    symbol=row["symbol"],
                    exchange=row["exchange"],
                    type=row["type"] if row["type"] != "other" else None,
                ),
            )
        except (PortfolioError, ValueError):
            self._retry_at[inst_id] = time.monotonic() + RETRY_SOON
            return {}
        self._retry_at[inst_id] = time.monotonic() + found["_retry_in"]
        if found["resolved_by"] == "caller":
            return {"_limited": True} if found.get("_limited") else {}
        call.notices.extend(n for n in scratch.notices if n not in call.notices)
        call.services.extend(s for s in scratch.services if s not in call.services)
        fill = {
            k: found[k]
            for k in ("name", "figi", "currency", "symbol", "exchange")
            if found.get(k) and not row[k]
        }
        if found.get("isin") and not row["isin"]:
            if self.store.find_instrument(isin=found["isin"]) in (
                None,
                self.store.instrument(inst_id),
            ):
                fill["isin"] = found["isin"]
        if row["type"] == "other" and found["type"] != "other":
            fill["type"] = found["type"]
        fill["resolved_by"] = found["resolved_by"]
        if found.get("_listing"):
            fill["_listing"] = found["_listing"]
        return fill

    def _complete(self, row: dict[str, Any], fill: dict[str, Any]) -> tuple[Any, Any]:
        """Write what :meth:`_completed` found; ``(row, change)``."""
        fields = {k: v for k, v in fill.items() if not k.startswith("_")}
        if not fields:
            return row, None
        after = self.store.update_instrument(int(row["id"]), fields)
        change: dict[str, Any] = {
            "action": "edited",
            "entity": "instrument",
            "id": row["id"],
            "before": instrument_out(row),
            "after": instrument_out(after),
        }
        self._keep_listing(after, fill.get("_listing"), change)
        return after, change

    def _keep_listing(
        self, row: dict[str, Any], listing: dict[str, Any] | None, change: dict[str, Any]
    ) -> None:
        """The resolving service's own symbol, kept with the instrument so
        its symbols per service (6.5) need no second request."""
        if not listing:
            return
        kept = self.store.put_symbol(
            int(row["id"]),
            listing["service"],
            listing["symbol"],
            listing.get("exchange"),
            listing.get("provider_symbol"),
        )
        change["symbols"] = [symbol_out(kept)] if kept else []

    def materialize(self, resolved: Resolved) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Store a resolved instrument if it is new, or add what a stored one
        lacked; ``(row, change)``."""
        if resolved.row is not None:
            return self._complete(resolved.row, resolved.fill)
        fields = resolved.fields or {}
        store = self.store
        existing = (
            None
            if fields.get("_separate")
            else store.find_instrument(
                isin=fields.get("isin"),
                wkn=fields.get("wkn"),
                # A listing that a service named for an ISIN or WKN decides nothing.
                symbol=None if fields.get("isin") or fields.get("wkn") else fields.get("symbol"),
                exchange=fields.get("exchange"),
                coin=fields.get("coin"),
            )
        )
        if existing is not None:
            return existing, None
        row = store.add_instrument(**fields)
        change: dict[str, Any] = {
            "action": "added",
            "entity": "instrument",
            "after": instrument_out(row),
        }
        self._keep_listing(row, fields.get("_listing"), change)
        if fields.get("_retry_in") is not None:
            self._retry_at[int(row["id"])] = time.monotonic() + fields["_retry_in"]
        return row, change

    async def _search(self, call: Call, inp: InstrumentInput) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "kind": "security",
            "isin": inp.isin,
            "wkn": inp.wkn,
            "symbol": inp.symbol,
            "exchange": inp.exchange,
            "type": inp.type or "other",
            "resolved_by": "caller",
        }
        query = inp.isin or inp.wkn or inp.symbol or ""
        env = await self.router.run(
            "search_instrument",
            SearchRequest(query=query, limit=20),
            what=f"instrument search for {query!r}",
        )
        call.took(env)
        # The service asked; a watchlist asks it for nothing more (6.5).
        fields["_asked"] = env.provider
        matches = (env.data or {}).get("instruments") or []
        match = _pick(matches, inp)
        storable = _storable(env)
        # Only for the comparison with the stored securities, never stored.
        fields["_listings"] = _family(matches, match)
        fields["_name"] = match.get("name") if fields["_listings"] else None
        fields["_bare"] = not (inp.isin or inp.wkn or inp.exchange)
        codes = {w.code for w in env.warnings}
        limited = match is None and "quota" in codes
        fields["_limited"] = limited
        soon = match is None and bool(codes & {"quota", "service_error"})
        fields["_retry_in"] = RETRY_SOON if soon else RETRY_LATER
        if match is None or not storable:
            if inp.isin is None and inp.symbol is None:
                if limited:
                    raise PortfolioError(
                        f"The WKN {inp.wkn} could not be looked up: a request limit is reached. "
                        "Try again in a minute, or name the security by ISIN."
                    )
                why = (
                    "could not be resolved by an active service"
                    if match is None
                    else f"was resolved only by {env.provider}, which forbids storing its results"
                )
                raise PortfolioError(
                    f"The WKN {inp.wkn} {why}; name the security by ISIN or by symbol and exchange."
                )
            if limited:
                call.warn(
                    "lookup_limit",
                    f"{inp.label()}: stored as given, because a request limit for looking up "
                    "securities is reached (see the quota warning). "
                    + (
                        "Add its exchange or ISIN with portfolio_edit_instrument later."
                        if fields["_bare"]
                        else "Its name and type are looked up again with a later booking or "
                        "portfolio_list."
                    ),
                )
            elif match is None:
                call.warn(
                    "not_resolved",
                    f"{inp.label()}: no active service could resolve it; stored as given.",
                )
            else:
                # The service's name, FIGI, type and listing may not be kept.
                call.warn(
                    "not_stored",
                    f"{inp.label()}: {env.provider} forbids storing its results; stored as "
                    "given, without its name or listing.",
                    env.provider,
                )
            return fields
        fields["name"] = match.get("name")
        fields["figi"] = match.get("figi")
        if inp.type is None and match.get("type"):
            fields["type"] = match["type"]
        if inp.exchange is None or match.get("exchange") == inp.exchange:
            fields["currency"] = match.get("currency")
        if fields["isin"] is None and match.get("isin"):
            same_symbol = inp.symbol is not None and match.get("symbol") == inp.symbol
            if same_symbol and (inp.exchange is None or match.get("exchange") == inp.exchange):
                fields["isin"] = match["isin"]
        if fields["isin"] is None and fields["symbol"] is None:
            # Only a WKN: quotes need a listing, so take the service's.
            fields["symbol"] = match.get("symbol")
            fields["exchange"] = match.get("exchange")
            call.warn(
                "assumption",
                f"WKN {inp.wkn} resolved to {match.get('name')} ({match.get('symbol')} on "
                f"{match.get('exchange') or 'an unnamed exchange'}); quotes use that listing.",
            )
        fields["resolved_by"] = env.provider
        if match.get("symbol"):
            fields["_listing"] = {
                "service": env.provider,
                "symbol": match["symbol"],
                "exchange": match.get("exchange"),
                "provider_symbol": match.get("provider_symbol"),
            }
        return fields

    # ------------------------------------------------ stored instruments

    async def edit_instrument(
        self, instrument_id: int, given: dict[str, Any], clear: Collection[str] = ()
    ) -> dict[str, Any]:
        """Correct a stored security. New identifiers can name another
        listing, so what was kept for the former one is dropped and the
        services are asked for what is missing."""

        async def run(call: Call) -> Any:
            store = self.store
            row = self._instrument(instrument_id)
            fields = {k: v for k, v in given.items() if v is not None}
            if row["kind"] != "security":
                raise PortfolioError(
                    "A coin is named by its symbol alone; there is nothing to edit."
                )
            for name in clear:
                if name not in ("isin", "wkn", "symbol", "exchange", "name"):
                    raise PortfolioError(
                        f"{name!r} cannot be cleared; clear one of isin, wkn, symbol, exchange "
                        "and name."
                    )
                if name in fields:
                    raise PortfolioError(f"{name} is both given and cleared.")
                fields[name] = None
            if fields.get("currency"):
                fields["currency"] = check_currency(fields["currency"])
            if fields.get("isin") and not isin_valid(fields["isin"]):
                raise PortfolioError(f"{fields['isin']} is not a valid ISIN (check digit).")
            fields = {k: v for k, v in fields.items() if row[k] != v}
            if not fields:
                return {"changes": []}
            idents = ("isin", "wkn", "symbol", "exchange")

            named = {k for k in idents if given.get(k) is not None}

            def replaced(name: str) -> bool:
                return bool(row[name] and name in fields)

            after = {**row, **fields}
            dropped = False
            keyed = bool(fields.get("isin") or (fields.get("wkn") and not after["isin"]))
            if keyed:
                # A new ISIN or WKN decides which security it is. The former
                # symbol can be another one's, so it stays only when named again.
                for k in idents:
                    if not row[k] or k in named or k in clear:
                        continue
                    if k == "wkn" and row["wkn"] == wkn_of(after["isin"]):
                        continue
                    if k == "exchange" and given.get("symbol") == row["symbol"]:
                        continue
                    fields[k] = None
                    dropped = True
            after = {**row, **fields}
            # Another security: nothing known about the former one holds.
            another = (
                dropped
                or replaced("isin")
                or (keyed and any(replaced(k) for k in idents))
                or (not after["isin"] and replaced("wkn"))
                or (
                    not (after["isin"] or after["wkn"])
                    and (replaced("symbol") or replaced("exchange"))
                )
            )
            if another:
                if given.get("name") is None:
                    fields["name"] = None
                if row["type"] != "other" and given.get("type") is None:
                    fields["type"] = "other"
            merged = {**row, **fields}
            if not (merged["isin"] or merged["wkn"] or merged["symbol"]):
                raise PortfolioError("A security needs an ISIN or a symbol.")
            if (
                merged["isin"]
                and merged["wkn"]
                and wkn_of(merged["isin"])
                not in (
                    None,
                    merged["wkn"],
                )
            ):
                raise PortfolioError(
                    f"The ISIN {merged['isin']} contains the WKN {wkn_of(merged['isin'])}, not "
                    f"{merged['wkn']}; correct or clear the other one too."
                )
            for ident in (
                {"isin": merged["isin"]},
                {"wkn": merged["wkn"]},
                {"symbol": merged["symbol"], "exchange": merged["exchange"]},
            ):
                other = store.find_instrument(**ident) if any(ident.values()) else None
                if other is not None and other["id"] != instrument_id:
                    raise PortfolioError(
                        f"Instrument {other['id']} ({instrument_label(other)}) has these "
                        "identifiers already. If both are the same security, join them with "
                        "portfolio_merge_instruments."
                    )
            moved = bool(set(idents) & set(fields))
            if moved:
                if another or any(row[k] for k in idents if k in fields):
                    fields["figi"] = None
                    if given.get("currency") is None:
                        fields["currency"] = None
                fields["resolved_by"] = "caller"
            found = await self._look_up_again(call, {**row, **fields}, now=True)
            found = {k: v for k, v in found.items() if k not in given or given[k] is None}
            for name in clear:
                found.pop(name, None)
            if not any((merged[k] or found.get(k)) for k in ("isin", "symbol")):
                raise PortfolioError(
                    f"No active service could resolve the WKN {merged['wkn']}; a security needs "
                    "an ISIN or a symbol, so name one too."
                )
            if fields.get("resolved_by") == "caller" and "resolved_by" not in found:
                call.warn(
                    "not_resolved",
                    f"No active service could resolve {instrument_label({**row, **fields})}; "
                    "stored as given.",
                )
            with store.transaction():
                price = store.supplied_price(instrument_id) if another else None
                if moved:
                    store.forget_listing(instrument_id, supplied=another)
                _, change = self._complete(row, {**fields, **found})
            changes = [change] if change else []
            if price is not None:
                changes.append(
                    {
                        "action": "deleted",
                        "entity": "supplied_price",
                        "instrument": {"id": row["id"], "label": instrument_label(row)},
                        "before": _supplied_out(price),
                    }
                )
            return {"changes": changes}

        return await self._guarded(run)

    async def merge_instruments(self, old_id: int, new_id: int) -> dict[str, Any]:
        """Join two entries of one security: everything of ``old_id`` moves to
        ``new_id``, which keeps its own details and takes over missing ones."""

        async def run(call: Call) -> Any:
            store = self.store
            old, new = self._instrument(old_id), self._instrument(new_id)
            if old_id == new_id:
                raise PortfolioError("Name two different instruments.")
            if old["kind"] != "security" or new["kind"] != "security":
                raise PortfolioError("Only securities can be joined.")
            if contradict(old, new):
                raise PortfolioError(
                    f"{instrument_label(old)} and {instrument_label(new)} have different ISINs or "
                    "WKNs, so they are different securities. Record a change of ISIN with "
                    "portfolio_corporate_action; correct a wrong one with "
                    "portfolio_edit_instrument."
                )
            if old_id in self.lineage(new_id) or new_id in self.lineage(old_id):
                raise PortfolioError(
                    "A corporate action links the two, so they are different securities."
                )
            fill = {
                k: old[k]
                for k in ("isin", "wkn", "name", "figi", "currency")
                if old[k] and not new[k]
            }
            if old["symbol"] and not new["symbol"]:
                fill.update(symbol=old["symbol"], exchange=old["exchange"])
            if new["type"] == "other":
                fill["type"] = old["type"]
            if new["resolved_by"] == "caller":
                fill["resolved_by"] = old["resolved_by"]

            def quantities() -> list[dict[int, float]]:
                out = []
                for row in store.portfolios():
                    held: dict[int, float] = {}
                    for lot in fifo.replay(store.transactions_of(int(row["id"]))).open_lots:
                        inst = new_id if lot.instrument_id == old_id else lot.instrument_id
                        held[inst] = held.get(inst, 0.0) + lot.quantity
                    out.append(held)
                return out

            before = quantities()
            with store.transaction():
                done = store.merge_instrument(old_id, new_id)
                after = store.update_instrument(new_id, fill)
                same = all(
                    a.keys() == b.keys() and all(fifo._eq(a[k], b[k]) for k in a)
                    for a, b in zip(before, quantities(), strict=True)
                )
                if not same:
                    raise PortfolioError(
                        "Joining them would change the quantity held, because a split or "
                        "corporate action is recorded for one of the two only, or on different "
                        "dates. Record it for both alike, then join them. Nothing was changed."
                    )
            self._retry_at.pop(old_id, None)
            return {
                "changes": [
                    {
                        "action": "merged",
                        "entity": "instrument",
                        "id": new_id,
                        "deleted": instrument_out(old),
                        "before": instrument_out(new),
                        "after": instrument_out(after),
                        "moved_transactions": done["moved"],
                        "splits_counted_once": [
                            {
                                k: a[k]
                                for k in (
                                    "id",
                                    "portfolio_id",
                                    "type",
                                    "date",
                                    "ratio_from",
                                    "ratio_to",
                                )
                            }
                            for a in done["doubled"]
                        ],
                    }
                ]
            }

        return await self._guarded(run)

    # ------------------------------------------------------ portfolios

    async def create_portfolio(self, inp: PortfolioInput) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            with self.store.transaction():
                row = self.store.add_portfolio(inp.name, inp.broker, inp.base_currency)
            return {
                "changes": [{"action": "added", "entity": "portfolio", "after": portfolio_out(row)}]
            }

        return await self._guarded(run)

    async def edit_portfolio(
        self,
        portfolio_id: int,
        name: str | None = None,
        broker: str | None = None,
        base_currency: str | None = None,
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            before = self._portfolio(portfolio_id)
            fields: dict[str, Any] = {}
            if name is not None:
                fields["name"] = PortfolioInput(name=name).name
            if broker is not None:
                fields["broker"] = broker.strip() or None
            if base_currency is not None:
                fields["base_currency"] = check_currency(base_currency)
            with self.store.transaction():
                after = self.store.update_portfolio(portfolio_id, **fields)
            changes = []
            if after != before:
                changes.append(
                    {
                        "action": "edited",
                        "entity": "portfolio",
                        "before": portfolio_out(before),
                        "after": portfolio_out(after),
                    }
                )
            return {"changes": changes}

        return await self._guarded(run)

    async def delete_portfolio(
        self, portfolio_id: int, delete_transactions: bool = False
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            row = self._portfolio(portfolio_id)
            txs = self.store.transactions_of(portfolio_id)
            if txs and not delete_transactions:
                raise PortfolioError(
                    f"Portfolio {portfolio_id} ({row['name']}) holds {len(txs)} transaction(s); "
                    "deleting it deletes them too. Repeat with delete_transactions true to do so."
                )
            with self.store.transaction():
                self.store.delete_portfolio(portfolio_id)
            return {
                "changes": [
                    {
                        "action": "deleted",
                        "entity": "portfolio",
                        "before": portfolio_out(row),
                        "deleted_transactions": [t["id"] for t in txs],
                    }
                ]
            }

        return await self._guarded(run)

    async def link_cointracking(self, name: str, base_currency: str) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            existing = self.store.cointracking_portfolio()
            if existing is not None:
                call.warn(
                    "unchanged",
                    f"CoinTracking is linked already as portfolio {existing['id']} "
                    f"({existing['name']}).",
                )
                return {"changes": [], "portfolio": portfolio_out(existing)}
            inp = PortfolioInput(name=name, base_currency=base_currency)
            if not any(a.name == "cointracking" for a in self.router.active):
                call.warn(
                    "settings",
                    "The service cointracking is not active; add it to the services setting and "
                    "enter its API key and secret, or the linked portfolio stays empty.",
                )
            with self.store.transaction():
                row = self.store.add_portfolio(inp.name, None, inp.base_currency, "cointracking")
            return {
                "changes": [{"action": "added", "entity": "portfolio", "after": portfolio_out(row)}]
            }

        return await self._guarded(run)

    # ---------------------------------------------------- transactions

    def _check_portfolio(self, portfolio_id: int) -> None:
        """Replay the portfolio; refuses a state FIFO cannot settle."""
        fifo.replay(self.store.transactions_of(portfolio_id))

    async def add_transaction(self, inp: TransactionInput) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            return await self.book(call, inp)

        return await self._guarded(run)

    async def add_transactions(
        self, portfolio_id: int, items: list[TransactionInput | str]
    ) -> dict[str, Any]:
        """Book many transactions by date, on one day those that add units
        first, whatever order a statement lists them in (plan 6.2). Each item
        stands alone, so one that fails leaves the others booked. A
        provisional one whose final booking, listed after it, has the earlier
        date and is booked already, is not booked any more. ``items``
        holds a validated input or the reason an item is invalid; the results
        keep the order of the items."""

        def when(entry: tuple[int, TransactionInput | str]) -> tuple[date, bool, int]:
            index, item = entry
            if isinstance(item, str):
                return date.min, False, index
            return item.date, item.type not in fifo.OPENING, index

        async def run(call: Call) -> Any:
            self._writable(portfolio_id)
            results: list[dict[str, Any]] = []
            #: Final bookings new in this batch that replaced nothing yet.
            finals: dict[int, dict[str, Any]] = {}
            for index, item in sorted(enumerate(items), key=when):
                entry: dict[str, Any] = {"index": index}
                if isinstance(item, str):
                    entry.update(status="failed", error=item)
                    results.append(entry)
                    continue
                item_call = Call()
                try:
                    final = await self._final_of(index, items, finals)
                    if final is None:
                        out = await self.book(item_call, item)
                    else:
                        # What it says about the security is still kept.
                        resolved = await self.resolve(item_call, item.instrument)
                        with self.store.transaction():
                            _, added = self.materialize(resolved)
                        out = {"changes": [added] if added else []}
                except (PortfolioError, StoreError, fifo.FifoError, ValueError) as exc:
                    entry.update(status="failed", error=str(exc))
                    results.append(entry)
                    continue
                for w in item_call.warnings:
                    call.warn(w.code, f"Item {index}: {w.message}", w.provider)
                for notice in item_call.notices:
                    if notice not in call.notices:
                        call.notices.append(notice)
                for name in item_call.services:
                    if name not in call.services:
                        call.services.append(name)
                if final is not None:
                    done = finals.pop(final)
                    entry.update(status="superseded", by=done["id"], changes=out["changes"])
                elif "existing" in out:
                    entry.update(status="duplicate", existing=out["existing"], changes=[])
                else:
                    kinds = {c["action"] for c in out["changes"] if c["entity"] == "transaction"}
                    entry["status"] = "replaced_provisional" if "replaced" in kinds else "booked"
                    entry["changes"] = out["changes"]
                    if (
                        item.external_ref
                        and not item.provisional
                        and entry["status"] == "booked"
                        and not any(w.code == "provisional_ambiguous" for w in item_call.warnings)
                    ):
                        done = self.store.transaction_by_ref(portfolio_id, item.external_ref)
                        if done is not None:
                            finals[index] = done
                results.append(entry)
            results.sort(key=lambda r: r["index"])
            counts: dict[str, int] = {}
            for r in results:
                counts[r["status"]] = counts.get(r["status"], 0) + 1
            return {
                "results": results,
                "counts": counts,
                "open_provisional": [
                    self.tx_out(t) for t in self.store.provisional_transactions(portfolio_id)
                ],
            }

        return await self._guarded(run)

    async def _final_of(
        self,
        index: int,
        items: Sequence[TransactionInput | str],
        finals: dict[int, dict[str, Any]],
    ) -> int | None:
        """The index in ``finals`` of the booking that replaces the
        provisional item ``index`` by the rules of :meth:`_replacement`: it is
        listed later, and the item is the only one it can replace."""
        window = timedelta(days=self.settings.provisional_match_days)

        async def fits(item: TransactionInput | str, final: dict[str, Any]) -> bool:
            if (
                isinstance(item, str)
                or not item.provisional
                or item.type != final["type"]
                or final["quantity"] is None
                or not fifo._eq(float(final["quantity"]), item.quantity)
                or abs(date.fromisoformat(final["date"]) - item.date) > window
            ):
                return False
            try:
                inst = await self.find(Call(), item.instrument)
            except PortfolioError:
                return False
            return int(inst["id"]) == int(final["instrument_id"])

        for at, final in finals.items():
            if at > index and await fits(items[index], final):
                others = [i for i in range(at) if i != index and await fits(items[i], final)]
                if not others:
                    return at
        return None

    async def book(self, call: Call, inp: TransactionInput) -> dict[str, Any]:
        """Book one transaction (plan 6.2). The CSV import uses this too."""
        store = self.store
        self._writable(inp.portfolio_id)
        if inp.external_ref:
            existing = store.transaction_by_ref(inp.portfolio_id, inp.external_ref)
            if existing is not None:
                call.warn(
                    "duplicate",
                    f"A transaction with the external reference {inp.external_ref!r} exists "
                    f"already in this portfolio (ID {existing['id']}); nothing was booked.",
                )
                return {"changes": [], "existing": self.tx_out(existing)}
        changes: list[dict[str, Any]] = []
        resolved = await self.resolve(call, inp.instrument)
        if inp.external_ref and store.transaction_by_ref(inp.portfolio_id, inp.external_ref):
            # Booked by another call while the instrument was being resolved.
            return await self.book(call, inp)
        with store.transaction():
            inst, added = self.materialize(resolved)
            if added:
                changes.append(added)
            currency, unit = money_unit(inp.currency) if inp.currency else (None, None)
            fields = {
                "portfolio_id": inp.portfolio_id,
                "instrument_id": inst["id"],
                "type": inp.type,
                "date": inp.date.isoformat(),
                "quantity": inp.quantity,
                "price": inp.price,
                "currency": currency,
                "unit": unit,
                "fees": inp.fees,
                "taxes": inp.taxes,
                "note": inp.note,
                "external_ref": inp.external_ref,
                "provisional": int(inp.provisional),
            }
            target = self._replacement(call, inp, inst["id"])
            if target is not None:
                before = self.tx_out(target)
                after = store.update_transaction(int(target["id"]), fields)
                changes.append(
                    {
                        "action": "replaced",
                        "entity": "transaction",
                        "id": target["id"],
                        "how": "explicit" if inp.replaces else "automatic",
                        "before": before,
                        "after": self.tx_out(after),
                    }
                )
            else:
                row = store.add_transaction(fields)
                changes.append(
                    {
                        "action": "added",
                        "entity": "transaction",
                        "id": row["id"],
                        "after": self.tx_out(row),
                    }
                )
            self._check_portfolio(inp.portfolio_id)
        out: dict[str, Any] = {"changes": changes}
        replaced = target is not None
        if inp.external_ref and not inp.provisional and not replaced:
            out["open_provisional"] = [
                self.tx_out(t) for t in store.provisional_transactions(inp.portfolio_id)
            ]
        return out

    def _replacement(
        self, call: Call, inp: TransactionInput, instrument_id: int
    ) -> dict[str, Any] | None:
        store = self.store
        if inp.replaces is not None:
            target = self._tx(inp.replaces)
            if int(target["portfolio_id"]) != inp.portfolio_id:
                raise PortfolioError(
                    f"Transaction {inp.replaces} belongs to portfolio {target['portfolio_id']}, "
                    f"not {inp.portfolio_id}."
                )
            if not target["provisional"]:
                raise PortfolioError(
                    f"Transaction {inp.replaces} is not provisional; only a provisional "
                    "transaction can be replaced. Change it with portfolio_edit_transaction."
                )
            return target
        if not inp.external_ref or inp.provisional:
            return None
        window = timedelta(days=self.settings.provisional_match_days)
        candidates = [
            t
            for t in store.provisional_transactions(inp.portfolio_id)
            if int(t["instrument_id"]) == instrument_id
            and t["type"] == inp.type
            and t["quantity"] is not None
            and fifo._eq(float(t["quantity"]), inp.quantity)
            and abs(date.fromisoformat(t["date"]) - inp.date) <= window
        ]
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            call.warn(
                "provisional_ambiguous",
                f"{len(candidates)} provisional transactions match this booking ("
                + ", ".join(str(t["id"]) for t in candidates)
                + "); none was replaced. Name the one to replace with replaces, or delete it.",
            )
        return None

    async def edit_transaction(self, tx_id: int, changes: dict[str, Any]) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            row = self._tx(tx_id)
            self._writable(int(row["portfolio_id"]))
            fields: dict[str, Any] = {}
            given = {k: v for k, v in changes.items() if v is not None}
            if "type" in given:
                if row["type"] in ("split", "corporate_action") or given["type"] in (
                    "split",
                    "corporate_action",
                ):
                    raise PortfolioError(
                        "The type of a split or corporate action cannot be changed; delete it "
                        "and record it again."
                    )
                fields["type"] = given["type"]
            for name in ("quantity", "price", "fees", "taxes", "ratio_from", "ratio_to"):
                if name in given:
                    value = float(given[name])
                    if value < 0 or (name in ("quantity", "ratio_from", "ratio_to") and value == 0):
                        raise PortfolioError(f"{name} must be positive.")
                    fields[name] = value
            if "date" in given:
                fields["date"] = date.fromisoformat(str(given["date"])).isoformat()
            if "currency" in given:
                fields["currency"], fields["unit"] = money_unit(str(given["currency"]))
            for name in ("note", "external_ref"):
                if name in given:
                    fields[name] = str(given[name]).strip() or None
            if "provisional" in given:
                fields["provisional"] = int(bool(given["provisional"]))
            merged = {**row, **fields}
            if merged["type"] in ("split", "corporate_action"):
                bad = {"quantity", "price", "currency", "fees", "taxes"} & set(fields)
                if bad:
                    raise PortfolioError(
                        f"A {merged['type']} has no {', '.join(sorted(bad))}; change its ratio, "
                        "date or note."
                    )
            else:
                if {"ratio_from", "ratio_to"} & set(fields):
                    raise PortfolioError("Only a split or corporate action has a ratio.")
                try:
                    check_booking(merged["type"], merged["price"], merged["currency"])
                except ValueError as exc:
                    raise PortfolioError(str(exc)) from exc
            ref = fields.get("external_ref")
            if ref and ref != row["external_ref"]:
                other = store.transaction_by_ref(int(row["portfolio_id"]), ref)
                if other is not None:
                    raise PortfolioError(
                        f"Transaction {other['id']} has the external reference {ref!r} already."
                    )
            before = self.tx_out(row)
            with store.transaction():
                after_row = store.update_transaction(tx_id, fields)
                self._check_portfolio(int(row["portfolio_id"]))
            after = self.tx_out(after_row)
            if after == before:
                return {"changes": []}
            return {
                "changes": [
                    {
                        "action": "edited",
                        "entity": "transaction",
                        "id": tx_id,
                        "before": before,
                        "after": after,
                    }
                ]
            }

        return await self._guarded(run)

    async def delete_transaction(self, tx_id: int) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            row = self._tx(tx_id)
            self._writable(int(row["portfolio_id"]))
            before = self.tx_out(row)
            with self.store.transaction():
                self.store.delete_transaction(tx_id)
                self._check_portfolio(int(row["portfolio_id"]))
            return {
                "changes": [
                    {"action": "deleted", "entity": "transaction", "id": tx_id, "before": before}
                ]
            }

        return await self._guarded(run)

    async def corporate_action(
        self,
        portfolio_id: int,
        instrument: InstrumentInput,
        on: date,
        ratio_from: float,
        ratio_to: float,
        new_instrument: InstrumentInput | None = None,
        note: str | None = None,
        external_ref: str | None = None,
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            self._writable(portfolio_id)
            if ratio_from <= 0 or ratio_to <= 0:
                raise PortfolioError("Both sides of the ratio must be positive.")
            if external_ref:
                existing = store.transaction_by_ref(portfolio_id, external_ref)
                if existing is not None:
                    call.warn(
                        "duplicate",
                        f"A transaction with the external reference {external_ref!r} exists "
                        f"already in this portfolio (ID {existing['id']}); nothing was booked.",
                    )
                    return {"changes": [], "existing": self.tx_out(existing)}
            changes: list[dict[str, Any]] = []
            old = await self.find(call, instrument)
            resolved_new = (
                await self.resolve(call, new_instrument, other_than=int(old["id"]))
                if new_instrument
                else None
            )
            with store.transaction():
                new_id = None
                if resolved_new is not None:
                    new, added_new = self.materialize(resolved_new)
                    if added_new:
                        changes.append(added_new)
                    if new["id"] != old["id"]:
                        if new["kind"] != old["kind"]:
                            raise PortfolioError("A security and a coin cannot be linked.")
                        if int(new["id"]) in self.lineage(int(old["id"])):
                            raise PortfolioError(
                                f"{instrument_label(new)} is a predecessor of "
                                f"{instrument_label(old)}; the link would be circular."
                            )
                        new_id = new["id"]
                row = store.add_transaction(
                    {
                        "portfolio_id": portfolio_id,
                        "instrument_id": old["id"],
                        "type": "corporate_action" if new_id else "split",
                        "date": on.isoformat(),
                        "note": (note or "").strip() or None,
                        "external_ref": external_ref,
                        "new_instrument_id": new_id,
                        "ratio_from": ratio_from,
                        "ratio_to": ratio_to,
                    }
                )
                self._check_portfolio(portfolio_id)
            changes.append(
                {
                    "action": "added",
                    "entity": "transaction",
                    "id": row["id"],
                    "after": self.tx_out(row),
                }
            )
            book = fifo.replay(store.transactions_of(portfolio_id))
            moved = [
                lot.as_dict()
                for lot in book.open_lots
                if lot.instrument_id == (new_id or old["id"])
            ]
            return {"changes": changes, "open_lots_after": moved}

        return await self._guarded(run)

    async def transactions(
        self,
        portfolio_id: int | None = None,
        instrument: InstrumentInput | None = None,
        type: str | None = None,
        provisional: bool | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            if portfolio_id is not None:
                self._portfolio(portfolio_id)
                rows = store.transactions_of(portfolio_id)
            else:
                rows = store.all_transactions()
            if instrument is not None:
                inst = await self.find(call, instrument)
                ids = set(self.lineage(int(inst["id"])))
                rows = [
                    r
                    for r in rows
                    if int(r["instrument_id"]) in ids
                    or (r["new_instrument_id"] is not None and int(r["new_instrument_id"]) in ids)
                ]
            if type is not None:
                rows = [r for r in rows if r["type"] == type]
            if provisional is not None:
                rows = [r for r in rows if bool(r["provisional"]) == provisional]
            if start is not None:
                rows = [r for r in rows if r["date"] >= start.isoformat()]
            if end is not None:
                rows = [r for r in rows if r["date"] <= end.isoformat()]
            return {"transactions": [self.tx_out(r) for r in rows]}

        return await self._guarded(run)

    # -------------------------------------------------- supplied prices

    async def supply_price(self, inp: SuppliedPriceInput) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            currency, unit = money_unit(inp.currency)
            stamp = inp.time if inp.time.tzinfo else inp.time.replace(tzinfo=UTC)
            stamp = stamp.astimezone(UTC).replace(microsecond=0)
            if stamp > datetime.now(UTC) + timedelta(minutes=5):
                raise PortfolioError("The price's time lies in the future.")
            changes: list[dict[str, Any]] = []
            resolved = await self.resolve(call, inp.instrument)
            with store.transaction():
                inst, added = self.materialize(resolved)
                if added:
                    changes.append(added)
                before = store.supplied_price(int(inst["id"]))
                if before is not None and before["price_time"] > stamp.isoformat():
                    raise PortfolioError(
                        f"A newer supplied price of {instrument_label(inst)} is stored already "
                        f"({before['price']} {before['unit']} from {before['source']}, "
                        f"{before['price_time']}); the older one was not stored."
                    )
                after = store.put_supplied_price(
                    int(inst["id"]),
                    inp.price,
                    currency,
                    unit,
                    inp.source.strip(),
                    stamp.isoformat(),
                )
            changes.append(
                {
                    "action": "edited" if before else "added",
                    "entity": "supplied_price",
                    "instrument": {"id": inst["id"], "label": instrument_label(inst)},
                    "before": _supplied_out(before),
                    "after": _supplied_out(after),
                }
            )
            if any(
                a.serves("crypto_quote" if inst["kind"] == "crypto" else "quote")
                for a in self.router.active
            ):
                call.warn(
                    "precedence",
                    "A price from an active service always wins; this supplied price counts "
                    "only while no active service has a price for the instrument.",
                )
            return {"changes": changes}

        return await self._guarded(run)

    # ------------------------------------------------------- valuation

    async def _rate(self, call: Call, from_c: str, to_c: str, on: date | None) -> float | None:
        if from_c == to_c:
            return 1.0
        key = (from_c, to_c, on)
        if key in call.rates:
            return call.rates[key]
        env = await self.router.run(
            "fx_convert",
            FxRequest(amount=1.0, from_currency=from_c, to_currency=to_c, on_date=on),
            what=f"conversion {from_c} → {to_c}",
        )
        call.took(env)
        rate = float(env.data["rate"]) if env.data else None
        call.rates[key] = rate
        return rate

    async def _price(self, call: Call, inst: dict[str, Any], currency: str) -> Priced | None:
        """The current price: from the first active service that has one, else
        the supplied price (plan 6.4 precedence)."""
        key = (int(inst["id"]), currency)
        if key in call.prices:
            return call.prices[key]
        priced: Priced | None = None
        if inst["kind"] == "crypto":
            env = await self.router.run(
                "crypto_quote",
                CryptoQuoteRequest(coin=inst["coin"], vs_currency=currency),
                what=f"quote for {inst['coin']} in {currency}",
            )
            call.took(env)
            if env.data:
                priced = Priced(
                    value=float(env.data["price"]),
                    currency=currency,
                    unit=currency,
                    provider=str(env.provider),
                    origin="service",
                    storable=_storable(env),
                    time=_dt(env.data.get("time")),
                )
        else:
            env = await self.router.run(
                "quote",
                QuoteRequest(
                    instrument=InstrumentRef(
                        isin=inst.get("isin"),
                        symbol=inst.get("symbol"),
                        exchange=inst.get("exchange"),
                    )
                ),
                what=f"quote for {instrument_label(inst)}",
            )
            call.took(env)
            if env.data:
                price = env.data["price"]
                priced = Priced(
                    value=float(price["value"]),
                    currency=price["currency"],
                    unit=price["unit"],
                    provider=str(env.provider),
                    origin="service",
                    storable=_storable(env),
                    time=_dt(env.data.get("time")),
                    previous_close=env.data.get("previous_close"),
                )
        if priced is None:
            priced = self._supplied(call, inst)
        call.prices[key] = priced
        return priced

    def _before_split(self, row: dict[str, Any]) -> bool:
        """Whether a supplied price is per unit of before a split, in whatever
        portfolio that was recorded. On the split's own day a price counts as
        one of after it only when the split was recorded before it came."""
        day = datetime.fromisoformat(row["price_time"]).astimezone(PRICE_TIME).date().isoformat()
        return any(
            ca["type"] == "split"
            and int(ca["instrument_id"]) == int(row["instrument_id"])
            and ca["ratio_to"] != ca["ratio_from"]
            and day <= ca["date"]
            and (ca["date"] != day or row["supplied_at"] <= ca["created_at"])
            for ca in self.store.corporate_actions()
        )

    def _supplied(self, call: Call, inst: dict[str, Any]) -> Priced | None:
        row = self.store.supplied_price(int(inst["id"]))
        if row is None:
            return None
        if self._before_split(row):
            call.warn(
                "price_before_split",
                f"The supplied price of {instrument_label(inst)} is from before a split, so it is "
                "not used. Supply a new one, per new unit.",
            )
            return None
        stamp = datetime.fromisoformat(row["price_time"])
        price_day = stamp.astimezone(PRICE_TIME).date()
        today = self.today()
        max_age = self.settings.supplied_price_max_age
        return Priced(
            value=float(row["price"]),
            currency=row["currency"],
            unit=row["unit"],
            provider="supplied",
            origin="supplied",
            storable=True,
            time=stamp,
            supplied_source=row["source"],
            age_trading_days=trading_days_between(price_day, today),
            stale=is_stale(price_day, today, max_age),
        )

    def _check(
        self, call: Call, inst: dict[str, Any], priced: Priced, *, keep: bool = True
    ) -> Check:
        """Plausibility (section 7); keeps the last valuation price when the
        valuation counts, its service allows storing and ``keep`` is set (a
        watchlist reads prices but values nothing, so it keeps none)."""
        key = (int(inst["id"]), f"{priced.provider}|{priced.currency}|{priced.value!r}")
        if key in call.checks:
            return call.checks[key]
        store = self.store
        inst_id = int(inst["id"])
        ref = choose_reference(
            instrument_id=inst_id,
            currency=priced.currency,
            provider=priced.provider,
            storable=priced.storable,
            previous_close=priced.previous_close,
            previous_close_unit=priced.unit,
            quote_day=priced.time.date() if priced.time else None,
            stored=store.valuation_price(inst_id),
            last_transaction=store.last_priced_transaction(inst_id),
            reset=self._reset(inst_id),
        )
        confirmed = {
            c["reference_hash"]: float(c["confirmed_factor"])
            for c in store.confirmations(inst_id)
            if c["confirmed_factor"] is not None
        }
        result = check(
            priced.major,
            ref,
            self.settings.jump_threshold(str(inst.get("type") or "other")),
            confirmed,
        )
        if keep and result.counts and priced.storable:
            try:
                store.save_valuation_price(
                    inst_id,
                    priced.value,
                    priced.currency,
                    priced.unit,
                    priced.provider,
                    priced.time.isoformat() if priced.time else None,
                    storable=priced.storable,
                )
            except NotStorable:  # pragma: no cover - guarded by the condition above
                pass
        call.checks[key] = result
        return result

    async def _cointracking(self, call: Call) -> Envelope:
        if call.cointracking is None:
            env = await self.router.run(
                "crypto_portfolio",
                CryptoPortfolioRequest(view="balances"),
                what="linked CoinTracking portfolio",
            )
            call.took(env)
            call.cointracking = env
        return call.cointracking

    async def _positions(
        self, call: Call, portfolio: dict[str, Any], with_lots: bool
    ) -> tuple[list[dict[str, Any]], str | None]:
        base = portfolio["base_currency"]
        if portfolio["kind"] == "cointracking":
            return await self._linked_positions(call, portfolio, with_lots)
        book = fifo.replay(self.store.transactions_of(int(portfolio["id"])))
        positions = []
        for inst_id, lots in book.positions().items():
            inst = await self._again(call, self._instrument(inst_id))
            qty = sum(lot.quantity for lot in lots)
            flags: list[str] = []
            if any(lot.provisional for lot in lots):
                flags.append("provisional")
            cost = await self._cost(call, lots, base)
            if cost is None:
                flags.append("unknown_cost")
            priced = await self._price(call, inst, base)
            out: dict[str, Any] = {
                "instrument": instrument_out(inst),
                "quantity": qty,
                "open_lot_count": len(lots),
                "first_opened": min(lot.opened for lot in lots).isoformat(),
                **({"open_lots": [lot.as_dict() for lot in lots]} if with_lots else {}),
                "cost": _round(cost),
                "cost_per_unit": _round(cost / qty) if cost is not None and qty else None,
            }
            await self._value(call, inst, priced, qty, cost, base, out, flags)
            out["flags"] = flags
            positions.append(out)
        return positions, None

    async def _cost(
        self, call: Call, lots: Sequence[fifo.Lot | fifo.LotCost], base: str
    ) -> float | None:
        """The lots' cost in ``base``, each lot converted at the ECB rate of
        the day it was opened (plan 7.1); None when a lot's cost is unknown
        or a rate is missing."""
        total = 0.0
        for lot in lots:
            if lot.cost is None or lot.currency is None:
                return None
            rate = await self._rate(call, lot.currency, base, lot.opened)
            if rate is None:
                return None
            total += lot.cost * rate
        return total

    async def _value(
        self,
        call: Call,
        inst: dict[str, Any],
        priced: Priced | None,
        qty: float,
        cost: float | None,
        base: str,
        out: dict[str, Any],
        flags: list[str],
    ) -> None:
        out["price"] = priced.as_dict() if priced else None
        out["value"] = out["gain"] = out["gain_pct"] = None
        if priced is None:
            flags.append("unpriced")
            out["plausibility"] = {"status": "not_checked"}
            return
        if priced.stale:
            flags.append("stale")
        result = self._check(call, inst, priced)
        out["plausibility"] = result.as_dict()
        if result.status == "flagged":
            flags.append("implausible")
        elif result.status == "not_checked":
            flags.append("not_checked")
        elif result.status == "confirmed":
            flags.append("confirmed_jump")
        rate = await self._rate(call, priced.currency, base, None)
        out["exchange_rate"] = {"from": priced.currency, "to": base, "rate": rate}
        if rate is None:
            flags.append("no_exchange_rate")
            return
        value = qty * priced.major * rate
        out["value"] = _round(value)
        if cost is not None:
            out["gain"] = _round(value - cost)
            out["gain_pct"] = _round((value - cost) / cost * 100, 2) if cost else None

    async def _again(self, call: Call, inst: dict[str, Any]) -> dict[str, Any]:
        """The instrument, looked up again when no service could resolve it."""
        if inst["kind"] != "security" or inst["resolved_by"] != "caller":
            return inst
        if call.lookups >= MAX_LOOKUPS or not (inst["isin"] or inst["wkn"] or inst["exchange"]):
            return inst
        if time.monotonic() < self._retry_at.get(int(inst["id"]), 0.0):
            return inst
        call.lookups += 1
        fill = await self._look_up_again(call, inst)
        if fill.get("_limited"):
            call.lookups = MAX_LOOKUPS
        with self.store.transaction():
            return self._complete(inst, fill)[0]

    async def _linked_positions(
        self, call: Call, portfolio: dict[str, Any], with_lots: bool = False
    ) -> tuple[list[dict[str, Any]], str | None]:
        env = await self._cointracking(call)
        if env.data is None:
            return [], env.error or "CoinTracking could not be read."
        base = portfolio["base_currency"]
        positions = []
        for holding in env.data.get("holdings", []):
            amount = float(holding["amount"])
            if amount <= 0:
                continue
            coin = str(holding["coin"]).upper()
            inst = self.store.find_instrument(coin=coin)
            flags = ["unknown_cost"]
            price = (holding.get("extras") or {}).get("cointracking_price")
            currency = holding.get("value_currency")
            if price is None and holding.get("value") is not None and amount:
                price = float(holding["value"]) / amount
            out: dict[str, Any] = {
                "instrument": instrument_out(inst)
                if inst
                else {"kind": "crypto", "coin": coin, "label": coin},
                "quantity": amount,
                **({"open_lots": []} if with_lots else {}),
                "cost": None,
                "cost_per_unit": None,
                "cost_note": "CoinTracking computes cost and gains itself; see crypto_portfolio "
                "with the view gains.",
            }
            priced = None
            if price is not None and currency:
                priced = Priced(
                    value=float(price),
                    currency=str(currency),
                    unit=str(currency),
                    provider="cointracking",
                    origin="cointracking",
                    # The owner's own data, but a market price CoinTracking
                    # computed: not kept as a last valuation price.
                    storable=False,
                )
            if inst is None:
                out["price"] = priced.as_dict() if priced else None
                out["plausibility"] = {"status": "not_checked"}
                out["value"] = out["gain"] = out["gain_pct"] = None
                if priced is None:
                    flags.append("unpriced")
                else:
                    flags.append("not_checked")
                    rate = await self._rate(call, priced.currency, base, None)
                    out["exchange_rate"] = {"from": priced.currency, "to": base, "rate": rate}
                    if rate is None:
                        flags.append("no_exchange_rate")
                    else:
                        out["value"] = _round(amount * priced.major * rate)
            else:
                await self._value(call, inst, priced, amount, None, base, out, flags)
            out["flags"] = flags
            positions.append(out)
        return positions, None

    async def portfolio_list(
        self,
        portfolio_id: int | None = None,
        total_currency: str | None = None,
        with_lots: bool = False,
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            return await self.overview(call, portfolio_id, total_currency, with_lots)

        return await self._guarded(run)

    async def overview(
        self,
        call: Call,
        portfolio_id: int | None = None,
        total_currency: str | None = None,
        with_lots: bool = False,
    ) -> dict[str, Any]:
        """Positions and totals of one or all portfolios (plan 6.3, section 7)."""
        store = self.store
        rows = [self._portfolio(portfolio_id)] if portfolio_id else store.portfolios()
        results = []
        for row in rows:
            positions, error = await self._positions(call, row, with_lots)
            results.append(
                {"portfolio": portfolio_out(row), "positions": positions, "error": error}
            )
        await self._double_counts(call, results, portfolio_id is None)
        self._same_twice(call, results)
        for res in results:
            res["totals"] = _totals(
                res["positions"], res["portfolio"]["base_currency"], res["error"]
            )
            _shares(res["positions"], res["totals"]["value"])
        out: dict[str, Any] = {"portfolios": results}
        if portfolio_id is None and results:
            out["total"] = await self._overall(call, results, total_currency)
        return out

    async def _double_counts(
        self, call: Call, results: list[dict[str, Any]], all_listed: bool
    ) -> None:
        """A coin in the linked CoinTracking portfolio and in a portfolio of
        transactions is possibly counted twice (6.1)."""
        linked = self.store.cointracking_portfolio()
        if linked is None:
            return
        linked_res = next((r for r in results if r["portfolio"]["id"] == linked["id"]), None)
        if linked_res is not None:
            linked_positions = linked_res["positions"]
        else:
            holds_crypto = any(
                p["instrument"].get("kind") == "crypto" for r in results for p in r["positions"]
            )
            if not holds_crypto:
                return
            linked_positions, _ = await self._linked_positions(call, linked)
        linked_coins = {p["instrument"].get("coin") for p in linked_positions}
        own_coins = {
            p["instrument"].get("coin")
            for r in results
            if r["portfolio"]["kind"] == "transactions"
            for p in r["positions"]
            if p["instrument"].get("kind") == "crypto"
        }
        if not all_listed:
            # Coins held in other transaction portfolios count too.
            for row in self.store.portfolios():
                if row["kind"] != "transactions":
                    continue
                for lot in fifo.replay(self.store.transactions_of(int(row["id"]))).open_lots:
                    inst = self.store.instrument(lot.instrument_id)
                    if inst and inst["kind"] == "crypto":
                        own_coins.add(inst["coin"])
        both = linked_coins & own_coins
        if not both:
            return
        for r in results:
            for p in r["positions"]:
                if p["instrument"].get("coin") in both and "double_counted" not in p["flags"]:
                    p["flags"].append("double_counted")
        call.warn(
            "double_counted",
            "Held both in the linked CoinTracking portfolio and in a portfolio of transactions, "
            "so possibly counted twice: " + ", ".join(sorted(str(c) for c in both)) + ". Keep "
            "each coin in one of them.",
        )

    def _same_twice(self, call: Call, results: list[dict[str, Any]]) -> None:
        """Held securities stored twice, as versions before 0.2.1 did when one
        was named once by ISIN and once by WKN or symbol."""
        ids = {
            int(p["instrument"]["id"])
            for r in results
            for p in r["positions"]
            if p["instrument"].get("kind") == "security"
        }
        seen: list[tuple[dict[str, Any], set[Any]]] = []
        for row in self.store.instruments() if ids else ():
            if row["kind"] != "security":
                continue
            inst_id = int(row["id"])
            figi, pairs, _ = self._marks(row)
            marks: set[Any] = {figi, row["wkn"] or wkn_of(row["isin"]), *pairs} - {None}
            for other, known in seen:
                if (
                    {inst_id, int(other["id"])} & ids
                    and marks & known
                    and not contradict(row, other)
                    and inst_id not in self.lineage(int(other["id"]))
                    and int(other["id"]) not in self.lineage(inst_id)
                ):
                    call.warn(
                        "possible_same_instrument",
                        f"Instruments {other['id']} ({instrument_label(other)}) and {inst_id} "
                        f"({instrument_label(row)}) are probably the same security, stored "
                        "twice. If the owner agrees, join them with portfolio_merge_instruments.",
                    )
            seen.append((row, marks))

    async def _overall(
        self, call: Call, results: list[dict[str, Any]], total_currency: str | None
    ) -> dict[str, Any]:
        bases = {r["portfolio"]["base_currency"] for r in results}
        currency = (
            check_currency(total_currency)
            if total_currency
            else (bases.pop() if len(bases) == 1 else "EUR")
        )
        value = cost = gain = 0.0
        incomplete: list[dict[str, Any]] = []
        for r in results:
            t = r["totals"]
            rate = await self._rate(call, t["currency"], currency, None)
            if rate is None:
                incomplete.append(
                    {"portfolio": r["portfolio"]["name"], "reason": "no_exchange_rate"}
                )
                continue
            value += (t["value"] or 0.0) * rate
            cost += (t["cost"] or 0.0) * rate
            gain += (t["gain"] or 0.0) * rate
            for item in t["incomplete"]:
                incomplete.append({"portfolio": r["portfolio"]["name"], **item})
            for p in r["positions"]:
                if "double_counted" in p["flags"]:
                    incomplete.append(
                        {
                            "portfolio": r["portfolio"]["name"],
                            "position": p["instrument"].get("label"),
                            "reason": "double_counted",
                        }
                    )
        out = {
            "currency": currency,
            "value": _round(value, 2),
            "cost": _round(cost, 2),
            "gain": _round(gain, 2),
            "gain_pct": _round(gain / cost * 100, 2) if cost else None,
            "complete": not incomplete,
            "incomplete": incomplete,
        }
        if len({r["portfolio"]["base_currency"] for r in results} | {currency}) > 1:
            out["note"] = (
                "Portfolio totals in other currencies are converted at today's ECB reference rate."
            )
        return out

    # ---------------------------------------------------- confirm price

    async def confirm_price(
        self, instrument: InstrumentInput, reason: str, portfolio_id: int | None = None
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            reason_text = reason.strip()
            if not reason_text:
                raise PortfolioError("Give the reason why the jump is real.")
            inst = await self.find(call, instrument)
            currency = self._valuation_currency(inst, portfolio_id)
            priced = await self._price(call, inst, currency)
            if priced is None:
                raise PortfolioError(
                    f"{instrument_label(inst)} has no current price, so there is no jump "
                    "to confirm."
                )
            result = self._check(call, inst, priced)
            if result.status != "flagged" or result.reference is None:
                call.warn(
                    "unchanged",
                    f"The price of {instrument_label(inst)} is not flagged "
                    f"({result.status}); nothing to confirm.",
                )
                return {"changes": [], "plausibility": result.as_dict()}
            with self.store.transaction():
                row = self.store.add_confirmation(
                    int(inst["id"]),
                    result.reference.kind,
                    result.reference.key,
                    reason_text,
                    coarse_factor(priced.major / result.reference.value),
                )
            call.checks.clear()
            return {
                "changes": [
                    {
                        "action": "added",
                        "entity": "price_confirmation",
                        "id": row["id"],
                        "instrument": {"id": inst["id"], "label": instrument_label(inst)},
                        "after": {
                            "reference": result.as_dict()["reference"],
                            "price": priced.as_dict(),
                            "change_pct": round(result.change_pct or 0.0, 2),
                            "reason": reason_text,
                            "expires": "with the next reference value, or when the price moves "
                            f"more than {result.threshold_pct:g} % from the confirmed one",
                        },
                    }
                ]
            }

        return await self._guarded(run)

    def _valuation_currency(self, inst: dict[str, Any], portfolio_id: int | None) -> str:
        if portfolio_id is not None:
            return str(self._portfolio(portfolio_id)["base_currency"])
        for row in self.store.portfolios():
            if row["kind"] != "transactions":
                continue
            book = fifo.replay(self.store.transactions_of(int(row["id"])))
            if any(lot.instrument_id == inst["id"] for lot in book.open_lots):
                return str(row["base_currency"])
        return "EUR"

    # ----------------------------------------------------------- closed

    async def closed(
        self, portfolio_id: int | None = None, instrument: InstrumentInput | None = None
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            rows = [self._portfolio(portfolio_id)] if portfolio_id else store.portfolios()
            ids: set[int] | None = None
            if instrument is not None:
                inst = await self.find(call, instrument)
                ids = set(self.lineage(int(inst["id"])))
            out = []
            for row in rows:
                if row["kind"] != "transactions":
                    continue
                base = row["base_currency"]
                book = fifo.replay(store.transactions_of(int(row["id"])))
                lots = []
                realised = 0.0
                incomplete: list[dict[str, Any]] = []
                for c in book.closed_lots:
                    if ids is not None and c.instrument_id not in ids:
                        continue
                    item = await self._closed_lot(call, c, base)
                    lots.append(item)
                    if c.kind != "sell":
                        continue
                    if item["result"] is None:
                        incomplete.append(
                            {
                                "position": item["instrument"]["label"],
                                "lot_id": c.lot_id,
                                "reason": "unknown_cost" if c.cost is None else "no_exchange_rate",
                            }
                        )
                    else:
                        realised += item["result"]
                out.append(
                    {
                        "portfolio": portfolio_out(row),
                        "closed_lots": lots,
                        "totals": {
                            "currency": base,
                            "realised_result": _round(realised, 2),
                            "complete": not incomplete,
                            "incomplete": incomplete,
                        },
                    }
                )
            return {"portfolios": out}

        return await self._guarded(run)

    async def _closed_lot(self, call: Call, c: fifo.ClosedLot, base: str) -> dict[str, Any]:
        inst = self.store.instrument(c.instrument_id)
        cost_rate = (
            await self._rate(call, c.cost_currency, base, c.opened) if c.cost_currency else None
        )
        sale_rate = await self._rate(call, c.currency, base, c.closed) if c.currency else None
        cost = c.cost * cost_rate if c.cost is not None and cost_rate is not None else None
        proceeds = (
            c.proceeds * sale_rate if c.proceeds is not None and sale_rate is not None else None
        )
        fees = c.fees * sale_rate if sale_rate is not None else (0.0 if not c.fees else None)
        result = None
        if c.kind == "sell" and cost is not None and proceeds is not None and fees is not None:
            result = proceeds - fees - cost
        return {
            "instrument": {"id": c.instrument_id, "label": instrument_label(inst)},
            "lot_id": c.lot_id,
            "kind": c.kind,
            "opened": c.opened.isoformat(),
            "closed": c.closed.isoformat(),
            "holding_days": c.holding_days,
            "quantity": c.quantity,
            "cost": _round(cost),
            "proceeds": _round(proceeds),
            "fees": _round(fees),
            "taxes": _round(c.taxes * sale_rate) if sale_rate is not None else None,
            "result": _round(result),
            "currency": base,
            "closing_transaction_id": c.closing_transaction_id,
            "provisional": c.provisional,
            "booked_in": {
                "cost_currency": c.cost_currency,
                "cost": _round(c.cost),
                "sale_currency": c.currency,
                "proceeds": _round(c.proceeds),
                "fees": _round(c.fees),
            },
        }

    # -------------------------------------------------- holdings history

    async def holdings_history(
        self,
        portfolio_id: int,
        instrument: InstrumentInput | None = None,
        valuation_dates: list[date] | None = None,
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            row = self._portfolio(portfolio_id)
            if row["kind"] != "transactions":
                raise PortfolioError(
                    "The linked CoinTracking portfolio has no history in palaia; see "
                    "crypto_portfolio for CoinTracking's own view."
                )
            book = fifo.replay(store.transactions_of(portfolio_id))
            ids: set[int] | None = None
            if instrument is not None:
                inst = await self.find(call, instrument)
                ids = set(self.lineage(int(inst["id"])))
            states = [s for s in book.states if ids is None or s.instrument_id in ids]
            base = row["base_currency"]
            out_states = []
            for s in states:
                item = s.as_dict()
                item["instrument"] = {
                    "id": s.instrument_id,
                    "label": instrument_label(store.instrument(s.instrument_id)),
                }
                # Cost in the base currency, as portfolio_list gives it.
                cost = await self._cost(call, s.lots, base)
                item["cost"] = _round(cost)
                item["currency"] = base
                if cost is None:
                    unknown = any(lot.cost is None or lot.currency is None for lot in s.lots)
                    item["cost_missing"] = "unknown_cost" if unknown else "no_exchange_rate"
                out_states.append(item)
            out: dict[str, Any] = {"portfolio": portfolio_out(row), "states": out_states}
            if valuation_dates:
                if len(valuation_dates) > MAX_VALUATION_DATES:
                    raise PortfolioError(
                        f"At most {MAX_VALUATION_DATES} valuation dates per call; each costs "
                        "service calls."
                    )
                out["valuations"] = await self._valuations(
                    call, book, sorted(set(valuation_dates)), row["base_currency"], ids
                )
            return out

        return await self._guarded(run)

    async def _valuations(
        self,
        call: Call,
        book: fifo.Book,
        days: list[date],
        base: str,
        ids: set[int] | None,
    ) -> list[dict[str, Any]]:
        """Value the holdings on past days with prices fetched now from the
        services and not stored (plan 6.3)."""
        held = {d: book.holdings_on(d) for d in days}
        wanted = {i for h in held.values() for i in h if ids is None or i in ids}
        closes: dict[int, tuple[list[dict[str, Any]], str, str] | None] = {}
        for inst_id in sorted(wanted):
            inst = self._instrument(inst_id)
            start, end = days[0] - timedelta(days=10), days[-1]
            if inst["kind"] == "crypto":
                env = await self.router.run(
                    "crypto_history",
                    CryptoHistoryRequest(coin=inst["coin"], vs_currency=base, start=start, end=end),
                    what=f"price history for {inst['coin']} in {base}",
                )
                call.took(env)
                closes[inst_id] = (env.data["bars"], base, base) if env.data else None
            else:
                env = await self.router.run(
                    "history",
                    HistoryRequest(
                        instrument=InstrumentRef(
                            isin=inst.get("isin"),
                            symbol=inst.get("symbol"),
                            exchange=inst.get("exchange"),
                        ),
                        start=start,
                        end=end,
                        # The quantities held on a past day are the shares
                        # as they were then; only as-traded closes match them.
                        basis="as_traded",
                    ),
                    what=f"price history for {instrument_label(inst)}",
                )
                call.took(env)
                if env.data and env.data.get("basis") != "as_traded":
                    call.warn(
                        "price_basis",
                        f"{instrument_label(inst)}: {env.provider} delivered closes adjusted "
                        "for later splits, which do not match the quantities held then; left "
                        "unpriced.",
                        env.provider,
                    )
                    closes[inst_id] = None
                    continue
                closes[inst_id] = (
                    (env.data["bars"], env.data["currency"], env.data["unit"]) if env.data else None
                )
        out = []
        for day in days:
            total = 0.0
            missing: list[str] = []
            items = []
            for inst_id, qty in sorted(held[day].items()):
                if ids is not None and inst_id not in ids:
                    continue
                label = instrument_label(self.store.instrument(inst_id))
                series = closes.get(inst_id)
                bar = _close_on(series[0], day) if series else None
                if series is None or bar is None:
                    missing.append(label)
                    items.append({"instrument": label, "quantity": qty, "value": None})
                    continue
                rate = await self._rate(call, series[1], base, day)
                if rate is None:
                    missing.append(label)
                    items.append({"instrument": label, "quantity": qty, "value": None})
                    continue
                value = qty * to_major(float(bar["close"]), series[2]) * rate
                total += value
                items.append(
                    {
                        "instrument": label,
                        "quantity": qty,
                        "close": bar["close"],
                        "close_date": str(bar["time"])[:10],
                        "unit": series[2],
                        "value": _round(value),
                    }
                )
            out.append(
                {
                    "date": day.isoformat(),
                    "positions": items,
                    "value": _round(total, 2),
                    "currency": base,
                    "complete": not missing,
                    "incomplete": [{"position": m, "reason": "unpriced"} for m in missing],
                }
            )
        return out


# ------------------------------------------------------------ module helpers


def _pick(matches: list[dict[str, Any]], inp: InstrumentInput) -> dict[str, Any] | None:
    if not matches:
        return None
    pool = matches
    if inp.isin:
        same = [m for m in pool if m.get("isin") == inp.isin]
        if not same:
            return None
        pool = same
    elif inp.symbol:
        same = [m for m in pool if str(m.get("symbol", "")).upper() == inp.symbol.upper()]
        if not same:
            return None
        pool = same
    if inp.exchange:
        on = [m for m in pool if m.get("exchange") == inp.exchange]
        if on:
            return on[0]
        if not (inp.isin or inp.wkn):
            # Named by its symbol there: one on another exchange can be another
            # company. Left are listings whose exchange the service does not
            # name by MIC, when they are all of one security.
            pool = [m for m in pool if not m.get("exchange")]
            names = {
                (m.get("extras") or {}).get("share_class_figi") or _plain(m.get("name")) or None
                for m in pool
            }
            if len(names) != 1 or None in names:
                return None
    return pool[0]


def _family(matches: list[dict[str, Any]], match: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The listings of the security that was asked for: the match, and those
    with its ISIN or share class."""
    if match is None:
        return []
    share = (match.get("extras") or {}).get("share_class_figi")
    return [
        m
        for m in matches
        if m is match
        or (match.get("isin") and m.get("isin") == match["isin"])
        or (share and (m.get("extras") or {}).get("share_class_figi") == share)
    ]


def _dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _close_on(bars: list[dict[str, Any]], day: date) -> dict[str, Any] | None:
    best = None
    for bar in bars:
        if str(bar["time"])[:10] <= day.isoformat():
            best = bar
    return best


def _supplied_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "price": row["price"],
        "currency": row["currency"],
        "unit": row["unit"],
        "source": row["source"],
        "time": row["price_time"],
    }


def _totals(positions: list[dict[str, Any]], base: str, error: str | None) -> dict[str, Any]:
    """Portfolio value and gain over the positions that count, marked
    incomplete with the positions that keep it from being whole (section 7)."""
    value = cost = 0.0
    gain_value = 0.0
    incomplete: list[dict[str, Any]] = []
    if error:
        incomplete.append({"position": None, "reason": "source_unavailable", "detail": error})
    for p in positions:
        label = p["instrument"].get("label")
        flags = p["flags"]
        excluded = None
        if "unpriced" in flags:
            excluded = "unpriced"
        elif "implausible" in flags:
            excluded = "implausible"
        elif "no_exchange_rate" in flags:
            excluded = "no_exchange_rate"
        if excluded:
            incomplete.append({"position": label, "reason": excluded, "counted": False})
            continue
        p_value = p["value"] or 0.0
        value += p_value
        if "stale" in flags:
            incomplete.append({"position": label, "reason": "stale", "counted": True})
        if p["cost"] is None:
            incomplete.append({"position": label, "reason": "unknown_cost", "counted": True})
        else:
            cost += p["cost"]
            gain_value += p_value
    gain = gain_value - cost
    return {
        "currency": base,
        "value": _round(value, 2),
        "cost": _round(cost, 2),
        "gain": _round(gain, 2),
        "gain_pct": _round(gain / cost * 100, 2) if cost else None,
        "complete": not incomplete,
        "incomplete": incomplete,
    }


def _shares(positions: list[dict[str, Any]], total: float | None) -> None:
    for p in positions:
        counted = p["value"] is not None and not {"implausible", "unpriced"} & set(p["flags"])
        p["share_pct"] = _round(p["value"] / total * 100, 2) if counted and total else None

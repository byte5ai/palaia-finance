"""Watchlists (plan 6.5): any number of named lists of instruments, each
entry with a note and an optional target and stop price.

Built on :class:`~.service.PortfolioService`, so a watchlist means the same
security as the portfolio: instruments are resolved once and stored the same
way (6.6), prices come from the active services or a supplied price by the
same precedence (6.4), and the same plausibility check runs on them (section
7). A watchlist values nothing, so it never keeps a price, not even the last
valuation price a portfolio keeps.

Each entry carries the ISIN and the symbol every active service uses for the
instrument, so the AI can build any export itself. A security's symbol per
service is asked once, when the instrument first lands on a watchlist, and
stored; a symbol from a service whose terms forbid storing it is not kept.
"""

from __future__ import annotations

from typing import Any

from ..adapters.base import Adapter
from ..models import SearchRequest
from ..router import Router
from .models import EntryInput, WatchlistInput, check_levels, money_unit
from .plausibility import to_major
from .service import (
    Call,
    PortfolioError,
    PortfolioService,
    _storable,
    instrument_label,
    instrument_out,
    symbol_out,
)

#: Fields of an entry the caller can clear in ``watchlist_edit``.
CLEARABLE = ("note", "target_price", "stop_price")


def watchlist_out(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row["id"], "name": row["name"]}


def _level(row: dict[str, Any], column: str) -> dict[str, Any] | None:
    if row[column] is None:
        return None
    return {"price": row[column], "currency": row["currency"], "unit": row["unit"]}


def _listing(matches: list[dict[str, Any]], inst: dict[str, Any]) -> dict[str, Any] | None:
    """The match that is this instrument: the same ISIN, or without one the
    same symbol; on the stored exchange when the service lists it there."""
    if inst.get("isin"):
        pool = [m for m in matches if m.get("isin") == inst["isin"]]
    elif inst.get("symbol"):
        pool = [m for m in matches if str(m.get("symbol", "")).upper() == inst["symbol"].upper()]
    else:
        return None
    if not pool:
        return None
    if inst.get("exchange"):
        on = [m for m in pool if m.get("exchange") == inst["exchange"]]
        if on:
            return on[0]
    return pool[0]


class WatchlistService:
    def __init__(self, core: PortfolioService) -> None:
        self.core = core

    @property
    def store(self) -> Any:
        return self.core.store

    # ---------------------------------------------------------- lookups

    def _watchlist(self, watchlist_id: int) -> dict[str, Any]:
        row = self.store.watchlist(watchlist_id)
        if row is None:
            raise PortfolioError(f"No watchlist with ID {watchlist_id}.")
        return row

    def _entry(self, entry_id: int) -> dict[str, Any]:
        row = self.store.entry(entry_id)
        if row is None:
            raise PortfolioError(f"No watchlist entry with ID {entry_id}.")
        return row

    # ---------------------------------------------------------- symbols

    def _symbol_services(self, kind: str) -> list[Adapter]:
        """The active services that name an instrument of this kind by their
        own symbol: for a security every one that searches securities, for
        a coin every one that prices coins."""
        tools = ("crypto_quote", "crypto_history") if kind == "crypto" else ("search_instrument",)
        return [a for a in self.core.router.active if any(a.serves(t) for t in tools)]

    def symbols_of(self, inst: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        """The symbols of the active services, and the active services that
        have none stored. A coin is asked for by its symbol everywhere."""
        services = self._symbol_services(str(inst["kind"]))
        if inst["kind"] == "crypto":
            return [
                {
                    "service": a.name,
                    "symbol": inst["coin"],
                    "exchange": None,
                    "provider_symbol": None,
                }
                for a in services
            ], []
        stored = {r["service"]: r for r in self.store.symbols(int(inst["id"]))}
        found = [symbol_out(stored[a.name]) for a in services if a.name in stored]
        missing = [a.name for a in services if a.name not in stored]
        return found, missing

    async def _lookup(
        self, call: Call, ident: dict[str, Any], services: list[str]
    ) -> list[dict[str, Any]]:
        """Ask each named service for its own listing of the instrument
        (``ident`` holds isin, symbol, exchange). Nothing is written here."""
        label = instrument_label({"kind": "security", "id": "new", **ident})
        query = ident.get("isin") or ident.get("symbol") or ident.get("wkn")
        if not query:
            return []
        found = []
        for adapter in self.core.router.active:
            if adapter.name not in services:
                continue
            env = await Router([adapter]).run(
                "search_instrument",
                SearchRequest(query=query, limit=20),
                what=f"symbol of {label} at {adapter.title}",
            )
            call.took(env)
            if env.data is None:
                continue
            if not _storable(env):
                call.warn(
                    "not_stored",
                    f"{adapter.title} forbids storing its results; its symbol of {label} is "
                    "not kept.",
                    adapter.name,
                )
                continue
            match = _listing((env.data or {}).get("instruments") or [], ident)
            if match is None:
                call.warn(
                    "not_covered", f"{adapter.title} has no listing of {label}.", adapter.name
                )
                continue
            found.append(
                {
                    "service": adapter.name,
                    "symbol": match["symbol"],
                    "exchange": match.get("exchange"),
                    "provider_symbol": match.get("provider_symbol"),
                }
            )
        return found

    def _keep(self, inst: dict[str, Any], listings: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Store the listings; the change that reports the added symbols."""
        kept = []
        for item in listings:
            row = self.store.put_symbol(
                int(inst["id"]),
                item["service"],
                item["symbol"],
                item.get("exchange"),
                item.get("provider_symbol"),
            )
            if row is not None:
                kept.append(symbol_out(row))
        if not kept:
            return None
        return {
            "action": "added",
            "entity": "instrument_symbols",
            "instrument": {"id": inst["id"], "label": instrument_label(inst)},
            "after": kept,
        }

    # ------------------------------------------------------------ output

    def entry_out(self, row: dict[str, Any]) -> dict[str, Any]:
        inst = self.core._instrument(int(row["instrument_id"]))
        symbols, missing = self.symbols_of(inst)
        return {
            "id": row["id"],
            "watchlist_id": row["watchlist_id"],
            "instrument": {**instrument_out(inst), "symbols": symbols, "symbols_missing": missing},
            "note": row["note"],
            "target": _level(row, "target_price"),
            "stop": _level(row, "stop_price"),
            "added_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ------------------------------------------------------------ writes

    async def create(self, inp: WatchlistInput) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            with self.store.transaction():
                row = self.store.add_watchlist(inp.name)
            return {
                "changes": [{"action": "added", "entity": "watchlist", "after": watchlist_out(row)}]
            }

        return await self.core._guarded(run)

    async def delete(self, watchlist_id: int, delete_entries: bool = False) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            row = self._watchlist(watchlist_id)
            entries = self.store.entries_of(watchlist_id)
            if entries and not delete_entries:
                raise PortfolioError(
                    f"Watchlist {watchlist_id} ({row['name']}) holds {len(entries)} entr"
                    f"{'y' if len(entries) == 1 else 'ies'}; deleting it deletes them too. "
                    "Repeat with delete_entries true to do so."
                )
            deleted = [self.entry_out(e) for e in entries]
            with self.store.transaction():
                self.store.delete_watchlist(watchlist_id)
            return {
                "changes": [
                    {
                        "action": "deleted",
                        "entity": "watchlist",
                        "id": watchlist_id,
                        "before": watchlist_out(row),
                        "deleted_entries": deleted,
                    }
                ]
            }

        return await self.core._guarded(run)

    async def add(self, inp: EntryInput) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            wl = self._watchlist(inp.watchlist_id)
            resolved = await self.core.resolve(call, inp.instrument)
            if resolved.row is not None:
                existing = store.entry_for(int(wl["id"]), int(resolved.row["id"]))
                if existing is not None:
                    call.warn(
                        "duplicate",
                        f"{instrument_label(resolved.row)} is on watchlist {wl['id']} already "
                        f"(entry {existing['id']}); nothing was added. Change it with "
                        "watchlist_edit.",
                    )
                    return {"changes": [], "existing": self.entry_out(existing)}
                ident = {**resolved.row, **resolved.fill}
                have = {r["service"] for r in store.symbols(int(ident["id"]))}
            else:
                ident = resolved.fields or {}
                # The service that resolved it is not asked again.
                have = {ident["_asked"]} if ident.get("_asked") else set()
            listings: list[dict[str, Any]] = []
            if ident.get("kind") == "security":
                wanted = [a.name for a in self._symbol_services("security") if a.name not in have]
                listings = await self._lookup(call, ident, wanted)
            currency, unit = money_unit(inp.currency) if inp.currency else (None, None)
            changes: list[dict[str, Any]] = []
            with store.transaction():
                inst, added = self.core.materialize(resolved)
                if added:
                    changes.append(added)
                if store.entry_for(int(wl["id"]), int(inst["id"])) is not None:
                    raise PortfolioError(
                        f"{instrument_label(inst)} was added to watchlist {wl['id']} by another "
                        "call meanwhile; nothing was added."
                    )
                kept = self._keep(inst, listings)
                if kept:
                    changes.append(kept)
                row = store.add_entry(
                    int(wl["id"]),
                    int(inst["id"]),
                    {
                        "note": inp.note,
                        "target_price": inp.target_price,
                        "stop_price": inp.stop_price,
                        "currency": currency,
                        "unit": unit,
                    },
                )
            changes.append(
                {
                    "action": "added",
                    "entity": "watchlist_entry",
                    "id": row["id"],
                    "after": self.entry_out(row),
                }
            )
            return {"changes": changes}

        return await self.core._guarded(run)

    async def rename(self, watchlist_id: int, name: str) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            before = self._watchlist(watchlist_id)
            new_name = WatchlistInput(name=name).name
            if new_name == before["name"]:
                return {"changes": []}
            with self.store.transaction():
                after = self.store.rename_watchlist(watchlist_id, new_name)
            return {
                "changes": [
                    {
                        "action": "edited",
                        "entity": "watchlist",
                        "id": watchlist_id,
                        "before": watchlist_out(before),
                        "after": watchlist_out(after),
                    }
                ]
            }

        return await self.core._guarded(run)

    async def edit_entry(
        self,
        entry_id: int,
        note: str | None = None,
        target_price: float | None = None,
        stop_price: float | None = None,
        currency: str | None = None,
        clear: list[str] | None = None,
        resolve_symbols: bool = False,
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            row = self._entry(entry_id)
            fields: dict[str, Any] = {}
            if note is not None:
                fields["note"] = note.strip() or None
            for name, value in (("target_price", target_price), ("stop_price", stop_price)):
                if value is not None:
                    if value <= 0:
                        raise PortfolioError(f"{name} must be positive.")
                    fields[name] = float(value)
            if currency is not None:
                fields["currency"], fields["unit"] = money_unit(currency)
            for name in clear or ():
                if name not in CLEARABLE:
                    raise PortfolioError(
                        f"{name!r} cannot be cleared; clear one of {', '.join(CLEARABLE)}."
                    )
                if name in fields:
                    raise PortfolioError(f"{name} is both given and cleared.")
                fields[name] = None
            merged = {**row, **fields}
            if merged["target_price"] is None and merged["stop_price"] is None:
                if currency is not None:
                    raise PortfolioError(
                        "The currency belongs to the target and stop price; the entry would "
                        "have neither."
                    )
                fields["currency"] = fields["unit"] = None
            else:
                try:
                    check_levels(merged["target_price"], merged["stop_price"], merged["currency"])
                except ValueError as exc:
                    raise PortfolioError(str(exc)) from exc
            fields = {k: v for k, v in fields.items() if row[k] != v}
            inst = self.core._instrument(int(row["instrument_id"]))
            listings: list[dict[str, Any]] = []
            if resolve_symbols and inst["kind"] == "security":
                _, missing = self.symbols_of(inst)
                listings = await self._lookup(call, inst, missing)
            before = self.entry_out(row)
            changes: list[dict[str, Any]] = []
            with store.transaction():
                kept = self._keep(inst, listings)
                after_row = store.update_entry(entry_id, fields) if fields else row
            if kept:
                changes.append(kept)
            if fields:
                changes.append(
                    {
                        "action": "edited",
                        "entity": "watchlist_entry",
                        "id": entry_id,
                        "before": before,
                        "after": self.entry_out(after_row),
                    }
                )
            return {"changes": changes}

        return await self.core._guarded(run)

    async def remove(self, entry_id: int) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            row = self._entry(entry_id)
            before = self.entry_out(row)
            with self.store.transaction():
                self.store.delete_entry(entry_id)
            return {
                "changes": [
                    {
                        "action": "deleted",
                        "entity": "watchlist_entry",
                        "id": entry_id,
                        "before": before,
                    }
                ]
            }

        return await self.core._guarded(run)

    # ------------------------------------------------------------- reads

    async def list(
        self, watchlist_id: int | None = None, with_prices: bool = False, currency: str = "EUR"
    ) -> dict[str, Any]:
        async def run(call: Call) -> Any:
            store = self.store
            rows = [self._watchlist(watchlist_id)] if watchlist_id else store.watchlists()
            out = []
            for wl in rows:
                entries = []
                for row in store.entries_of(int(wl["id"])):
                    item = self.entry_out(row)
                    if with_prices:
                        await self._priced(call, row, item, currency)
                    entries.append(item)
                out.append({"watchlist": watchlist_out(wl), "entries": entries})
            return {"watchlists": out}

        return await self.core._guarded(run)

    async def _priced(
        self, call: Call, row: dict[str, Any], item: dict[str, Any], currency: str
    ) -> None:
        """The current price, its plausibility, and where it stands against
        the target (reached at or above it) and the stop (reached at or
        below it). A coin is quoted in the entry's currency, else in
        ``currency``. Nothing is stored."""
        core = self.core
        inst = core._instrument(int(row["instrument_id"]))
        flags: list[str] = []
        priced = await core._price(call, inst, row["currency"] or currency)
        item["price"] = priced.as_dict() if priced else None
        levels = [
            (key, column, kind)
            for key, column, kind in (
                ("target", "target_price", "target_reached"),
                ("stop", "stop_price", "stop_reached"),
            )
            if row[column] is not None
        ]
        for key, _, _ in levels:
            item[key].update(reached=None, distance_pct=None)
        if priced is None:
            flags.append("unpriced")
            item["plausibility"] = {"status": "not_checked"}
            item["flags"] = flags
            return
        if priced.stale:
            flags.append("stale")
        result = core._check(call, inst, priced, keep=False)
        item["plausibility"] = result.as_dict()
        if result.status == "flagged":
            flags.append("implausible")
        elif result.status == "not_checked":
            flags.append("not_checked")
        elif result.status == "confirmed":
            flags.append("confirmed_jump")
        if levels:
            rate = await core._rate(call, row["currency"], priced.currency, None)
            if row["currency"] != priced.currency:
                item["exchange_rate"] = {
                    "from": row["currency"],
                    "to": priced.currency,
                    "rate": rate,
                }
            if rate is None:
                flags.append("no_exchange_rate")
            else:
                for key, column, flag in levels:
                    level = to_major(float(row[column]), str(row["unit"])) * rate
                    item[key]["distance_pct"] = round((priced.major / level - 1.0) * 100.0, 2)
                    if result.status == "flagged":
                        # An implausible price raises no target or stop.
                        continue
                    reached = priced.major >= level if key == "target" else priced.major <= level
                    item[key]["reached"] = reached
                    if reached:
                        flags.append(flag)
        item["flags"] = flags

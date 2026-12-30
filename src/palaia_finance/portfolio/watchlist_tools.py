"""The MCP tools of the Watchlists group (plan 6.5, 9.4)."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from ..envelope import guard
from ..models import InstrumentType
from ..units import check_currency
from .models import EntryInput, WatchlistInput
from .tools import DELETE, READ, WRITE, _required, instrument_input
from .watchlists import WatchlistService

#: Tools this group registers, read and write.
READ_TOOLS = ("watchlist_list",)
WRITE_TOOLS = (
    "watchlist_create",
    "watchlist_delete",
    "watchlist_add",
    "watchlist_edit",
    "watchlist_remove",
)

Clearable = Literal["note", "target_price", "stop_price"]


def register_watchlist_tools(server: MCPServer, service: WatchlistService) -> None:
    @server.tool(annotations=READ)
    async def watchlist_list(
        watchlist_id: int | None = None, with_prices: bool = False, currency: str = "EUR"
    ) -> dict[str, Any]:
        """Watchlists with their entries: the instrument (ISIN, WKN, name,
        type, and in symbols the symbol each active service uses for it;
        symbols_missing names active services without one), note, target
        and stop price with currency and unit. With with_prices true, each
        entry also gets its current price from the active services (or a
        supplied price), the plausibility check, and per target and stop
        distance_pct (price against the level) and reached: the target at
        or above it, the stop at or below it, flagged in flags as
        target_reached or stop_reached; an implausible price reaches
        neither. Coins without a target currency are quoted in currency.
        Nothing is stored. Without watchlist_id: all watchlists."""
        return await guard(
            lambda: service.list(watchlist_id, with_prices, check_currency(currency))
        )

    @server.tool(annotations=WRITE)
    async def watchlist_create(name: str) -> dict[str, Any]:
        """Create a named watchlist."""
        return await guard(lambda: service.create(WatchlistInput(name=name)))

    @server.tool(annotations=DELETE)
    async def watchlist_delete(watchlist_id: int, delete_entries: bool = False) -> dict[str, Any]:
        """Delete a watchlist by its ID. A watchlist with entries is only
        deleted with delete_entries true, and its entries with it; the
        result lists them."""
        return await guard(lambda: service.delete(watchlist_id, delete_entries))

    @server.tool(annotations=WRITE)
    async def watchlist_add(
        watchlist_id: int,
        note: str | None = None,
        target_price: float | None = None,
        stop_price: float | None = None,
        currency: str | None = None,
        instrument_id: int | None = None,
        isin: str | None = None,
        wkn: str | None = None,
        symbol: str | None = None,
        exchange: str | None = None,
        coin: str | None = None,
        instrument_type: InstrumentType | None = None,
        separate_instrument: bool = False,
    ) -> dict[str, Any]:
        """Add an instrument to a watchlist, with an optional note, target
        and stop price (both in currency; GBX for pence). Name the
        instrument by ISIN, WKN, symbol and exchange (MIC), coin, or a
        stored instrument_id; a new one is resolved once and stored with
        the symbol each active service uses for it. An instrument already
        on the watchlist is not added again: the result returns its entry.
        separate_instrument as in portfolio_add_transaction."""
        return await guard(
            lambda: service.add(
                EntryInput(
                    watchlist_id=watchlist_id,
                    instrument=_required(
                        instrument_input(
                            instrument_id,
                            isin,
                            wkn,
                            symbol,
                            exchange,
                            coin,
                            instrument_type,
                            separate_instrument,
                        )
                    ),
                    note=note,
                    target_price=target_price,
                    stop_price=stop_price,
                    currency=currency,
                )
            )
        )

    @server.tool(annotations=WRITE)
    async def watchlist_edit(
        watchlist_id: int | None = None,
        name: str | None = None,
        entry_id: int | None = None,
        note: str | None = None,
        target_price: float | None = None,
        stop_price: float | None = None,
        currency: str | None = None,
        clear: list[Clearable] | None = None,
        resolve_symbols: bool = False,
    ) -> dict[str, Any]:
        """Rename a watchlist (watchlist_id and name), or change an entry by
        its entry_id: note, target_price, stop_price, currency (of both
        prices); only the fields given change, and clear empties note,
        target_price or stop_price. resolve_symbols asks the active services
        that have no symbol of the entry's instrument yet. Reports the
        watchlist or entry before and after."""

        async def run() -> dict[str, Any]:
            if (watchlist_id is None) == (entry_id is None):
                raise ValueError(
                    "Give watchlist_id to rename a watchlist, or entry_id to change an entry."
                )
            if watchlist_id is not None:
                given = [
                    n
                    for n, v in (
                        ("note", note),
                        ("target_price", target_price),
                        ("stop_price", stop_price),
                        ("currency", currency),
                        ("clear", clear),
                    )
                    if v is not None
                ]
                if resolve_symbols:
                    given.append("resolve_symbols")
                if given:
                    raise ValueError(
                        f"{', '.join(given)} belong to an entry; give its entry_id instead."
                    )
                if name is None:
                    raise ValueError("Give the watchlist's new name.")
                return await service.rename(watchlist_id, name)
            if name is not None:
                raise ValueError("name renames a watchlist; give its watchlist_id instead.")
            return await service.edit_entry(
                int(entry_id or 0),
                note,
                target_price,
                stop_price,
                currency,
                list(clear) if clear else None,
                resolve_symbols,
            )

        return await guard(run)

    @server.tool(annotations=DELETE)
    async def watchlist_remove(entry_id: int) -> dict[str, Any]:
        """Remove an entry from its watchlist by the entry's ID (never by
        search). The instrument stays stored."""
        return await guard(lambda: service.remove(entry_id))
